"""Independent command groups preserve guards and dynamic arguments."""

from scripts.device_profiles.__main__ import main
from scripts.device_profiles.audit import audit
from scripts.device_profiles.model import read_json
from scripts.device_profiles.recipes import recipes


def test_derived_reference_does_not_inflate_wire_coverage(tmp_path):
    js = tmp_path / "index.android.bundle"
    js.write_text("function f(o){return {remainTime:o.deviceStatus.hi*256 + +o.deviceStatus.lo}}")
    out = tmp_path / "result"
    main(["build", "--type", "0xDB", "--plugin", str(js), "--out", str(out)])
    data = read_json(out / "profile.json")
    report = audit(data, registry=True)["registry"]
    assert "remainTime" in report["missing_names"]
    assert "remainTime" in report["derived_only"]
    assert "remainTime" not in report["unexplained_names"]
    assert "remainTime" not in read_json(out / "ha.draft.json")["pending"]


def test_transition_parameters_and_constants_are_separate():
    profile = {
        "properties": {"zone": {}, "step": {}},
        "behavior": {
            "transitions": [
                {"event": "onClick", "command": {"zone": "?", "step": "3"}},
                {"event": "onClick", "command": {"zone": "1", "step": "2"}},
                {"event": "onClick", "command": {"apiKey": "test", "step": "2"}},
            ]
        },
        "commands": [],
    }
    first, second, third = recipes(profile)
    assert first["fixed"] == {"step": "3"}
    assert first["parameters"] == ["zone"]
    assert second["fixed"] == {"step": "2", "zone": "1"}
    assert third["unresolved"] and "apiKey" not in str(third)


def test_codec_group_deduplicated_and_screen_alternatives_preserved():
    base = {"source": "lua_probe", "evidence": "1"}
    command = {
        "source": "weex",
        "action": "luaControl",
        "fields": ["lua.a", "lua.b"],
        "unknown": [],
        "evidence": "2",
        "candidates": [
            {"key": "a", "value": "1", "condition": "device.x"},
            {"key": "a", "value": "2", "condition": "!device.x"},
            {"key": "b", "value": None},
        ],
    }
    profile = {
        "behavior": {"transitions": []},
        "commands": [
            dict(base, fields=["lua.a"], requires=["lua.b"]),
            dict(base, fields=["lua.b"], requires=["lua.a"]),
            command,
        ],
    }
    group, screen = recipes(profile)
    assert group["parameters"] == ["lua.a", "lua.b"]
    assert screen["fixed"] == {}
    assert screen["unresolved"] == ["conditional binding"]
    assert screen["alternatives"]["lua.a"][1]["value"] == "2"
    assert screen["parameters"] == ["lua.b"]
    assert (
        len(recipes({"behavior": {"transitions": []}, "commands": [dict(command, fields=[])]})) == 0
    )
