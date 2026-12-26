"""Offline inventory of unpacked appliance plugins. Run as python -m scripts.analyze_plugins."""

import argparse
import ast
import hashlib
import json
import re
from pathlib import Path

from custom_components.holabrain.registry import CategorySpec, get_category, referenced_keys

from .plugin_fields import inspect_bundle

_COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "holabrain"
_BUNDLE = "index.android.bundle"
_FOLDER = re.compile(r"(0x[0-9a-fA-F]{2})(?:_[a-zA-Z0-9]{1,16})?")
_GROUPS = ("status", "command", "config")


def _category(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{2}", value):
        raise ValueError("Expected a device type such as 0xE1")
    return "0x" + value[2:].upper()


def _references(spec: CategorySpec, names: set[str]) -> dict[str, list[str]]:
    """Provide leads outside the registry without treating a string match as support."""
    stem = spec.primary_platform or spec.category
    refs: dict[str, list[str]] = {}
    for folder in (_COMPONENT, _COMPONENT / "aiodollin"):
        for path in sorted(folder.glob(f"{stem}*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and node.value in names:
                    refs.setdefault(node.value, []).append(
                        f"{path.relative_to(_COMPONENT)}:{node.lineno}"
                    )
    return {key: sorted(set(locations)) for key, locations in refs.items()}


def _plugin(path: Path, override: str | None) -> tuple[str, dict]:
    manifest = path / "app.json"
    app = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    if not isinstance(app, dict):
        raise ValueError("Expected app.json to contain an object")
    declared = _category(app["type"]) if "type" in app else None
    match = _FOLDER.fullmatch(path.name)
    folder = _category(match[1]) if match else None
    category = override or folder or declared
    if not category:
        raise ValueError("Missing category, use --category 0xNN")
    identity = category + (path.name[4:] if match else "")
    if not (path / _BUNDLE).is_file():
        return identity, {"runtime": "weex", "category": category}
    conflict = any(value and value != category for value in (declared, folder))
    version = str(app.get("version", ""))
    source = (path / _BUNDLE).read_bytes()
    report = inspect_bundle(source)
    fields = report["fields"]
    spec = None if conflict and not override else get_category(category)
    unmapped = None
    refs = {}
    if spec:
        known = referenced_keys(spec)
        unmapped = {kind: sorted(fields[kind].keys() - known) for kind in ("status", "command")}
        refs = _references(
            spec, set(unmapped["status"] + unmapped["command"]) | fields["config"].keys()
        )
    return identity, {
        "category": category,
        "declared": declared,
        "runtime": "javascript",
        "version": version if re.fullmatch(r"\d+(?:\.\d+){1,3}", version) else None,
        "sha256": hashlib.sha256(source).hexdigest(),
        "warning": f"folder={folder}, app.json={declared}, selected={category}"
        if conflict
        else None,
        "unmapped": unmapped,
        "references": refs,
        **report,
    }


def _is_plugin(path: Path) -> bool:
    return (path / _BUNDLE).is_file() or any(path.glob("T*/weex.js"))


def _observed(report: dict, diagnostics: dict) -> list[str]:
    """Restrict the result to plugin field names shared by a single HA device's status."""
    if not isinstance(diagnostics, dict) or not isinstance(diagnostics.get("data", {}), dict):
        raise ValueError("Invalid diagnostics")
    data = diagnostics.get("data", diagnostics)
    devices = data.get("devices", {"device": data})
    if not isinstance(devices, dict):
        raise ValueError("Invalid diagnostics device list")
    matches = [
        device
        for device in devices.values()
        if isinstance(device, dict) and device.get("device_type") == report["category"]
    ]
    if len(matches) != 1 or not isinstance(matches[0].get("status"), dict):
        raise ValueError("Expected one matching device with cached status in HA diagnostics")
    fields = report["fields"]
    names = fields["status"].keys() | fields["command"].keys()
    return sorted(names.intersection(matches[0]["status"]))


def analyze(root: Path, category: str | None = None, diagnostics: dict | None = None) -> dict:
    """Scan one package or the immediate category folders of a local collection."""
    if category:
        category = _category(category)
    if _is_plugin(root):
        targets = [root]
    elif category or diagnostics is not None:
        raise ValueError("--category and --diagnostics require a single package folder")
    else:
        targets = [
            item
            for item in sorted(root.iterdir())
            if _FOLDER.fullmatch(item.name) and _is_plugin(item)
        ]
    if not targets:
        raise ValueError("No unpacked plugins found")
    plugins = {}
    for target in targets:
        try:
            identity, row = _plugin(target, category)
        except ValueError as exc:
            raise ValueError(f"{target.name}: {exc}") from exc
        if identity in plugins:
            raise ValueError(f"Duplicate package identity: {identity}")
        if diagnostics is not None:
            if "fields" not in row or (row["warning"] and not category):
                raise ValueError("Expected JavaScript and an unambiguous or explicit category")
            row["observed"] = _observed(row, diagnostics)
        plugins[identity] = row
    return {"schema": 1, "plugins": plugins}


def _inventory(data: dict) -> dict[str, set[str] | None]:
    try:
        if data["schema"] != 1 or not data["plugins"]:
            raise ValueError("Unsupported or empty report")
        result = {}
        for name, row in data["plugins"].items():
            if row["runtime"] == "weex":
                result[name] = None
                continue
            if row["runtime"] != "javascript":
                raise ValueError("Unknown runtime")
            if not all(isinstance(row["fields"][kind], dict) for kind in _GROUPS):
                raise ValueError("Invalid field inventory")
            result[name] = {f"{kind}.{key}" for kind in _GROUPS for key in row["fields"][kind]}
        return result
    except (AttributeError, TypeError, KeyError) as exc:
        raise ValueError("Invalid comparison report") from exc


def changes(previous: dict, current: dict) -> list[str]:
    """Diff field names by role, independently of module IDs, line numbers and HA mappings."""
    old, new = _inventory(previous), _inventory(current)
    diff = []
    for name in sorted(old.keys() | new.keys()):
        if name not in old or name not in new:
            diff.append(f"{name} {'+' if name in new else '-'} package")
        elif old[name] is None or new[name] is None:
            if old[name] != new[name]:
                diff.append(f"{name} ! runtime changed")
        else:
            diff.extend(f"{name} + {key}" for key in sorted(new[name] - old[name]))
            diff.extend(f"{name} - {key}" for key in sorted(old[name] - new[name]))
    return diff


def _summary(report: dict, details: bool) -> None:
    for name, row in report["plugins"].items():
        if row["runtime"] == "weex":
            print(f"{name}  Weex — разбор пропущен")
            continue
        fields = row["fields"]
        counts = "  ".join(f"{key}={len(fields[key])}" for key in _GROUPS)
        print(f"{name}  v{row['version'] or '?'}  {counts}  Lottie={len(row['animations'])}")
        if row["warning"]:
            print("  !", row["warning"])
        if "observed" in row:
            print("  Совпадения в статусе HA —", ", ".join(row["observed"]) or "нет")
        if row["unmapped"] is None:
            print("  Проверка реестра пропущена")
        for group, names in fields.items():
            if group == "config" or row["unmapped"] is None:
                title, keys = group, sorted(names)
            else:
                title, keys = f"{group} вне реестра", row["unmapped"][group]
            if keys:
                print(f"  {title} — {', '.join(keys)}")
            if details:
                for key, site in sorted(names.items()):
                    hint = ", ".join(row["references"].get(key, []))
                    location = f"{_BUNDLE}:{site['line']}:{site['column']}"
                    print(
                        f"    {group}.{key}  {location}  module={site['module']}  {hint}".rstrip()
                    )
        if row["unresolved_calls"]:
            print(f"  Вызовы sendDeviceCommands без найденных полей — {row['unresolved_calls']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Unpacked plugin directory or collection")
    parser.add_argument("--category", help="Explicit type for one package with incorrect metadata")
    parser.add_argument("--diagnostics", type=Path, help="Local HA diagnostics for one plugin")
    parser.add_argument("--json", type=Path, help="Save a new JSON report")
    parser.add_argument("--compare", type=Path, help="Compare field names with a previous report")
    parser.add_argument(
        "--details", action="store_true", help="Show first use and Python references"
    )
    args = parser.parse_args(argv)
    try:
        diagnostics = None
        if args.diagnostics:
            diagnostics = json.loads(args.diagnostics.read_text(encoding="utf-8"))
            if not isinstance(diagnostics, dict):
                raise ValueError("Invalid HA diagnostics")
        report = analyze(args.path, args.category, diagnostics)
        if args.compare:
            previous = json.loads(args.compare.read_text(encoding="utf-8"))
            diff = changes(previous, report)
            print("\n".join(diff) or "Изменений в списке полей и пакетов нет")
        _summary(report, args.details)
        if args.json:
            with args.json.open("x", encoding="utf-8") as output:
                json.dump(report, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
