"""Post-generation checks must not influence the generator."""

import copy
import json
import subprocess
import sys

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.audit import audit
from scripts.device_profiles.collect import add_cloud
from scripts.device_profiles.model import Profile, device_id, read_json, write_json
from scripts.device_profiles.semantics import resolve


def _example():
    p = Profile(device_id("0xE1", "TEST0001"))
    p.note("power", "js", "module")
    p.note("doorstatus", "lua", "probe", codec=True)
    resolve(p, [])
    return p.data


def test_registry_is_optional_and_names_are_not_evidence():
    profile = _example()
    original = copy.deepcopy(profile)
    result = audit(profile, registry=True)
    compare = result["registry"]
    assert compare["matched_names"] == ["power"]
    assert "doorstatus" in compare["missing_names"]
    assert compare["eligible_entities"] == []
    assert compare["review_descriptors"]
    assert result["codec_fields"] == 1
    assert result["platforms"] == {}
    assert profile == original
    profile["device"]["type"] = "0xF9"
    assert audit(profile, registry=True)["registry"] is None


def test_compare_identity_and_regressions():
    new = _example()
    previous = Profile(new["device"])
    resolve(previous, [{"power": "0", "previous": "1"}])
    old = previous.data
    new["properties"]["power"].update(unit="W", options={"1": "single"}, when={"test": "3"})
    new["commands"].append({"action": "example", "fields": ["power"]})
    new["behavior"]["rules"].append({"when": "test"})
    diff = audit(new, old)["diff"]
    assert diff["added"] == ["lua.doorstatus"]
    assert diff["removed"] == ["previous"]
    assert diff["regressions"] == ["power"]
    assert {"unit", "options", "when", "type", "platform", "verification"} <= set(
        diff["changed"]["power"]
    )
    assert diff["sections_changed"] == ["commands"]
    assert diff["behavior_changed"] == ["rules"]
    assert not any(audit(new, new)["diff"].values())
    reordered = copy.deepcopy(new)
    reordered["commands"].append({"action": "other", "fields": ["power"]})
    new["commands"].insert(0, {"action": "other", "fields": ["power"]})
    assert not any(audit(new, reordered)["diff"].values())
    old["device"]["subtype"] = "4"
    with pytest.raises(ValueError, match="identity"):
        audit(new, old)


def test_cli_blind_build_and_audit(tmp_path):
    plugin = tmp_path / "index.android.bundle"
    plugin.write_text("const x=d.deviceStatus.power;")
    dest = tmp_path / "audit"
    program = """
import sys
from scripts.device_profiles.__main__ import main
main(['build', '--type', '0xE1', '--plugin', sys.argv[1], '--out', sys.argv[2]])
main(['check', sys.argv[2] + '/profile.json'])
assert 'homeassistant' not in sys.modules
assert 'custom_components.holabrain.registry' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", program, str(plugin), str(dest)], check=True)
    source = dest / "profile.json"
    assert (dest / "ha.draft.json").is_file()
    report = dest / "review.json"
    args = ["check", str(source), "--registry", "--against", str(source), "--out", str(report)]
    assert main(args) == 0
    data = read_json(report)
    assert not any(data["diff"].values())
    assert data["registry"]["matched_names"] == ["power"]
    with pytest.raises(SystemExit):
        main(args)
    assert data == read_json(report)


def test_reject_inconsistent_proof_and_strip_nested_identifiers(tmp_path):
    p = Profile(device_id("0xE1"))
    add_cloud(
        p,
        {
            "module": [{"modelValue": [{"ok": 1, "api_key": "omit"}]}],
            "sn8Config": {"moduleParams": {"mode": {"client_id": "omit"}}},
        },
    )
    assert "omit" not in json.dumps(p.data)
    assert p.data["capabilities"]["params"]["modelValue"] == [{"ok": 1}]
    profile = _example()
    profile["properties"]["power"]["verification"] = "confirmed"
    write_json(tmp_path / "invalid.json", profile)
    with pytest.raises(ValueError, match="evidence"):
        audit(read_json(tmp_path / "invalid.json"))
