"""An HTTP receipt is not a device state report."""

from datetime import timedelta

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.holabrain.aiodollin.exceptions import ApiError
from custom_components.holabrain.const import MODE_COOPERATIVE
from tests.conftest import DISHWASHER_CODE as CODE
from tests.conftest import FakeCloud


async def test_real_state_only(hass, config_entry, setup_integration, mqtt_spy, push, entity_id_of):
    await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    entity = entity_id_of("sensor", f"{CODE}_command_status")
    assert entity is not None
    def status():
        return hass.states.get(entity).state

    assert status() == "idle"
    await coordinator.async_send_instruction(CODE, {"softWaterGear": "4"})
    assert status() == "accepted"
    topic = f"eu/eu_{CODE}/dev"
    mqtt_spy.last.deliver(topic, {"status": {"softWaterGear": "4"}}, retain=True)
    await hass.async_block_till_done()
    await push(topic, {"status": {"doorstatus": "1"}})
    assert status() == "accepted"
    await push(topic, {"status": {"softWaterGear": "4"}})
    assert status() == "confirmed"
    assert hass.states.get(entity).attributes["source"] == "mqtt"


async def test_confirm_newest_only(hass, config_entry, setup_integration):
    await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    before = dt_util.utcnow() - timedelta(seconds=1)
    await coordinator.async_send_instruction(CODE, {"softWaterGear": "1"})
    await coordinator.async_send_instruction(CODE, {"softWaterGear": "2"})
    tracker = coordinator.commands
    tracker.observe(CODE, {"softWaterGear": "2"}, "http", before)
    tracker.observe(CODE, {"softWaterGear": "1"}, "sse", dt_util.utcnow())
    assert tracker.status(CODE) == "accepted"
    tracker.observe(CODE, {"softWaterGear": 2}, "sse", dt_util.utcnow())
    assert tracker.status(CODE) == "confirmed"


async def test_control_read_does_not_repeat_command(hass, setup_integration, config_entry, cloud):
    await setup_integration()
    cloud.apply_instructions = True
    co = config_entry.runtime_data.coordinator
    await co.async_send_instruction(CODE, {"distributorGear": "1"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
    await hass.async_block_till_done()
    assert co.commands.status(CODE) == "confirmed"
    assert cloud.calls(FakeCloud.COMMAND) == 1


async def test_no_followup_io_when_sharing(hass, setup_integration, config_entry, cloud):
    await setup_integration()
    co = config_entry.runtime_data.coordinator
    await co.async_set_mode(MODE_COOPERATIVE)
    await co.async_send_instruction(CODE, {"softWaterGear": "4"})
    reads = cloud.calls(FakeCloud.QUERY)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert co.commands.status(CODE) == "unconfirmed"
    assert cloud.calls(FakeCloud.QUERY) == reads


async def test_rejection_visible_without_payload(setup_integration, config_entry, cloud):
    await setup_integration()
    co = config_entry.runtime_data.coordinator
    cloud.fail_next(FakeCloud.COMMAND, {"code": 9999, "msg": "refused"})
    with pytest.raises(ApiError):
        await co.async_send_instruction(CODE, {"power": "0"})
    assert co.commands.status(CODE) == "failed"


async def test_schedule_and_cancel_require_device_state(setup_integration, config_entry):
    await setup_integration()
    co = config_entry.runtime_data.coordinator
    ticket = co.commands.begin(CODE, "0xE1", {"power": "2", "modeEU": "4", "orderTime": "60"})
    co.commands.accept(CODE, ticket)
    co.commands.observe(CODE, {"power": "2", "modeEU": "3"}, "sse", dt_util.utcnow())
    assert co.commands.status(CODE) == "accepted"
    co.commands.observe(CODE, {"power": "2", "modeEU": 4}, "sse", dt_util.utcnow())
    assert co.commands.status(CODE) == "confirmed"
    ticket = co.commands.begin(CODE, "0xE1", {"power": "4", "orderTime": "0"})
    co.commands.accept(CODE, ticket)
    co.commands.observe(CODE, {"power": "4"}, "http", dt_util.utcnow())
    assert co.commands.status(CODE) == "accepted"
    co.commands.observe(CODE, {"power": "5"}, "http", dt_util.utcnow())
    assert co.commands.status(CODE) == "confirmed"
