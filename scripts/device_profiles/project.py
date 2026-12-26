"""Build the small data-only allowlist consumed by HA, without loading its registry."""

from .model import valid_key, validate
from .semantics import _domain


def project(profile: dict) -> dict:
    validate(profile)
    entities = {}
    pending = []
    for key, prop in profile["properties"].items():
        if not valid_key(key) or prop["conflicts"]:
            continue
        platform = prop["platform"]
        if not platform:
            # Only materialize these as sensors when this actual device reports the field.
            if (
                "read" in prop["access"]
                and not any("conflicts" in warning for warning in profile["warnings"])
                and any(
                    s["kind"] in {"js", "javascript_probe", "cloud", "graph"}
                    and s["access"] == "read"
                    for s in prop["sources"]
                )
            ):
                pending.append(key)
            continue
        spec = {"name": prop["name"], "platform": platform, "when": prop["when"]}
        if prop["type"] == "boolean":
            spec.update(on=prop["on"], off=prop["off"])
        if prop["type"] == "enum":
            spec["options"] = prop["options"]
        if prop["unit"] or prop["range"]:
            spec["unit"] = prop["unit"]
        if platform == "number":
            spec["range"] = prop["range"]
        if platform in {"switch", "number", "select"}:
            if not any(s["kind"] == "trace" and s["level"] == "confirmed" for s in prop["sources"]):
                raise ValueError(f"{key}: no confirmed trace")
            spec["verified_codes"] = sorted(_domain(prop))
        entities[key] = spec
    return {
        "schema": 1,
        "device": profile["device"],
        "entities": entities,
        "pending": sorted(pending),
    }
