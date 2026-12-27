"""The offline composer and HA agree on scope, field names and command constraints."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.device_profiles.__main__ import main
from scripts.device_profiles.model import read_json, write_json

from tests.conftest import DISHWASHER_CODE as CODE


async def test_profile_identity_and_live_guard(hass, config_entry, setup_integration, entity_id_of):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    device = coordinator.devices[CODE]
    status = entity_id_of("sensor", CODE + "_command_status")
    attrs = hass.states.get(status).attributes
    assert attrs["holabrain_profile"] == {
        "type": "0xE1",
        "model": device.model,
        "subtype": None,
        "protocol": device.thing_protocol,
    }
    assert attrs["holabrain_state"] == coordinator.machine_state(CODE)
    assert CODE not in str(attrs["holabrain_profile"])
    start = entity_id_of("button", CODE + "_start_cycle")
    assert hass.states.get(start).attributes["holabrain_role"] == "start_cycle"
    coordinator.async_set_updated_data(
        {
            **coordinator.data,
            CODE: coordinator.data[CODE].apply_push({"power": "1", "doorstatus": "0"}),
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(start).attributes["holabrain_blocked"] == "door_open"
    power = entity_id_of("switch", CODE + "_power")
    assert "holabrain_blocked" not in hass.states.get(power).attributes


def test_generate_cards_for_builtins_and_independent_templates(tmp_path: Path):
    write_json(
        tmp_path / "diag.json",
        {
            "devices": {
                "appliance-00000001": {
                    "device_type": "0xE1",
                    "model": "TEST0001",
                    "thing_protocol": 1,
                    "status": {"power": "1", "modeEU": "4"},
                },
                "appliance-00000002": {
                    "device_type": "0xF9",
                    "model": "TEST0002",
                    "thing_protocol": 1,
                    "raw": {"deviceSubType": 3},
                    "status": {"observed": "PRIVATE_STATUS"},
                },
            }
        },
    )
    out = tmp_path / "package"
    assert main(["generate", "--diagnostics", str(tmp_path / "diag.json"), "--out", str(out)]) == 0
    models = read_json(out / "report.json")["models"]
    assert models[0]["file"] is None
    for model in models:
        card = read_json(out / "cards" / model["card"])
        assert card["type"] == "custom:holabrain-card"
        assert card["profile"]["device"] == model["device"]
        assert "device" not in card
        assert card["profile"]["fields"] == ({"observed": "sensor"} if model["file"] else {})
        html = (out / "cards" / model["preview"]).read_text()
        assert "holabrain-profile-view" in html
        for raw in ("appliance-00000001", "PRIVATE_STATUS"):
            assert raw not in html and raw not in json.dumps(card)
    assert len(list((out / "holabrain_profiles").glob("*.json"))) == 1


def test_card_layout_uses_only_bound_fields_and_unambiguous_translations(tmp_path: Path):
    from scripts.device_profiles.cards import export_card

    report = {"device": {"type": "0xAA", "model": "DEMO1234"}, "programs": {}}
    fields = {k: {"platform": "sensor", "name": k} for k in ("temp", "water", "mode", "other")}

    def row(kind: str, key: str, title: str, group: str = "first") -> dict:
        return {
            "kind": kind,
            "key": key,
            "group": group,
            "screen": "private/path",
            "labels": {"ru": title, "en": "Example"},
            "at": {"line": 1, "column": 1},
        }

    interface = [
        row("screen", "", "Статус", ""),
        row("group", "", "Вода"),
        row("field", "water", "Влажность"),
        row("field", "temp", "Температура"),
        row("option", "mode", "Лишний пункт"),
        row("field", "unknown", "Лишнее поле"),
        row("field", "mode", "Режим", "second"),
        row("field", "temp", "Другая подпись", "second"),
        row("field", "other", "<script>private</script>", "second"),
    ]
    export_card(tmp_path, "test", report, fields, interface=interface, locale="ru")
    config = read_json(tmp_path / "test.json")
    assert config["profile"]["layout"] == {
        "groups": [
            {"keys": ["water", "temp"], "titles": {"ru": "Вода"}},
            {"keys": ["mode", "other"], "titles": {"ru": "Статус"}},
        ],
        "labels": {"mode": {"ru": "Режим"}, "water": {"ru": "Влажность"}},
    }
    preview = (tmp_path / "test.html").read_text()
    assert "private" not in json.dumps(config)
    assert "Влажность" in preview and "Лишнее поле" not in preview
    export_card(tmp_path, "old", report, fields)
    assert "layout" not in read_json(tmp_path / "old.json")["profile"]
    export_card(tmp_path, "auto", report, fields, interface=interface)
    labels = read_json(tmp_path / "auto.json")["profile"]["layout"]["labels"]
    assert labels["mode"] == {"ru": "Режим", "en": "Example"}
