"""Static witnesses for state tables, ordered reducers and UI event handlers."""

import re
from collections.abc import Iterator

from tree_sitter import Node

from ..plugin_fields import _FUNCTIONS, _binding, _name, _properties
from .model import AXIS, Machine, ancestor, scalar, walk

_ENUM = re.compile(r"(?:[A-Z_]+_STATU[ES]_LIST|[a-z]\w*(?:Status|State))$")
_HINT = re.compile(rb"STATU[ES]_LIST|machineStatus|deviceStatus|heatStatus|work_status")
_MEMBER = re.compile(r"(?:this\.)?(?:\w+\.){0,5}\w+$", re.ASCII)


def _unwrap(n: Node) -> Node:
    while n.type in {"parenthesized_expression", "sequence_expression"}:
        n = n.named_children[-1]
    return n


def _enum(n: Node | None) -> tuple[str, str] | None:
    if n and n.type == "member_expression":
        group = _name(n.child_by_field_name("object"))
        if _ENUM.fullmatch(group) and _name(n):
            return group, _name(n)
    return None


def _field(n: Node) -> str:
    if n.type == "member_expression" and len(n.text) <= 100:
        text = n.text.decode()
        if _MEMBER.fullmatch(text):
            return text
    return ""


def _value(obj: Node, name: str) -> Node | None:
    prop = _properties(obj).get(name)
    return prop.child_by_field_name("value") if prop else None


def _defs(fn: Node, before: int) -> dict[str, Node]:
    """Collect direct local aliases up to a use, excluding sibling callbacks."""
    result = {}
    for item in walk(fn, _FUNCTIONS):
        if item.start_byte >= before:
            break
        if item.type == "variable_declarator" and (value := item.child_by_field_name("value")):
            result[_name(item.child_by_field_name("name"))] = value
    return result


def _expr(n: Node, env: dict[str, Node]) -> str:
    """Render a restricted predicate vocabulary. Never include a function body."""
    n = _unwrap(n)
    if n.type == "identifier":
        ref = env.get(_name(n))
        return (_name(ref) if ref and ref.type == "member_expression" else "") or _name(n)
    if n.type == "binary_expression":
        op = n.child_by_field_name("operator").text.decode()
        a, b = (_expr(n.child_by_field_name(key), env) for key in ("left", "right"))
        return f"({a} {op} {b})"
    if n.type == "unary_expression":
        op = n.child_by_field_name("operator").text.decode()
        return op + _expr(n.child_by_field_name("argument"), env)
    if n.type == "subscript_expression":
        return (
            _name(n.child_by_field_name("object"))
            + "["
            + _expr(n.child_by_field_name("index"), env)
            + "]"
        )
    if pair := _enum(n):
        return ".".join(pair)
    return scalar(n) or _field(n) or "?"


def _numeric_table(node: Node) -> list[str] | None:
    """Resolve a truthy code lookup only for a unique literal table in this bundle."""
    obj = node.child_by_field_name("object")
    key = _name(obj)
    root = ancestor(node, "program")
    if not key.endswith("_CODE_LIST") or not root:
        return None
    tables = []
    for statement in root.named_children:
        if key.encode() not in statement.text:
            continue
        for item in walk(statement):
            if (
                item.type != "assignment_expression"
                or _name(item.child_by_field_name("left")) != key
            ):
                continue
            table = item.child_by_field_name("right")
            if table.type != "object":
                continue
            codes = []
            for prop in table.named_children:
                if prop.type != "pair":
                    return None
                code = prop.child_by_field_name("key").text.strip(b"'\"")
                val = prop.child_by_field_name("value")
                if not code.isdigit() or val.type != "string":
                    return None
                if len(val.text) > 2:
                    codes.append(code.decode())
            tables.append(codes)
    return tables[0] if len(tables) == 1 else None


def _predicate(node: Node, env: dict) -> list:
    """Compile a bounded expression vocabulary for the offline viewer."""
    n = _unwrap(node)
    child = n.child_by_field_name
    if n.type == "identifier":
        ref = env.get(_name(n))
        if ref and ref.type == "member_expression" and _name(ref):
            return ["field", _name(ref)]
    elif n.type == "number" and n.text.isdigit():
        return ["constant", int(n.text)]
    elif n.type == "unary_expression" and child("operator").text == b"+":
        return ["num", _predicate(child("argument"), env)]
    elif n.type == "binary_expression":
        op = child("operator").text.decode()
        if op in {"==", "===", ">", "||", "&&"}:
            return [op, _predicate(child("left"), env), _predicate(child("right"), env)]
    elif n.type == "subscript_expression" and (codes := _numeric_table(n)) is not None:
        return ["in", _predicate(child("index"), env), codes]
    return ["unknown"]


def _classifier(machine: Machine, fn: Node, result: str, initial: Node) -> None:
    """Recognize assignments to the returned state in a prioritized ternary chain."""
    env = _defs(fn, initial.start_byte)
    nodes = list(walk(fn, _FUNCTIONS))
    if not any(
        n.type == "pair"
        and _name(n.child_by_field_name("key")) == "machineStatus"
        and _name(n.child_by_field_name("value")) == result
        for n in nodes
    ):
        return
    for n in nodes:
        if n.type != "assignment_expression" or _name(n.child_by_field_name("left")) != result:
            continue
        if not (pair := _enum(n.child_by_field_name("right"))):
            continue
        # The false arms are represented by first-match priority. A nested write
        # inside an already matched short circuit is a separate override.
        guards = []
        current = n
        while current.parent and current.parent != fn:
            parent = current.parent
            if parent.type == "ternary_expression" and current == parent.child_by_field_name(
                "consequence"
            ):
                guards.append(parent.child_by_field_name("condition"))
            if (
                parent.type == "binary_expression"
                and parent.child_by_field_name("operator").text == b"&&"
                and current == parent.child_by_field_name("right")
            ):
                guards.append(parent.child_by_field_name("left"))
            current = parent
        if guards:
            target = machine.state(*pair, n)
            kind = "override" if len(guards) > 1 else "priority"
            guards.reverse()
            machine.rule(target, " && ".join(_expr(item, env) for item in guards), n, kind)
            predicate = _predicate(guards[0], env)
            for item in guards[1:]:
                predicate = ["&&", predicate, _predicate(item, env)]
            machine.rules[-1]["predicate"] = predicate
    machine.rule(machine.state(*_enum(initial), initial), "otherwise", initial, "priority")
    machine.rules[-1]["predicate"] = ["default"]


def _dispatch(n: Node) -> Node | None:
    if n.type != "object":
        return None
    if _name(_value(n, "type")) != "SET_MACHINE_STATUS":
        return None
    payload = _value(n, "payload")
    return _value(payload, "status") if payload and payload.type == "object" else None


def _decide(condition: Node, env: dict, variable: str, source: tuple) -> bool | None:
    condition = _unwrap(condition)
    if condition.type == "identifier" and _name(condition) in env:
        condition = env[_name(condition)]
    if condition.type != "binary_expression":
        return None
    op = condition.child_by_field_name("operator").text
    left, right = condition.child_by_field_name("left"), condition.child_by_field_name("right")
    target = _enum(right)
    if (
        _name(left) == variable
        and target
        and target[0] == source[0]
        and op in (b"===", b"==", b"!==", b"!=")
    ):
        return (source == target) == (op in (b"===", b"=="))
    return None


def _writes(node: Node, env: dict, variable: str, source: tuple) -> Iterator[Node]:
    """Follow only statically selected branches of a synchronous event handler."""
    if node.type in _FUNCTIONS or node.type == "switch_statement":
        return
    if node.type in {"ternary_expression", "if_statement"}:
        test = _decide(node.child_by_field_name("condition"), env, variable, source)
        if test is not None:
            arm = node.child_by_field_name("consequence" if test else "alternative")
            if arm:
                yield from _writes(arm, env, variable, source)
        return
    if node.type == "binary_expression" and node.child_by_field_name("operator").text in (
        b"&&",
        b"||",
        b"??",
    ):
        return
    if (value := _dispatch(node)) and _enum(value):
        yield value
    for child in node.named_children:
        yield from _writes(child, env, variable, source)


def _command(call: Node, env: dict[str, Node]) -> dict:
    bindings = {}
    for key, value in env.items():
        bindings[key] = _binding(value, bindings)
    for arg in call.child_by_field_name("arguments").named_children[:2]:
        obj = _binding(arg, bindings)
        if not isinstance(obj, Node):
            continue
        obj = _value(obj, "commands") or obj
        if obj.type == "object":
            return {
                k: scalar(v.child_by_field_name("value")) or "?"
                for k, v in _properties(obj).items()
                if k
            }
    return {}


def _switch(machine: Machine, switch: Node) -> None:
    variable = _name(switch.child_by_field_name("value"))
    cases = switch.child_by_field_name("body").named_children
    if not any(_enum(case.child_by_field_name("value")) for case in cases):
        return
    fn = ancestor(switch, *_FUNCTIONS, "program")
    outer = ancestor(fn, *_FUNCTIONS, "program")
    env = _defs(outer, fn.start_byte) if outer else {}
    parent = fn.parent
    handler = _name(parent.child_by_field_name("name")) if parent else ""
    inline = (
        parent and parent.type == "pair" and _name(parent.child_by_field_name("key")) == "onPress"
    )
    linked = (
        handler
        and outer
        and any(
            p.type == "pair"
            and _name(p.child_by_field_name("key")) == "onPress"
            and _name(p.child_by_field_name("value")) == handler
            for p in walk(outer)
        )
    )
    event = "onPress" if inline or linked else "switch"
    for case in cases:
        pair = _enum(case.child_by_field_name("value"))
        if not pair:
            continue
        start = machine.state(*pair, case)
        effects = []
        guards = []
        commands = []
        for statement in case.children_by_field_name("body"):
            if statement.type == "if_statement" and (
                statement.child_by_field_name("consequence").type == "return_statement"
            ):
                guards.append("!" + _expr(statement.child_by_field_name("condition"), env))
                continue
            if statement.type in {"return_statement", "break_statement", "throw_statement"}:
                break
            if statement.type != "expression_statement":
                continue
            effects.extend(_writes(statement, env, variable, pair))
            for call in walk(
                statement, _FUNCTIONS | {"if_statement", "ternary_expression", "binary_expression"}
            ):
                if (
                    call.type == "call_expression"
                    and _name(call.child_by_field_name("function")) == "sendDeviceCommands"
                ):
                    commands.append(call)
        if not commands and not effects:
            continue
        # Several plugins dispatch an optimistic update immediately after the switch.
        tail = switch.next_named_sibling
        if tail and tail.type == "expression_statement":
            effects.extend(_writes(tail, env, variable, pair))
        writes = [{"state": machine.state(*_enum(w), w), "at": machine.at(w)} for w in effects]
        site = commands[0] if commands else case
        target = writes[-1]["state"] if writes else None
        command = _command(site, _defs(fn, site.start_byte)) if commands else {}
        machine.action(start, target, event, site, " && ".join(guards), command, writes)
        if commands:
            sequence = [(site.start_byte, "send"), *((w.start_byte, "write") for w in effects)]
            machine.transitions[-1]["order"] = [step for _, step in sorted(sequence)]


def _codes(machine: Machine, node: Node, name: str, right: Node) -> None:
    """Recover Babel's table construction via the exported enum reference."""
    fn = ancestor(node, *_FUNCTIONS, "program")
    table = _defs(fn, node.start_byte).get(_name(right))
    if not table or table.type != "parenthesized_expression":
        return
    groups = {}
    for item in walk(fn, _FUNCTIONS):
        if item.start_byte >= node.start_byte:
            break
        if item.type == "assignment_expression":
            group = _name(item.child_by_field_name("left"))
            if _ENUM.fullmatch(group):
                groups[_name(item.child_by_field_name("right"))] = group
    for call in walk(table):
        if call.type != "call_expression":
            continue
        args = call.child_by_field_name("arguments").named_children
        if len(args) != 3 or args[1].type != "member_expression" or not scalar(args[2]):
            continue
        group = groups.get(_name(args[1].child_by_field_name("object")))
        key = f"{machine.namespace}.{group}.{_name(args[1])}"
        if key in machine.states:
            machine.states[key].update(code=scalar(args[2]), table=name, code_at=machine.at(call))


def _free_action(machine: Machine, call: Node) -> None:
    """One synchronous command and one explicit dispatch, no known source condition."""
    fn = ancestor(call, *_FUNCTIONS, "switch_statement")
    if not fn or fn.type == "switch_statement":
        return
    body = fn.child_by_field_name("body")
    if not body or body.type != "statement_block" or body.named_child_count != 1:
        return
    statement = body.named_children[0]
    if statement.type != "expression_statement":
        return
    expr = statement.named_children[0]
    if (
        expr.type != "sequence_expression"
        or expr.named_child_count != 2
        or call not in expr.named_children
    ):
        return
    send_first = expr.named_children[0] == call
    second = expr.named_children[1 if send_first else 0]
    if second.type != "call_expression":
        return
    args = second.child_by_field_name("arguments").named_children
    if len(args) != 1 or not (value := _dispatch(args[0])) or not (pair := _enum(value)):
        return
    target = machine.state(*pair, value)
    machine.action(
        None,
        target,
        "handler",
        call,
        command=_command(call, {}),
        writes=[{"state": target, "at": machine.at(value)}],
    )
    machine.transitions[-1]["order"] = ["send", "write"] if send_first else ["write", "send"]


def _assignment(machine: Machine, node: Node) -> None:
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    name = _name(left)
    if name.endswith("_VALUE_LIST") and right.type == "identifier":
        _codes(machine, node, name, right)
    elif _ENUM.fullmatch(name) and name not in {"initState", "initialState"}:
        if right.type == "identifier":
            fn = ancestor(node, *_FUNCTIONS, "program")
            right = _defs(fn, node.start_byte).get(_name(right), right)
        if right.type == "object":
            for key, prop in _properties(right).items():
                label = scalar(prop.child_by_field_name("value"))
                if key and label:
                    machine.state(name, key, prop, label)
    elif AXIS.search(name) and scalar(right) and (axis := _field(left)):
        if ".status." in axis or ".deviceStatus." in axis:
            machine.state(_axis(left), scalar(right), node)
        branch = ancestor(node, "if_statement", *_FUNCTIONS)
        if not branch or branch.type != "if_statement":
            return
        cond = _unwrap(branch.child_by_field_name("condition"))
        if cond.type != "binary_expression" or cond.child_by_field_name("operator").text not in (
            b"==",
            b"===",
        ):
            return
        a, b = cond.child_by_field_name("left"), cond.child_by_field_name("right")
        if scalar(a):
            a, b = b, a
        block = branch.child_by_field_name("consequence")
        if _field(a) == axis and scalar(b) and block.start_byte <= node.start_byte < block.end_byte:
            machine.action(
                machine.state(_axis(left), scalar(b), cond),
                machine.state(_axis(left), scalar(right), node),
                "assignment",
                node,
            )


def _named_table(machine: Machine, obj: Node) -> None:
    name = scalar(_value(obj, "key"))
    if not (AXIS.search(name) or name.endswith("_mode_set")):
        return
    table = _value(obj, "value")
    if not table or table.type != "object":
        return
    for key, prop in _properties(table).items():
        if key and (label := scalar(prop.child_by_field_name("value"))):
            machine.state(name, key, prop, label)


def _axis(n: Node) -> str:
    fields = _field(n).split(".")
    for group in ("deviceStatus", "statusData", "appData", "status"):
        if group in fields[:-1]:
            return ".".join(fields[fields.index(group) :])
    return _field(n)


def _observe(machine: Machine, n: Node) -> None:
    if n.child_by_field_name("operator").text not in (b"===", b"==", b"!=", b"!=="):
        return
    a, b = n.child_by_field_name("left"), n.child_by_field_name("right")
    if scalar(a):
        a, b = b, a
    if not scalar(b) or not (AXIS.search(_name(a)) or _name(a) in {"heat", "reheating"}):
        return
    axis = _axis(a)
    if axis.startswith(("deviceStatus.", "appData.", "statusData.", "status.")):
        machine.state(axis, scalar(b), n)
    elif axis.count(".") == 1:
        fn = ancestor(n, *_FUNCTIONS, "program")
        env = {}
        for key, value in _defs(fn, n.start_byte).items():
            env[key] = _binding(value, env)
        if env.get(axis.split(".")[0]) == "status":
            machine.state(f"deviceStatus.{_name(a)}", scalar(b), n)


def inspect_js(machine: Machine, root: Node) -> None:
    for statement in root.named_children:
        machine.module = None
        call = statement.named_children[0] if statement.named_child_count else None
        if (
            call
            and call.type == "call_expression"
            and _name(call.child_by_field_name("function")) == "__d"
        ):
            if not _HINT.search(statement.text):
                continue
            args = call.child_by_field_name("arguments").named_children
            if len(args) > 1 and args[1].type == "number" and args[1].text.isdigit():
                machine.module = int(args[1].text)
        for n in walk(statement):
            if n.type == "assignment_expression":
                _assignment(machine, n)
            elif n.type == "binary_expression":
                _observe(machine, n)
            elif n.type == "pair" and _name(n.child_by_field_name("key")) == "key":
                _named_table(machine, n.parent)
            elif n.type == "variable_declarator" and _enum(value := n.child_by_field_name("value")):
                fn = ancestor(n, *_FUNCTIONS)
                if fn:
                    _classifier(machine, fn, _name(n.child_by_field_name("name")), value)
            elif (
                n.type == "call_expression"
                and _name(n.child_by_field_name("function")) == "sendDeviceCommands"
            ):
                _free_action(machine, n)
            elif n.type == "switch_statement":
                _switch(machine, n)
