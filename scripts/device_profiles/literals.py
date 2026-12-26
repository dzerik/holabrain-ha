"""Bounded literal evidence from JS AST nodes. Never evaluate plugin code."""

import json
import re
import unicodedata
from collections import defaultdict

from scripts.plugin_fields import (
    _FUNCTIONS,
    _LANGUAGE,
    _MEMBERS,
    _ROOTS,
    _binding,
    _name,
    _properties,
)
from tree_sitter import Node, Parser

from .model import _PRIVATE, valid_key

_STATUS = {k for k, v in _ROOTS.items() if v == "status"} | {
    "appData",
    "statusData",
    "status",
    "deviceDetail",
}
_TYPES = {
    "int": "integer",
    "integer": "integer",
    "double": "number",
    "float": "number",
    "number": "number",
    "bool": "boolean",
    "boolean": "boolean",
    "enum": "enum",
    "string": "string",
    "stringNumber": "string",
}
_UNITS = {
    "°C",
    "°F",
    "%",
    "°",
    "W",
    "kW",
    "Wh",
    "kWh",
    "A",
    "V",
    "Hz",
    "rpm",
    "L",
    "mL",
    "m3",
    "m3/h",
    "L/min",
    "s",
    "sec",
    "min",
    "h",
    "ms",
    "kg",
    "g",
    "Pa",
    "kPa",
    "bar",
    "ppm",
    "dB",
    "lx",
    "K",
    "mg/m3",
    "μg/m3",
}
_TOKEN = re.compile(r"(?:[a-zA-Z_][a-zA-Z_-]{0,26}[0-9]{0,3}|-?\d{1,7}(?:\.\d{1,5})?)")
_NUMBER = re.compile(rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def _literal(n: Node | None) -> str | float | int | bool | None:
    if not n or n.end_byte - n.start_byte > 32:
        return None
    raw = n.text
    if n.type == "string":
        value = raw[1:-1].decode()
        if _TOKEN.fullmatch(value) and not _PRIVATE.search(value.replace("_", "")):
            return value
    elif n.type in {"true", "false"} or raw in {b"!0", b"!1"}:
        return raw in {b"true", b"!0"}
    elif n.type in {"number", "unary_expression"} and _NUMBER.fullmatch(raw):
        number = float(raw)
        if abs(number) <= 10_000_000:
            return int(number) if number.is_integer() else number
    return None


def _values(obj: Node) -> dict[str, Node]:
    return {k: v for k, p in _properties(obj).items() if (v := p.child_by_field_name("value"))}


def _options(table: Node, reverse: bool) -> dict[str, str]:
    """Weex value tables use symbol -> code. UI options use code -> label."""
    if table.type not in {"object", "array"} or not 1 <= table.named_child_count <= 64:
        return {}
    result = {}
    for entry in table.named_children:
        if entry.type == "pair":
            key = entry.child_by_field_name("key")
            code = _name(key) if key.type == "property_identifier" else _literal(key)
            label = _literal(entry.child_by_field_name("value"))
            if reverse or (isinstance(code, str) and type(label) in {int, float}):
                code, label = label, code
        elif entry.type == "object":
            p = _values(entry)
            code = _literal(p.get("value") or p.get("code"))
            label = _literal(p.get("label") or p.get("name"))
        else:
            code = label = _literal(entry)
        if code is None or label is None:
            return {}
        code, label = str(code), str(label)
        if code in result or any(
            not _TOKEN.fullmatch(t) or _PRIVATE.search(t.replace("_", "")) for t in (code, label)
        ):
            return {}
        result[code] = label
    return result


def _limits(p: dict[str, Node]) -> dict:
    if "range" in p and p["range"].type == "object":
        p = _values(p["range"])
    limits = {k: _literal(p[k]) for k in ("min", "max", "step") if k in p}
    # One unconditional interval only. The discriminator 1 is not a step.
    interval = p.get("interval")
    if not limits and interval and interval.type == "object" and interval.named_child_count == 1:
        pair = interval.named_child(0)
        bounds = pair.child_by_field_name("value")
        if (
            bounds
            and bounds.type == "array"
            and bounds.named_child_count == 2
            and pair.child_by_field_name("key").text == b"1"
        ):
            limits = {
                "min": _literal(bounds.named_child(0)),
                "max": _literal(bounds.named_child(1)),
            }
    if (
        {"min", "max"} <= limits.keys()
        and all(type(v) in {int, float} for v in limits.values())
        and limits["min"] < limits["max"]
        and limits.get("step", 1) > 0
    ):
        return limits
    return {}


def _definition(p: dict[str, Node], named: bool) -> dict:
    info = {}
    kind = _literal(p.get("type") or p.get("dataType"))
    if kind in _TYPES:
        info["type"] = _TYPES[kind]
        if kind == "stringNumber":
            info["format"] = kind
    unit = p.get("unit")
    if unit and unit.type == "string" and unit.end_byte - unit.start_byte <= 20:
        text = unicodedata.normalize("NFKC", unit.text[1:-1].decode())
        if text in _UNITS:
            info["unit"] = text
    if limits := _limits(p):
        info["range"] = limits
    table = p.get("options") or p.get("enum")
    if not table and named and "value" in p and p["value"].type == "object":
        table = p["value"]
    if table and (options := _options(table, table == p.get("value"))):
        info["options"] = options
        info.setdefault("type", "enum")
    return info


def _source(n: Node | None, env: dict) -> str | Node | None:
    if (
        n
        and (n.type in _MEMBERS or (n.type == "identifier" and _name(n) not in env))
        and _name(n) in _STATUS
    ):
        return "status"
    return _binding(n, env)


def _field(n: Node, env: dict) -> str:
    if n.type == "identifier":
        return env.get(("field", _name(n)), "")
    if n.type in _MEMBERS and _source(n.child_by_field_name("object"), env) == "status":
        return _name(n)
    return ""


class _Collector:
    def __init__(self, keys: set[str]) -> None:
        self.keys = {k for k in keys if valid_key(k)}
        self.seen = defaultdict(set)
        self.items = []

    def record(self, key: str, channel: str, node: Node, info: dict) -> None:
        if not info or key not in self.keys or len(self.items) >= 4096:
            return
        seen = self.seen[key, channel]
        signature = json.dumps(info, sort_keys=True)
        if len(seen) < 64 and signature not in seen:
            seen.add(signature)
            line, column = node.start_point
            at = {"line": line + 1, "column": column + 1}
            self.items.append({"key": key, "channel": channel, "at": at, **info})

    def literal(self, key: str, channel: str, node: Node | None) -> None:
        if key not in self.keys or not node:
            return
        if node.type == "ternary_expression":
            for branch in ("consequence", "alternative"):
                self.literal(key, channel, node.child_by_field_name(branch))
        elif (value := _literal(node)) is not None:
            self.record(key, channel, node, {"value": value})

    def payload(self, node: Node, env: dict, envelope: str = "commands") -> bool:
        obj = _binding(node, env)
        if not isinstance(obj, Node):
            return False
        fields = _values(obj)
        if envelope in fields:
            obj = _binding(fields[envelope], env)
            if not isinstance(obj, Node):
                return False
            fields = _values(obj)
        for key, value in fields.items():
            self.literal(key, "command", value)
        return bool(self.keys.intersection(fields))

    def visit(self, n: Node, env: dict) -> None:
        child = n.child_by_field_name
        if n.type in _FUNCTIONS:
            env = env.copy()
            params = child("parameters")
            for param in params.named_children if params else [child("parameter")]:
                name = _name(param)
                env.pop(name, None)
                env.pop(("field", name), None)
        elif n.type == "statement_block" and any(
            c.type == "lexical_declaration" for c in n.named_children
        ):
            env = env.copy()
        elif n.type in {"variable_declarator", "assignment_expression"}:
            target, value = child("name") or child("left"), child("value") or child("right")
            if value:
                self.visit(value, env)
            if target.type == "identifier":
                name = _name(target)
                env["field", name] = _field(value, env) if value else ""
                env[name] = _source(value, env)
            elif target.type == "object_pattern":
                status = _source(value, env) == "status"
                for key, prop in _properties(target).items():
                    name = _name(prop.child_by_field_name("value") or prop)
                    env["field", name] = key if status else ""
                    env[name] = None
            return
        elif n.type == "binary_expression" and child("operator").text in (
            b"==",
            b"===",
            b"!=",
            b"!==",
        ):
            left, right = child("left"), child("right")
            self.literal(_field(left, env), "status", right)
            self.literal(_field(right, env), "status", left)
        elif n.type == "switch_statement":
            key = _field(child("value").named_child(0), env)
            for case in child("body").named_children:
                self.literal(key, "status", case.child_by_field_name("value"))
        elif n.type == "call_expression":
            fn = _name(child("function"))
            if fn in {"sendDeviceCommands", "luaControl"}:
                envelope = "params" if fn == "luaControl" else "commands"
                for arg in child("arguments").named_children[:2]:
                    if self.payload(arg, env, envelope):
                        break
        elif n.type == "object":
            fields = _values(n)
            if "instruction" in fields:
                self.payload(fields["instruction"], env)
            identity = fields.get("key") or fields.get("property")
            key = _name(identity) if identity and identity.type == "string" else ""
            if key in self.keys:
                self.record(key, "definition", n, _definition(fields, True))
            for name, value in fields.items():
                if name in self.keys and value.type == "object":
                    metadata = _values(value)
                    if "key" not in metadata and "property" not in metadata:
                        self.record(name, "definition", value, _definition(metadata, False))
        for c in n.named_children:
            self.visit(c, env)


def extract_literals(data: bytes, keys: set[str]) -> list[dict]:
    """Extract evidence for existing keys only, with one-based byte locations."""
    collector = _Collector(keys)
    if not collector.keys:
        return []
    data.decode("utf-8")
    root = Parser(_LANGUAGE).parse(data).root_node
    if root.has_error:
        raise ValueError("Invalid JavaScript or unsupported binary bundle")
    collector.visit(root, {})
    return sorted(collector.items, key=lambda x: (x["at"]["line"], x["at"]["column"]))
