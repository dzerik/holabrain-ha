"""Compile profiles from local artifacts. Inference runs before any HA comparison."""

import argparse
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .collect import add_cloud, add_plugins, add_probe, snapshots
from .dashboard import export_dashboard
from .domains import infer_domains
from .formulas import extract_formulas
from .interface import build_interface
from .journal import journal_target, learn
from .links import infer_links
from .literals import extract_literals
from .model import Profile, device_id, read_json, validate, write_json
from .project import project
from .recipes import recipes
from .semantics import check_readings, resolve


def _identity(args, trace: dict, diagnostics: list) -> dict:
    src = trace.get("device", {})
    kind = args.type or src.get("type")
    model = args.model or src.get("model")
    for folder in (args.plugin, args.graph):
        if not folder:
            continue
        name = folder.name if folder.is_dir() else folder.parent.name
        match = re.fullmatch(r"(0x[0-9a-fA-F]{2})(?:_([a-zA-Z0-9]{8}))?", name)
        if match:
            if (kind and kind.lower() != match[1].lower()) or (
                model and match[2] and model != match[2]
            ):
                raise ValueError("Selected package identity mismatch")
            kind = match[1]
            model = model or match[2]
    if diagnostics:
        body = diagnostics[0].get("data", diagnostics[0])
        records = body["devices"].values() if "devices" in body else [body]
        rows = [
            r
            for r in records
            if (not kind or r.get("device_type") == kind) and (not model or r.get("model") == model)
        ]
        if len(rows) == 1:
            kind = kind or rows[0].get("device_type")
            model = model or rows[0].get("model")
    return device_id(
        kind,
        model,
        args.subtype or src.get("subtype"),
        args.protocol if args.protocol is not None else src.get("protocol"),
    )


def compile_profile(args: argparse.Namespace) -> dict:
    trace = read_json(args.trace) if args.trace else {}
    diagnostics = [read_json(path) for path in args.diagnostics]
    if args.device_ref:
        for doc in diagnostics:
            data = doc.get("data", doc)
            if "devices" in data:
                if args.device_ref not in data["devices"]:
                    raise ValueError("Selected device is missing from diagnostics")
                data["devices"] = {args.device_ref: data["devices"][args.device_ref]}
    p = Profile(_identity(args, trace, diagnostics))
    if not any((diagnostics, trace, args.plugin, args.graph, args.cloud, args.codec, args.journal)):
        raise ValueError("Supply at least one source of evidence")
    source = add_plugins(p, args.plugin, args.codec, args.graph)
    samples = [s for data in diagnostics for s in snapshots(p, data)]
    for path in args.cloud:
        add_cloud(p, read_json(path))
    reports = [read_json(path) for path in args.probe]
    if args.probe_js:
        from .js_probe import probe as js_probe

        path = args.plugin
        if not path:
            raise ValueError("--probe-js requires --plugin")
        if path.is_dir():
            path = next(path.glob("T*/weex.js"), path / "index.android.bundle")
        from .js_probe import ProbeError as JsError

        try:
            reports.append(js_probe(path))
        except JsError as exc:
            raise ValueError(str(exc)) from exc
    if args.lua_engine:
        from .lua_probe import probe as lua_probe

        if not args.codec:
            raise ValueError("--lua-engine requires --codec")
        from .lua_probe import ProbeError as LuaError

        try:
            reports.extend(lua_probe(path, args.lua_engine) for path in args.codec)
        except LuaError as exc:
            raise ValueError(str(exc)) from exc
    for result in reports:
        add_probe(p, result)
        if result.get("failed_runs") or result.get("truncated"):
            p.data["warnings"].append(f"{result['engine']}: incomplete experiment")
        if result.get("runs") == 0:
            p.data["warnings"].append(f"{result['engine']}: no handler executed")
    observed = {}
    if args.journal:
        ref = journal_target(p.data["device"], diagnostics, args.device_ref)
        observed = learn(p, [read_json(path) for path in args.journal], ref)
    values = resolve(p, samples, trace, journal_values=observed)
    keys = {k for k in p.data["properties"] if not k.startswith("lua.")}
    infer_domains(p.data, extract_literals(source, keys) if source else [])
    check_readings(p.data, values)
    p.data["links"] = infer_links(p.data, trace.get("pairs"))
    p.data["commands"].sort(key=lambda c: json.dumps(c, sort_keys=True))
    p.data["formulas"] = extract_formulas(source, keys) if source else []
    p.data["recipes"] = recipes(p.data)
    if source and args.plugin:
        p.data["interface"] = build_interface(p.data, args.plugin, source)
    validate(p.data)
    return p.data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build", help="Infer a data-only appliance profile")
    for key in ("type", "model", "subtype"):
        build.add_argument("--" + key)
    build.add_argument("--protocol", type=int)
    for key in ("plugin", "graph", "trace", "lua-engine"):
        build.add_argument("--" + key, type=Path)
    for key in ("codec", "diagnostics", "cloud", "probe", "journal"):
        build.add_argument("--" + key, type=Path, action="append", default=[])
    build.add_argument(
        "--device-ref", help="Device pseudonym in a local HA journal or account report"
    )
    build.add_argument("--probe-js", action="store_true", help="Opt into isolated JS experiments")
    dashboard = commands.add_parser("dashboard", help="Export offline explorer and Lovelace card")
    dashboard.add_argument("profile", type=Path)
    for subcommand in (build, dashboard):
        subcommand.add_argument("--locale", help="Use exact localized field names in card tiles")
        subcommand.add_argument(
            "--entities", type=Path, help="JSON mapping from field to entity_id"
        )
        subcommand.add_argument("--out", type=Path, required=True)
    lab = commands.add_parser("lab", help="Compile a local appliance laboratory and HA additions")
    for subcommand in (lab, commands.add_parser("generate", help="Package observed additions")):
        subcommand.add_argument("profiles", type=Path, nargs="*")
        subcommand.add_argument("--diagnostics", type=Path, help="Match templates to HA devices")
        subcommand.add_argument("--journal", type=Path, action="append", default=[])
        subcommand.add_argument("--device-ref", help="Select one device from diagnostics")
        subcommand.add_argument("--locale", help="Prefer unambiguous translated sensor titles")
        subcommand.add_argument("--out", type=Path, required=True)
    lab.add_argument("--catalog", type=Path, help="Directory of static packages")
    lab.add_argument("--compare", type=Path, action="append", default=[])
    lab.add_argument("--history", type=Path, action="append", default=[])
    lab.add_argument("--scenario", type=Path, action="append", default=[])
    lab.add_argument("--answer", type=Path, help="Import a model response for one device")
    lab.add_argument("--endpoint", help="Optional Chat Completions endpoint")
    lab.add_argument("--model-name")
    lab.add_argument("--key-env")
    lab.add_argument("--allow-remote", action="store_true")
    check = commands.add_parser("check", help="Audit a profile after independent generation")
    check.add_argument("profile", type=Path)
    check.add_argument("--against", type=Path, help="Older profile for the same device identity")
    check.add_argument("--registry", action="store_true", help="Compare names with HA descriptors")
    check.add_argument("--out", type=Path, help="New report file (default: stdout)")
    args = parser.parse_args(argv)
    try:
        if args.action == "check":
            from .audit import audit

            report = audit(
                read_json(args.profile),
                read_json(args.against) if args.against else None,
                registry=args.registry,
            )
            if args.out:
                write_json(args.out, report)
            else:
                print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if args.out.exists():
            raise ValueError("Choose a new output directory")
        if args.action in {"generate", "lab"}:
            from .generation import generate

            totals = generate(args)
            print(f"{args.out}: {totals['manifests']} manifests, "
                  f"{totals['readings']} readings, {totals['controls']} controls")
            return 0
        generating = args.action == "build"
        profile = compile_profile(args) if generating else read_json(args.profile)
        validate(profile)
        bindings = read_json(args.entities) if args.entities else {}
        if not isinstance(bindings, dict):
            raise ValueError("Expected an object mapping fields to entity IDs")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=args.out.parent) as temp:
            staging = Path(temp)
            if generating:
                write_json(staging / "profile.json", profile)
                filename = "ha.json" if profile["device"]["model"] else "ha.draft.json"
                write_json(staging / filename, project(profile))
            export_dashboard(profile, staging, bindings, locale=args.locale)
            if args.out.exists():
                raise ValueError("Choose a new output directory")
            staging.rename(args.out)
        print(
            f"{args.out}: {len(profile['properties'])} properties, "
            f"{len(profile['commands'])} command groups"
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ImportError,
        RuntimeError,
        StopIteration,
    ) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
