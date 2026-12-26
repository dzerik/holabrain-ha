"""Scheduling uses the staged E1 cycle and current Home Assistant time zone."""

from __future__ import annotations

import pytest
import voluptuous as vol
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized

from custom_components.holabrain.const import DOMAIN
from tests.conftest import DISHWASHER_CODE, DISHWASHER_MODEL


def _enable_delay(cloud):
    cloud.capabilities[DISHWASHER_MODEL] += [
        "delay", "extra_drying", {"alternate_wash": ["upper", "lower", "upper_and_lower"]},
    ]
    cloud.set_attr(DISHWASHER_CODE, power="1", runState="0", washingState="0")


async def test_schedule_submits_the_staged_cycle_as_an_appointment(
    hass, cloud, setup_integration, config_entry, entity_id_of, freezer
):
    freezer.move_to("2026-12-26 19:40:00+00:00")
    await hass.config.async_set_time_zone("Europe/Moscow")
    _enable_delay(cloud)
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    for role, option in (
        ("program_select", "intensive"), ("extra_option", "extra_drying"), ("wash_zone", "upper"),
    ):
        await hass.services.async_call(
            "select", "select_option",
            {"entity_id": entity_id_of("select", f"{DISHWASHER_CODE}_{role}"), "option": option},
            blocking=True,
        )
    assert hass.states.get(program).attributes["delay_supported"] is True
    await hass.services.async_call(
        DOMAIN, "schedule_dishwasher", {"entity_id": program, "delay_hours": 3}, blocking=True
    )
    assert [body for kind, _, body in cloud.requests if kind == "appointment"] == [{
        "applianceCode": DISHWASHER_CODE,
        "modeEU": "2",
        "addFuncEU": "1",
        "washArea": "1",
        "power": "2",
        "orderTime": "180",
        "time": "01:40",
        "tomorrow": 1,
    }]
    assert not cloud.instructions
    assert not config_entry.runtime_data.coordinator.draft(DISHWASHER_CODE)


@pytest.mark.parametrize(
    ("attrs", "error"),
    [
        ({"power": "0"}, "appliance_off"),
        ({"power": "2"}, "delay_not_standby"),
        ({"power": "3", "runState": "1"}, "delay_not_standby"),
        ({"power": "3", "runState": "2"}, "delay_not_standby"),
        ({"power": "6"}, "delay_not_standby"),
        ({"doorstatus": "0"}, "door_open"),
        ({"childLock": "1"}, "child_lock"),
        ({"faultCode": "1"}, "appliance_fault"),
        ({"remoteControl": "0"}, "write_blocked"),
        ({"modeEU": "99"}, "no_program"),
        ({"addFuncEU": "6"}, "incompatible_extra"),
        ({"washArea": "9"}, "write_blocked"),
        ({"orderCountDown": "12", "orderTime": "180"}, "delay_unsupported"),
    ],
)
async def test_schedule_requires_delay_capability_standby_and_a_valid_cycle(
    hass, cloud, setup_integration, entity_id_of, attrs, error
):
    _enable_delay(cloud)
    if error == "delay_unsupported":
        cloud.capabilities[DISHWASHER_MODEL].remove("delay")
    cloud.set_attr(DISHWASHER_CODE, **attrs)
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    if error == "delay_unsupported":
        assert "delay_supported" not in hass.states.get(program).attributes
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "schedule_dishwasher", {"entity_id": program, "delay_hours": 1}, blocking=True
        )
    assert err.value.translation_key == error
    assert not cloud.calls("appointment") and not cloud.instructions


@pytest.mark.parametrize(
    ("power", "reported", "minutes"), [("2", "137", 137), ("2", "1501", None), ("1", "137", None)]
)
async def test_only_a_pending_delay_can_be_counted_down_or_cancelled(
    hass, cloud, setup_integration, entity_id_of, power, reported, minutes
):
    _enable_delay(cloud)
    cloud.set_attr(
        DISHWASHER_CODE, power=power, orderTime="180", orderCountDown=reported, remainTimeL="30"
    )
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    attrs = hass.states.get(program).attributes
    assert attrs["delay_active"] == (power == "2")
    assert attrs.get("delay_remaining") == minutes
    cancel = hass.services.async_call(
        DOMAIN, "cancel_dishwasher_schedule", {"entity_id": program}, blocking=True
    )
    if power == "2":
        await cancel
        assert cloud.instructions == [(DISHWASHER_CODE, {"power": "4", "orderTime": "0"})]
    else:
        with pytest.raises(ServiceValidationError) as err:
            await cancel
        assert err.value.translation_key == "delay_inactive"
        assert not cloud.instructions


@pytest.mark.parametrize("auto_open", [True, False, None])
async def test_finish_by_requires_matching_door_program_and_extra(
    hass, cloud, setup_integration, entity_id_of, freezer, auto_open
):
    freezer.move_to("2026-12-26 19:40:00+00:00")
    await hass.config.async_set_time_zone("Europe/Moscow")
    _enable_delay(cloud)
    cloud.set_attr(DISHWASHER_CODE, autoDoorOpen="1", modeEU="4", addFuncEU="1")
    rows = {"default": {"time": 60}}
    if auto_open is not None:
        rows["extra_drying"] = {"time": 150}
    data = {
        "autoOpenDoor": {"eco": rows},
        "autoOpenDoorClose": {"eco": {"extra_drying": {"time": 80}}},
        "openNotSupportAddFunc": {"eco": [] if auto_open else ["auto_open"]},
    }
    cloud.fail_next("wash_config", {"code": 0, "data": {"sn8Config": data}})
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    call = hass.services.async_call(
        DOMAIN, "schedule_dishwasher",
        {"entity_id": program, "finish_by": "2026-12-27 05:00:00"}, blocking=True,
    )
    if auto_open is None:
        with pytest.raises(ServiceValidationError) as err:
            await call
        assert err.value.translation_key == "delay_no_duration"
        assert not cloud.calls("appointment")
        return
    await call
    body, = (body for kind, _, body in cloud.requests if kind == "appointment")
    assert body["orderTime"] == "180" and body["time"] == "01:40" and body["tomorrow"] == 1
    assert body["modeEU"] == "4" and body["addFuncEU"] == "1"
    if auto_open:
        assert body["autoDoorOpen"] == 1
    else:
        assert "autoDoorOpen" not in body


async def test_schedule_enforces_normal_entity_control_permissions(
    hass, cloud, setup_integration, entity_id_of, hass_read_only_user
):
    _enable_delay(cloud)
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "schedule_dishwasher", {"entity_id": program, "delay_hours": 1},
            context=Context(user_id=hass_read_only_user.id), blocking=True,
        )
    assert not cloud.calls("appointment")


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"delay_hours": 1, "finish_by": "2026-12-27 05:00:00"},
        {"delay_hours": True},
        {"delay_hours": 1.5},
        {"delay_hours": 1, "power": "3"},
    ],
)
async def test_schedule_rejects_bad_or_conflicting_arguments(
    hass, cloud, setup_integration, entity_id_of, arguments
):
    _enable_delay(cloud)
    assert await setup_integration()
    program = entity_id_of("select", f"{DISHWASHER_CODE}_program_select")
    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await hass.services.async_call(
            DOMAIN, "schedule_dishwasher", {"entity_id": program, **arguments}, blocking=True
        )
    assert not cloud.calls("appointment")
