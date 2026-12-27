"""Recover a small UI index from Weex bundles without running their JavaScript."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterator

from scripts.plugin_fields import _LANGUAGE, _name, _properties
from tree_sitter import Node, Parser

from .model import _PRIVATE, valid_key

# These are lexical indexes only. Check the AST including the parent before using a hit.
_LANG = re.compile(rb"""\b([a-z]{2}(?:[-_][A-Za-z]{2,4})?|langName)['"]?\s*[:=]\s*[{('"]""")
_UI = re.compile(rb"""\b(ctrlKey|key|config|options|programs|title|label)['"]?\s*:""")
_CALL = re.compile(rb"""(i18nFormat|\$t)\s*\(""")
_KEY_REF = re.compile(rb"""[\w$]+\.(\w+)\.key""")
_VALUE_REF = re.compile(rb"""[\w$]+\.\w+\.value\.(\w+)""")
_UNSAFE = re.compile(
    r"[@<>\\{};=\x00-\x1f]|://|www\.|\b\w+\.[a-z]{2,}\b|\d{6}|"
    r"(?:\d+[ .:+()-]*){7}|(?:[\da-f]{2}[:-]){5}|\b[\da-f]{12,}\b|"
    r"\w+\s*\(\)|(?:javascript|data|mailto|tel):|\b(?:function|return|eval)\b\s*\(",
    re.I,
)
_LANG_NAMES = {"英语": "en", "中文": "zh", "繁體中文": "zh-Hant", "俄语": "ru"}
_LOCALES = set(
    [
        "en",
        "ru",
        "de",
        "it",
        "fr",
        "es",
        "pt",
        "zh",
        "ja",
        "ko",
        "tr",
        "el",
        "nl",
        "pl",
        "sk",
        "uk",
        "ro",
        "hu",
        "hr",
        "cs",
        "sl",
        "fi",
        "sv",
        "et",
        "lt",
        "vi",
    ]
)


def _literal(node: Node | None) -> str:
    if not node or node.type != "string" or node.end_byte - node.start_byte > 600:
        return ""
    raw = node.text.decode()
    if "\\" not in raw:
        return raw[1:-1]
    try:
        return json.loads('"' + raw[1:-1].replace("\\'", "'") + '"')
    except ValueError:
        return ""


def _short(text: str) -> bool:
    return bool(
        0 < len(text) <= 96
        and text.strip()
        and not _UNSAFE.search(text)
        and not _PRIVATE.search(text)
        and all(ch.isprintable() for ch in text)
    )


def _token(node: Node | None) -> str:
    """Literal token or a symbolic property, never an arbitrary expression."""
    if not node or node.end_byte - node.start_byte > 96:
        return ""
    if node.type == "member_expression":
        match = _KEY_REF.fullmatch(node.text) or _VALUE_REF.fullmatch(node.text)
        return match[1].decode() if match else ""
    if node.type == "number":
        return node.text.decode()
    return _literal(node)


def _values(obj: Node) -> dict[str, Node]:
    return {
        k: p.child_by_field_name("value") for k, p in _properties(obj).items() if p.type == "pair"
    }


def _pairs(node: Node) -> Iterator[tuple[str, Node]]:
    """Read plain dictionaries and Babel (put(x={...}, k, v), put(x, k, v), x)."""
    while node.type == "parenthesized_expression" and node.named_child_count == 1:
        node = node.named_child(0)
    if node.type == "object":
        yield from _values(node).items()
    elif node.type == "sequence_expression":
        *items, target = node.named_children
        if target.type != "identifier":
            return
        for item in items:
            args = item.child_by_field_name("arguments")
            values = args.named_children if args else []
            base = values[0] if len(values) == 3 else item
            if base.type == "assignment_expression":
                if base.child_by_field_name("left").text != target.text:
                    continue
                initial = base.child_by_field_name("right")
                if initial.type == "object":
                    yield from _pairs(initial)
            elif base.text != target.text:
                continue
            if len(values) == 3 and (key := _token(values[1])):
                yield key, values[2]


def _flatten(node: Node, path: str = "") -> Iterator[tuple[str, str]]:
    if path.count(".") > 6:
        return
    for key, value in _pairs(node):
        if not key or not _short(key):
            continue
        sub = path + key
        if value.type == "string":
            if _short(label := _literal(value)):
                yield sub, label
        elif value.type in {"object", "parenthesized_expression"}:
            yield from _flatten(value, sub + ".")


def _anchors(root: Node, source: bytes, pattern: re.Pattern, start: int = 0) -> Iterator[Node]:
    for hit in pattern.finditer(source, start):
        node = root.descendant_for_byte_range(*hit.span(1))
        if node.type in {"property_identifier", "identifier"}:
            yield node
        elif node.type == "string_fragment" and node.parent.type == "string":
            yield node.parent


def _dictionary(root: Node, source: bytes, cache: dict) -> tuple[dict, list]:
    labels = defaultdict(dict)
    ranges = []
    for node in _anchors(root, source, _LANG):
        name, parent = _literal(node) or _name(node), node.parent
        if parent.type == "pair":
            value = parent.child_by_field_name("value")
        elif parent.type == "member_expression" and parent.parent.type == "assignment_expression":
            value = parent.parent.child_by_field_name("right")
        else:
            continue
        if name == "langName":
            name, value = _LANG_NAMES.get(_literal(value), ""), parent.parent
        lang = name.replace("_", "-").split("-")[0]
        if lang not in _LOCALES or value.type not in {"object", "parenthesized_expression"}:
            continue
        raw = value.text
        ranges.append((value.start_byte, value.end_byte))
        if raw not in cache:
            cache[raw] = dict(_flatten(value))
        for path, label in cache[raw].items():
            labels[path][lang] = label
    return labels, ranges


def _translation(node: Node | None) -> str:
    if (
        node
        and node.type == "binary_expression"
        and node.child_by_field_name("operator").text == b"||"
    ):
        node = node.child_by_field_name("left")
    if not node or node.type != "call_expression":
        return ""
    name = _name(node.child_by_field_name("function"))
    args = node.child_by_field_name("arguments").named_children
    if name == "$t" and args:
        return _literal(args[0])
    if name == "i18nFormat" and len(args) == 2:
        return _token(args[0]) + "." + _token(args[1])
    return ""


def _container(node: Node) -> str:
    """Named list or computed property enclosing a descriptor."""
    for _ in range(8):
        node = node.parent
        if not node:
            break
        if node.type == "pair":
            name = _name(node.child_by_field_name("key"))
            if valid_key(name) and name not in {"attrs", "data", "computed"}:
                return name
    return ""


def _key(token: str, keys: set[str]) -> str:
    if not valid_key(token):
        return ""
    if token in keys:
        return token
    return f"lua.{token}" if f"lua.{token}" in keys else ""


def _options(token: str, codes: dict, labels: dict) -> Iterator[tuple[str, dict]]:
    """Only take codes explicitly defined for the same property."""
    for symbol, code in codes.get(token, {}).items():
        if texts := labels.get(f"{token}.{symbol}"):
            yield code, texts


def _bindings(root: Node, data: bytes, start: int, labels: dict) -> tuple[dict, dict]:
    """Resolve literal caption overrides and $t("section."+row.label) in config.map."""
    fields, prefixes, formats = {}, {}, {}
    for node in _anchors(root, data, _CALL, start):
        call = node.parent
        if call.type == "member_expression":
            call = call.parent
        if call.type != "call_expression":
            continue
        path = _translation(call)
        parent = call.parent
        if path and path in labels:
            if parent.type == "pair" and _container(parent.parent) == "formatText":
                formats[_name(parent.child_by_field_name("key"))] = labels[path]
            elif parent.type == "arguments":
                args = parent.named_children
                if len(args) == 3 and args[-1] == call and _KEY_REF.fullmatch(args[1].text):
                    fields[_token(args[1])] = labels[path]
            continue
        if node.text != b"$t":
            continue
        args = call.child_by_field_name("arguments").named_children
        if not args or args[0].type != "binary_expression":
            continue
        expr = args[0]
        if expr.child_by_field_name("operator").text != b"+":
            continue
        prefix = _literal(expr.child_by_field_name("left"))
        if not prefix.endswith(".") or _name(expr.child_by_field_name("right")) != "label":
            continue
        for _ in range(10):
            if parent.type == "arguments":
                fn = parent.parent.child_by_field_name("function")
                if fn and (match := re.search(rb"\.(\w+)\.config\.map$", fn.text)):
                    prefixes[match[1].decode()] = prefix
                break
            if not parent.parent:
                break
            parent = parent.parent

    for node in _anchors(root, data, re.compile(rb"\.(title)\s*="), start):
        if node.parent.type != "member_expression":
            continue
        assign = node.parent.parent
        if assign.type != "assignment_expression":
            continue
        case = assign.parent
        if case.type == "sequence_expression":
            case = case.parent
        if case.type != "expression_statement" or case.parent.type != "switch_case":
            continue
        field = _token(case.parent.child_by_field_name("value"))
        value = assign.child_by_field_name("right")
        if (texts := labels.get(_translation(value))) or (
            (match := re.fullmatch(rb"\w+\.formatText\.(\w+)", value.text))
            and (texts := formats.get(match[1].decode()))
        ):
            fields[field] = texts
    return fields, prefixes


def _screen(file: str, data: bytes, keys: set[str], files: dict, cache: dict) -> Iterator[dict]:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return
    root = Parser(_LANGUAGE).parse(data).root_node
    if root.has_error:
        return
    labels, dictionaries = _dictionary(root, data, cache)
    screen = file[:-3]
    # Compiled page bundles repeat the shared component library before the page.
    page = re.search(rb"/pages/\w+\.vue['\"]", data)
    start = page.start() if page else 0
    fields, prefixes = _bindings(root, data, start, labels)

    def row(node, kind, texts, key="", group="", code="", screen=screen):
        line, column = node.start_point
        result = {
            "screen": screen,
            "kind": kind,
            "labels": texts,
            "at": {"line": line + 1, "column": column + 1, "file": file},
        }
        if key:
            result["key"] = key
        if valid_key(group):
            result["group"] = group
        if code:
            result["code"] = code
        return result

    if "/" not in file or b".vue" in data or b"ctrlKey" in data:
        yield row(root, "screen", {})
    codes = {}
    seen = set()
    for node in _anchors(root, data, _UI):
        pair = node.parent
        if pair.type != "pair" or pair.parent.type != "object":
            continue
        obj = pair.parent
        if obj.start_byte in seen or any(a <= obj.start_byte < b for a, b in dictionaries):
            continue
        seen.add(obj.start_byte)
        props = _values(obj)
        token = _token(props.get("ctrlKey") or props.get("key"))
        if (key := _key(token, keys)) and (value := props.get("value")) and value.type == "object":
            codes[token] = {k: text for k, v in _values(value).items() if _short(text := _token(v))}
        if node.start_byte < start:
            continue
        group = _container(obj)
        for kind in ("config", "options", "programs"):
            items = props.get(kind)
            field = token or group
            if not items or items.type != "array" or not (target := _key(field, keys)):
                continue
            for item in items.named_children:
                if item.type != "object":
                    continue
                entry = _values(item)
                code = _token(entry.get("value") or entry.get("code"))
                label = entry.get("label") or entry.get("title")
                if not _short(code) or not label:
                    continue
                texts = labels.get(_translation(label), {})
                if not texts and _short(text := _literal(label)):
                    texts = labels.get(prefixes[field] + text, {}) if field in prefixes else {}
                    texts = texts or {"und": text}
                if texts:
                    mode = "program" if re.search("mode|program", field, re.I) else "option"
                    yield row(item, mode, texts, target, group, code)
        title = props.get("title") or props.get("label")
        if not title:
            continue
        path = _translation(title)
        texts = labels.get(path) or fields.get(token, {})
        if not texts and _short(text := _literal(title)):
            texts = {"und": text}
        destination = _literal(props.get("path")).removeprefix("./")
        if destination in files and texts:
            yield row(title, "screen", texts, group=group, screen=destination[:-3])
        elif key:
            yield row(title, "field", texts, key, group)
        elif path and texts:
            if group == "formatText" and file != "weex.js" and page:
                yield row(title, "screen", texts)
            else:
                yield row(title, "group", texts, group=path.split(".")[0])

    for node in _anchors(root, data, _CALL, start):
        call = node.parent
        if call.type == "member_expression":
            call = call.parent
        path = _translation(call)
        group, _, name = path.rpartition(".")
        if not group:
            continue
        key = _key(group, keys)
        if key:
            for code, texts in _options(group, codes, labels):
                mode = "program" if re.search("mode|program", group, re.I) else "option"
                yield row(call, mode, texts, key, group, code)
        if not (texts := labels.get(path)):
            continue
        if _container(call) in {"minibarTitle", "pageTitle", "headerTitle"}:
            yield row(call, "screen", texts)
            continue
        if key and name == "title":
            yield row(call, "field", texts, key, group)
        elif name in {"headerTitle", "pageTitle", "title"}:
            yield row(call, "group", texts, group=group.rsplit(".", 1)[-1])


def extract_weex_ui(files: dict[str, bytes], keys: set[str]) -> list[dict]:
    """Extract evidence for local screens only, using one-based byte coordinates."""
    safe = {
        name: data
        for name, data in files.items()
        if name.endswith(".js")
        and _short(name[:-3])
        and all(valid_key(part.replace("-", "_")) for part in name[:-3].split("/"))
    }
    cache, rows = {}, {}
    for file in sorted(safe, key=lambda x: (x != "weex.js", x)):
        for row in _screen(file, safe[file], keys, safe, cache):
            identity = tuple(row.get(k) for k in ("screen", "kind", "key", "code"))
            if row["kind"] == "group":
                identity += (row.get("group"), tuple(sorted(row["labels"].items())))
            if identity not in rows or not rows[identity]["labels"]:
                rows[identity] = row
    return list(rows.values())
