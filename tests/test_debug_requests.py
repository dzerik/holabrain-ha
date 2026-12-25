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
    params = {"modeEU": "7", "addFuncEU": "4", "washArea": "3"}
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
