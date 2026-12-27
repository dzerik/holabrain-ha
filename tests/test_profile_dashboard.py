"""Dashboard output is static, explicitly bound and safe to open locally."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.dashboard import export_dashboard


def test_cli_preserves_behavior_and_publishes_only_complete_results(tmp_path: Path):
    graph = tmp_path / "graph.json"
    graph.write_text(
        json.dumps(
            {
                "schema": 1,
                "sources": {"weex1": {"sha256": "a" * 64}},
                "states": {
                    "power.on": {
                        "axis": "deviceStatus.power",
                        "name": "on",
                        "at": {"line": 2, "column": 3, "source": "weex1"},
                    }
                },
                "rules": [],
                "transitions": [],
            }
        )
    )
    ids = tmp_path / "ids.json"
    out = tmp_path / "new"
    args = [
        "build",
        "--type",
        "0xE4",
        "--model",
        "TEST0001",
        "--graph",
        str(graph),
        "--entities",
        str(ids),
        "--out",
        str(out),
    ]
    ids.write_text('{"power":"switch.test"}')
    with pytest.raises(SystemExit):
        main(args)
    assert not out.exists()
    ids.write_text('{"power":"sensor.test"}')
    assert main(args) == 0
    card, _, data = _read(out)
    assert data["axes"] == {"deviceStatus.power": ["on"]}
    assert data["fields"][0]["sources"][0]["kind"] == "state_axis"
    assert card["cards"][0]["entity"] == "sensor.test"
    assert json.loads((out / "ha.json").read_text())["pending"] == []
    with pytest.raises(SystemExit):
        main(args)


@pytest.fixture
def profile() -> dict:
    return {
        "schema": 1,
        "device": {"type": "0xE1", "model": "Sample 300", "subtype": "42", "sn": "PRIVATE"},
        "properties": {
            "power": {
                "type": "boolean",
                "access": ["read", "write"],
                "name": "Питание",
                "platform": "switch",
                "verification": "confirmed",
                "sources": [{"kind": "cloud", "evidence": "manual", "raw": "PRIVATE"}],
                "conflicts": [],
            },
            "cycle": {
                "type": "enum",
                "access": ["read"],
                "name": "Этап мойки",
                "platform": "sensor",
                "verification": "observed",
                "sources": [{"kind": "status", "evidence": "snapshot"}],
                "options": {"1": "Мойка", "2": "Сушка"},
                "value": "PRIVATE",
            },
            "delay": {
                "name": "Отложенный старт",
                "access": ["read", "write"],
                "type": "integer",
                "unit": "ч",
                "range": {"min": 0, "max": 8, "step": 1, "raw": "PRIVATE"},
                "conflicts": ["Разные диапазоны"],
                "verification": "described",
                "sources": [{"kind": "lua", "evidence": "mapping"}],
            },
            "other": {"type": "string", "name": "Режим", "access": ["read"]},
        },
        "behavior": {"states": {"PRIVATE": {}}, "transitions": [], "rules": ["PRIVATE"]},
        "commands": [
            {
                "action": "start_cycle",
                "fields": ["power"],
                "requires": ["door_closed"],
                "source": "js",
                "evidence": "start button",
                "payload": "PRIVATE",
            }
        ],
    }


def _read(out: Path) -> tuple[dict, str, dict]:
    card = json.loads((out / "card.json").read_text(encoding="utf-8"))
    html = (out / "index.html").read_text(encoding="utf-8")
    payload = html.split('<script type="application/json" id="profile">')[1].split("</script>")[0]
    return card, html, json.loads(payload)


def test_unbound_template_is_inert_and_omits_raw_data(tmp_path: Path, profile: dict) -> None:
    export_dashboard(profile, tmp_path)
    card, html, data = _read(tmp_path)
    assert card["type"] == "grid"
    assert profile["device"]["model"] in card["title"]
    assert card["cards"] == [data["hint"]]
    assert data["hint"]["type"] == "markdown"
    assert "index.html" in data["hint"]["content"]
    assert "PRIVATE" not in html
    assert "default-src 'none'" in html
    assert "src=" not in html
    assert "fetch(" not in html
    assert data["commands"][0]["action"] == "start_cycle"
    assert data["behavior"] == {"states": 1, "rules": 1, "transitions": 0}
    assert data["fields"][0]["sources"] == [{"kind": "status", "evidence": "snapshot"}]
    assert data["fields"][1]["domains"] == []


def test_card_uses_only_supplied_bindings(tmp_path: Path, profile: dict) -> None:
    entities = {"power": "switch.test_1", "cycle": "sensor.test_cycle"}
    export_dashboard(profile, tmp_path, entities)
    card, _, data = _read(tmp_path)
    assert [tile["entity"] for tile in card["cards"]] == ["sensor.test_cycle", "switch.test_1"]
    assert {tile["type"] for tile in card["cards"]} == {"tile"}
    assert all(tile["icon_tap_action"] == {"action": "none"} for tile in card["cards"])
    assert "start_cycle" not in json.dumps(card)
    assert card["cards"] == [
        {**data["tile"], "entity": f["entity"], "name": f["name"]}
        for f in data["fields"]
        if f["entity"]
    ]


@pytest.mark.parametrize(
    "entities",
    [
        {"cycle": "switch.test"},
        {"cycle": "sensor."},
        {"cycle": "sensor.abc__test"},
        {"cycle": "sensor.abc\n"},
        {"cycle": "sensor." + "a" * 250},
        {"cycle": "sensor.name", "other": "sensor.name"},
        {"unknown": "sensor.test"},
        {"delay": "number.delay"},
        {"other": "select.test"},
        {"power": None},
        {"power": ["switch.test"]},
    ],
)
def test_invalid_bindings_are_rejected(tmp_path: Path, profile: dict, entities: dict) -> None:
    with pytest.raises(ValueError):
        export_dashboard(profile, tmp_path, entities)
    assert not list(tmp_path.iterdir())


def test_unconfirmed_controls_are_blocked(tmp_path: Path, profile: dict) -> None:
    profile["properties"]["power"]["verification"] = "described"
    with pytest.raises(ValueError, match="entity_id"):
        export_dashboard(profile, tmp_path, {"power": "switch.test"})


def test_existing_read_only_sensor_for_unknown_field(tmp_path: Path, profile: dict) -> None:
    profile["device"]["model"] = None
    export_dashboard(profile, tmp_path, {"other": "binary_sensor.test"})
    card, _, _ = _read(tmp_path)
    assert "0xE1" in card["title"]
    assert card["cards"][0]["entity"] == "binary_sensor.test"


def test_html_metadata_cannot_end_script(tmp_path: Path, profile: dict) -> None:
    name = '</script><img src="bad" onerror="throw 1">'
    profile["device"]["model"] = name
    profile["properties"]["cycle"]["name"] = name
    export_dashboard(profile, tmp_path)
    _, html, data = _read(tmp_path)
    assert name not in html
    assert html.count("</script>") == 2
    assert data["fields"][0]["name"] == name
    assert data["device"]["model"] == name


def test_empty_profile_retains_template(tmp_path: Path) -> None:
    export_dashboard({"device": {"type": "0xC3"}, "properties": {}}, tmp_path)
    card, _, data = _read(tmp_path)
    assert card["cards"] == [data["hint"]]
    assert data["fields"] == []
    assert data["commands"] == []


def test_research_keys_are_not_entity_ids(tmp_path: Path) -> None:
    profile = {
        "device": {"type": "0xE1"},
        "properties": {
            "lua.diy_times": {
                "platform": None,
                "verification": "reproduced",
                "sources": [{"kind": "lua_probe", "evidence": "table"}],
            }
        },
    }
    export_dashboard(profile, tmp_path)
    card, _, data = _read(tmp_path)
    assert "lua.diy_times" not in json.dumps(card)
    assert data["fields"][0]["key"] == "lua.diy_times"
    assert data["fields"][0]["platform"] is None
    assert data["fields"][0]["domains"] == ["sensor", "binary_sensor"]
    export_dashboard(profile, tmp_path, {"lua.diy_times": "sensor.example"})
    assert _read(tmp_path)[0]["cards"][0]["entity"] == "sensor.example"
