"""Exercise the data-only manifest all the way through HA and mocked HTTP."""

import json

from scripts.device_profiles.__main__ import main
from scripts.device_profiles.model import device_id

from custom_components.holabrain.generated import GeneratedProfiles
from tests.conftest import device_entry

CODE = "123451234512345"
MODEL = "TEST0001"


def _build(tmp_path):
    trace = {
        "device": device_id("0xF9", MODEL, "3", 1),
        "definitions": {
            "cool": {"type": "boolean", "on": "1", "off": "0", "when": {"ready": "1"}},
            "boost": {"type": "boolean", "on": "1", "off": "0"},
            "zone": {"type": "enum", "options": {"1": "Each", "2": "Both"}},
            "level": {"type": "number", "range": {"min": 0, "max": 1, "step": 0.5}},
            "reading": {"type": "number", "unit": "°C"},
        },
        "samples": [{"reading": "20", "door": True}],
        "exchanges": [],
    }
    for key, codes in {
        "cool": ["0", "1"],
        "boost": ["0", "1"],
        "zone": ["1", "2"],
        "level": ["0.0", "0.5", "1.0"],
    }.items():
        for i, v in enumerate(codes):
            trace["exchanges"].append(
                {
                    "before": {key: codes[i - 1], "ready": "1"},
                    "instruction": {key: v},
                    "accepted": True,
                    "after": {key: v},
                    "source": "http",
                }
            )
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(trace))
    out = tmp_path / "export"
    assert main(["build", "--trace", str(src), "--out", str(out)]) == 0
    target = tmp_path / "holabrain_profiles"
    target.mkdir()
    manifest = json.loads((out / "ha.json").read_text())
    manifest["pending"] = ["newValue", "missing"]
    file = target / "test.json"
    file.write_text(json.dumps(manifest))
    return file


def _device(cloud):
    cloud.devices.append({**device_entry(CODE, "Fridge", "0xF9", MODEL), "subType": 3})
    cloud.capabilities[MODEL] = []
    cloud.states[CODE] = {
        "online": 1,
        "reading": "20",
        "door": True,
        "cool": "0",
        "ready": "0",
        "zone": "1",
        "level": "0.0",
        "boost": "0",
        "newValue": 14,
    }


async def test_profile_integration(tmp_path, hass, setup_integration, cloud, entity_id_of):
    _build(tmp_path)
    _device(cloud)
    assert await setup_integration()

    def entity(platform, key):
        return entity_id_of(platform, CODE + "_generated_" + key)

    for platform, key, state in (
        ("switch", "cool", "unavailable"),
        ("binary_sensor", "door", "on"),
        ("sensor", "newValue", "14"),
        ("select", "zone", "Each"),
        ("number", "level", "0.0"),
    ):
        assert hass.states.get(entity(platform, key)).state == state
    assert float(hass.states.get(entity("sensor", "reading")).state) == 20
    assert entity("sensor", "missing") is None
    bindings = {
        key: entity(platform, key)
        for platform, key in (
            ("sensor", "reading"),
            ("binary_sensor", "door"),
            ("switch", "boost"),
            ("number", "level"),
            ("select", "zone"),
        )
    }
    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps(bindings))
    output = tmp_path / "lovelace"
    assert (
        main(
            [
                "dashboard",
                str(tmp_path / "export/profile.json"),
                "--out",
                str(output),
                "--entities",
                str(ids),
            ]
        )
        == 0
    )
    cards = json.loads((output / "card.json").read_text())["cards"]
    assert {tile["entity"] for tile in cards} == set(bindings.values())
    assert all(hass.states.get(tile["entity"]) is not None for tile in cards)
    for platform, key, service, data, expected in [
        ("switch", "boost", "turn_on", {}, "1"),
        ("select", "zone", "select_option", {"option": "Both"}, "2"),
        ("number", "level", "set_value", {"value": 0.5}, "0.5"),
    ]:
        await hass.services.async_call(
            platform, service, {"entity_id": entity(platform, key), **data}, blocking=True
        )
        assert cloud.instructions[-1] == (CODE, {key: expected})


async def test_wrong_subtype_never_materializes(tmp_path, setup_integration, cloud, entity_id_of):
    _build(tmp_path)
    _device(cloud)
    cloud.devices[-1]["subType"] = 5
    assert await setup_integration()
    assert entity_id_of("switch", CODE + "_generated_boost") is None


async def test_profile_respects_modelled_category_exclusions(
    tmp_path, setup_integration, cloud, entity_id_of
):
    profile = _build(tmp_path)
    raw = json.loads(profile.read_text())
    raw["device"]["type"] = "0xE1"
    raw["pending"] = ["power", "totalWater", "newValue"]
    profile.write_text(json.dumps(raw))
    cloud.devices.append({**device_entry(CODE, "Test", "0xE1", MODEL), "subType": 3})
    cloud.capabilities[MODEL] = []
    cloud.states[CODE] = {"online": 1, "power": "0", "totalWater": 12, "newValue": 45}
    assert await setup_integration()
    assert entity_id_of("sensor", CODE + "_generated_newValue")
    for key in ("power", "totalWater"):
        assert entity_id_of("sensor", CODE + "_generated_" + key) is None


def test_reject_duplicate_and_unverified(tmp_path):
    f = _build(tmp_path)
    raw = json.loads(f.read_text())
    f.with_name("duplicate.json").write_text(json.dumps(raw))
    assert not any(GeneratedProfiles.load(str(f.parent)).profiles.values())
    raw["entities"]["boost"]["verified_codes"] = ["1"]
    f.write_text(json.dumps(raw))
    f.with_name("duplicate.json").write_text("bad")
    assert GeneratedProfiles.load(str(f.parent)).profiles == {}


async def test_profile_discovery_is_incremental_and_controls_fail_closed(
    tmp_path, hass, setup_integration, config_entry, cloud, entity_id_of
):
    """Late keys appear once. Unknown wire codes cannot silently enable controls."""
    _build(tmp_path)
    _device(cloud)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    device = coordinator.data[CODE]
    states = {
        **coordinator.data,
        CODE: device.apply_push({"missing": "7", "boost": "unknown", "ready": "1"}),
    }
    coordinator.async_set_updated_data(states)
    await hass.async_block_till_done()
    entity = entity_id_of("sensor", CODE + "_generated_missing")
    assert hass.states.get(entity).state == "7"
    assert hass.states.get(entity_id_of("switch", CODE + "_generated_cool")).state == "off"
    assert hass.states.get(entity_id_of("switch", CODE + "_generated_boost")).state == "unavailable"
    coordinator.async_set_updated_data(states)
    await hass.async_block_till_done()
    assert entity_id_of("sensor", CODE + "_generated_missing") == entity
    assert not cloud.instructions
