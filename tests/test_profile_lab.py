"""Real HA lifecycle for administrator-managed, strictly read-only additions."""

import json

import pytest

from tests.conftest import device_entry

CODE = "990000000000001"
MODEL = "LAB00001"


@pytest.fixture
async def lab(hass, hass_ws_client, setup_integration, cloud):
    cloud.devices.append(device_entry(CODE, "Demo", "0xFA", MODEL))
    cloud.capabilities[MODEL] = []
    cloud.states[CODE] = {
        "online": 1,
        "humidity": "0",
        "extraA": 1,
        "privateKey": 42,
        "wifiPassword": 42,
        "messageNo": 87,
        "contact": "secret text",
        "raw": {"value": 1},
    }
    assert await setup_integration()
    client = await hass_ws_client(hass)

    async def call(action="list", **kwargs):
        await client.send_json_auto_id({"type": "holabrain/laboratory", "action": action, **kwargs})
        return await client.receive_json()

    return call


async def target(call):
    response = await call()
    assert response["success"], response.get("error")
    return next(t for t in response["result"]["targets"] if t["device"]["model"] == MODEL)


def request(t, **data):
    return {"target": t["target"], "revision": t["revision"], **data}


async def test_live_preview_install_rollback(lab, entity_id_of, hass):
    t = await target(lab)
    assert set(t["fields"]) == {"humidity", "extraA"}
    assert CODE not in json.dumps(t) and not t["automatic"]
    changes = request(t, fields={"humidity": "Humidity"})
    preview = await lab("preview", **changes)
    assert preview["success"]
    assert preview["result"]["card"]["profile"]["fields"] == {"humidity": "sensor"}
    assert not entity_id_of("sensor", CODE + "_generated_humidity")
    result = await lab("apply", **changes)
    assert result["success"], result.get("error")
    await hass.async_block_till_done()
    entity = entity_id_of("sensor", CODE + "_generated_humidity")
    assert hass.states.get(entity).state == "0"
    assert not (await lab("apply", **changes))["success"]
    current = await target(lab)
    assert current["rollback"] and current["fields"]["humidity"]["source"] == "managed"
    assert (await lab("rollback", **request(current)))["success"]
    await hass.async_block_till_done()
    state = hass.states.get(entity)
    assert state is None or state.state == "unavailable"
    assert not (await target(lab))["rollback"]


async def test_invalid_or_unseen_keys_never_install(lab):
    t = await target(lab)
    for fields in (
        {"newCommand": "Power"},
        {"humidity": {"platform": "switch"}},
        {"messageNo": "Seq"},
        {"privateKey": "Key"},
        {"humidity": ""},
    ):
        assert not (await lab("apply", **request(t, fields=fields)))["success"]
    assert not (await lab("rollback", **request(t)))["success"]
    assert not (await target(lab))["rollback"]


async def test_review_file_must_match_account_and_scope(lab, config_entry, tmp_path):
    t = await target(lab)
    directory = tmp_path / "holabrain_laboratory" / config_entry.entry_id
    directory.mkdir(parents=True)
    path = directory / "report.json"
    report = {"format": "holabrain.lab/v1", "device": t["device"], "fields": {}}
    path.write_text(json.dumps(report))
    assert (await lab("report", **request(t)))["result"]["report"] == report
    report["device"] = {**t["device"], "model": "LAB00002"}
    path.write_text(json.dumps(report))
    assert (await lab("report", **request(t)))["result"]["report"] is None
    path.write_text("{bad")
    assert (await lab("report", **request(t)))["result"]["report"] is None
    assert not (await target(lab))["rollback"]


async def test_automatic_mode_filters_native_and_discovered_keys(
    lab, entity_id_of, hass, config_entry, cloud
):
    t = await target(lab)
    assert (await lab("apply", **request(t, automatic=True, fields={})))["success"]
    await hass.async_block_till_done()
    assert entity_id_of("sensor", CODE + "_generated_humidity")
    assert not entity_id_of("sensor", CODE + "_generated_wifiPassword")
    cloud.states[CODE]["fanLevel"] = "2"
    await config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert entity_id_of("sensor", CODE + "_generated_fanLevel")
    assert (await target(lab))["automatic"]
    native = next(t for t in (await lab())["result"]["targets"] if t["device"]["type"] == "0xE1")
    assert "power" not in native["fields"] and "totalWater" not in native["fields"]


async def test_only_admin_can_access_lab(lab, hass, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": "holabrain/laboratory", "action": "list"})
    assert not (await client.receive_json())["success"]


async def test_profile_safety_after_a_numeric_field_changes_type(
    lab, entity_id_of, config_entry, cloud, hass
):
    t = await target(lab)
    assert (await lab("apply", **request(t, fields={"humidity": "Level"})))["success"]
    await hass.async_block_till_done()
    entity = entity_id_of("sensor", CODE + "_generated_humidity")
    cloud.states[CODE]["humidity"] = "private text"
    await config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity).state in {"unknown", "unavailable"}
    assert "private text" not in json.dumps(await target(lab))


async def test_preview_does_not_modify_a_manually_installed_sensor(
    setup_integration, tmp_path, hass_ws_client, hass, cloud
):
    cloud.devices.append(device_entry(CODE, "Demo", "0xFA", MODEL))
    cloud.capabilities[MODEL] = []
    cloud.states[CODE] = {"online": 1, "humidity": "5"}
    directory = tmp_path / "holabrain_profiles"
    directory.mkdir()
    path = directory / "manual.json"
    original = json.dumps(
        {
            "schema": 1,
            "device": {"type": "0xFA", "model": MODEL, "protocol": None, "subtype": None},
            "entities": {"humidity": {"name": "Manual", "platform": "sensor", "when": {}}},
            "pending": [],
        }
    )
    path.write_text(original)
    assert await setup_integration()
    client = await hass_ws_client(hass)

    async def call(action="list", **kwargs):
        await client.send_json_auto_id({"type": "holabrain/laboratory", "action": action, **kwargs})
        return await client.receive_json()

    t = await target(call)
    assert t["fields"]["humidity"]["source"] == "file"
    assert (await call("apply", **request(t, fields={"humidity": "Alias"})))["success"]
    assert (await target(call))["fields"]["humidity"]["name"] == "Alias"
    assert (await call("rollback", **request(await target(call))))["success"]
    assert (await target(call))["fields"]["humidity"]["name"] == "Manual"
    assert path.read_text() == original
