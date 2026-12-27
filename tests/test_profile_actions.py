"""Exercise command reconstruction through the offline action analysis API."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from scripts.device_profiles.actions import analyze_actions
from scripts.device_profiles.model import Profile, read_json
from scripts.device_profiles.semantics import resolve


def _profile() -> dict:
    trace = read_json(Path("docs/examples/profile-trace.json"))
    profile = Profile(trace["device"])
    resolve(profile, [], trace)
    return profile.data


def test_only_verified_direct_commands_are_exported():
    report = analyze_actions(_profile())
    assert set(report["manifest"]["entities"]) == {"power", "level", "mode"}
    switch = report["manifest"]["entities"]["power"]
    assert switch["verified_codes"] == ["0", "1"]
    assert switch["when"] == {"ready": "1"}
    action = next(a for a in report["actions"] if a["fields"] == ["power"])
    assert action["mode"] == "verified"
    assert action["dependencies"] == ["ready"]
    assert action["constraints"]["power"]["codes"] == ["0", "1"]
    assert report["totals"]["controls"] == 3


def test_conflicting_model_and_composite_traces_never_export_controls():
    profile = _profile()
    profile["warnings"].append("diagnostic conflicts with model")
    report = analyze_actions(profile)
    assert not report["manifest"]["entities"]
    assert all(a["mode"] == "simulation" for a in report["actions"])
    profile["warnings"].clear()
    profile["commands"][0]["fields"].append("mode")
    report = analyze_actions(profile)
    assert "power" not in report["manifest"]["entities"]
    assert report["actions"][0]["unresolved"]


def _graph() -> dict:
    p = Profile({"type": "0xFA"})
    p.note("start", "graph", "local", access="write")
    p.note("level", "graph", "local", access="write")["inference"] = {
        "definition": {"range": {"min": 1, "max": 7, "step": 2}, "type": "integer"},
        "command": {"values": [1, 5]},
    }
    p.data["behavior"]["states"] = {"idle": {}, "running": {}}
    p.data["behavior"]["transitions"].append(
        {
            "event": "start",
            "source": "idle",
            "target": "running",
            "kind": "local",
            "checks": [{"field": "ready", "op": "is", "value": True, "bypass": False}],
            "guard": "!loading",
            "command": {"start": "1", "level": "?"},
            "order": ["send", "write"],
            "writes": [{"state": "running"}],
        }
    )
    return p.data


def test_rebuild_graph_requirements_without_authorizing_writes():
    report = analyze_actions(_graph())
    assert report["manifest"]["entities"] == {}
    (action,) = report["actions"]
    assert action["mode"] == "simulation" and action["kind"] == "composite"
    assert action["fixed"] == {"start": "1"}
    assert action["parameters"] == ["level"]
    assert action["dependencies"] == ["loading", "ready"]
    assert action["source"] == "idle" and action["target"] == "running"
    assert action["constraints"]["level"]["range"]["step"] == 2
    assert action["constraints"]["level"]["examples"] == [1, 5]


_NODE = pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required for replay")


@_NODE
def test_scenario_replay_checks_payload_state_and_range_with_step():
    step = {"id": "edge-0", "parameters": {"level": 3}, "expect": {"start": "1", "level": 3}}
    base = {
        "state": "idle",
        "facts": {"ready": True, "loading": False},
        "steps": [step],
        "final": "running",
    }
    scenarios = [
        base,
        dict(base, steps=[dict(step, parameters={"level": 4})]),
        dict(base, steps=[dict(step, expect={"start": "1"})]),
        dict(base, final="idle"),
        dict(base, facts={"ready": True}),
        dict(base, steps=[{"id": "edge-0"}]),
        dict(base, steps=[{"id": "edge-99"}]),
        dict(base, steps=[dict(step, parameters={"level": 3, "start": "0"})]),
    ]
    report = analyze_actions(_graph(), scenarios=scenarios)
    assert report["totals"]["passed"] == 1
    passed, off_step, wrong_command, wrong_state, *invalid = report["scenarios"]
    assert passed["ok"] and passed["final"] == "running"
    assert off_step["final"] == "idle" and off_step["steps"][0]["issues"]
    assert wrong_command["steps"][0]["issues"] == ["command mismatch"]
    assert wrong_state["issues"] == ["final state mismatch"]
    assert not any(case["ok"] for case in invalid)
    assert report["manifest"]["entities"] == {}


def test_summary_emits_only_counts_generated_ids_and_known_modes():
    from scripts.device_profiles.actions import action_summary

    report = analyze_actions(_graph())
    report["totals"]["name"] = "private"
    report["actions"][0]["event"] = "private"
    summary = action_summary(report)
    assert "private" not in str(summary)
    assert "level" not in str(summary)
    assert "device" not in summary
    assert summary["totals"]["composite"] == 1
    assert summary["actions"] == [
        dict(
            id="edge-0",
            mode="simulation",
            kind="composite",
            fields=2,
            parameters=1,
            dependencies=2,
            unresolved=0,
        )
    ]


@_NODE
def test_cli_validates_recorded_direct_code_and_exports_manifest(tmp_path: Path):
    from scripts.device_profiles.actions import main
    from scripts.device_profiles.model import write_json

    profile, case, out = (tmp_path / f"{stem}.json" for stem in ("profile", "case", "manifest"))
    write_json(profile, _profile())
    write_json(
        case,
        {
            "facts": {"ready": "1"},
            "steps": [{"id": "trace-0", "parameters": {"power": "0"}, "expect": {"power": "0"}}],
        },
    )
    argv = [str(profile), "--scenario", str(case), "--out", str(out), "--manifest"]
    assert main(argv) == 0
    assert read_json(out)["entities"]["power"]["platform"] == "switch"
    assert main(argv) == 2


def test_codec_dependencies_remain_separate_from_local_fields():
    profile = Profile({"type": "0xFA"})
    for key in ["power", "mode"]:
        profile.note(key, "lua_probe", "codec", access="write", codec=True)
    profile.command("experiment", ["lua.power"], "lua_probe", "codec", ["lua.mode"])
    report = analyze_actions(profile.data)
    (group,) = report["actions"]
    assert group["dependencies"] == ["lua.mode"]
    assert group["parameters"] == ["lua.mode", "lua.power"]
    assert group["mode"] == "simulation"
