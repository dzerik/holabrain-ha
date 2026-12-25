"""Only supported, explicitly confirmed commands reach the selected device."""

import json

import pytest
import voluptuous as vol
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr

from custom_components.holabrain.const import DOMAIN
from tests.conftest import DISHWASHER_CODE, DISHWASHER_MODEL


async def request(hass, entry, action="schema", *, code=DISHWASHER_CODE, context=None, **data):
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, code)})
    return await hass.services.async_call(
        DOMAIN,
        "debug_request",
        {"config_entry_id": entry.entry_id, "device_id": device.id, "action": action, **data},
        blocking=True,
        return_response=True,
        context=context,
    )


async def test_schema_is_local_and_profile_bound(hass, setup_integration, config_entry, cloud):
    # These keys would independently establish support through presence discovery.
    for key in ("autoDoorOpen", "softWaterGear", "salt"):
        cloud.states[DISHWASHER_CODE].pop(key, None)
    cloud.capabilities[DISHWASHER_MODEL] = [
        "rinse_aid",
        {"rinse_aid_gear": "3"},
        {"modelValue": [{"rapid": "7"}]},
    ]
    assert await setup_integration()
    before = len(cloud.requests)
    result = await request(hass, config_entry)
    assert len(cloud.requests) == before
    assert result["fields"]["distributorGear"]["max"] == 3
    assert result["fields"]["power"]["choices"] == {"on": "1", "off": "0"}
    assert "doorstatus" not in result["fields"]
    assert "autoDoorOpen" not in result["fields"]
    assert "softWaterGear" not in result["fields"]
    assert result["start"]["modeEU"]["choices"] == {"rapid": "7"}
    assert "washArea" not in result["start"]
    assert "power_wash" not in result["start"]["addFuncEU"]["choices"]


async def test_query_targets_one_appliance_and_redacts(
    hass, setup_integration, config_entry, cloud
):
    cloud.add_lamp()
    assert await setup_integration()
    before = cloud.calls(cloud.QUERY)
    cloud.states[DISHWASHER_CODE]["accessToken"] = "private"
    result = await request(hass, config_entry, "query")
    assert result["response"]["realTemp"] == "58"
    assert "private" not in json.dumps(result)
    assert cloud.calls(cloud.QUERY) == before + 1
    assert not cloud.instructions


async def test_send_multiple_writable_fields(hass, setup_integration, config_entry, cloud):
    assert await setup_integration()
    values = {"distributorGear": "2", "softWaterGear": "4", "autoDoorOpen": "2"}
    result = await request(hass, config_entry, "set", parameters=values, confirm=True)
    assert result["accepted"] is True
    assert cloud.instructions == [(DISHWASHER_CODE, values)]


@pytest.mark.parametrize(
    "data",
    [
        {"parameters": {"power": "1"}, "confirm": False},
        {"parameters": {"power": "1"}, "confirm": "true"},
        {"parameters": {"power": "3"}},
        {"parameters": {"doorstatus": "0"}},
        {"parameters": {"softWaterGear": "7"}},
        {"parameters": {"distributorGear": "2.5"}},
        {"parameters": {"distributorGear": 2}},
        {"parameters": {"autoDoorOpen": "0"}},
        {"parameters": {}},
        {"parameters": {"power": "0", "runState": "1"}},
        {"parameters": {"power": "1"}, "device_id": "unrelated"},
        {"parameters": {"modeEU": "7", "addFuncEU": "4"}, "action": "start"},
    ],
)
async def test_reject_invalid_submissions(hass, setup_integration, config_entry, cloud, data):
    assert await setup_integration()
    before = len(cloud.requests)
    with pytest.raises((ServiceValidationError, vol.Invalid)):
        await request(hass, config_entry, **{"action": "set", "confirm": True, **data})
    assert len(cloud.requests) == before


async def test_start_uses_composer_and_current_guards(hass, setup_integration, config_entry, cloud):
    cloud.states[DISHWASHER_CODE].update(power="1", doorstatus="0")
    cloud.capabilities[DISHWASHER_MODEL] += ["alternate_wash", "power_wash"]
    assert await setup_integration()
    params = {"modeEU": "4", "addFuncEU": "4", "washArea": "3"}
    with pytest.raises(ServiceValidationError) as exc:
        await request(hass, config_entry, "start", parameters=params, confirm=True)
    assert exc.value.translation_key == "door_open"
    assert not cloud.instructions
    cloud.states[DISHWASHER_CODE]["doorstatus"] = "1"
    await config_entry.runtime_data.coordinator.async_refresh_now()
    result = await request(hass, config_entry, "start", parameters=params, confirm=True)
    assert result["accepted"]
    assert cloud.instructions == [(DISHWASHER_CODE, {**params, "power": "3"})]


async def test_request_admin_only(hass, setup_integration, config_entry, cloud, hass_admin_user):
    assert await setup_integration()
    user = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_USER])
    before = len(cloud.requests)
    with pytest.raises(Unauthorized):
        await request(hass, config_entry, "query", context=Context(user_id=user.id))
    assert len(cloud.requests) == before


async def test_removed_profile_option_cannot_be_submitted_from_old_form(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    assert "autoDoorOpen" in (await request(hass, config_entry))["fields"]
    config_entry.runtime_data.coordinator.capabilities.clear()
    with pytest.raises(ServiceValidationError):
        await request(hass, config_entry, "set", parameters={"autoDoorOpen": "1"}, confirm=True)
    assert not cloud.instructions


async def test_power_exemption_does_not_apply_to_other_settings(
    hass, setup_integration, config_entry, cloud
):
    cloud.states[DISHWASHER_CODE].update(power="0", doorstatus="0")
    assert await setup_integration()
    with pytest.raises(ServiceValidationError) as err:
        await request(hass, config_entry, "set", parameters={"distributorGear": "2"}, confirm=True)
    assert err.value.translation_key == "appliance_off"
    await request(hass, config_entry, "set", parameters={"power": "1"}, confirm=True)
    assert cloud.instructions == [(DISHWASHER_CODE, {"power": "1"})]


async def test_no_cycle_from_running_state(hass, setup_integration, config_entry, cloud):
    assert await setup_integration()
    params = {"modeEU": "7", "addFuncEU": "0"}
    with pytest.raises(ServiceValidationError):
        await request(hass, config_entry, "start", parameters=params, confirm=True)
    assert not cloud.instructions


@pytest.mark.parametrize(
    ("modes", "codes", "extra", "expected"),
    [
        (
            ["normal", "glass"],
            {"normal": "3", "glass": "5"},
            {},
            {"universal": "3", "delicate": "5"},
        ),
        (
            ["normal", "glass"],
            {"universal": "3", "glass": "9", "party": "12"},
            {},
            {"universal": "3", "delicate": "9"},
        ),
        (
            ["glass"],
            {"glass": "5", "hygiene": "15", "hygiene72": "15", "auto": "1"},
            {"cloudMode": ["auto", "hygiene72"]},
            {"delicate": "5", "auto": "1", "hygiene": "15"},
        ),
        (["unrecognized"], {"unrecognized": "42"}, {}, {}),
    ],
)
async def test_profile_programmes(
    hass, setup_integration, config_entry, cloud, modes, codes, extra, expected
):
    cloud.capabilities[DISHWASHER_MODEL] = [{"mode": modes, "modelValue": [codes], **extra}]
    cloud.states[DISHWASHER_CODE].update(modeEU="3", power="1")
    assert await setup_integration()
    response = await request(hass, config_entry)
    assert response["start"].get("modeEU", {}).get("choices", {}) == expected
    state = hass.states.get("select.dishwasher_programme")
    assert state.attributes["options"] == list(expected)
    if "universal" in expected:
        assert state.state == "universal"
    if not expected:
        assert not response["start"]
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "button", "press", {"entity_id": "button.dishwasher_start_cycle"}, blocking=True
            )
        assert not cloud.instructions


async def test_cycle_extras_follow_the_programme(hass, setup_integration, config_entry, cloud):
    cloud.states[DISHWASHER_CODE].update(power="1", doorstatus="1", modeEU="4")
    cloud.capabilities[DISHWASHER_MODEL] += ["power_wash", "extra_drying", "turbo_speed"]
    assert await setup_integration()
    schema = await request(hass, config_entry)
    assert schema["extras_by_program"]["7"] == {"none": "0"}
    assert schema["extras_by_program"]["3"] == {
        "none": "0",
        "extra_drying": "1",
        "turbo_speed": "6",
        "power_wash": "4",
    }
    assert schema["extras_by_program"]["4"]["power_wash"] == "4"

    for mode in ("7", "1", "8"):
        with pytest.raises(ServiceValidationError):
            await request(
                hass,
                config_entry,
                "start",
                confirm=True,
                parameters={"modeEU": mode, "addFuncEU": "4"},
            )
    assert not cloud.instructions

    # The bound appliance offers Universal + Power Wash despite the printed manual.
    await request(
        hass, config_entry, "start", confirm=True,
        parameters={"modeEU": "3", "addFuncEU": "4"},
    )
    assert cloud.instructions[-1][1]["modeEU"] == "3"

    async def select(entity, option):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": entity, "option": option}, blocking=True
        )

    extra = "select.dishwasher_extra_option"
    await select(extra, "power_wash")
    await select("select.dishwasher_programme", "rapid")
    assert hass.states.get(extra).attributes["options"] == ["none"]
    assert hass.states.get(extra).state == "none"
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.dishwasher_start_cycle"}, blocking=True
    )
    assert cloud.instructions[-1][1]["addFuncEU"] == "0"


async def test_appliance_programme_table_is_an_explicit_read(
    hass, setup_integration, config_entry, cloud
):
    from custom_components.holabrain.const import CONF_MODE, MODE_COOPERATIVE

    hass.config_entries.async_update_entry(config_entry, options={CONF_MODE: MODE_COOPERATIVE})
    cloud.states[DISHWASHER_CODE].update(autoDoorOpen="1")
    cloud.states[DISHWASHER_CODE].update(diyWash="0", washTemp="0", rinseTemp="0", strength="0")
    assert await setup_integration()
    assert not cloud.calls("wash_config")
    data = {"autoOpenDoor": {"eco": {"default": {"time": 208, "temp": 50}}}}
    cloud.fail_next("wash_config", {"code": 0, "data": {"sn8Config": data}})
    result = await request(hass, config_entry, "wash_config")
    assert result["response"]["sn8Config"] == data
    attrs = hass.states.get("select.dishwasher_programme").attributes
    assert attrs["cycle_previews"]["eco"]["none"] == {"minutes": 208, "temperature": 50}
    assert result["response"]["observed"]["realTemp"] == "58"
    assert result["response"]["observed"]["modeEU"] == "4"
    assert result["response"]["observed"]["diyWash"] == "0"
    assert result["response"]["observed"]["washTemp"] == "0"
    schema = await request(hass, config_entry)
    assert "diyWash" not in schema["fields"]
    assert DISHWASHER_CODE not in json.dumps(result)
    with pytest.raises(ServiceValidationError):
        await request(hass, config_entry, "wash_config", parameters={"modeEU": "8"})
    assert cloud.calls("wash_config") == 1
    assert not cloud.instructions


async def test_read_ota_status_never_starts_an_update(hass, setup_integration, config_entry, cloud):
    assert await setup_integration()
    assert not cloud.calls("ota_status")
    cloud.fail_next("ota_status", {"code": 0, "data": {"needUpgrade": False}})
    cloud.fail_next("firmware", {"code": 0, "data": None})
    result = await request(hass, config_entry, "ota")
    assert result["response"]["available"] is False
    assert result["response"]["current"] == cloud.devices[0]["firmwareVersion"]
    with pytest.raises(ServiceValidationError):
        await request(hass, config_entry, "ota", parameters={"install": "1"}, confirm=True)
    assert cloud.calls("ota_status") == cloud.calls("firmware") == 1
    assert not cloud.instructions
