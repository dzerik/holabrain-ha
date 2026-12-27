"""Independence and scope of offline evidence."""

import hashlib

import pytest
from scripts.device_profiles.collect import add_cloud, add_plugins, add_probe, snapshots
from scripts.device_profiles.model import Profile, device_id
from scripts.device_profiles.semantics import resolve


def test_ha_capability_cache_and_inconsistent_sources():
    p = Profile(device_id("0xF9", "TEST0001"))
    sample = {
        "device_type": "0xF9",
        "model": "TEST0001",
        "status": {"mode": "1"},
        "capabilities": {
            "features": ["modelValue"],
            "device_type": "0xF9",
            "params": {"modelValue": [{"auto": "1"}, {"cool": "2"}]},
        },
    }
    resolve(p, snapshots(p, sample))
    assert p.data["properties"]["mode"]["options"] == {"1": "auto", "2": "cool"}
    with pytest.raises(ValueError, match="Conflicting"):
        add_cloud(p, {"module": [{"modelValue": [{"other": "1"}]}]})
    with pytest.raises(ValueError, match="Mismatched"):
        add_cloud(p, {"device_type": "0xA1", "features": [], "params": {}})


def test_plugin_and_experiment(tmp_path):
    p = Profile(device_id("0xAB"))
    file = tmp_path / "index.android.bundle"
    file.write_text("const x=d.deviceStatus.power;")
    add_plugins(p, file, [], None)
    assert p.data["properties"]["power"]["access"] == ["read"]
    raw = {
        "engine": "javascript",
        "sha256": "wrong",
        "findings": [{"key": "power", "access": "write", "effect": True}],
    }
    with pytest.raises(ValueError):
        add_probe(p, raw)
    raw["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    add_probe(p, raw)
    assert p.data["properties"]["power"]["access"] == ["read", "write"]
    assert p.data["properties"]["power"]["platform"] is None


def test_scoped_snapshots_and_dictionary():
    p = Profile(device_id("0xAB", "TEST0001"))
    row = {
        "device_type": "0xAB",
        "model": "TEST0001",
        "status": {"mode": "off"},
        "raw": {"deviceSubType": 3},
        "thing_protocol": 1,
    }
    with pytest.raises(ValueError):
        snapshots(p, {"devices": {"first": row, "second": row}})
    assert snapshots(p, {"data": row}) == [{"mode": "off"}]
    assert p.data["device"]["subtype"] == "3"
    add_cloud(
        p, {"module": ["lock", {"gear": "5"}], "sn8Config": {"moduleParams": {"mode": ["a"]}}}
    )
    assert p.data["capabilities"]["features"] == ["gear", "lock"]
    assert "lock" not in p.data["properties"]
