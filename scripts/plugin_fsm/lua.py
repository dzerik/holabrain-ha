"""Read explicit Lua state writes. A decode table does not imply a sequence."""

import re

from tree_sitter import Node

from .model import AXIS, VALUE, Machine, ancestor, scalar, walk


def _path(n: Node) -> str:
    if n.type == "identifier":
        return n.text.decode()
    if n.type in {"bracket_index_expression", "dot_index_expression"}:
        table, key = n.child_by_field_name("table"), n.child_by_field_name("field")
        name = scalar(key) if n.type == "bracket_index_expression" else key.text.decode()
        if (base := _path(table)) and name:
            return f"{base}.{name}"
    return ""


def _assignment(n: Node) -> tuple[Node, Node] | None:
    lists = [c for c in n.named_children if c.type in {"variable_list", "expression_list"}]
    if len(lists) == 2 and all(c.named_child_count == 1 for c in lists):
        return lists[0].named_children[0], lists[1].named_children[0]
    return None


def _condition(node: Node) -> tuple[str, str] | None:
    cond = node.child_by_field_name("condition")
    while cond and cond.type == "parenthesized_expression":
        cond = cond.named_children[0]
    if (
        not cond
        or cond.type != "binary_expression"
        or cond.child_by_field_name("operator").text != b"=="
    ):
        return None
    left, right = cond.child_by_field_name("left"), cond.child_by_field_name("right")
    if scalar(left):
        left, right = right, left
    code = scalar(right) or _constant(right)
    var = _path(left)
    if left.type == "function_call":
        name = _path(left.child_by_field_name("name"))
        args = left.child_by_field_name("arguments").named_children
        if name in {"getBit", "bit.band", "bit_band"} and len(args) == 2:
            var = f"{name}({_path(args[0])}, {scalar(args[1])})"
    return (var, code) if var and code else None


def _constant(node: Node) -> str:
    name = _path(node)
    return name if re.fullmatch(r"(?:\w+\.)?[A-Z][A-Z_0-9]+", name) else ""


def inspect_lua(machine: Machine, root: Node) -> None:
    constants = {}
    for node in walk(root):
        if node.type != "assignment_statement" or not (pair := _assignment(node)):
            continue
        key, value = pair
        axis = _path(key)
        if axis and axis.split(".")[-1].isupper() and scalar(value):
            constants[axis] = scalar(value)
            continue
        if key.type == "bracket_index_expression":
            field = key.child_by_field_name("field")
            if resolved := constants.get(_path(field)):
                axis = _path(key.child_by_field_name("table")) + "." + resolved
        label = scalar(value) or constants.get(_constant(value)) or _constant(value)
        if not AXIS.search(axis) or not label or not VALUE.fullmatch(axis):
            continue
        if axis.startswith(("uptable.", "keyT.", "keyV.")) or axis.isupper():
            continue
        branch = ancestor(
            node,
            "elseif_statement",
            "if_statement",
            "else_statement",
            "function_declaration",
            "function_definition",
        )
        if not branch or branch.type.startswith("function"):
            continue
        otherwise = branch.type == "else_statement"
        if otherwise and any(n.type == "elseif_statement" for n in branch.parent.named_children):
            continue
        condition = branch.parent if otherwise else branch
        if not (comparison := _condition(condition)):
            continue
        var, code = comparison
        target = machine.state(axis, label, value)
        if var == axis and not otherwise:
            machine.action(machine.state(axis, code, branch), target, "assignment", node)
        else:
            guard = f"{var} {'~=' if otherwise else '=='} {code}"
            kind = "mapping" if "." in axis else "binding"
            machine.rule(target, guard, branch, kind)
