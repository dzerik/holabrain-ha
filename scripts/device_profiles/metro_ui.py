"""Static UI evidence from Metro factories. Never load a plugin or copy a resource tree."""

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise

from scripts.plugin_fields import _FUNCTIONS, _LANGUAGE, _location, _name
from scripts.plugin_fsm.javascript import _defs
from scripts.plugin_fsm.model import scalar, walk
from tree_sitter import Node, Parser

from .model import _PRIVATE, valid_key

_INTEREST = re.compile(
    rb"\blanguage\s*\.|\.Screen\b|\.t\s*\(|\btitleKey\b|_LIST\b|OPTIONAL_MODULE|"
    rb"\b\w{1,72}Option\b|\breducerKey\b|\binstructName\b"
)
_LOCALE = re.compile(r"([a-z]{2})(?:_([A-Z]{2}))?")
_UNSAFE = re.compile(
    r"[@<>\\{}=;/]|\w\.\w|https?|www|(?:\d\D?){7}|[a-f0-9]{12}|[a-z]\w*\("
    r"|(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}",
    re.I,
)


def _pairs(obj: Node) -> dict[str, Node]:
    """Accept literal keys, including numeric and quoted keys such as '90mins'."""
    result = {}
    for prop in obj.named_children:
        if prop.type != "pair":
            continue
        key = prop.child_by_field_name("key")
        if key.type != "computed_property_name" and key.end_byte - key.start_byte <= 82:
            result[key.text.decode().strip("'\"")] = prop.child_by_field_name("value")
    return result


def _text(node: Node) -> str:
    if node.type != "string" or node.end_byte - node.start_byte > 580:
        return ""
    # Metro escapes non-ASCII text in both single- and double-quoted JS strings.
    text = re.sub(
        r"\\(?:u([a-fA-F0-9]{4})|x([a-fA-F0-9]{2})|(['\"]))",
        lambda m: m[3] or chr(int(m[1] or m[2], 16)),
        node.text[1:-1].decode(),
    ).strip()
    if (
        not text.isprintable()
        or len(text) > 96
        or _UNSAFE.search(text)
        or _PRIVATE.search(text.replace("_", ""))
    ):
        return ""
    return text


def _localize(module: Node, words: dict) -> None:
    """Read only the dictionary paired with a language base in a merge call."""
    for args in walk(module):
        if args.type != "arguments":
            continue
        items = args.named_children
        for base, obj in pairwise(items):
            if (
                obj.type != "object"
                or base.type != "member_expression"
                or _name(base.child_by_field_name("object")) != "language"
                or not (locale := _LOCALE.fullmatch(_name(base)))
            ):
                continue
            lang = "zh-HK" if locale[0] == "zh_HK" else locale[1]
            pending = [("", obj)]
            while pending:
                prefix, group = pending.pop()
                for key, value in _pairs(group).items():
                    if len(prefix + key) > 80 or _PRIVATE.search(key.replace("_", "")):
                        continue
                    if value.type == "object":
                        pending.append((prefix + key + ".", value))
                    elif text := _text(value):
                        words[prefix + key][lang].add(text)


def _number(node: Node) -> int | None:
    if node.type == "number" and len(node.text) <= 9 and node.text.isdigit():
        return int(node.text)
    return None


@dataclass
class _Module:
    number: int
    factory: Node
    deps: list[Node]
    definitions: dict[str, Node]
    exports: dict[str, Node]

    def imported(self, ref: Node) -> int | None:
        """Resolve r(d[i]) and the wrapped default import of a Screen component."""
        params = self.factory.child_by_field_name("parameters")
        if not params or params.named_child_count < 7:
            return None
        if ref.type == "identifier":
            ref = self.definitions.get(_name(ref), ref)
        for _ in range(2):
            if ref.type != "call_expression":
                return None
            args = ref.child_by_field_name("arguments").named_children
            if len(args) != 1:
                return None
            if ref.child_by_field_name("function").text == params.named_child(1).text:
                key = args[0]
                if (
                    key.type == "subscript_expression"
                    and key.child_by_field_name("object").text == params.named_child(6).text
                    and (index := _number(key.child_by_field_name("index"))) is not None
                    and index < len(self.deps)
                ):
                    return _number(self.deps[index])
                return None
            ref = args[0]
        return None


def _modules(root: Node, words: dict) -> dict[int, _Module]:
    result = {}
    for statement in root.named_children:
        call = statement.named_child(0) if statement.named_child_count else None
        if (
            not call
            or call.type != "call_expression"
            or call.child_by_field_name("function").text != b"__d"
            or not _INTEREST.search(statement.text)
        ):
            continue
        args = call.child_by_field_name("arguments").named_children
        if len(args) < 2 or (number := _number(args[1])) is None:
            continue
        factory = args[0]
        if factory.type not in _FUNCTIONS:
            continue
        if b"language" in factory.text:
            _localize(factory, words)
        params = factory.child_by_field_name("parameters")
        deps = args[2].named_children if len(args) > 2 and args[2].type == "array" else []
        definitions = _defs(factory, factory.end_byte)
        exports = {}
        if params and params.named_child_count >= 6:
            for item in walk(factory, _FUNCTIONS):
                if item.type != "assignment_expression":
                    continue
                left = item.child_by_field_name("left")
                if (
                    left.type == "member_expression"
                    and left.child_by_field_name("object").text == params.named_child(5).text
                ):
                    value = item.child_by_field_name("right")
                    if value.type == "identifier":
                        value = definitions.get(_name(value), value)
                    exports[_name(left)] = value
        result[number] = _Module(number, factory, deps, definitions, exports)
    return result


def _translated(value: Node | None) -> str:
    if (
        value
        and value.type == "call_expression"
        and _name(value.child_by_field_name("function")) == "t"
    ):
        args = value.child_by_field_name("arguments").named_children
        return scalar(args[0]) if args else ""
    return ""


def _reference(module: _Module, value: Node) -> tuple[int | None, str]:
    if value.type == "member_expression":
        return module.imported(value.child_by_field_name("object")), _name(value)
    return None, ""


def _codes(module: _Module, table: Node, names: Node) -> dict[str, str]:
    """Recognize Babel's (temp={}, defineProperty(temp, modes.A, '1'), ..., temp)."""
    if table.type == "object":
        return {key: scalar(value) for key, value in _pairs(table).items()}
    if table.type != "parenthesized_expression" or not table.named_child_count:
        return {}
    sequence = table.named_child(0)
    if sequence.type != "sequence_expression":
        return {}
    start, *calls, end = sequence.named_children
    if (
        start.type != "assignment_expression"
        or end.type != "identifier"
        or start.child_by_field_name("left").text != end.text
        or start.child_by_field_name("right").type != "object"
    ):
        return {}
    codes = {}
    for call in calls:
        if call.type != "call_expression" or _name(call.child_by_field_name("function")) not in {
            "default",
            "defineProperty",
        }:
            continue
        args = call.child_by_field_name("arguments").named_children
        if len(args) != 3 or args[0].text != end.text:
            continue
        ref = args[1]
        if ref.type not in {"member_expression", "subscript_expression"}:
            continue
        alias = ref.child_by_field_name("object")
        if alias.type == "identifier" and module.definitions.get(_name(alias)) == names:
            key = scalar(ref.child_by_field_name("index")) or _name(ref)
            codes[key] = scalar(args[2])
    return codes


def extract_metro_ui(data: bytes, keys: set[str]) -> list[dict]:
    """Return UI candidates in source order. No inferred device capabilities or writes."""
    data.decode("utf-8")
    root = Parser(_LANGUAGE).parse(data).root_node
    if root.has_error:
        raise ValueError("Invalid JavaScript or unsupported binary bundle")
    words = defaultdict(lambda: defaultdict(set))
    modules = _modules(root, words)
    labels = {
        key: {
            lang: next(iter(locales[lang]))
            for lang in sorted(locales, key=lambda x: (x != "ru", x != "en", x))
            if len(locales[lang]) == 1
        }
        for key, locales in words.items()
    }
    keys = {key for key in keys if valid_key(key)}
    bindings = defaultdict(set)
    sections = defaultdict(set)
    screens = {}
    headers = defaultdict(set)
    objects = []
    for module in modules.values():
        for obj in walk(module.factory):
            if obj.type != "object":
                continue
            props = _pairs(obj)
            for key in keys.intersection(props):
                ref = props[key]
                if ref.type == "subscript_expression":
                    ref = ref.child_by_field_name("object")
                target, name = _reference(module, ref)
                if target is not None:
                    bindings[target, name].add(key)
            if "component" in props and "name" in props and obj.parent.type == "arguments":
                args = obj.parent.named_children
                if (
                    len(args) >= 2
                    and args[1] == obj
                    and _name(args[0]) == "Screen"
                    and _name(obj.parent.parent.child_by_field_name("function")) == "createElement"
                ):
                    component = props["component"]
                    if component.type == "member_expression" and _name(component) == "default":
                        component = component.child_by_field_name("object")
                    screens[module.number, obj] = scalar(props["name"]), module.imported(component)
            if (
                "navigation" in props
                and ("canGoBack" in props or "showMore" in props)
                and (title := _translated(props.get("title")))
            ):
                headers[module.number].add(title)
            if props.keys() & {"title", "titleKey", "instructName", "name"}:
                objects.append((module, obj, props))
            if (
                "data" in props
                and props["data"].type == "array"
                and (title := _translated(props.get("title")))
                and title in labels
            ):
                for item in walk(props["data"], _FUNCTIONS):
                    if item.type != "object":
                        continue
                    ref = _pairs(item).get("name")
                    if ref and ref.type == "member_expression":
                        target, name = _reference(module, ref.child_by_field_name("object"))
                        sections[target, name, _name(ref)].add(title)

    rows = []
    routes = defaultdict(set)
    for (number, obj), (name, target) in screens.items():
        if not valid_key(name) or _UNSAFE.search(name):
            continue
        if target is not None:
            routes[target].add(name)
        title = next(iter(headers[target])) if len(headers[target]) == 1 else ""
        rows.append(
            dict(
                kind="screen", screen=name, at=_location(obj, number), labels=labels.get(title, {})
            )
        )

    def add(module, obj, kind, title, *, group="", key="", code="", text=""):
        translations = labels.get(title) or ({"und": text} if text else {})
        if not translations and kind != "group":
            return
        row = dict(kind=kind, at=_location(obj, module.number), labels=translations)
        if len(routes[module.number]) == 1:
            row["screen"] = next(iter(routes[module.number]))
        if group and valid_key(group) and not _UNSAFE.search(group):
            row["group"] = group
        if key in keys:
            row["key"] = key
        if re.fullmatch(r"-?\d{1,5}", code):
            row["code"] = code
        rows.append(row)

    for module in modules.values():
        for group, table in module.exports.items():
            if group in {"MODE_LIST", "PATTERN_LIST", "OPTIONAL_MODULE"} and table.type == "object":
                kind = "option" if group == "OPTIONAL_MODULE" else "program"
                values = group.removesuffix("_LIST") + "_VALUE_LIST"
                codes = (
                    _codes(module, module.exports[values], table)
                    if values in module.exports
                    else {}
                )
                fields = bindings[module.number, values]
                add(module, table, "group", "", group=group)
                for symbol, value in _pairs(table).items():
                    title = scalar(value)
                    if kind == "option":
                        add(module, value, kind, title, group=group, key=title)
                    else:
                        parents = sections[module.number, group, symbol]
                        for parent in sorted(parents) or [group]:
                            for key in sorted(fields) or [""]:
                                code = codes.get(symbol) or codes.get(title, "")
                                add(module, value, kind, title, group=parent, key=key, code=code)
            elif table.type == "array" and group.endswith("Option"):
                fields = bindings[module.number, group]
                if len(fields) != 1:
                    continue
                key = next(iter(fields))
                add(module, table, "group", "", group=group, key=key)
                for item in table.named_children:
                    props = _pairs(item)
                    if "label" not in props or "value" not in props:
                        continue
                    if "i18n" in props and props["i18n"].text not in {b"!0", b"true"}:
                        continue
                    title = scalar(props["label"]) if "i18n" in props else ""
                    text = "" if "i18n" in props else _text(props["label"])
                    add(
                        module,
                        item,
                        "option",
                        title,
                        group=group,
                        key=key,
                        code=scalar(props["value"]),
                        text=text,
                    )

    for module, obj, props in objects:
        title = _translated(props.get("title")) or scalar(props.get("titleKey"))
        if "instructName" in props:
            key = scalar(props["instructName"])
            if key in keys:
                group = next(
                    (name for name, value in module.exports.items() if value == obj.parent), ""
                )
                add(
                    module,
                    obj,
                    "field",
                    scalar(props.get("name")),
                    key=key,
                    group=group,
                )
        elif title and ("reducerKey" in props or "label" in props or "titleKey" in props):
            ref = props.get("reducerKey") or props.get("label") or props["titleKey"]
            target, name = _reference(module, ref)
            if target in modules:
                ref = modules[target].exports.get(name)
            if (key := scalar(ref)) in keys:
                add(module, obj, "field", title, key=key)
        elif title and "mode" in props:
            add(module, obj, "program", title, key="mode", code=scalar(props["mode"]))
        elif title and "data" in props and props["data"].type == "array":
            add(module, obj, "group", title, group=title)
        elif (
            (name := _translated(props.get("name")))
            and name.endswith(".title")
            and "key" in props
        ):
            add(module, obj, "option", name, group=name.partition(".")[0])
    return sorted(rows, key=lambda row: (row["at"]["line"], row["at"]["column"]))
