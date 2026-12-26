"""Build offline command templates without assuming status codes are instructions."""

from collections import defaultdict

from .domains import _literal
from .model import valid_key
from .semantics import _domain


def _weex(command: dict) -> dict:
    """Preserve guarded alternatives. Never flatten branches into a single payload."""
    variants = defaultdict(list)
    fixed = {}
    parameters = []
    issues = set(command.get("unknown", []))
    for item in command["candidates"]:
        if valid_key(item["key"]):
            variants["lua." + item["key"]].append(item)
    alternatives = {}
    for key in command["fields"]:
        options = variants[key]
        if not options:
            issues.add("missing binding")
        elif len(options) == 1 and not options[0].get("condition"):
            value = options[0].get("value")
            if _literal(value):
                fixed[key] = value
            else:
                parameters.append(key)
        else:
            alternatives[key] = [
                {
                    "condition": f.get("condition", ""),
                    "value": f.get("value") if _literal(f.get("value")) else None,
                }
                for f in options
            ]
            issues.add("conditional binding")
    return {
        "event": command["action"],
        "fields": command["fields"],
        "fixed": fixed,
        "parameters": parameters,
        "alternatives": alternatives,
        "unresolved": sorted(issues),
        "evidence": command["evidence"],
    }


def recipes(profile: dict) -> list[dict]:
    """Recover action-specific constants, staged fields, dependencies and unknowns."""
    result = []
    for i, t in enumerate(profile["behavior"]["transitions"]):
        raw = t.get("command") or {}
        if not raw:
            continue
        fixed, params, issues = {}, [], set()
        for key, value in raw.items():
            if not valid_key(key) or key not in profile["properties"]:
                issues.add("unknown field")
            elif value == "?":
                params.append(key)
            elif _literal(value):
                fixed[key] = value
            else:
                issues.add("unknown value")
        result.append(
            {
                "id": f"edge-{i}",
                "edge": i,
                "event": t["event"],
                "fields": sorted([*fixed, *params]),
                "fixed": fixed,
                "parameters": sorted(params),
                "unresolved": sorted(issues),
            }
        )
    groups = set()
    for i, command in enumerate(profile["commands"]):
        source = command["source"]
        if source == "weex" and command["fields"]:
            result.append({"id": f"screen-{i}", **_weex(command)})
        if source == "lua_probe" and command["requires"]:
            fields = tuple(sorted(set(command["fields"] + command["requires"])))
            if fields in groups:
                continue
            groups.add(fields)
            result.append(
                {
                    "id": f"group-{i}",
                    "event": "codec",
                    "fields": list(fields),
                    "fixed": {},
                    "parameters": list(fields),
                    "unresolved": [],
                    "evidence": command["evidence"],
                }
            )
        if source == "trace" and command["action"] == "confirmed":
            fields = command["fields"]
            result.append(
                {
                    "id": f"trace-{i}",
                    "event": "trace",
                    "fields": fields,
                    "fixed": {},
                    "parameters": fields,
                    "unresolved": [],
                    "when": profile["properties"][fields[0]]["when"],
                    "codes": sorted(_domain(profile["properties"][fields[0]])),
                }
            )
    return result
