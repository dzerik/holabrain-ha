"""Partial domains from static evidence, kept separate from verified HA definitions."""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterator

from .model import TYPES

# A comparison does not enumerate every possible value. Preserve direction and original
# scalar representation, even when both "0" and 0 are used by a single screen.
_LITERAL = re.compile(r"[-+a-zA-Z0-9_°.%:/ ]{1,64}")


def _literal(value: object) -> bool:
    if isinstance(value, str):
        return bool(_LITERAL.fullmatch(value)) and value.strip() not in ("", "undefined", "NaN")
    return type(value) in (int, float, bool) and abs(value) <= 2**53 - 1 and math.isfinite(value)


def _comparisons(expr: list) -> Iterator[tuple[str, object]]:
    if len(expr) != 3:
        return
    op, a, b = expr
    if op in ("&&", "||"):
        yield from _comparisons(a)
        yield from _comparisons(b)
        return
    if op in ("==", "===") and a[0] == "constant":
        a, b = b, a
    if a[0] == "num":
        a = a[1]
    if a[0] != "field":
        return
    if op in ("==", "===") and b[0] == "constant":
        yield a[1], b[1]
    elif op == "in":
        for value in b:
            yield a[1], value


def _graph_literals(profile: dict) -> Iterator[dict]:
    graph = profile["behavior"]
    for rule in graph["rules"]:
        at = rule["at"]
        for key, value in _comparisons(rule.get("predicate", [])):
            yield dict(key=key, channel="status", at=at, value=value)
        if not at["source"].startswith("lua"):
            continue
        target = graph["states"][rule["target"]]
        guard = rule["guard"]
        if rule["kind"] == "binding" and (m := re.fullmatch(r"luaTable\.(\w+) == (.+)", guard)):
            yield dict(key="lua." + m[1], channel="command", at=at, value=m[2], code=target["name"])
        if rule["kind"] == "mapping" and " == " in guard:
            key = "lua." + target["axis"].split(".")[-1]
            yield dict(
                key=key, channel="status", at=at, value=target["name"], code=guard.split(" == ")[-1]
            )
    for edge in graph["transitions"]:
        for key, value in (edge.get("command") or {}).items():
            yield dict(key=key, channel="command", value=value, at=edge["at"])
    for command in profile["commands"]:
        if command["source"] != "weex":
            continue
        for item in command["candidates"]:
            yield dict(
                key="lua." + item["key"],
                value=item.get("value"),
                channel="command" if command["action"] == "luaControl" else "status",
                at=command["sites"][0],
            )


def _kind(values: list) -> str:
    if not values:
        return "unknown"
    if all(isinstance(v, bool) for v in values):
        return "boolean"
    if any(isinstance(v, bool) for v in values):
        return "unknown"
    if all(re.fullmatch(r"-?(0|[1-9]\d*)", str(v)) for v in values):
        return "integer"
    if all(re.fullmatch(r"-?(0|[1-9]\d*)(\.\d+)?", str(v)) for v in values):
        return "number"
    return "string" if all(isinstance(v, str) for v in values) else "unknown"


def _summarize(items: list) -> dict:
    values = {}
    codes = defaultdict(set)
    locations = []
    result = {}
    conflicts = []
    for item in items:
        v = item.get("value")
        if _literal(v):
            values[json.dumps(v)] = v
            if _literal(item.get("code")):
                codes[str(v)].add(str(item["code"]))
        at = item["at"]
        location = f"{at.get('source', at.get('file', 'js'))}:{at['line']}:{at['column']}"
        if len(locations) < 16 and location not in locations:
            locations.append(location)
    if values:
        result["values"] = [values[k] for k in sorted(values)]
    if codes:
        result["codes"] = {name: sorted(numbers) for name, numbers in codes.items()}
    for key in ("type", "unit", "options", "range", "format"):
        proposals = {
            json.dumps(item[key], sort_keys=True): item[key] for item in items if item.get(key)
        }
        if len(proposals) > 1:
            conflicts.append(key)
        elif proposals:
            result[key] = next(iter(proposals.values()))
    if conflicts:
        result["ambiguous"] = conflicts
    if not result:
        return {}
    if result.get("type") not in TYPES:
        result["type"] = (
            "enum"
            if result.get("options") or len(codes) > 1
            else "number"
            if result.get("range")
            else _kind(result.get("values", []))
        )
    result["locations"] = sorted(locations)
    return result


def infer_domains(profile: dict, literals: list[dict]) -> None:
    """Attach partial evidence after resolve(). Never promote a source into an HA control."""
    props = profile["properties"]
    grouped = defaultdict(list)
    for item in [*_graph_literals(profile), *literals]:
        key = item["key"]
        if key in props:
            grouped[key, item["channel"]].append(item)
    for (key, channel), items in sorted(grouped.items()):
        if domain := _summarize(items):
            props[key].setdefault("inference", {})[channel] = domain
    for p in props.values():
        hints = p.get("inference", {})
        if not hints or p["platform"] or p["type"] != "unknown" or p["conflicts"]:
            continue
        # A command with the same spelling may encode a separate operation. Never
        # infer the type of the read channel from its write when both are present.
        channel = "status" if "read" in p["access"] else "command"
        definition = hints.get("definition", {})
        if definition.get("ambiguous"):
            continue
        kind = definition.get("type", "unknown")
        if kind == "unknown":
            kind = hints.get(channel, {}).get("type", "unknown")
        p["type"] = kind
        for attr in ("unit", "range", "options"):
            if attr in definition:
                p[attr] = definition[attr]
