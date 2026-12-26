"""Reconstruct local command templates without widening the verified HA write domain."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from .model import read_json, write_json
from .project import project
from .recipes import recipes
from .semantics import _accepts

# Only the project's data interpreter runs in Node. Profiles never become JS code.
_REPLAY = """
import {readFileSync} from "node:fs";
import {replay} from "./replay.mjs";
const {profile, scenarios} = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(scenarios.map(scenario => {
    try { return replay(profile, scenario); }
    catch { return null; }
})));
"""


def _eligible(profile: dict, candidates: dict) -> dict:
    """Apply the same exclusions as package generation before handing controls to HA."""
    device = profile["device"]
    if device["protocol"] is None or any("conflicts" in w for w in profile["warnings"]):
        return {}
    controls = {k: spec for k, spec in candidates.items() if spec.get("verified_codes")}
    if not controls:
        return {}

    from custom_components.holabrain.generic import HIDDEN_LIFETIME_COUNTERS, generic_status_keys
    from custom_components.holabrain.registry import get_category, referenced_keys

    category = get_category(device["type"])
    excluded = set(referenced_keys(category)) | HIDDEN_LIFETIME_COUNTERS if category else set()
    return {
        key: spec
        for key, spec in controls.items()
        if key not in excluded
        and generic_status_keys([key])
        and any(
            s["kind"] == "trace" and s["level"] == "confirmed" and s["access"] == "write"
            for s in profile["properties"][key]["sources"]
        )
    }


def _graph_requirements(action: dict, edge: dict, states: dict) -> None:
    """Expose the prerequisites used by plugin_fsm/simulator.mjs without evaluating JS."""
    checks = [c for c in edge.get("checks", []) if c.get("bypass") is not True]
    for guard in filter(None, (edge.get("guard") or "").split(" && ")):
        excluded = re.fullmatch(r"!\((\w+) === \w+\.(\w+)\)", guard)
        if guard == "!loading":
            checks.append({"field": "loading", "op": "is", "value": False})
        elif excluded:
            checks.append({"field": excluded[1], "op": "!==", "value": excluded[2]})
        else:
            action["unresolved"].append("unknown guard")
    if any(c.get("op") not in {"is", "!=="} or c.get("bypass", False) is None for c in checks):
        action["unresolved"].append("unknown condition")
    action.update(
        source=edge.get("source"),
        target=edge.get("target"),
        checks=checks,
        guard=edge.get("guard", ""),
        dependencies=sorted({c["field"] for c in checks}),
        order=edge.get("order", []),
    )
    if edge.get("kind") != "local" or any(action[k] not in states for k in ("source", "target")):
        action["unresolved"].append("unknown transition")


def _constraints(prop: dict) -> dict:
    # A comparison in a status reducer cannot establish a write range. Even
    # literals passed to the command handler describe only observed examples.
    hints = prop.get("inference", {})
    definition = hints.get("definition", {})
    result = {}
    if not definition.get("ambiguous"):
        if definition.get("range"):
            result["range"] = definition["range"]
        if definition.get("options"):
            result["codes"] = sorted(definition["options"])
    if examples := hints.get("command", {}).get("values"):
        result["examples"] = examples
    return result


def _check_step(action: dict, step: dict, row: dict) -> None:
    issues = row["issues"]
    if set(step.get("parameters", {})) - set(action["parameters"]):
        issues.append("unexpected parameter")
    for key, value in row["command"].items():
        rule = action["constraints"][key]
        if "range" in rule and not _accepts({"type": "number", "range": rule["range"]}, value):
            issues.append(f"{key}: outside range or step")
        if "codes" in rule and str(value) not in rule["codes"]:
            issues.append(f"{key}: unknown code")
    if "expect" in step and json.dumps(step["expect"], sort_keys=True) != json.dumps(
        row["command"], sort_keys=True
    ):
        issues.append("command mismatch")
    if "next" in step and step["next"] != row["next"]:
        issues.append("next state mismatch")


def _replay(profile: dict, actions: list[dict], scenarios: list[dict]) -> list[dict]:
    if not scenarios:
        return []
    machine = {"schema": 1, "behavior": profile["behavior"], "recipes": actions, "formulas": []}
    try:
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", _REPLAY],
            cwd=Path(__file__).parent,
            input=json.dumps({"profile": machine, "scenarios": scenarios}, allow_nan=False),
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Offline replay needs a working Node.js 22 installation") from exc
    lookup = {a["id"]: a for a in actions}
    results = []
    for case, replay in zip(scenarios, json.loads(proc.stdout), strict=True):
        if not replay or not replay["steps"]:
            results.append({"ok": False, "issues": ["invalid scenario"], "steps": []})
            continue
        result = {"initial": replay["initial"], "steps": [], "issues": []}
        current = replay["initial"]
        for i, row in enumerate(replay["steps"]):
            _check_step(lookup[row["id"]], case["steps"][i], row)
            result["steps"].append(row)
            if row["issues"]:
                row["next"] = None
                break
            if row["next"] is not None:
                current = row["next"]
        else:
            if "final" in case and case["final"] != current:
                result["issues"].append("final state mismatch")
        result["final"] = current
        result["ok"] = not result["issues"] and not result["steps"][-1]["issues"]
        results.append(result)
    return results


def analyze_actions(profile: dict, *, scenarios: list[dict] | None = None) -> dict:
    """Rebuild templates from profile evidence and isolate direct trace controls."""
    manifest = project(profile)
    candidates = _eligible(profile, manifest["entities"])
    manifest["pending"] = []
    manifest["entities"] = {}
    actions = []
    for template in recipes(profile):
        fields = template["fields"]
        action = {
            **template,
            "kind": "direct" if len(fields) == 1 else "composite",
            "dependencies": sorted(template.get("when", {})),
            "constraints": {k: _constraints(profile["properties"].get(k, {})) for k in fields},
            "mode": "simulation",
        }
        if "edge" in template:
            machine = profile["behavior"]
            _graph_requirements(action, machine["transitions"][template["edge"]], machine["states"])
        origin, index = template["id"].split("-")
        if origin == "group":
            action["dependencies"] = profile["commands"][int(index)]["requires"]
        if origin == "trace":
            record = profile["commands"][int(index)]
            if len(fields) != 1 or record["requires"] != action["dependencies"]:
                action["unresolved"].append("inconsistent trace")
            else:
                key = fields[0]
                action["constraints"][key] = {"codes": template["codes"]}
                if key in candidates:
                    manifest["entities"][key] = candidates[key]
                    action["mode"] = "verified"
        actions.append(action)
    if manifest["entities"]:
        from custom_components.holabrain.generated import _parse

        _parse(manifest)
    results = _replay(profile, actions, scenarios or [])
    direct = sum(a["kind"] == "direct" for a in actions)
    totals = {
        "actions": len(actions),
        "direct": direct,
        "composite": len(actions) - direct,
        "unresolved": sum(bool(a["unresolved"]) for a in actions),
        "controls": len(manifest["entities"]),
        "scenarios": len(results),
        "passed": sum(case["ok"] for case in results),
    }
    return {
        "schema": 1,
        "device": profile["device"],
        "totals": totals,
        "actions": actions,
        "scenarios": results,
        "manifest": manifest,
    }


def action_summary(report: dict) -> dict:
    """Expose counts and generated IDs only, without appliance details or scenario data."""
    keys = ("actions", "direct", "composite", "unresolved", "controls", "scenarios", "passed")
    return {
        "totals": {k: int(report["totals"][k]) for k in keys},
        "actions": [
            {
                "id": action["id"],
                "kind": action["kind"],
                "mode": action["mode"],
                "fields": len(action["fields"]),
                "parameters": len(action["parameters"]),
                "dependencies": len(action["dependencies"]),
                "unresolved": len(action["unresolved"]),
            }
            for action in report["actions"]
            if re.fullmatch(r"(?:edge|screen|trace|group)-[0-9]+", action["id"])
            and action["kind"] in {"direct", "composite"}
            and action["mode"] in {"verified", "simulation"}
        ],
    }


def main(argv: list[str] | None = None) -> int:
    """Emit the audit or only its verified controls, never installing either."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--scenario", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--manifest", action="store_true", help="Export verified controls only")
    args = parser.parse_args(argv)
    try:
        cases = [read_json(path) for path in args.scenario]
        report = analyze_actions(read_json(args.profile), scenarios=cases)
        failed = report["totals"]["passed"] != len(cases)
        if args.manifest:
            if failed or not report["manifest"]["entities"]:
                print("Export needs verified controls and passing scenarios", file=sys.stderr)
                return 1
            report = report["manifest"]
        if args.out:
            write_json(args.out, report)
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if failed else 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
        print("Invalid input, replay unavailable or output already exists", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
