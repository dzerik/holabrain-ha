"""HA lifecycle, device isolation and scheduled polling with account events."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.holabrain.aiodollin.transport.sse import SseChannel, decode_update
from custom_components.holabrain.const import CONF_MODE, MODE_COOPERATIVE, MODE_EXCLUSIVE
from custom_components.holabrain.debug import get_debug_manager
from custom_components.holabrain.diagnostics import device_report
from tests.conftest import DISHWASHER_CODE, FakeCloud


@pytest.fixture
def readers(monkeypatch):
    running = []

    async def read(self, receive):
        running.append(receive)
        try:
            await asyncio.Event().wait()
        finally:
            running.remove(receive)

    monkeypatch.setattr(SseChannel, "async_run", read)
    return running


def status(code=DISHWASHER_CODE):
    return decode_update(
        json.dumps(
            {
                "thingCode": code,
                "messageType": "status",
                "data": {"query": {"realTemp": "42"}, "header": {"clientId": "sensitive-client"}},
            }
        ),
        "eu",
    )


async def test_sse_reaches_sensor_and_capture_without_postponing_http(
    hass, config_entry, setup_integration, readers, entity_id_of, cloud, freezer
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    manager = get_debug_manager(hass)
    manager.start(config_entry.entry_id)
    (receive,) = readers
    before = cloud.calls(FakeCloud.QUERY)
    freezer.tick(timedelta(seconds=45))
    assert not receive(status("999"))
    assert receive(status())
    await hass.async_block_till_done()
    entity = entity_id_of("sensor", f"{DISHWASHER_CODE}_realTemp")
    assert hass.states.get(entity).state == "42"
    report = device_report(coordinator, DISHWASHER_CODE)
    fresh = report["freshness"]
    assert fresh["state_source"] == "sse"
    assert fresh["last_status_at"] == fresh["last_sse_at"] > fresh["last_poll_at"]
    assert fresh["last_status_push_at"] is None
    info = manager.info(config_entry.entry_id)
    assert "sse" in info["status"]
    entries = [e for e in info["journal"]["events"] if e["transport"] == "sse"]
    (entry,) = entries
    assert entry["body"] == {"query": {"realTemp": "42"}}
    assert entry["device_ref"] == info["devices"][0]["device_ref"]
    assert DISHWASHER_CODE not in json.dumps(entry)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert cloud.calls(FakeCloud.QUERY) == before + 1


async def test_stream_is_exclusive_and_joined_on_unload(
    hass, setup_integration, config_entry, readers
):
    hass.config_entries.async_update_entry(config_entry, options={CONF_MODE: MODE_COOPERATIVE})
    assert await setup_integration()
    assert not readers
    coordinator = config_entry.runtime_data.coordinator
    await coordinator.async_set_mode(MODE_EXCLUSIVE)
    await hass.async_block_till_done()
    (first,) = readers
    await coordinator.async_set_mode(MODE_COOPERATIVE)
    assert not readers
    assert not first(status())
    await coordinator.async_set_mode(MODE_EXCLUSIVE)
    await hass.async_block_till_done()
    (second,) = readers
    assert not first(status())
    assert second(status())
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert not readers
    assert not second(status())
