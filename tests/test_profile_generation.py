"""Configuration generation through the public compiler and HA profile loader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.model import Profile, device_id, read_json, write_json

from custom_components.holabrain.generated import GeneratedProfiles


def make_profile(tmp_path: Path, name: str, *args: str) -> Path:
    path = tmp_path / name
    assert main(["build", *args, "--out", str(path)]) == 0
    return path / "profile.json"


def test_package_filters_registry_and_preserves_verified_controls(tmp_path: Path) -> None:
    diagnostic = tmp_path / "device.json"
    write_json(
        diagnostic,
        {
            "device_type": "0xE1",
            "model": "FAKE0001",
            "thing_protocol": 1,
            "status": {
                "power": "0",
                "totalWater": "56",
                "extraState": "PRIVATE_VALUE",
                "ready": True,
            },
        },
    )
    machine = make_profile(tmp_path, "input", "--diagnostics", str(diagnostic))
    demo = make_profile(tmp_path, "demo", "--trace", "docs/examples/profile-trace.json")
    out = tmp_path / "out"
    assert main(["generate", str(machine), str(demo), "--out", str(out)]) == 0
    installed = GeneratedProfiles.load(str(out / "holabrain_profiles")).profiles
    assert len(installed) == 2
    entities = installed["0xE1", "FAKE0001", None, 1]
    assert set(entities) == {"ready", "extraState"}
    assert entities["ready"]["platform"] == "binary_sensor"
    assert entities["extraState"]["platform"] == "sensor"
    assert installed["0xF9", "TEST0001", "3", 1] == read_json(demo.parent / "ha.json")["entities"]
    report = read_json(out / "report.json")
    assert report["totals"] == {"models": 2, "manifests": 2, "readings": 4, "controls": 3}
    assert report["models"][0]["fields"]["power"]["decision"] == "builtin"
    assert report["models"][0]["fields"]["totalWater"]["decision"] == "excluded"
    for path in out.rglob("*"):
        if path.is_file():
            assert "PRIVATE_VALUE" not in path.read_text()


def template(tmp_path: Path, kind: str, model: str | None = None, **kw) -> Path:
    p = Profile(device_id(kind, model))
    p.note("plugOnly", "js", "binding")
    p.note("luaField", "lua", "input", codec=True)
    p.data.update(kw)
    path = tmp_path / f"{kind}-{model}.json"
    write_json(path, p.data)
    return path


def test_bind_closest_package_and_keep_unknown_models_separate(tmp_path: Path) -> None:
    generic = template(tmp_path, "0xF9")
    exact = template(
        tmp_path,
        "0xF9",
        "FAKE0001",
        interface=[
            {"kind": "field", "key": "temp", "labels": {"ru": "Температура"}},
        ],
    )
    account = tmp_path / "d.json"
    write_json(
        account,
        {
            "data": {
                "devices": {
                    "appliance-12345678": {
                        "device_type": "0xF9",
                        "model": "FAKE0001",
                        "thing_protocol": 1,
                        "raw": {"deviceSubType": 3},
                        "status": {"temp": 45},
                    },
                    "appliance-87654321": {
                        "device_type": "0xF9",
                        "model": "FAKE0002",
                        "thing_protocol": 0,
                        "status": {"temp": "cold", "power": True},
                    },
                    "appliance-99999999": {
                        "device_type": "0xFA",
                        "model": "FAKE0003",
                        "status": {"mode": "1"},
                        "capabilities": {
                            "params": {"modelValue": [{"summer": "1"}, {"winter": "2"}]}
                        },
                    },
                }
            }
        },
    )
    out = tmp_path / "out"
    assert (
        main(
            [
                "generate",
                str(generic),
                str(exact),
                "--locale",
                "ru",
                "--diagnostics",
                str(account),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    data = GeneratedProfiles.load(str(out / "holabrain_profiles")).profiles
    assert len(data) == 3
    one = data["0xF9", "FAKE0001", "3", 1]
    assert set(one) == {"temp"} and one["temp"]["name"] == "Температура"
    assert data["0xF9", "FAKE0002", None, 0]["temp"]["name"] == "Temp"
    assert data["0xFA", "FAKE0003", None, None]["mode"]["options"] == {"1": "summer", "2": "winter"}
    report = read_json(out / "report.json")
    assert [r["source"] for r in report["models"]] == ["model", "type", "diagnostics"]
    assert report["models"][0]["fields"]["plugOnly"]["decision"] == "unobserved"
    assert report["models"][0]["fields"]["lua.luaField"]["decision"] == "codec"
    assert "appliance-" not in json.dumps(report)


def test_plugin_metadata_is_checked_against_all_observations(tmp_path: Path) -> None:
    p = Profile(device_id("0xF9"))
    definitions = {
        "temperature": {"format": "stringNumber", "type": "string", "unit": "°C"},
        "problem": {"type": "number", "unit": "kWh"},
        "spare": {"type": "number", "unit": "L", "ambiguous": ["unit"]},
        "phase": {"type": "enum", "options": {"0": "idle", "1": "running"}},
        "other": {"type": "enum", "options": {"0": "idle", "1": "running"}},
    }
    for key, definition in definitions.items():
        p.note(key, "js", "definition")["inference"] = {"definition": definition}
    write_json(tmp_path / "p", p.data)
    record = {
        "device_type": "0xF9",
        "model": "TEST0001",
        "thing_protocol": 1,
        "status": {"temperature": "43.5", "problem": "5", "spare": 4, "phase": "1", "other": "1"},
    }
    account = {
        "devices": {
            "appliance-00000001": record,
            "appliance-00000002": dict(record, status={"problem": "error", "other": "2"}),
        }
    }
    write_json(tmp_path / "d", account)
    out = tmp_path / "out"
    assert (
        main(
            [
                "generate",
                str(tmp_path / "p"),
                "--diagnostics",
                str(tmp_path / "d"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    data = GeneratedProfiles.load(str(out / "holabrain_profiles")).profiles
    readings = data["0xF9", "TEST0001", None, 1]
    assert readings["temperature"]["unit"] == "°C"
    assert readings["phase"]["labels"] == {"0": "idle", "1": "running"}
    assert not readings["other"].get("labels")
    assert not readings["problem"].get("unit") and not readings["spare"].get("unit")
    assert all(r["platform"] == "sensor" for r in readings.values())


async def test_generated_sensor_labels_fall_back_to_unknown_wire_codes(
    tmp_path, hass, setup_integration, config_entry, cloud, entity_id_of
):
    from tests.conftest import device_entry

    code = "123451234512345"
    p = Profile(device_id("0xF9"))
    p.note("phase", "js", "binding")["inference"] = {
        "definition": {"type": "enum", "options": {"0": "idle", "1": "running"}}
    }
    write_json(tmp_path / "p", p.data)
    write_json(
        tmp_path / "d", {"device_type": "0xF9", "model": "TEST0001", "status": {"phase": "1"}}
    )
    out = tmp_path / "package"
    main(["generate", str(tmp_path / "p"), "--diagnostics", str(tmp_path / "d"), "--out", str(out)])
    (out / "holabrain_profiles").rename(tmp_path / "holabrain_profiles")
    cloud.devices.append(device_entry(code, "Test device", "0xF9", "TEST0001"))
    cloud.capabilities["TEST0001"] = []
    cloud.states[code] = {"online": 1, "phase": "1"}
    assert await setup_integration()
    entity = entity_id_of("sensor", code + "_generated_phase")
    assert hass.states.get(entity).state == "running"
    assert hass.states.get(entity).attributes["holabrain_field"] == "phase"
    assert hass.states.get(entity).attributes["holabrain_profile"]["model"] == "TEST0001"
    coordinator = config_entry.runtime_data.coordinator
    coordinator.async_set_updated_data({code: coordinator.data[code].apply_push({"phase": "2"})})
    await hass.async_block_till_done()
    assert hass.states.get(entity).state == "2"
    assert not cloud.instructions


def test_journal_requires_exact_target_and_can_discover_readings(tmp_path: Path) -> None:
    target = "appliance-aabbccdd"
    row = {"device_type": "0xF9", "model": "TEST0001", "status": {"mode": "1"}}
    account = tmp_path / "d"
    write_json(
        account, {"devices": {target: row, "appliance-eeeeeeee": dict(row, status={"wrong": 2})}}
    )
    log = tmp_path / "j"
    write_json(
        log,
        {
            "journal": {
                "generation": "sensitive",
                "events": [
                    {
                        "id": 1,
                        "transport": "sse",
                        "kind": "status",
                        "direction": "in",
                        "device_ref": target,
                        "at": "2026-01-02T00:00:00+00:00",
                        "body_format": "json",
                        "body": {"change": {"diy": "0"}},
                    }
                ],
            }
        },
    )
    out = tmp_path / "result"
    args = ["generate", "--diagnostics", str(account), "--journal", str(log), "--out", str(out)]
    with pytest.raises(SystemExit):
        main(args)
    assert not out.exists()
    assert main([*args, "--device-ref", target]) == 0
    data = GeneratedProfiles.load(str(out / "holabrain_profiles")).profiles
    assert set(data["0xF9", "TEST0001", None, None]) == {"mode", "diy"}
    report = read_json(out / "report.json")
    assert report["models"][0]["fields"]["diy"]["sources"] == ["sse"]
    assert report["models"][0]["learning"]["frames"] == {"sse": 1}
    assert target not in json.dumps(report)


def test_refuse_collisions_and_review_untrusted_or_unobserved_sources(tmp_path: Path) -> None:
    base = template(tmp_path, "0xF9")
    conflicted = template(
        tmp_path, "0xFA", "TEST0001", warnings=["Package type conflicts with app.json"]
    )
    device = tmp_path / "device"
    write_json(device, {"device_type": "0xFA", "model": "TEST0001", "status": {"observed": "1"}})
    out = tmp_path / "out"
    for args in [
        [],
        [str(base), str(base)],
        [str(base), "--device-ref", "appliance-12345678"],
        [str(conflicted), str(conflicted), "--diagnostics", str(device)],
    ]:
        with pytest.raises(SystemExit):
            main(["generate", *args, "--out", str(out)])
        assert not out.exists()
    main(["generate", str(conflicted), "--diagnostics", str(device), "--out", str(out)])
    report = read_json(out / "report.json")
    assert not list((out / "holabrain_profiles").glob("*.json"))
    assert report["models"][0]["fields"]["observed"]["decision"] == "conflict"
    assert report["totals"]["manifests"] == 0
    with pytest.raises(SystemExit):
        main(["generate", str(base), "--out", str(out)])
    assert report == read_json(out / "report.json")


def test_localized_programs_require_matching_cloud_codes(tmp_path: Path) -> None:
    rows = [
        {"key": "mode", "code": code, "labels": {"ru": name}, "kind": "program"}
        for code, name in [("1", "Лето"), ("2", "Зима"), ("2", "Зимний"), ("3", "Демо")]
    ]
    plug = template(tmp_path, "0xF9", interface=rows)
    d = tmp_path / "d"
    write_json(
        d,
        {
            "device_type": "0xF9",
            "model": "TEST0001",
            "status": {"mode": "1"},
            "capabilities": {"params": {"modelValue": [{"summer": "1"}, {"winter": "2"}]}},
        },
    )
    out = tmp_path / "out"
    main(["generate", str(plug), "--diagnostics", str(d), "--locale", "ru", "--out", str(out)])
    data = GeneratedProfiles.load(str(out / "holabrain_profiles")).profiles
    mode = data["0xF9", "TEST0001", None, None]["mode"]
    assert mode["platform"] == "sensor" and mode["options"] == {"1": "Лето", "2": "winter"}
    report = read_json(out / "report.json")["models"][0]
    assert report["programs"]["mode"]["3"] == {"titles": ["Демо"], "cloud": []}
    assert report["programs"]["mode"]["2"] == {"titles": ["Зима", "Зимний"], "cloud": ["winter"]}
    assert report["fields"]["mode"]["name"] == "Mode"


def test_html_review_is_self_contained_and_does_not_render_markup(tmp_path: Path) -> None:
    src = tmp_path / "d"
    write_json(src, {"device_type": "0xF9", "model": "TEST0001", "status": {"temp": 8}})
    plug = template(
        tmp_path,
        "0xF9",
        interface=[
            {"key": "temp", "kind": "field", "labels": {"ru": "<img src=x onerror=alert(1)>"}}
        ],
    )
    out = tmp_path / "out"
    main(["generate", str(plug), "--diagnostics", str(src), "--locale", "ru", "--out", str(out)])
    html = (out / "index.html").read_text()
    assert "<img src=x" not in html and "https://" not in html
    assert "TEST0001" in html and "report.json" in html and "holabrain_profiles/" in html


def test_type_only_template_cannot_supply_another_models_capabilities(tmp_path: Path):
    broad = template(
        tmp_path,
        "0xF9",
        capabilities={"features": ["demoFeature"], "params": {"modelValue": [{"unrelated": "1"}]}},
    )
    write_json(
        tmp_path / "d", {"device_type": "0xF9", "model": "TEST0001", "status": {"mode": "1"}}
    )
    out = tmp_path / "out"
    main(["generate", str(broad), "--diagnostics", str(tmp_path / "d"), "--out", str(out)])
    model = read_json(out / "report.json")["models"][0]
    assert not model["features"]
    assert "labels" not in model["fields"]["mode"]


def test_reject_rebinding_observations_and_unloadable_output(tmp_path: Path):
    write_json(tmp_path / "d", {"device_type": "0xF9", "model": "TEST0001", "status": {"v": 1}})
    observed = make_profile(tmp_path, "first", "--diagnostics", str(tmp_path / "d"))
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        main(["generate", str(observed), "--diagnostics", str(tmp_path / "d"), "--out", str(out)])
    assert not out.exists()
    profile = read_json(observed)
    profile["properties"]["v"]["name"] = "x" * 129
    write_json(tmp_path / "bad", profile)
    with pytest.raises(SystemExit):
        main(["generate", str(tmp_path / "bad"), "--out", str(out)])
    assert not out.exists()


def test_never_use_display_labels_for_actuators(tmp_path: Path):
    path = make_profile(tmp_path, "demo", "--trace", "docs/examples/profile-trace.json")
    raw = read_json(path.parent / "ha.json")
    raw["entities"]["power"]["labels"] = {"0": "disabled"}
    folder = tmp_path / "profiles"
    folder.mkdir()
    write_json(folder / "poison.json", raw)
    assert not GeneratedProfiles.load(str(folder)).profiles
