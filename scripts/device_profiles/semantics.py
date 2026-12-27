"""Infer scalar semantics. A candidate command and a confirmed round trip are different."""

import math
import re
from collections import defaultdict
from decimal import Decimal

from .collect import match_device
from .model import TYPES, Profile, valid_key


def _scalar(value: object) -> bool:
    return type(value) in {str, int, float, bool} and len(str(value)) <= 128


def _number(value: object) -> bool:
    return type(value) in {float, int} and math.isfinite(value)


def _type(values: list) -> str:
    if not values:
        return "unknown"
    if all(type(v) is bool for v in values):
        return "boolean"
    if all(type(v) is int for v in values):
        return "integer"
    if all(_number(v) for v in values):
        return "number"
    return "string"


def _range(raw: dict) -> dict:
    limits = {k: raw[k] for k in ("min", "max", "step")}
    low, high, step = limits.values()
    if not all(_number(i) for i in limits.values()) or low >= high or step <= 0:
        raise ValueError("Invalid numeric range")
    return limits


def _accepts(prop: dict, value: object) -> bool:
    kind = prop["type"]
    if kind == "boolean":
        return str(value) in (prop["on"], prop["off"])
    if kind == "enum":
        return str(value) in prop["options"]
    if kind in {"integer", "number"}:
        if not re.fullmatch(r"-?\d{1,15}(?:\.\d{1,10})?", str(value)):
            return False
        num = Decimal(str(value))
        if kind == "integer" and num != num.to_integral_value():
            return False
        if prop["range"]:
            lo, hi, step = (Decimal(str(prop["range"][k])) for k in ("min", "max", "step"))
            return lo <= num <= hi and (num - lo) % step == 0
    return True


def _describe(prop: dict, definition: dict, values: list) -> None:
    options = definition.get("options", {})
    kind = definition.get("type", "enum" if options else _type(values))
    if kind not in TYPES or not isinstance(options, dict):
        raise ValueError("Invalid scalar description")
    if len(set(options.values())) != len(options) or any(
        not _scalar(k) or not isinstance(v, str) or not v.strip() for k, v in options.items()
    ):
        raise ValueError("Invalid enum")
    if kind == "enum" and not options:
        raise ValueError("Missing enum codes")
    prop.update(type=kind, options=options)
    if "name" in definition:
        prop["name"] = definition["name"]
    else:
        prop["name"] = (
            re.sub(r"(?<=[a-z])(?=[A-Z])", " ", prop["name"]).replace("_", " ").capitalize()
        )
    if kind == "boolean":
        prop.update(on=str(definition.get("on", True)), off=str(definition.get("off", False)))
        if prop["on"] == prop["off"]:
            raise ValueError("Ambiguous on/off codes")
    if kind in {"integer", "number"}:
        prop["unit"] = definition.get("unit")
        if definition.get("range") is not None:
            prop["range"] = _range(definition["range"])
    if any(not _accepts(prop, v) for v in values):
        prop["conflicts"].append("Observed value outside the declared domain")


def _domain(prop: dict) -> set[str]:
    """Only finite sets of exact wire codes are eligible for automatic controls."""
    if prop["type"] == "boolean":
        return {prop["on"], prop["off"]}
    if prop["type"] == "enum":
        return set(prop["options"])
    r = prop["range"]
    if r:
        low, high, step = (Decimal(str(r[k])) for k in ("min", "max", "step"))
        n = (high - low) / step
        if n == int(n) and n <= 255:
            return {format(low + step * i, "f") for i in range(int(n) + 1)}
    return set()


def _confirmed(key: str, prop: dict, exchanges: list, guards: dict) -> bool:
    domain = _domain(prop)
    if not domain:
        return False
    seen = set()
    for x in exchanges:
        instruction = x.get("instruction")
        if not isinstance(instruction, dict) or set(instruction) != {key}:
            continue
        if x.get("accepted") is not True or x.get("source") not in {"http", "sse"}:
            continue
        before = x["before"]
        after = x["after"]
        code = instruction[key]
        if not isinstance(code, str) or code not in domain:
            continue
        if not _scalar(before.get(key)) or not _scalar(after.get(key)):
            continue
        if not all(k in before and str(before[k]) == v for k, v in guards.items()):
            continue
        if str(after[key]) == code and str(before[key]) != code:
            seen.add(code)
    return seen == domain


def check_readings(profile: dict, values: dict[str, list]) -> None:
    """Check declarative plugin metadata before discarding the private status samples."""
    for key, observed in values.items():
        prop = profile["properties"][key]
        hint = prop.get("inference", {}).get("definition", {})
        if (
            prop["platform"] != "sensor"
            or not observed
            or not hint
            or hint.get("ambiguous")
            or prop["options"]
            or prop["unit"]
            or any(s["kind"] == "trace" for s in prop["sources"])
        ):
            continue
        options = hint.get("options")
        if hint.get("type") == "enum" and isinstance(options, dict) and options:
            if (
                len(options) <= 256
                and all(str(v) in options for v in observed)
                and all(
                    isinstance(v, str) and v.isprintable() and 0 < len(v) <= 128
                    for v in [*options, *options.values()]
                )
                and len(set(options.values())) == len(options)
            ):
                prop["checked_definition"] = "labels"
        elif hint.get("unit") and (
            hint.get("type") in {"integer", "number"} or hint.get("format") == "stringNumber"
        ):
            numeric = {
                "type": "integer" if hint.get("type") == "integer" else "number",
                "range": None,
            }
            if all(_accepts(numeric, v) for v in observed):
                prop["checked_definition"] = "unit"


def resolve(
    p: Profile,
    samples: list[dict],
    trace: dict | None = None,
    *,
    journal_values: dict[str, list] | None = None,
) -> dict[str, list]:
    """Apply a model-bound observation set. Return transient samples for metadata checks."""
    trace = trace or {}
    device = p.data["device"]
    if trace:
        if trace.get("device") != device or not device["model"]:
            raise ValueError("Evidence must declare the full matching device identity")
        match_device(p, trace["device"])
    values = defaultdict(list)
    for key, observations in (journal_values or {}).items():
        values[key].extend(observations)
    definitions = trace.get("definitions", {})
    exchanges = trace.get("exchanges", [])
    inputs = [*samples, *trace.get("samples", [])]
    for x in exchanges:
        inputs.extend((x["before"], x["after"]))
    for index, snapshot in enumerate(inputs):
        if not isinstance(snapshot, dict):
            raise ValueError("Expected flat status object")
        for key, val in snapshot.items():
            if valid_key(key) and _scalar(val):
                values[key].append(val)
                p.note(key, "status", f"snapshot {index + 1}", level="observed")
    params = p.data["capabilities"].get("params", {})
    options = {}
    for pair in params.get("modelValue", []):
        if isinstance(pair, dict):
            for name, code in pair.items():
                if isinstance(name, str) and _scalar(code):
                    options[str(code)] = name
    if (
        options
        and "mode" in values
        and "mode" not in definitions
        and all(str(v) in options for v in values["mode"])
    ):
        definitions = {**definitions, "mode": {"options": options}}
        p.note("mode", "cloud", "modelValue", level="described")
    for key in trace.get("definitions", {}):
        p.note(key, "trace", "definition", level="described")
    for key, prop in p.data["properties"].items():
        definition = definitions.get(key, {}) if valid_key(key) else {}
        _describe(prop, definition, values.get(key, []))
        if key == "mode" and options and prop["options"] and options != prop["options"]:
            prop["conflicts"].append("Cloud and declared options disagree")
        guards = definition.get("when", {})
        if not isinstance(guards, dict) or any(
            not valid_key(k) or not _scalar(v) for k, v in guards.items()
        ):
            raise ValueError("Invalid required status conditions")
        prop["when"] = {k: str(v) for k, v in guards.items()}
        if not device["model"] or not values.get(key) or prop["conflicts"]:
            continue
        prop["platform"] = "binary_sensor" if prop["type"] == "boolean" else "sensor"
        if device["protocol"] is None or any("conflicts" in w for w in p.data["warnings"]):
            continue
        if _confirmed(key, prop, exchanges, prop["when"]):
            p.note(
                key,
                "trace",
                "accepted + changed status for every code",
                access="write",
                level="confirmed",
            )
            prop["platform"] = {
                "enum": "select",
                "boolean": "switch",
                "number": "number",
                "integer": "number",
            }[prop["type"]]
            p.command("confirmed", [key], "trace", "direct, one field", list(guards))
    return values
