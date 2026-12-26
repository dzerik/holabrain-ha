"""Inference must stay independent of the HA projection and of particular models."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.links import infer_links
from scripts.device_profiles.model import device_id, read_json, write_json


def test_pairs_do_not_enable_ha_or_leak_into_exports(tmp_path):
    source = tmp_path / "input.json"
    out = tmp_path / "result"
    trace = {
        "device": device_id("0xF9", "FAKE0001"),
        "pairs": [{"status": {"rpm": v}, "codec": {"speed": v}} for v in (891101, 891109, 891113)],
    }
    write_json(source, trace)
    main(["build", "--trace", str(source), "--out", str(out)])
    assert read_json(out / "profile.json")["links"][0]["confidence"] == "supported"
    assert read_json(out / "ha.json")["entities"] == {}
    assert all("891101" not in file.read_text() for file in out.iterdir())


def _links(profile: dict, pairs: list[dict] | None = None) -> dict:
    links = infer_links(profile, pairs)
    assert all(link["evidence"] for link in links)
    by_name = {(link["left"], link["right"]): link["confidence"] for link in links}
    assert len(by_name) == len(links)
    return by_name


def test_three_layers_without_promoting_a_property() -> None:
    profile = {
        "properties": {
            "autoDoorOpen": {"verification": "discovered", "platform": None},
            "lua.door_auto_open": {"access": ["write"]},
        },
        "capabilities": {
            "config_keys": ["autoOpenDoor"],
            "features": ["autoOpenDoor"],
            "params": {"sn8Config": {"autoOpenDoor": 0}},
        },
    }
    original = deepcopy(profile)
    assert _links(profile) == {
        ("autoDoorOpen", "lua.door_auto_open"): "candidate",
        ("autoDoorOpen", "cloud.autoOpenDoor"): "candidate",
        ("lua.door_auto_open", "cloud.autoOpenDoor"): "candidate",
    }
    assert profile == original


def test_qualification_abbreviations_and_module_context() -> None:
    sources = [{"kind": "javascript_probe", "evidence": "webpack module 123 @byte 80"}]
    profile = {
        "properties": {
            "zone1DHWMax": {"sources": sources},
            "lua.zone1_dhw_max": {"sources": sources},
            "lua.zone2_dhw_max": {},
            "lua.zone1_dhw_min": {},
            "temp": {},
            "lua.temperature": {},
            "speed": {},
            "lua.speedy": {},
        },
        "capabilities": {"params": {"spinRate": 2, "sn8Config": {"power": True}}},
    }
    profile["properties"].update({"spin_rate": {}, "lua.power": {}})
    assert _links(profile) == {
        ("zone1DHWMax", "lua.zone1_dhw_max"): "candidate",
        ("temp", "lua.temperature"): "candidate",
        ("spin_rate", "cloud.spinRate"): "candidate",
        ("lua.power", "cloud.power"): "candidate",
    }
    assert "webpack 123" in str(infer_links(profile))


def test_evidence_keeps_plugin_lookups_separate_from_cloud_or_lua() -> None:
    def probe(bundle: str) -> dict:
        return {"kind": "javascript_probe", "evidence": f"javascript · {bundle} · metro module 1"}

    profile = {
        "properties": {
            "x": {"sources": [probe("aaaa1111bbbb")]},
            "lua.x": {"sources": [probe("cccc2222dddd"), {"kind": "weex"}]},
        },
        "capabilities": {"config_keys": ["x"]},
    }
    links = infer_links(profile)
    evidence = str(links)
    assert "Weex" in evidence and "JS" in evidence
    assert "metro 1" not in evidence
    assert "Lua" not in evidence
    assert "облачного описания" not in evidence
    profile["capabilities"]["features"] = ["x"]
    profile["properties"]["lua.x"]["sources"].extend([{"kind": "lua"}, {"kind": "lua_probe"}])
    evidence = str(infer_links(profile))
    assert "Lua" in evidence and "облачного описания" in evidence


def test_ambiguous_names_can_be_separated_by_varying_measurements() -> None:
    profile = {"properties": {"door": {}, "lua.door_status": {}, "lua.door_state": {}}}
    assert set(_links(profile).values()) == {"ambiguous"}
    pairs = [
        {"status": {"door": v}, "codec": {"door_status": v, "door_state": 1 - v}} for v in (1, 0, 1)
    ]
    assert _links(profile, pairs) == {
        ("door", "lua.door_status"): "supported",
        ("door", "lua.door_state"): "conflict",
    }


def test_wire_codes_do_not_collapse_leading_zeroes_or_booleans() -> None:
    pairs = [{"status": {"x": "01", "y": True}, "codec": {"x": 1, "y": 1}}]
    assert _links({}, pairs) == {("x", "lua.x"): "conflict", ("y", "lua.y"): "conflict"}


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ({"type": "integer"}, {"type": "number"}, "candidate"),
        ({"type": "integer"}, {"type": "boolean"}, "conflict"),
        ({"unit": "s"}, {"unit": "h"}, "conflict"),
        ({"conflicts": ["unreliable"]}, {}, "conflict"),
        ({"options": {"1": "a"}}, {"options": {"3": "a"}}, "conflict"),
    ],
)
def test_declared_conflicts(left: dict, right: dict, expected: str) -> None:
    profile = {"properties": {"x": left, "lua.x": right}}
    assert _links(profile) == {("x", "lua.x"): expected}


def test_synchronous_observations_can_overrule_a_name() -> None:
    pairs = [{"status": {"door": str(v)}, "codec": {"door_state": v, "door": 1}} for v in (0, 0, 1)]
    assert _links({}, pairs) == {
        ("door", "lua.door_state"): "supported",
        ("door", "lua.door"): "conflict",
    }


def test_nonmatching_names_require_two_changes_and_no_mismatches() -> None:
    pairs = [
        {
            "status": {"sensor": str(v), "stuck": 0},
            "codec": {"setting": v, "noisy": v if index != 2 else 1},
            "cloud": {"knob": float(v)},
        }
        for index, v in enumerate([8, 8, 9, 8])
    ]
    assert _links({}, pairs[:3]) == {}
    assert _links({}, pairs) == {
        ("sensor", "lua.setting"): "supported",
        ("sensor", "cloud.knob"): "supported",
        ("lua.setting", "cloud.knob"): "supported",
    }


def test_partial_snapshots_must_not_be_zipped() -> None:
    pairs = [
        {"status": {"a": value}} if side == 0 else {"codec": {"b": value}}
        for value in (1, 2, 1)
        for side in (0, 1)
    ]
    assert _links({}, pairs) == {}
    assert _links({}, [{"status": {"x": 1}, "codec": {"x": 1}}] * 5) == {
        ("x", "lua.x"): "candidate"
    }


def test_shared_pattern_is_ambiguous_in_both_directions() -> None:
    pairs = [
        {"status": {"x": v, "y": v}, "codec": {"a": v, "b": v}, "cloud": {"x": 9}}
        for v in (1, 2, 3)
    ]
    assert _links({}, pairs) == {
        ("x", "lua.a"): "ambiguous",
        ("x", "lua.b"): "ambiguous",
        ("y", "lua.a"): "ambiguous",
        ("y", "lua.b"): "ambiguous",
        ("x", "cloud.x"): "conflict",
    }


def test_no_private_keys_raw_values_or_non_scalar_observations() -> None:
    pairs = []
    for label in ("private_first", "private_second", "private_first"):
        sample = {
            "slot": label,
            "deviceSN": label,
            "accessToken": label,
            "messageNo": label,
            "nested": {"value": label},
            "invalid": float("nan"),
            "unknown": None,
        }
        pairs.append({"status": sample, "codec": sample})
    assert _links({}, pairs) == {("slot", "lua.slot"): "supported"}
    assert "private_" not in json.dumps(infer_links({}, pairs))


@pytest.mark.parametrize("pairs", [{}, [False], [{"status": []}], [{"invalid": {}}]])
def test_malformed_pairs_are_rejected(pairs: object) -> None:
    with pytest.raises(ValueError, match="Expected"):
        infer_links({}, pairs)
