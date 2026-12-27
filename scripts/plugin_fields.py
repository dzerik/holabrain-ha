"""Extract field names and first use sites from JavaScript without loading the plugin."""

import re
from typing import Any

import tree_sitter_javascript
from tree_sitter import Language, Node, Parser

_LANGUAGE = Language(tree_sitter_javascript.language())
_ROOTS = {
    "deviceStatus": "status",
    "deviceStatusUpdate": "status",
    "mqtt": "status",
    "flushData": "status",
    "sn8Config": "config",
}
_INTEREST = re.compile(
    rb"deviceStatus|mqtt|flushData|sn8Config|sendDeviceCommands|instruction|layers"
)
_FUNCTIONS = {"function_expression", "function_declaration", "arrow_function", "method_definition"}
_MEMBERS = {"member_expression", "subscript_expression"}
_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{0,79}")
# A binding can identify a status/config source or a literal command object.
type Bindings = dict[str, str | Node]


def _name(node: Node | None) -> str:
    """Only accept literal identifiers, never computed keys or arbitrary values."""
    if node is None or node.type == "computed_property_name":
        return ""
    if node.type == "subscript_expression":
        index = node.child_by_field_name("index")
        return _name(index) if index.type == "string" else ""
    if node.type == "member_expression":
        return _name(node.child_by_field_name("property"))
    if node.type in {"sequence_expression", "parenthesized_expression"}:
        return _name(node.named_children[-1])
    if node.type not in {
        "property_identifier",
        "identifier",
        "string",
        "shorthand_property_identifier",
        "shorthand_property_identifier_pattern",
    }:
        return ""
    text = node.text.decode().strip("'\"")
    return text if _NAME.fullmatch(text) else ""


def _properties(obj: Node) -> dict[str, Node]:
    return {
        _name(item.child_by_field_name("key") or item): item
        for item in obj.named_children
        if item.type
        in {
            "pair",
            "pair_pattern",
            "shorthand_property_identifier",
            "shorthand_property_identifier_pattern",
        }
    }


def _binding(node: Node | None, env: Bindings) -> str | Node | None:
    if node is None:
        return None
    if node.type == "identifier":
        return env.get(_name(node))
    if node.type in _MEMBERS:
        return _ROOTS.get(_name(node))
    if node.type == "object":
        return node
    if node.type == "parenthesized_expression":
        return _binding(node.named_children[-1], env)
    if node.type == "ternary_expression":
        # Babel emits "void 0 === s ? {} : s" for a defaulted status object.
        return _binding(node.child_by_field_name("alternative"), env)
    if node.type == "binary_expression" and node.child_by_field_name("operator").text in (
        b"||",
        b"??",
    ):
        return _binding(node.child_by_field_name("left"), env) or _binding(
            node.child_by_field_name("right"), env
        )
    if node.type == "call_expression":
        fn = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments").named_children
        if fn.text == b"JSON.parse" and args:
            return _binding(args[0], env)
        if _name(fn) == "filterCommandOption" and len(args) == 2:
            return _binding(args[1], env)
    return None


def _location(node: Node, module: int | None) -> dict:
    row, col = node.start_point
    return {"line": row + 1, "column": col + 1, "module": module}


def _animation(props: dict[str, Node], module: int | None) -> dict | None:
    if not {"layers", "assets", "w", "h", "v", "fr", "ip", "op"} <= props.keys():
        return None
    layers = props["layers"].child_by_field_name("value")
    if layers is None or layers.type != "array":
        return None
    info = _location(props["layers"], module)
    for name, key in (("width", "w"), ("height", "h"), ("fps", "fr")):
        value = props[key].child_by_field_name("value")
        if value is None or not re.fullmatch(rb"\d{1,5}(?:\.\d{1,6})?", value.text):
            return None
        info[name] = float(value.text)
    return {**info, "layers": layers.named_child_count}


class _Inspector:
    def __init__(self) -> None:
        self.fields: dict[str, dict] = {"status": {}, "command": {}, "config": {}}
        self.animations: list[dict] = []
        self.unresolved_calls = 0
        self.module: int | None = None

    def _record(self, kind: str, name: str, node: Node) -> None:
        if name:
            self.fields[kind].setdefault(name, _location(node, self.module))

    def _payload(self, candidate: Node | None, env: Bindings) -> bool:
        obj = _binding(candidate, env)
        if not isinstance(obj, Node):
            return False
        props = _properties(obj)
        if "commands" in props:  # Oven commands live inside a request envelope.
            obj = _binding(props["commands"].child_by_field_name("value"), env)
            if not isinstance(obj, Node):
                return False
            props = _properties(obj)
        for key, prop in props.items():
            self._record("command", key, prop)
        return any(props)

    def visit(self, node: Node, env: Bindings) -> None:
        kind = node.type
        child = node.child_by_field_name
        if kind == "statement_block" and any(
            item.type == "lexical_declaration" for item in node.named_children
        ):
            env = env.copy()
        if kind in _FUNCTIONS:
            env = env.copy()
            params = child("parameters")
            for param in params.named_children if params else [child("parameter")]:
                if param.type == "object_pattern":
                    for prop in _properties(param).values():
                        env.pop(_name(prop.child_by_field_name("value") or prop), None)
                else:
                    env.pop(_name(param.child_by_field_name("left") or param), None)
        elif kind in {"variable_declarator", "assignment_expression"}:
            target = child("name") or child("left")
            value = child("value") or child("right")
            if value is not None:
                self.visit(value, env)
            source = _binding(value, env)
            if target.type == "identifier":
                if source is not None:
                    env[_name(target)] = source
                else:
                    env.pop(_name(target), None)
            elif target.type == "object_pattern" and isinstance(source, str):
                for key, prop in _properties(target).items():
                    self._record(source, key, prop)
            return
        elif kind in _MEMBERS:
            source = _binding(child("object"), env)
            if isinstance(source, str):
                self._record(source, _name(node), child("property") or child("index"))
        elif kind == "call_expression" and _name(child("function")) == "sendDeviceCommands":
            # Depending on the plugin, a device ID can precede the command.
            args = child("arguments").named_children
            if not any(self._payload(arg, env) for arg in args[:2]):
                self.unresolved_calls += 1
        elif kind == "object":
            props = _properties(node)
            if "instruction" in props:
                self._payload(props["instruction"].child_by_field_name("value"), env)
            if "layers" in props and (animation := _animation(props, self.module)):
                self.animations.append(animation)
        for item in node.named_children:
            self.visit(item, env)


def inspect_bundle(source: bytes) -> dict[str, Any]:
    """Parse a plain JS bundle. A partial parse must never look like a removed capability."""
    source.decode("utf-8")
    root = Parser(_LANGUAGE).parse(source).root_node
    if root.has_error or not any(
        item.type not in {"comment", "empty_statement"} for item in root.named_children
    ):
        raise ValueError("Invalid JavaScript or unsupported binary bundle")
    inspector = _Inspector()
    env: Bindings = {}
    for statement in root.named_children:
        inspector.module = None
        call = statement.named_child(0) if statement.named_child_count else None
        if (
            call
            and call.type == "call_expression"
            and call.child_by_field_name("function").text == b"__d"
        ):
            # Skip unrelated Metro modules, including the framework and its assets.
            if not _INTEREST.search(statement.text):
                continue
            args = call.child_by_field_name("arguments").named_children
            if len(args) >= 2 and args[1].type == "number" and args[1].text.isdigit():
                inspector.module = int(args[1].text)
        inspector.visit(statement, env)
    return {
        "fields": inspector.fields,
        "animations": inspector.animations,
        "unresolved_calls": inspector.unresolved_calls,
    }
