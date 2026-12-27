"""One invocation from account discovery to a validated, local review."""

import json

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.model import Profile, device_id, read_json, write_json

from custom_components.holabrain.generated import GeneratedProfiles


def test_catalog_onboarding_from_diagnostics(tmp_path):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    p = Profile(device_id("0xE1"))
    p.note("notObserved", "graph", "fixture")
    p.note("temp", "codec", "fixture", codec=True)
    write_json(catalog / "profile.json", p.data)
    diag = tmp_path / "diag.json"
    write_json(
        diag,
        {
            "devices": {
                f"unit-{n}": {
                    "device_type": kind,
                    "model": f"LAB0000{n}",
                    "thing_protocol": 1,
                    "status": {"extra": "2", "mail": "secret-contact@example.invalid"},
                }
                for n, kind in enumerate(("0xE1", "0xAC", "0xDB", "0xB1", "0xE2"))
            }
        },
    )
    dest = tmp_path / "review"
    assert (
        main(["lab", "--catalog", str(catalog), "--diagnostics", str(diag), "--out", str(dest)])
        == 0
    )
    assert len(GeneratedProfiles.load(str(dest / "holabrain_profiles")).profiles) == 5
    assert (dest / "lab.html").is_file()
    reports = [read_json(f) for f in (dest / "laboratory").glob("*.json")]
    assert len(reports) == 5
    e1 = next(r for r in reports if r["device"]["type"] == "0xE1")
    assert e1["source"] == "type"
    assert e1["fields"]["notObserved"]["decision"] == "unobserved"
    assert e1["fields"]["lua.temp"]["decision"] == "codec"
    assert e1["advice"]["mode"] == "offline"
    assert "secret-contact" not in json.dumps(reports)
    assert "unit-0" not in (dest / "lab.html").read_text()


def test_history_and_comparison_stay_advisory(tmp_path):
    spec = Profile(device_id("0xE1", "TEST0001", protocol=1))
    spec.data["behavior"]["states"] = {
        "job.ready": {"label": "idle"},
        "job.busy": {"label": "running"},
    }
    spec.data["behavior"]["transitions"] = [
        {
            "source": "job.ready",
            "event": "start",
            "target": "job.busy",
            "guard": "secret text",
            "kind": "local",
        }
    ]
    other = Profile(device_id("0xE1", "TEST0002", protocol=1))
    other.note("other", "cloud", "model")
    write_json(tmp_path / "model", spec.data)
    write_json(tmp_path / "other", other.data)
    raw = {
        "device": spec.data["device"],
        "series": {
            "wash_stage": [
                [f"2026-01-01T10:0{i}:00Z", s]
                for i, s in enumerate(("idle", "main_wash", "drying", "finished"))
            ]
        },
    }
    write_json(tmp_path / "history", raw)
    dest = tmp_path / "out"
    args = [
        "lab",
        str(tmp_path / "model"),
        "--compare",
        str(tmp_path / "other"),
        "--history",
        str(tmp_path / "history"),
        "--out",
        str(dest),
    ]
    assert main(args) == 0
    report = read_json(next((dest / "laboratory").glob("*.json")))
    assert report["comparisons"][0]["kind"] == "family"
    assert "other" not in report["fields"]
    assert report["history"]["graph"]["edges"]
    assert report["graph"]["edges"] == [
        {"source": "job.ready", "event": "start", "target": "job.busy", "guarded": True}
    ]
    assert "secret text" not in json.dumps(report)
    assert report["actions"]["totals"]["controls"] == 0
    assert not list((dest / "holabrain_profiles").iterdir())
    raw["device"] = other.data["device"]
    write_json(tmp_path / "mismatch", raw)
    args[-3], args[-1] = str(tmp_path / "mismatch"), str(tmp_path / "bad")
    with pytest.raises(SystemExit):
        main(args)
    assert not (tmp_path / "bad").exists()
