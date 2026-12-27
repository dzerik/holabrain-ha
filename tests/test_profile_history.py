"""Exercise the offline history report using only synthetic device recordings."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.device_profiles.history import analyze_history

_DEVICE = {"type": "0xE1", "model": "TEST0001", "protocol": 1, "subtype": None}


def _points(*items: tuple[int, object]) -> list:
    return [[f"2026-01-01T10:{minute:02d}:00Z", value] for minute, value in items]


def _report(**series: list) -> dict:
    return analyze_history({"device": _DEVICE, "series": series})


def test_cycles_merge_unsorted_series_at_equal_instants() -> None:
    report = _report(
        wash_stage=_points((5, "rinse"), (1, "wash"), (8, "finished"), (0, "idle")),
        temperature=_points((1, "30.5"), (3, 39.5), (5, 28), (8, 24)),
        program=[["2026-01-01T13:01:00+03:00", "eco"]],
    )
    assert report["device"] == _DEVICE
    assert report["phase_field"] == "wash_stage"
    assert report["cycles"] == [
        {
            "program": "eco",
            "duration_s": 420,
            "complete": True,
            "phases": [
                {
                    "phase": "wash",
                    "duration_s": 240,
                    "temperature": {"min": 30.5, "max": 39.5, "mean": 35, "count": 2},
                },
                {
                    "phase": "rinse",
                    "duration_s": 180,
                    "temperature": {"min": 28, "max": 28, "mean": 28, "count": 1},
                },
            ],
        }
    ]


def test_program_statistics_exclude_gaps_and_keep_repeated_phases() -> None:
    report = _report(
        washing_phase=_points(
            (0, "idle"),
            (1, "wash"),
            (3, "spin"),
            (4, "wash"),
            (5, "idle"),
            (6, "wash"),
            (8, "idle"),
            (9, "wash"),
            (10, "unavailable"),
            (15, "spin"),
            (30, "idle"),
            (32, "wash"),
        ),
        program=_points((0, "cotton"), (8, "quick")),
        working_temperature=_points((1, 21), (2, 30), (4, 33), (6, 40), (15, 99)),
    )
    assert [c["complete"] for c in report["cycles"]] == [True, True, False, False, False]
    assert [c["program"] for c in report["cycles"][:2]] == ["cotton", "cotton"]
    assert report["programs"] == [
        {
            "program": "cotton",
            "count": 2,
            "duration_s": {"min": 120, "max": 240, "mean": 180, "count": 2},
            "phases": [
                {
                    "phase": "wash",
                    "duration_s": {"min": 60, "max": 120, "mean": 100, "count": 3},
                    "temperature": {"min": 21, "max": 40, "mean": 31, "count": 4},
                },
                {
                    "phase": "spin",
                    "duration_s": {"min": 60, "max": 60, "mean": 60, "count": 1},
                    "temperature": None,
                },
            ],
        }
    ]
    assert report["warnings"]


def test_simultaneous_states_timers_faults_and_sparse_field_statistics() -> None:
    report = _report(
        phase=_points((0, "idle"), (2, "cooking"), (6, "finished")),
        machine_status=_points((1, "running"), (3, "pause"), (4, "running")),
        door_open=_points((0, False), (3, True), (4, False)),
        remaining_time=_points((2, "4"), (3, 3), (6, 0)),
        fault=_points((2, "none"), (4, "e1"), (5, "none")),
        someField=_points((2, 1), (3, 1), (6, 2)),
        otherField=_points((1, 0), (3, 0)),
    )
    assert report["fields"]["someField"] == {
        "samples": 3,
        "changes": 1,
        "distinct": 2,
        "dynamic": True,
        "by_phase": {"cooking": 2, "finished": 1},
    }
    assert not report["fields"]["otherField"]["dynamic"]
    graph = report["graph"]
    assert graph["nodes"] == ["idle", "cooking", "finished"]
    assert graph["edges"] == [
        {"from": "idle", "to": "cooking", "count": 1},
        {"from": "cooking", "to": "finished", "count": 1},
    ]
    assert graph["parallel"] == ["door_open", "machine_status"]
    assert graph["timers"] == ["remaining_time"]
    assert graph["errors"] == ["fault"]
    assert graph["tracks"]["fault"]["edges"][0] == {"from": "none", "to": "e1", "count": 1}
    assert [frame["at_s"] for frame in report["episode"]] == [0, 60, 120, 180, 240]
    assert report["episode"][1]["state"] == {
        "phase": "cooking",
        "machine_status": "pause",
        "fault": "none",
        "door_open": True,
        "remaining_time": 3,
    }
    assert report["episode"][-1]["state"]["phase"] == "finished"


def test_minimal_report_drops_identifiers_and_unknown_literals() -> None:
    report = analyze_history(
        {
            "device": {**_DEVICE, "serial": "SENSITIVE"},
            "series": {
                "stage": _points((0, "idle"), (1, "SECRET"), (2, "SECRET"), (3, "off")),
                "program": _points((0, "alpha@example.invalid")),
                "door": _points((2, "CONFIDENTIAL")),
                "fault": _points((1, "url.example")),
                "unknownField": _points((1, "PRIVATE_VALUE")),
                "accessToken": _points((1, "token-value")),
                "device_id": _points((1, 123456789)),
                "temperature": _points((1, "nan"), (2, "unavailable")),
                "machine": _points((1, None)),
            },
        }
    )
    text = json.dumps(report, allow_nan=False)
    for private in (
        "SENSITIVE",
        "SECRET",
        "example",
        "CONFIDENTIAL",
        "PRIVATE_VALUE",
        "accessToken",
        "token-value",
        "device_id",
        "123456789",
        "2026-01",
    ):
        assert private not in text
    assert report["fields"]["unknownField"]["samples"] == 1
    assert report["cycles"][0]["phases"][0]["temperature"] is None
    assert report["episode"][0]["state"]["stage"] == "phase_1"


def test_no_stale_phases_or_transitions_across_power_loss_and_history_gaps() -> None:
    report = _report(
        phase=[
            *_points((0, "idle"), (1, "wash"), (7, "rinse"), (11, "drying")),
            ["2026-01-03T10:01:00Z", "spin"],
            ["2026-01-03T10:02:00Z", "idle"],
        ],
        power=_points((0, "off"), (1, "on"), (3, "off"), (5, "on")),
        program=_points((1, "eco"), (3, "quick"), (9, "wool")),
    )
    assert [(c["program"], c["duration_s"], c["complete"]) for c in report["cycles"]] == [
        ("eco", 120, True),
        ("quick", 120, False),
        ("wool", 120, False),
        (None, 60, False),
    ]
    assert not any(edge["to"] == "spin" for edge in report["graph"]["edges"])
    assert report["episode"][-1]["state"]["power"] == "off"
    assert report["episode"][-1]["state"]["phase"] == "off"


@pytest.mark.parametrize(
    "series",
    [
        {},
        [],
        {"phase": []},
        {"phase": [None]},
        {"phase": [["wrong", 1]]},
        {"phase": [["2026-01-01T10:00", "idle"]]},
        {"phase": _points((1, {}))},
        {"phase": _points((1, "wash"), (1, "rinse"))},
        {"phase": _points((1, "idle")) * 200_001},
    ],
)
def test_bad_input_raises_value_error(series: object) -> None:
    with pytest.raises(ValueError):
        analyze_history({"device": _DEVICE, "series": series})


def test_replay_is_bounded_and_preserves_phase_boundaries() -> None:
    report = _report(
        state=_points((0, "idle"), (1, "preheating"), (3, "cooking"), (21, "cook_complete")),
        temperature=[
            [f"2026-01-01T10:{i // 60:02d}:{i % 60:02d}Z", i % 200] for i in range(60, 1260)
        ],
    )
    frames = report["episode"]
    assert frames[0]["at_s"] == 0
    assert frames[-1]["at_s"] == 1200
    assert any(frame["at_s"] == 120 and frame["state"]["state"] == "cooking" for frame in frames)
    assert len(frames) <= 512
    assert "episode_sampled" in report["warnings"]


def test_standalone_cli_refuses_to_overwrite_a_report(tmp_path: Path) -> None:
    data = {"device": _DEVICE, "series": {"power": _points((0, 0), (1, 1), (2, 0))}}
    path = tmp_path / "input.json"
    out = tmp_path / "report.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    cmd = [sys.executable, "-m", "scripts.device_profiles.history", str(path), "--out", str(out)]
    subprocess.run(cmd, check=True)
    assert json.loads(out.read_text(encoding="utf-8"))["cycles"][0]["duration_s"] == 60
    assert subprocess.run(cmd, check=False, capture_output=True).returncode != 0


def test_machine_status_overrides_stale_stage_and_selects_complete_episode() -> None:
    report = _report(
        wash_stage=_points((1, "wash"), (4, "rinse"), (11, "drying")),
        machine_status=_points(
            (0, "standby"),
            (1, "running"),
            (2, "pause"),
            (3, "running"),
            (6, "finished"),
            (10, "running"),
        ),
    )
    assert report["cycles"][0]["duration_s"] == 300
    assert report["episode"][-1]["state"]["wash_stage"] == "finished"
    assert report["episode_cycle"] == 0
    assert report["fields"]["machine_status"]["by_phase"] == {
        "standby": 1,
        "wash": 3,
        "finished": 2,
    }


@pytest.mark.parametrize(
    ("delay", "changed", "expected"),
    [
        ("01.540", {}, "eco"),
        ("02", {}, "eco"),
        ("02.001", {}, None),
        ("01.540", {"program": "unknown"}, None),
        ("01.540", {"program": "intensive"}, "intensive"),
        ("01.540", {"power": "off"}, None),
        ("01.540", {"power": "unavailable"}, None),
    ],
)
def test_independent_program_during_a_brief_idle_phase_gap(delay, changed, expected) -> None:
    start = "2026-01-01T10:00:"
    series = {
        "program": [[start + "00Z", "eco"]],
        "power": [[start + "00Z", "on"]],
        "wash_stage": [
            [start + "00Z", "idle"],
            [start + "01Z", "unknown"],
            [start + delay + "Z", "main_wash"],
            [start + "30Z", "finished"],
        ],
    }
    for key, value in changed.items():
        series[key].append([start + "01.2Z", value])
    if "power" in changed:
        series["power"].append([start + "01.4Z", "on"])
    result = _report(**series)
    assert len(result["cycles"]) == 1
    assert result["cycles"][0]["program"] == expected
    assert result["episode"][0]["state"].get("program") == expected
    if expected == "eco":
        assert result["fields"]["program"]["samples"] == 1
    if expected:
        assert result["cycles"][0]["complete"]
        assert result["programs"][0]["program"] == expected


def test_ha_report_skew_does_not_create_a_phantom_cycle() -> None:
    report = _report(
        wash_stage=[
            ["2026-01-01T10:00:00Z", "idle"],
            ["2026-01-01T10:00:01Z", "unknown"],
            ["2026-01-01T10:00:01.5Z", "pre_wash"],
            ["2026-01-01T10:10:01.5Z", "finished"],
        ],
        program=[
            ["2026-01-01T10:00:01.0003Z", "eco"],
            ["2026-01-01T10:00:01.50033Z", "intensive"],
        ],
    )
    assert len(report["cycles"]) == 1
    assert report["cycles"][0]["complete"]
    assert report["programs"][0]["program"] == "intensive"
    assert report["programs"][0]["duration_s"]["mean"] == 600
    assert report["episode"][0]["state"]["program"] == "intensive"


def test_stationary_samples_and_inferred_stops_do_not_create_reports() -> None:
    report = _report(
        phase=_points((0, "idle"), (1, "wash")),
        power=_points((1, "on"), (11, "off")),
        door=[[f"2026-01-01T10:{i // 60:02d}:{i % 60:02d}Z", "closed"] for i in range(60, 660)],
    )
    assert report["fields"]["phase"]["samples"] == 2
    assert report["fields"]["door"]["samples"] == 600
    assert [f["at_s"] for f in report["episode"]] == [0, 600]
