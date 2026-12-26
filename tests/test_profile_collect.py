"""Independence and scope of offline evidence."""

import hashlib

import pytest
from scripts.device_profiles.collect import add_cloud, add_plugins, add_probe, snapshots
from scripts.device_profiles.model import Profile, device_id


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
