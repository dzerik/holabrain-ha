"""Generate per-model installation files and check them against the actual HA loader."""

from __future__ import annotations

import json
from argparse import Namespace
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from custom_components.holabrain.generated import GeneratedProfiles
from custom_components.holabrain.generic import HIDDEN_LIFETIME_COUNTERS, generic_status_keys
from custom_components.holabrain.registry import get_category, referenced_keys

from .cards import export_card
from .collect import snapshots
from .interface import captions
from .journal import journal_target, learn
from .model import LEVELS, Profile, device_id, read_json, validate, write_json
from .project import project
from .semantics import check_readings, resolve

_READINGS = {"sensor", "binary_sensor"}


def _scope(device: dict) -> tuple:
    return tuple(device[k] for k in ("type", "model", "subtype", "protocol"))


def _choose(profiles: list[dict], device: dict) -> dict | None:
    matches = []
    for profile in profiles:
        scope = profile["device"]
        if all(v is None or device[k] == v for k, v in scope.items()):
            rank = (scope["model"] is not None, sum(v is not None for v in scope.values()))
            matches.append((rank, profile))
    if not matches:
        return None
    best = max(rank for rank, _ in matches)
    selected = [p for rank, p in matches if rank == best]
    if len(selected) != 1:
        raise ValueError("Ambiguous templates for the same device")
    return selected[0]


def _bind(profiles: list[dict], args: Namespace) -> list[tuple[dict, str]]:
    diagnostics = read_json(args.diagnostics)
    data = diagnostics.get("data", diagnostics)
    if args.device_ref and "devices" in data:
        if args.device_ref not in data["devices"]:
            raise ValueError("Selected device is missing from diagnostics")
        data["devices"] = {args.device_ref: data["devices"][args.device_ref]}
    if args.journal and "devices" in data and len(data["devices"]) != 1:
        raise ValueError("Select exactly one device with --device-ref for journal imports")
    records = data["devices"].values() if "devices" in data else [data]
    groups = {}
    for row in records:
        device = device_id(row["device_type"], row["model"])
        if not device["model"]:
            raise ValueError("Diagnostics require an eight-character model")
        # Reuse the compiler's subtype and protocol matching for each individual record.
        identity = Profile(device)
        snapshots(identity, row)
        groups.setdefault(_scope(identity.data["device"]), []).append(row)
    result = []
    for scope, rows in groups.items():
        device = device_id(*scope)
        chosen = _choose(profiles, device)
        p = Profile(device)
        source = "diagnostics"
        if chosen:
            if any(
                prop["verification"] in {"observed", "confirmed"}
                or any(s["kind"] == "trace" for s in prop["sources"])
                for prop in chosen["properties"].values()
            ):
                raise ValueError(
                    "Use static packages with --diagnostics, or generate the saved profile directly"
                )
            source = "model" if chosen["device"]["model"] else "type"
            p.data = deepcopy(chosen)
            p.data["device"] = device
            if source == "type":
                # A generic plugin is reusable. A capability table belongs to a model.
                p.data["capabilities"] = {}
                for key, prop in list(p.data["properties"].items()):
                    sources = [s for s in prop["sources"] if s["kind"] != "cloud"]
                    if not sources:
                        del p.data["properties"][key]
                        continue
                    prop.update(
                        sources=sources,
                        access=sorted({s["access"] for s in sources}),
                        verification=max((s["level"] for s in sources), key=LEVELS.index),
                    )
            for prop in p.data["properties"].values():
                # Static estimates are not declarations about the newly observed unit.
                prop.update(unit=None, range=None, options={})
                prop.pop("checked_definition", None)
        samples = [snapshot for row in rows for snapshot in snapshots(p, row)]
        observed = {}
        if args.journal or args.device_ref:
            ref = journal_target(device, [diagnostics], args.device_ref)
            if args.journal:
                observed = learn(p, [read_json(path) for path in args.journal], ref)
        values = resolve(p, samples, journal_values=observed)
        check_readings(p.data, values)
        result.append((p.data, source))
    return result


def _programs(profile: dict, locale: str | None) -> dict:
    """Compare explicit program bindings with code tables for that exact field."""
    programs = {}
    params = profile["capabilities"].get("params", {})
    for row in profile.get("interface", []):
        key = row["key"]
        if row["kind"] != "program" or not key or not row["code"]:
            continue
        codes = programs.setdefault(key, {})
        program = codes.setdefault(str(row["code"]), {"titles": set(), "cloud": set()})
        title = row["labels"].get(locale or "en")
        if title:
            program["titles"].add(title)
    for key, codes in programs.items():
        tables = [params.get(key + "_codes")]
        if key == "mode":
            tables.extend(params.get("modelValue", []))
        for table in tables:
            if isinstance(table, dict):
                for title, code in table.items():
                    if type(code) in (str, int):
                        item = codes.setdefault(str(code), {"titles": set(), "cloud": set()})
                        item["cloud"].add(title)
        for item in codes.values():
            item.update(titles=sorted(item["titles"]), cloud=sorted(item["cloud"]))
    return programs


def _reading(spec: dict, prop: dict, name: str | None, programs: dict) -> None:
    """Never relabel control codes or override a hand-written trace definition."""
    if spec["platform"] not in _READINGS or any(s["kind"] == "trace" for s in prop["sources"]):
        return
    if name and name.isprintable() and len(name) <= 128 and "<" not in name:
        spec["name"] = name
    if spec["platform"] != "sensor" or spec.get("unit"):
        return
    if options := spec.get("options"):
        translated = dict(options)
        for code, label in options.items():
            item = programs.get(code)
            if item and item["cloud"] == [label] and len(item["titles"]) == 1:
                translated[code] = item["titles"][0]
        if len(set(translated.values())) == len(options):
            spec["options"] = translated
        return
    hint = prop.get("inference", {}).get("definition", {})
    if prop.get("checked_definition") == "labels":
        spec["labels"] = hint["options"]
    elif prop.get("checked_definition") == "unit":
        spec["unit"] = hint["unit"]


def _package(profile: dict, folder: Path, locale: str | None) -> dict:
    device = profile["device"]
    category = get_category(device["type"])
    mapped = referenced_keys(category) if category else set()
    names = captions(profile.get("interface", []), locale)
    programs = _programs(profile, locale)
    manifest = project(profile)
    # Candidates from a plugin alone stay in the review, even if a future status
    # were to contain an identically named field.
    candidates = manifest["entities"]
    manifest["pending"] = []
    accepted = manifest["entities"] = {}
    fields = {}
    mismatch = any("conflicts" in warning for warning in profile["warnings"])
    for key, prop in sorted(profile["properties"].items()):
        entry = fields[key] = {
            "level": prop["verification"],
            "sources": sorted({s["kind"] for s in prop["sources"]}),
        }
        if key.startswith("lua."):
            decision = "codec"
        elif not generic_status_keys([key]) or (category and key in HIDDEN_LIFETIME_COUNTERS):
            decision = "excluded"
        elif key in mapped:
            decision = "builtin"
        elif mismatch or prop["conflicts"]:
            decision = "conflict"
        elif not device["model"]:
            decision = "no_model"
        elif "read" not in prop["access"]:
            decision = "command_only"
        elif key not in candidates:
            decision = "unobserved"
        else:
            spec = candidates[key]
            _reading(spec, prop, names.get(key), programs.get(key, {}) if locale else {})
            accepted[key] = spec
            entry["name"] = spec["name"]
            if spec.get("unit"):
                entry["unit"] = spec["unit"]
            if labels := spec.get("labels") or spec.get("options"):
                entry["labels"] = labels
            entry["platform"] = spec["platform"]
            decision = "reading" if spec["platform"] in _READINGS else "control"
        entry["decision"] = decision
    kind, model, subtype, protocol = _scope(device)
    stem = f"{kind}-{model}-s{subtype or ''}-p{protocol if protocol is not None else 'any'}"
    name = stem + ".json" if accepted else None
    if name:
        write_json(folder / name, manifest)
    row = {"device": device, "file": name, "fields": fields, "warnings": profile["warnings"]}
    row["programs"] = programs
    row["features"] = profile["capabilities"].get("features", [])
    if learning := profile.get("learning"):
        row["learning"] = {k: learning[k] for k in ("sessions", "frames", "dropped", "outcomes")}
    if model and not mismatch and (accepted or category):
        export_card(
            folder.parent / "cards", stem, row, accepted,
            interface=profile.get("interface", []), locale=locale,
        )
    return row


def generate(args: Namespace) -> dict:
    """Stage the complete batch and publish only after HA accepts every scope."""
    profiles = [read_json(path) for path in args.profiles]
    laboratory = getattr(args, "action", None) == "lab"
    if laboratory and args.catalog:
        from .catalog import load_catalog

        profiles.extend(load_catalog(args.catalog))
    for profile in profiles:
        validate(profile)
    if (args.journal or args.device_ref) and not args.diagnostics:
        raise ValueError("Journal and device selection require --diagnostics")
    batch = (
        _bind(profiles, args)
        if args.diagnostics
        else [(profile, "profile") for profile in profiles]
    )
    if not batch:
        raise ValueError("Supply profiles or nonempty diagnostics")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.out.parent) as tmp:
        staging = Path(tmp)
        folder = staging / "holabrain_profiles"
        folder.mkdir()
        rows = []
        scopes = set()
        batch.sort(key=lambda pair: str(_scope(pair[0]["device"])))
        for profile, source in batch:
            scope = _scope(profile["device"])
            if scope in scopes:
                raise ValueError("Duplicate device scope")
            scopes.add(scope)
            rows.append({**_package(profile, folder, args.locale), "source": source})
        loaded = GeneratedProfiles.load(str(folder)).profiles
        expected = {_scope(row["device"]) for row in rows if row["file"]}
        if loaded.keys() != expected or not all(loaded.values()):
            raise ValueError("Home Assistant rejected a generated manifest")
        platforms = [spec["platform"] for entries in loaded.values() for spec in entries.values()]
        readings = sum(p in _READINGS for p in platforms)
        totals = dict(
            models=len(rows),
            manifests=len(loaded),
            readings=readings,
            controls=len(platforms) - readings,
        )
        report = dict(schema=1, totals=totals, models=rows)
        if laboratory:
            from .studio import export_laboratory

            export_laboratory(staging, args, [item[0] for item in batch], rows)
        write_json(staging / "report.json", report)
        template = Path(__file__).with_name("generation.html").read_text(encoding="utf-8")
        payload = json.dumps(report, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        (staging / "index.html").write_text(
            template.replace("@@REPORT@@", payload), encoding="utf-8"
        )
        if args.out.exists():
            raise ValueError("Choose a new output directory")
        staging.rename(args.out)
    return totals
