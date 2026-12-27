"""Generated profiles never need to import the hand-written HA registry."""

import pytest
from scripts.device_profiles.model import Profile, device_id, read_json, validate, write_json


def test_evidence_round_trip(tmp_path):
    p = Profile(device_id("0xc3", "TEST0001"))
    p.note("power", "js", "1:3")
    p.note("power", "js", "1:3")
    p.note("power", "lua", "2:4", codec=True, access="write")
    assert p.note("accessToken", "status", "hidden") is None
    assert len(p.data["properties"]["power"]["sources"]) == 1
    assert p.data["properties"]["lua.power"]["access"] == ["write"]
    path = tmp_path / "profile.json"
    write_json(path, p.data)
    validate(read_json(path))
    with pytest.raises(FileExistsError):
        write_json(path, p.data)
    p.data["properties"]["power"]["platform"] = "switch"
    with pytest.raises(ValueError):
        validate(p.data)


def test_identity_and_duplicate_keys(tmp_path):
    with pytest.raises(ValueError):
        device_id("0xC3", "*")
    file = tmp_path / "bad.json"
    file.write_text('{"schema":1,"schema":2}')
    with pytest.raises(ValueError):
        read_json(file)
