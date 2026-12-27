"""Follow local event callbacks under one candidate state at a time."""

from dataclasses import dataclass

from tree_sitter import Node

from ..plugin_fields import _FUNCTIONS, _name
from .javascript import _defs, _enum, _unwrap, _value
from .model import Machine, ancestor, walk


def _resolve(node: Node | None, env: dict[str, Node]) -> Node | None:
    seen = set()
    while node and node.type == "identifier" and _name(node) in env:
        if node.id in seen:
            return None
        seen.add(node.id)
        node = env[_name(node)]
    return node


def _status(n: Node, env: dict) -> bool:
    ref = _resolve(_unwrap(n), env)
    return bool(ref and ref.type == "member_expression" and _name(ref) == "machineStatus")


def _truth(n: Node, env: dict, state: tuple, depth: int = 0) -> bool | None:
    """Three-valued evaluation. Unknowns never select an arm."""
    if depth > 20:
        return None
    n = _resolve(_unwrap(n), env)
    if not n:
        return None
    if n.type in {"true", "false", "number"}:
        return {b"true": True, b"false": False, b"1": True, b"0": False}.get(n.text)
    if n.type == "unary_expression" and n.child_by_field_name("operator").text == b"!":
        value = _truth(n.child_by_field_name("argument"), env, state, depth + 1)
        return None if value is None else not value
    if n.type != "binary_expression":
        return None
    a, b = n.child_by_field_name("left"), n.child_by_field_name("right")
    op = n.child_by_field_name("operator").text
    if op in (b"&&", b"||"):
        left = _truth(a, env, state, depth + 1)
        if left is None or left == (op == b"||"):
            return left
        return _truth(b, env, state, depth + 1)
    if _enum(a):
        a, b = b, a
    target = _enum(b)
    if (
        target
        and state
        and target[0] == state[0]
        and _status(a, env)
        and op in (b"==", b"===", b"!=", b"!==")
    ):
        return (target == state) == (op in (b"==", b"==="))
    return None


def _hooks(env: dict) -> dict[str, str]:
    """Pair value and setter only when the two slots come from the same useState."""
    slots = {}
    for key, n in env.items():
        if n.type != "subscript_expression":
            continue
        base = _resolve(n.child_by_field_name("object"), env)
        if not base or base.type != "call_expression":
            continue
        args = base.child_by_field_name("arguments").named_children
        origin = base
        if len(args) == 2 and args[1].text == b"2":
            origin = _resolve(args[0], env)
        if not origin or origin.type != "call_expression":
            continue
        if _name(origin.child_by_field_name("function")) == "useState":
            slots.setdefault(base.id, {})[n.child_by_field_name("index").text] = key
    return {v[b"0"]: v[b"1"] for v in slots.values() if b"0" in v and b"1" in v}


@dataclass
class _Route:
    env: dict[str, Node]
    state: tuple[str, str]
    target: Node
    confirm: dict[str, Node]
    constrained: bool = False
    loading: bool = False

    def visible(self, prop: Node, owner: Node) -> bool:
        child = prop
        while child.parent and child.parent != owner:
            n = child.parent
            if n.type in {"ternary_expression", "if_statement"}:
                cond = n.child_by_field_name("condition")
                test = _truth(cond, self.env, self.state)
                # A guard on props.loading is environmental, independent of status.
                if test is None:
                    ref = _resolve(cond, self.env)
                    if not ref or ref.type != "binary_expression":
                        return False
                    var = ref.child_by_field_name("right")
                    if (
                        ref.child_by_field_name("operator").text != b"&&"
                        or _name(_resolve(var, self.env)) != "loading"
                        or child != n.child_by_field_name("alternative")
                    ):
                        return False
                    self.loading = True
                else:
                    if child != n.child_by_field_name("consequence" if test else "alternative"):
                        return False
                    self.constrained = True
            elif n.type in {"binary_expression", "switch_case"}:
                return False
            child = n
        return True

    def follow(self, node: Node, depth: int = 0) -> list[tuple[str, Node]] | None:
        """Trace only direct calls, selected branches and a paired confirmation dialog."""
        if depth > 32:
            return None
        if node == self.target:
            return []
        kind = node.type
        if kind in _FUNCTIONS:
            return self.follow(node.child_by_field_name("body"), depth + 1)
        if kind == "call_expression":
            fn = node.child_by_field_name("function")
            if fn.type != "identifier":
                return None
            args = node.child_by_field_name("arguments").named_children
            if (
                _name(fn) in self.confirm
                and len(args) == 1
                and _truth(args[0], self.env, self.state)
            ):
                return [("open", node), ("onConfirm", self.confirm[_name(fn)])]
            callee = _resolve(fn, self.env)
            if callee and callee.type in _FUNCTIONS:
                tail = self.follow(callee, depth + 1)
                if tail is not None:
                    return [("call", node), *tail]
            return None
        if kind == "switch_statement":
            if not _status(node.child_by_field_name("value"), self.env):
                return None
            selected = False
            for case in node.child_by_field_name("body").named_children:
                selected |= _enum(case.child_by_field_name("value")) == self.state
                if selected:
                    self.constrained = True
                    children = case.children_by_field_name("body")
                    if children:
                        return self.follow(children[0], depth + 1)
            return None
        if kind in {"ternary_expression", "if_statement"}:
            answer = _truth(node.child_by_field_name("condition"), self.env, self.state)
            if answer is None:
                return None
            self.constrained = True
            arm = node.child_by_field_name("consequence" if answer else "alternative")
            return self.follow(arm, depth + 1) if arm else None
        if kind in {
            "expression_statement",
            "return_statement",
            "parenthesized_expression",
            "sequence_expression",
            "statement_block",
        }:
            for n in node.named_children:
                result = self.follow(n, depth + 1)
                if result is not None or n.type in {
                    "return_statement",
                    "if_statement",
                    "switch_statement",
                }:
                    return result
        return None


def _paths(machine: Machine, fn: Node, action: dict) -> list[dict]:
    component = ancestor(fn, *_FUNCTIONS, "program")
    if not component:
        return []
    env = _defs(component, component.end_byte)
    hooks = _hooks(env)
    buttons = []
    confirm = {}
    for prop in walk(component, _FUNCTIONS):
        if prop.type != "pair":
            continue
        key = _name(prop.child_by_field_name("key"))
        ref = _resolve(prop.child_by_field_name("value"), env)
        if key == "onPress" and ref and ref.type in _FUNCTIONS:
            buttons.append((prop, ref))
        if key == "onConfirm" and ref == fn:
            visible = _name(_value(prop.parent, "modalVisible"))
            if visible in hooks:
                confirm[hooks[visible]] = prop
    axis = machine.states[action["source"] or action["target"]]["axis"]
    if action["source"]:
        # For a switch case, the action already carries a source and command.
        for prop, button in buttons:
            if button == fn:
                state = machine.states[action["source"]]["name"]
                route = _Route(env, (axis, state), fn, confirm)
                visible = route.visible(prop, component)
                conditions = [action.get("guard")]
                if visible and route.loading:
                    conditions.append("!loading")
                return [
                    {
                        **action,
                        "path": [{"kind": "onPress", "at": machine.at(prop)}],
                        "guard": " && ".join(filter(None, conditions)),
                    }
                ]
        return []
    results = []
    for key, state in machine.states.items():
        if (
            state["axis"] != axis
            or state["at"]["source"] != machine.namespace
            or "label" not in state
        ):
            continue
        for prop, button in buttons:
            route = _Route(env, (axis, state["name"]), fn, confirm)
            if not route.visible(prop, component):
                continue
            trace = route.follow(button)
            if trace is None or not route.constrained:
                continue
            path = [{"kind": k, "at": machine.at(n)} for k, n in [("onPress", prop), *trace]]
            results.append(
                {
                    **action,
                    "source": key,
                    "event": "onConfirm" if path[-1]["kind"] == "onConfirm" else "onPress",
                    "path": path,
                    "guard": "!loading" if route.loading else "",
                }
            )
    return results


def expand_handlers(machine: Machine, root: Node) -> None:
    modules = {}
    for statement in root.named_children:
        if statement.type != "expression_statement":
            continue
        call = statement.named_children[0]
        if call.type == "call_expression" and _name(call.child_by_field_name("function")) == "__d":
            args = call.child_by_field_name("arguments").named_children
            if len(args) == 3 and args[1].type == "number" and args[1].text.isdigit():
                modules[int(args[1].text)] = args
    actions = []
    for t in machine.transitions:
        if t["at"]["source"] != machine.namespace or t["event"] not in {"handler", "onPress"}:
            actions.append(t)
            continue
        site = t["at"]
        machine.module = site["module"]
        point = (site["line"] - 1, site["column"] - 1)
        node = root.descendant_for_point_range(point, point)
        fn = ancestor(node, *_FUNCTIONS)
        routes = _paths(machine, fn, t) if fn else []
        for route in routes:
            button = route["path"][0]["at"]
            point = (button["line"] - 1, button["column"] - 1)
            prop = ancestor(root.descendant_for_point_range(point, point), "pair")
            if prop and (checks := _button_checks(machine, prop, modules)):
                route["checks"] = checks
        actions.extend(routes or [t])
    machine.transitions = actions


def _dependency(prop: Node, module: list[Node]) -> int | None:
    """Link the component in createElement to its actual Metro dependency."""
    factory, _, deps = module
    call = ancestor(prop, "call_expression")
    if not call or _name(call.child_by_field_name("function")) != "createElement":
        return None
    args = call.child_by_field_name("arguments").named_children
    if len(args) < 2 or args[1] != prop.parent:
        return None
    target = args[0]
    if target.type == "member_expression":
        target = target.child_by_field_name("object")
    params = factory.child_by_field_name("parameters").named_children
    if len(params) < 7 or deps.type != "array":
        return None
    ref = _resolve(target, _defs(factory, prop.start_byte))
    if not ref or ref.type != "call_expression":
        return None
    inner = ref.child_by_field_name("arguments").named_children
    if len(inner) == 1 and inner[0].type == "call_expression":
        ref = inner[0]
    require = ref.child_by_field_name("function")
    keys = ref.child_by_field_name("arguments").named_children
    if require.text != params[1].text or len(keys) != 1 or keys[0].type != "subscript_expression":
        return None
    key = keys[0]
    index = key.child_by_field_name("index").text
    if key.child_by_field_name("object").text != params[6].text or not index.isdigit():
        return None
    if int(index) < deps.named_child_count:
        entry = deps.named_children[int(index)]
        if entry.type == "number" and entry.text.isdigit():
            return int(entry.text)
    return None


def _check(node: Node, env: dict, props: Node) -> dict | None:
    """Recognize the predicate || optOut pattern used by shared button wrappers."""
    if node.type != "binary_expression" or node.child_by_field_name("operator").text != b"||":
        return None
    flag = _resolve(node.child_by_field_name("right"), env)
    if not flag:
        return None
    if flag.type == "binary_expression" and flag.child_by_field_name("operator").text == b"&&":
        flag = _resolve(flag.child_by_field_name("right"), env)
    option = _name(flag)
    if not option.startswith("nonCheck"):
        return None
    explicit = _value(props, option)
    bypass = _truth(explicit, {}, ()) if explicit else False
    value = True
    target = node.child_by_field_name("left")
    if target.type == "unary_expression" and target.child_by_field_name("operator").text == b"!":
        target = target.child_by_field_name("argument")
        value = False
    elif target.type == "binary_expression":
        if target.child_by_field_name("operator").text != b"!==":
            return None
        a, b = target.child_by_field_name("left"), target.child_by_field_name("right")
        if a.type == "string" or _enum(a):
            a, b = b, a
        if _enum(b):
            value = _enum(b)[1]
        elif b.type == "string":
            value = _name(b) or (b.text[1:-1].decode() if b.text[1:-1].isdigit() else "")
        else:
            return None
        if not value:
            return None
        target = a
    field = _name(_resolve(target, env))
    if not field:
        return None
    return {
        "field": field,
        "op": "is" if isinstance(value, bool) else "!==",
        "value": value,
        "option": option,
        "bypass": bypass,
    }


def _button_checks(machine: Machine, prop: Node, modules: dict) -> list:
    local = modules.get(machine.module)
    if not local or (module_id := _dependency(prop, local)) not in modules:
        return []
    factory = modules[module_id][0]
    checks = []
    for call in walk(factory):
        if (
            call.type != "call_expression"
            or call.child_by_field_name("function").type != "identifier"
        ):
            continue
        fn = ancestor(call, *_FUNCTIONS)
        if (
            not fn
            or fn.parent.type != "pair"
            or _name(fn.parent.child_by_field_name("key")) != "onPress"
        ):
            continue
        wrapper = ancestor(fn, *_FUNCTIONS)
        if not wrapper:
            continue
        env = _defs(wrapper, fn.start_byte)
        forwarded = _resolve(call.child_by_field_name("function"), env)
        if _name(forwarded) != "onPress":
            continue
        branch = call
        while branch != fn:
            parent = branch.parent
            if (
                parent.type == "ternary_expression"
                and parent.child_by_field_name("consequence") == branch
            ):
                cond = parent.child_by_field_name("condition")
                if check := _check(cond, env, prop.parent):
                    check["at"] = {**machine.at(cond), "module": module_id}
                    checks.append(check)
            branch = parent
    return checks[::-1]
