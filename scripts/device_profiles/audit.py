"""Offline profile review. The hand-written registry is an optional post-build reference."""

import json
from collections import Counter

from .interface import interface_summary
from .model import LEVELS, validate
from .project import project


def _section(profile: dict, name: str):
    if name == "commands":
        return sorted(json.dumps(c, sort_keys=True) for c in profile[name])
    return profile.get(name, [])


def _diff(new: dict, old: dict) -> dict:
    validate(old)
    if new["device"] != old["device"]:
        raise ValueError("Compare only profiles with the same device identity")
    a, b = old["properties"], new["properties"]
    facets = (
        "access",
        "type",
        "on",
        "off",
        "range",
        "unit",
        "options",
        "when",
        "platform",
        "verification",
        "conflicts",
        "name",
        "inference",
    )
    changed = {}
    regressions = []
    for key in sorted(a.keys() & b.keys()):
        before, after = a[key], b[key]
        fields = [k for k in facets if before.get(k) != after.get(k)]
        if fields:
            changed[key] = fields
        if LEVELS.index(before["verification"]) > LEVELS.index(after["verification"]) or (
            before["platform"] and before["platform"] != after["platform"]
        ):
            regressions.append(key)
    return {
        "added": sorted(b.keys() - a.keys()),
        "removed": sorted(a.keys() - b.keys()),
        "changed": changed,
        "regressions": regressions,
        "sections_changed": [
            k
            for k in (
                "artifacts",
                "commands",
                "capabilities",
                "warnings",
                "links",
                "formulas",
                "recipes",
                "interface",
                "screen_paths",
                "learning",
            )
            if _section(old, k) != _section(new, k)
        ],
        "behavior_changed": [
            k
            for k in ("states", "rules", "transitions")
            if old["behavior"][k] != new["behavior"][k]
        ],
    }


def _gaps(spec, platform: str, prop: dict) -> list[str]:
    """Describe missing equivalence checks even when a status key is present."""
    gaps = []
    if prop["platform"] != platform:
        gaps.append("platform")
    if getattr(spec, "unit", None) and spec.unit != prop["unit"]:
        gaps.append("unit")
    if getattr(spec, "transform", None) or getattr(spec, "summary_key", None):
        gaps.append("transform")
    if spec.gates.keys() or prop.get("when"):
        gaps.append("review_conditions")
    if getattr(spec, "capability", None) or getattr(spec, "options_from_capability", None):
        gaps.append("review_capability")
    if platform in {"switch", "binary_sensor"} and (
        (prop.get("on"),) != spec.on_values or getattr(spec, "invert", False)
    ):
        gaps.append("polarity")
    if platform == "select" and spec.options and set(spec.options.values()) != set(prop["options"]):
        gaps.append("option_codes")
    if platform == "sensor" and spec.value_map and set(spec.value_map) != set(prop["options"]):
        gaps.append("option_codes")
    if platform == "number" and (
        spec.max_from_gear
        or prop["range"] != {"min": spec.native_min, "max": spec.native_max, "step": spec.step}
    ):
        gaps.append("range")
    if platform in {"number", "select", "switch", "button"}:
        if prop["verification"] != "confirmed":
            gaps.append("unverified_command")
        if (
            platform == "button"
            or getattr(spec, "command_key", spec.key) != spec.key
            or getattr(spec, "extra_command", None)
            or (
                platform == "switch"
                and (
                    spec.on_command != {spec.key: prop.get("on")}
                    or spec.off_command != {spec.key: prop.get("off")}
                )
            )
        ):
            gaps.append("command_shape")
    return gaps


def _registry(profile: dict) -> dict | None:
    # Never import HA during generation, comparison with an older file, or card export.
    from custom_components.holabrain.generic import HIDDEN_LIFETIME_COUNTERS
    from custom_components.holabrain.registry import get_category, referenced_keys

    category = get_category(profile["device"]["type"])
    if category is None:
        return None
    props = profile["properties"]
    keys = {k for k in props if not k.startswith("lua.")}
    reference = referenced_keys(category)
    derived = {f["name"] for f in profile.get("formulas", [])}
    missing = []
    for platform, specs in (
        ("sensor", category.sensors),
        ("binary_sensor", category.binary_sensors),
        ("select", category.selects),
        ("switch", category.switches),
        ("number", category.numbers),
        ("button", category.buttons),
    ):
        for desc in specs:
            if desc.key.startswith("@"):
                continue
            gaps = _gaps(desc, platform, props[desc.key]) if desc.key in keys else ["missing"]
            if gaps:
                missing.append({"key": desc.key, "platform": platform, "review": gaps})
    return {
        "category": category.category,
        "reference_keys": len(reference),
        "matched_names": sorted(keys & reference),
        "missing_names": sorted(reference - keys),
        "derived_only": sorted((reference - keys) & derived),
        "unexplained_names": sorted(reference - keys - derived),
        "extra_names": sorted(keys - reference),
        "review_descriptors": missing,
        "review_state_rules": len(category.states),
        "review_guard_rules": len(category.guard),
        "eligible_entities": sorted(
            project(profile)["entities"].keys() - reference - HIDDEN_LIFETIME_COUNTERS
        ),
    }


def audit(profile: dict, previous: dict | None = None, *, registry: bool = False) -> dict:
    """Summarize evidence and list differences without dumping captured payloads."""
    projection = project(profile)
    props = profile["properties"]
    report = {
        "schema": 1,
        "device": profile["device"],
        "verification": dict(Counter(p["verification"] for p in props.values())),
        "conflicts": sorted(k for k, p in props.items() if p["conflicts"]),
        "codec_fields": sum(k.startswith("lua.") for k in props),
        "properties": len(props),
        "interface": interface_summary(profile.get("interface", [])),
        "types": dict(Counter(p["type"] for p in props.values())),
        "inferred": sum(bool(p.get("inference")) for p in props.values()),
        "links": dict(Counter(link["confidence"] for link in profile.get("links", []))),
        "behavior": {k: len(v) for k, v in profile["behavior"].items()},
        "commands": len(profile["commands"]),
        "formulas": len(profile.get("formulas", [])),
        "templates": len(profile.get("recipes", [])),
        "compound": sum(len(cmd["fields"]) > 1 for cmd in profile.get("recipes", [])),
        "unresolved": sum(bool(cmd["unresolved"]) for cmd in profile.get("recipes", [])),
        "platforms": dict(Counter(e["platform"] for e in projection["entities"].values())),
        "pending": len(projection["pending"]),
        "warnings": profile["warnings"],
    }
    if learning := profile.get("learning"):
        report["learning"] = {
            k: learning[k]
            for k in ("sessions", "events", "frames", "dropped", "outcomes", "skipped")
        }
        report["learning"]["observed_keys"] = len(learning["fields"])
        report["learning"]["accepted"] = sum(item["accepted"] for item in learning["commands"])
        report["learning"]["varying_keys"] = sorted(
            k for k, v in learning["fields"].items() if v.get("changes")
        )
    if previous is not None:
        report["diff"] = _diff(profile, previous)
    if registry:
        report["registry"] = _registry(profile)
    return report
