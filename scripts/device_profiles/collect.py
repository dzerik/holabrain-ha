"""Collect field evidence without consulting any hand-authored device mappings."""

import hashlib
import json
import re
from pathlib import Path

from scripts.plugin_fields import inspect_bundle
from scripts.plugin_fsm import analyze

from .model import Profile, read_json, valid_key


def _where(loc: dict) -> str:
    return f"{loc.get('source', 'js')} · {loc['line']}:{loc['column']}"


def _fields(node: object) -> set[str]:
    if not isinstance(node, list):
        return set()
    if len(node) == 2 and node[0] == "field" and valid_key(node[1]):
        return {node[1]}
    return set().union(*(_fields(child) for child in node))


def _graph(p: Profile, graph: dict) -> None:
    if graph.get("schema") != 1:
        raise ValueError("Unsupported graph version")
    p.data["behavior"] = {k: graph[k] for k in ("states", "rules", "transitions")}
    p.data["artifacts"].update({k: v["sha256"] for k, v in graph["sources"].items()})
    for state in graph["states"].values():
        # A screen may only compare a status field with literals. Keep such names
        # for inspection without treating the literals as an exhaustive wire enum.
        axis = state.get("axis", "")
        loc = state.get("at", {})
        if loc.get("source", "").startswith(("js", "weex")) and re.search(
            r"(?:^|\.)(?:deviceStatus|statusData|status|appData)\.\w+$", axis
        ):
            p.note(axis.rsplit(".", 1)[1], "state_axis", _where(loc))
    for rule in graph["rules"]:
        loc = _where(rule["at"])
        for key in _fields(rule.get("predicate")):
            p.note(key, "graph", loc)
        if rule["at"]["source"].startswith("lua"):
            binding = re.match(r"luaTable\.(\w+) ", rule["guard"])
            if binding:
                p.note(binding[1], "lua", loc, codec=True, access="write")
            if rule["kind"] == "mapping":
                axis = graph["states"][rule["target"]]["axis"].split(".")[-1]
                p.note(axis, "lua", loc, codec=True)
    for t in graph["transitions"]:
        loc = _where(t["at"])
        fields = [k for k in t.get("command") or {} if valid_key(k)]
        for key in fields:
            p.note(key, "graph", loc, access="write")
        guards = []
        for check in t.get("checks", []):
            if check.get("bypass") is False and valid_key(check["field"]):
                guards.append(check["field"])
                p.note(check["field"], "graph", _where(check["at"]))
        p.command(t["event"], fields, "graph", loc, guards, origin=t["source"], target=t["target"])
    weex = graph.get("weex", {})
    for i, file in enumerate(weex.get("files", [])):
        p.data["artifacts"][f"screen{i}"] = file["sha256"]
        p.data.setdefault("screen_paths", {})[f"screen{i}"] = file["file"]
        if file["format"] == "parse-error":
            p.data["warnings"].append(f"screen{i}: parse error")
    for cmd in weex.get("commands", []):
        first = cmd["sites"][0]
        loc = f"{first['file']} · {first['line']}:{first['column']}"
        keys = []
        for field in cmd["fields"]:
            key = field["key"]
            if p.note(
                key,
                "weex",
                loc,
                access="write" if cmd["action"] == "luaControl" else "read",
                codec=True,
            ):
                keys.append("lua." + key)
        p.command(
            cmd["action"],
            keys,
            "weex",
            loc,
            sites=cmd["sites"],
            unknown=cmd["unknown"],
            candidates=[f for f in cmd["fields"] if valid_key(f["key"])],
        )


def add_plugins(
    p: Profile, plugin: Path | None, codecs: list[Path], graph: Path | None
) -> bytes | None:
    if not (plugin or codecs or graph):
        return
    package = plugin if plugin and plugin.is_dir() else plugin.parent if plugin else None
    if graph:
        raw = read_json(graph / "graph.json" if graph.is_dir() else graph)
    else:
        weex = bool(plugin and (plugin.name == "weex.js" or any(plugin.glob("T*/weex.js"))))
        raw = analyze(([plugin] if plugin else []) + codecs, weex_commands=weex)
    _graph(p, raw)
    hashes = set(p.data["artifacts"].values())
    for codec in codecs:
        if hashlib.sha256(codec.read_bytes()).hexdigest() not in hashes:
            raise ValueError("Graph and Lua source differ")
    if not package or not plugin:
        return
    kind = p.data["device"]["type"]
    if (
        re.fullmatch("0x[0-9A-Fa-f]{2}(_.*)?", package.name)
        and package.name[:4].lower() != kind.lower()
    ):
        raise ValueError("Package type mismatch")
    app = package / "app.json"
    if app.is_file() and str(read_json(app).get("type", kind)).lower() != kind.lower():
        p.data["warnings"].append("Package type conflicts with app.json")
    path = plugin if plugin.is_file() else package / "index.android.bundle"
    if not path.is_file():
        path = next(package.glob("T*/weex.js"))
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() not in hashes:
        raise ValueError("Graph and plugin source differ")
    if path.name == "weex.js":
        return data
    report = inspect_bundle(data)
    for topic, fields in report["fields"].items():
        if topic == "config":
            p.data["capabilities"]["config_keys"] = sorted(k for k in fields if valid_key(k))
        else:
            for k, loc in fields.items():
                p.note(k, "js", _where(loc), access="read" if topic == "status" else "write")
    if report["unresolved_calls"]:
        p.data["warnings"].append(f"JS: {report['unresolved_calls']} unresolved calls")
    return data


def add_probe(p: Profile, probe: dict) -> None:
    engine = probe["engine"]
    if engine not in {"lua", "javascript"}:
        raise ValueError("Unknown experiment")
    codec = engine == "lua"
    if not any(
        h == probe["sha256"] and k.startswith("lua") == codec
        for k, h in p.data["artifacts"].items()
    ):
        raise ValueError("Experiment does not match the selected source")
    for finding in probe["findings"]:
        if finding.get("effect") is not True:
            continue
        key = finding["key"]
        source = engine + "_probe"
        access = finding["access"]
        wire = codec or (probe.get("format") == "webpack" and access == "write")
        loc = f"{engine} · {probe['sha256'][:12]}"
        detail = finding.get("evidence", "")
        if re.fullmatch(
            r"(metro|webpack|script)( module [0-9]+)? @byte [0-9]+ \(synthetic\)", detail
        ):
            loc += " · " + detail
        if codec:
            changed = finding.get("group", {}).get("variation", {}).get("changed", [])
            if changed and all(type(i) is int for i in changed):
                loc += " · bytes " + ", ".join(map(str, changed))
        if (
            p.note(key, source, loc, level="reproduced", access=access, codec=wire)
            and access == "write"
        ):
            prefix = "lua." if wire else ""
            p.command(
                "experiment",
                [prefix + key],
                source,
                loc,
                [prefix + k for k in finding.get("requires", []) if valid_key(k)],
            )


def match_device(p: Profile, device: dict) -> None:
    """Do not attach a report from another model to the target."""
    for k, target in p.data["device"].items():
        actual = device.get(k)
        if actual is not None and str(actual) != str(target):
            raise ValueError(f"Mismatched {k} in evidence")


def _public_params(value):
    """Keep the capability tree, filtering private identifiers at every depth."""
    if isinstance(value, dict):
        return {k: _public_params(v) for k, v in value.items() if valid_key(k) or k.isdecimal()}
    if isinstance(value, list):
        return [_public_params(v) for v in value]
    return value


def add_cloud(p: Profile, raw: dict | list) -> None:
    """Retain model-specific capability names and option tables separately from wire keys."""
    if isinstance(raw, dict):
        match_device(p, raw.get("device", {}))
        raw = raw.get("data", raw)
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, list):
        raw = {"module": raw}
    if raw.get("device_type") and raw["device_type"] != p.data["device"]["type"]:
        raise ValueError("Mismatched cached capability type")
    features = set()
    params = dict(raw.get("params", {}))
    for item in raw.get("module", raw.get("features", [])):
        if valid_key(item):
            features.add(item)
        elif isinstance(item, dict):
            for key, value in item.items():
                if valid_key(key):
                    features.add(key)
                    if isinstance(value, (int, float, str, list)):
                        params[key] = value
    config = raw.get("sn8Config") or {}
    if isinstance(config.get("moduleParams"), dict):
        params["sn8Config"] = {k: v for k, v in config["moduleParams"].items() if valid_key(k)}
    if "openType" in config:
        params["openType"] = config["openType"]
    caps = p.data["capabilities"]
    caps["features"] = sorted(set(caps.get("features", [])) | features)
    stored = caps.setdefault("params", {})
    for key, value in _public_params(params).items():
        if key in stored and stored[key] != value:
            raise ValueError(f"Conflicting capability definitions for {key}")
        stored[key] = value
    for key in features:
        if key in p.data["properties"]:
            p.note(key, "cloud", "module", level="described")


def snapshots(p: Profile, data: dict) -> list[dict]:
    """Accept an HA diagnostic export (one device or one unambiguous account match)."""
    data = data.get("data", data)
    records = data["devices"].values() if "devices" in data else [data]
    device = p.data["device"]
    selected = []
    for row in records:
        raw = row.get("raw") or {}
        subtype = next((raw[k] for k in ("deviceSubType", "subType", "subtype") if k in raw), None)
        if row.get("device_type") != device["type"] or row.get("model") != device["model"]:
            continue
        if device["subtype"] is not None and str(subtype) != device["subtype"]:
            continue
        if device["protocol"] is not None and row.get("thing_protocol") != device["protocol"]:
            continue
        selected.append((row, subtype))
    if len(selected) != 1:
        raise ValueError("Expected exactly one matching device in diagnostics")
    row, subtype = selected[0]
    if subtype is not None:
        device["subtype"] = str(subtype)
    if row.get("thing_protocol") is not None:
        device["protocol"] = row["thing_protocol"]
    if row.get("capabilities"):
        add_cloud(p, row["capabilities"])
    return [row["status"]] if isinstance(row.get("status"), dict) else []
