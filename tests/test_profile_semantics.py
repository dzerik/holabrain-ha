"""Synthetic status and command evidence shared across unrelated appliance families."""

from scripts.device_profiles.model import Profile, device_id, validate
from scripts.device_profiles.semantics import resolve

DEVICE = device_id("0xF9", "FAKE0001", "2", 1)


def exchange(key, before, after, **rest):
    return {
        "source": "sse",
        "accepted": True,
        "instruction": {key: after},
        "before": {key: before, "ready": "1"},
        "after": {key: after},
        **rest,
    }


def test_controls_require_every_code_and_exact_changed_status():
    trace = {
        "device": DEVICE,
        "definitions": {
            "fan": {"type": "enum", "options": {"1": "Low", "2": "High"}, "when": {"ready": "1"}}
        },
        "exchanges": [exchange("fan", "1", "2"), exchange("fan", "2", "1", accepted=False)],
    }
    for fail in (True, False):
        p = Profile(DEVICE)
        trace["exchanges"][1]["accepted"] = not fail
        resolve(p, [], trace)
        validate(p.data)
        fan = p.data["properties"]["fan"]
        assert fan["platform"] == ("sensor" if fail else "select")
        assert fan["verification"] == ("observed" if fail else "confirmed")


def test_unknown_or_composite_writes_never_promote():
    p = Profile(DEVICE)
    resolve(
        p,
        [],
        {
            "device": DEVICE,
            "definitions": {"lock": {"type": "boolean", "on": "1", "off": "0"}},
            "exchanges": [
                exchange("lock", "1", "1"),
                exchange("lock", "1", "0", instruction={"lock": "0", "power": "1"}),
            ],
        },
    )
    assert p.data["properties"]["lock"]["platform"] == "binary_sensor"


def test_conflict_and_no_personal_snapshot_data():
    p = Profile(DEVICE)
    trace = {
        "device": DEVICE,
        "definitions": {"depth": {"type": "number", "range": {"min": 0, "max": 5, "step": 1}}},
    }
    resolve(p, [{"depth": 6, "apiToken": "private", "mode": "private"}], trace)
    validate(p.data)
    assert "private" not in str(p.data)
    assert p.data["properties"]["depth"]["platform"] is None
    assert p.data["properties"]["depth"]["conflicts"]
