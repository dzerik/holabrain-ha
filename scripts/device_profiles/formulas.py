"""Recover numeric candidates from JS without retaining or running plugin code.

Expressions describe a complete snapshot. A plugin may merge deltas with cached
values before calculating a number. We never invent these missing inputs.
"""

from __future__ import annotations

import math
import re
from operator import add, mul, sub, truediv

from scripts.plugin_fields import _FUNCTIONS, _LANGUAGE, _MEMBERS, _name, _properties
from tree_sitter import Node, Parser

from .model import valid_key

_ARITHMETIC = {"+": add, "-": sub, "*": mul, "/": truediv, "%": math.fmod}
_BITS = {"<<", ">>", "|", "&"}
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_MAX_DEPTH = 16
_MAX_NODES = 63
_MAX_VALUE = 2**53 - 1
_Bindings = dict[str, tuple[list | None, Node | None]]


def _number(value: object) -> float | None:
    if isinstance(value, str):
        value = value.strip()
        if len(value) > 64 or not _DECIMAL.fullmatch(value):
            return None
        value = float(value)
    if type(value) in (float, int) and abs(value) <= _MAX_VALUE:
        return float(value)
    return None


def _int32(number: float) -> int:
    return (int(number) + 2**31) % 2**32 - 2**31


def evaluate(expression: list, status: dict) -> int | float | None:
    """Evaluate the same finite numeric subset as the browser, including JS shifts."""
    remaining = _MAX_NODES

    def visit(expr: list, depth: int) -> float | None:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > _MAX_DEPTH or not isinstance(expr, list):
            return None
        if len(expr) == 2:
            op, value = expr
            if op == "field" and isinstance(value, str):
                return _number(status.get(value))
            if op == "constant" and type(value) in (float, int):
                return _number(value)
            return None
        if len(expr) != 3 or not isinstance(expr[0], str):
            return None
        op, lhs, rhs = expr
        a = visit(lhs, depth + 1)
        b = visit(rhs, depth + 1)
        if a is None or b is None or (op in {"/", "%"} and b == 0):
            return None
        if op in _ARITHMETIC:
            return _number(_ARITHMETIC[op](a, b))
        if op in _BITS:
            x, y = _int32(a), _int32(b)
            if op == "<<":
                return _int32(x << (y & 31))
            if op == ">>":
                return x >> (y & 31)
            return x & y if op == "&" else x | y
        return None

    return visit(expression, 1)


def _inputs(expr: list) -> list[str]:
    """Bound expansion even when each alias refers to its predecessor twice."""
    fields = set()
    pending = [(expr, 1)]
    for _ in range(_MAX_NODES):
        node, depth = pending.pop()
        if depth > _MAX_DEPTH:
            return []
        if node[0] == "field":
            fields.add(node[1])
        elif len(node) == 3:
            pending.extend((child, depth + 1) for child in node[1:])
        if not pending:
            return sorted(fields)
    return []


def _expression(node: Node | None, env: _Bindings, keys: set[str], depth: int = 0) -> list | None:
    if node is None or depth >= _MAX_DEPTH * 2:
        return None

    def parse(child: Node) -> list | None:
        return _expression(child, env, keys, depth + 1)

    kind = node.type
    child = node.child_by_field_name
    if kind in _MEMBERS:
        key = _name(node)
        return ["field", key] if key in keys else None
    if kind in {"identifier", "shorthand_property_identifier"}:
        return env.get(_name(node), (None, None))[0]
    if kind == "number" and node.end_byte - node.start_byte <= 64:
        literal = node.text.decode()
        if literal.lower().startswith(("0x", "0b", "0o")) and not literal.endswith("n"):
            value = _number(int(literal, 0))
        else:
            value = _number(literal)
        if value is not None:
            return ["constant", int(value) if value.is_integer() else value]
    if kind == "parenthesized_expression":
        return parse(node.named_child(0))
    if kind == "call_expression" and child("function").text == b"Number":
        args = child("arguments")
        if args.named_child_count == 1:
            return parse(args.named_child(0))
    if kind == "unary_expression":
        op = child("operator").text
        value = parse(child("argument"))
        if op == b"+":
            return value
        if op == b"-" and value:
            return ["-", ["constant", 0], value]
    if kind == "binary_expression":
        op = child("operator").text.decode()
        left, right = child("left"), child("right")
        # A final empty-string prefix only formats the number for the UI.
        if not depth and op == "+" and left.type == "string" and left.text in (b'""', b"''"):
            return parse(right)
        if op in {"||", "??"}:
            # Accept a previous snapshot only for the exact same input key.
            a, b = parse(left), parse(right)
            return a if a and a[0] == "field" and a == b else None
        if op in _ARITHMETIC or op in _BITS:
            a, b = parse(left), parse(right)
            if a and b:
                return [op, a, b]
    return None


def _getter_name(fn: Node) -> str:
    """Weex exposes computed properties directly and through a property helper."""
    if name := _name(fn.child_by_field_name("name")):
        return name
    parent = fn.parent
    while parent and parent.type == "parenthesized_expression":
        parent = parent.parent
    if parent and parent.type == "pair":
        return _name(parent.child_by_field_name("key"))
    if parent and parent.type == "arguments" and parent.named_child_count == 3:
        key = parent.named_child(1)
        if key.type == "string" and parent.named_child(2).start_byte <= fn.start_byte:
            return _name(key)
    return ""


def extract_formulas(data: bytes, keys: set[str]) -> list[dict]:
    """Keep named arithmetic only if every operand is known and the name is unambiguous."""
    data.decode("utf-8")
    root = Parser(_LANGUAGE).parse(data).root_node
    if root.has_error:
        raise ValueError("Invalid JavaScript or unsupported binary bundle")
    keys = {key for key in keys if valid_key(key)}
    found = {}
    conflicts = set()

    def record(name: str, expr: list | None, source: Node | None) -> None:
        if not expr or len(expr) != 3 or not source or not valid_key(name):
            return
        inputs = _inputs(expr)
        if not inputs or name in inputs:
            return
        if name in found:
            if expr != found[name]["expression"]:
                conflicts.add(name)
            return
        row, col = source.start_point
        found[name] = {
            "name": name,
            "inputs": inputs,
            "expression": expr,
            "at": {"line": row + 1, "column": col + 1},
        }

    def walk(node: Node, env: _Bindings, depth: int = 0) -> None:
        if depth > 256:
            return
        kind = node.type
        child = node.child_by_field_name
        if kind in _FUNCTIONS:
            # Minified variable names are reused freely in adjacent callbacks.
            env = {}
        elif kind == "statement_block":
            env = env.copy()
        for item in node.named_children:
            walk(item, env, depth + 1)
        if kind in {"variable_declarator", "assignment_expression", "pair"}:
            target = child("name") or child("left") or child("key")
            value = child("value") or child("right")
            name = _name(target)
            if target.type == "object_pattern":
                for key, prop in _properties(target).items():
                    alias = _name(prop.child_by_field_name("value") or prop)
                    env[alias] = (["field", key] if key in keys else None, prop)
                return
            if value and value.type == "identifier":
                expr, source = env.get(_name(value), (None, None))
            else:
                expr, source = _expression(value, env, keys), value
            if target.type == "identifier":
                env[name] = (expr, source)
                if len(name) < 3:
                    return
            record(name, expr, source)
        elif kind == "shorthand_property_identifier":
            record(_name(node), *env.get(_name(node), (None, None)))
        elif kind in {"update_expression", "augmented_assignment_expression"}:
            env.pop(_name(child("argument") or child("left")), None)
        elif kind == "return_statement" and node.named_child_count == 1:
            fn = node.parent.parent
            if fn and fn.type in _FUNCTIONS:
                value = node.named_child(0)
                expr = _expression(value, env, keys)
                if expr:
                    record(_getter_name(fn), expr, value)
        elif kind == "arrow_function" and child("body").type != "statement_block":
            value = child("body")
            record(_getter_name(node), _expression(value, env, keys), value)

    walk(root, {})
    return [found[name] for name in sorted(found.keys() - conflicts)]
