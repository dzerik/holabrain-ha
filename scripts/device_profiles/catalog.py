"""Index local plugin templates and compare evidence without copying capabilities."""

from __future__ import annotations

import json
import re
from argparse import Namespace
from pathlib import Path

from .model import read_json, validate


def _raw(folder: Path) -> dict | None:
    from .__main__ import compile_profile

    match = re.fullmatch(r"(0x[0-9a-fA-F]{2})(?:_([a-zA-Z0-9]{8}))?", folder.name)
    if not match:
        return None
    graph = folder / "graph.json"
    plugin = (folder / "index.android.bundle").is_file() or any(folder.glob("T*/weex.js"))
    codecs = sorted(folder.glob("*.lua"))
    if not (graph.is_file() or plugin or codecs):
        return None
    if any(p.is_symlink() for p in folder.rglob("*")):
        raise ValueError("Catalog packages must not contain links")
    return compile_profile(
        Namespace(
            type=match[1],
            model=match[2],
            protocol=None,
            subtype=None,
            plugin=folder if plugin else None,
            graph=graph if graph.is_file() else None,
            codec=codecs,
            cloud=[],
            diagnostics=[],
            probe=[],
            trace=None,
            journal=[],
            device_ref=None,
            probe_js=False,
            lua_engine=None,
        )
    )


def load_catalog(root: Path) -> list[dict]:
    """Accept an explicit directory of static profiles or conventionally named packages."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Choose a local catalog directory")
    result, scopes = [], set()
    for folder in [root, *sorted(p for p in root.iterdir() if p.is_dir())]:
        path = folder / "profile.json"
        if folder.is_symlink() or path.is_symlink():
            raise ValueError("Catalog must not contain links")
        profile = read_json(path) if path.is_file() else _raw(folder)
        if profile is None:
            continue
        validate(profile)
        if any(
            s["kind"] in {"status", "trace", "http", "sse", "mqtt"}
            or s["level"] in {"observed", "confirmed"}
            for prop in profile["properties"].values()
            for s in prop["sources"]
        ) or profile.get("learning"):
            raise ValueError("Catalog requires static templates without device observations")
        scope = json.dumps(profile["device"], sort_keys=True)
        if scope in scopes:
            raise ValueError("Duplicate template for device scope")
        scopes.add(scope)
        result.append(profile)
    if not result:
        raise ValueError("No static profiles or plugin packages in catalog")
    return result


def _groups(profile: dict) -> dict[str, set[str]]:
    cfg = profile["capabilities"]
    return {
        "features": set(cfg.get("features", [])),
        "configuration": set(cfg.get("config_keys", [])),
        "commands": {
            c["action"] + "(" + ",".join(sorted(c["fields"])) + ")" for c in profile["commands"]
        },
        "programs": {
            f"{item['key']}={item['code']}"
            for item in profile.get("interface", [])
            if item.get("code") and item.get("key")
        },
        "screens": {i["screen"] for i in profile.get("interface", []) if i.get("screen")},
    }


def inventory(profiles: list[dict]) -> list[dict]:
    rows = []
    for p in profiles:
        validate(p)
        props = p["properties"]
        rows.append(
            {
                "device": p["device"],
                "fields": len(props),
                "observed": sum(
                    prop["verification"] in {"observed", "confirmed"} for prop in props.values()
                ),
                "artifacts": p["artifacts"],
                **{name: len(items) for name, items in _groups(p).items()},
            }
        )
    return rows


def compare(original: dict, candidate: dict) -> dict:
    """Compare two models or revisions. Report changed definitions, never promote them."""
    for p in (original, candidate):
        validate(p)
    before, after = original["device"], candidate["device"]
    if before["type"] != after["type"]:
        raise ValueError("Compare only devices from the same appliance type")
    old, new = original["properties"], candidate["properties"]
    columns = (
        "type",
        "platform",
        "options",
        "range",
        "unit",
        "access",
        "verification",
        "when",
        "on",
        "off",
        "conflicts",
        "name",
        "verified_codes",
    )
    changed = {}
    for key in sorted(old.keys() & new.keys()):
        diff = [col for col in columns if old[key].get(col) != new[key].get(col)]
        if diff:
            changed[key] = diff
    left, right = _groups(original), _groups(candidate)
    return {
        "kind": "revision" if before == after else "family",
        "before": before,
        "after": after,
        "artifacts_changed": original["artifacts"] != candidate["artifacts"],
        "behavior_changed": original["behavior"] != candidate["behavior"],
        "recipes_changed": original.get("recipes", []) != candidate.get("recipes", []),
        "fields": {
            "added": sorted(new.keys() - old.keys()),
            "removed": sorted(old.keys() - new.keys()),
            "changed": changed,
        },
        **{
            k: {"added": sorted(right[k] - left[k]), "removed": sorted(left[k] - right[k])}
            for k in left
        },
    }
