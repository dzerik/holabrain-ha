"""MQTT link health and the provenance of each appliance's cached status."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.holabrain.const import DOMAIN, MODE_COOPERATIVE
from custom_components.holabrain.diagnostics import (
    async_get_config_entry_diagnostics,
    device_report,
)
from tests.conftest import DISHWASHER_CODE, LAMP_CODE, FakeCloud, MqttSpy

POLL_TIME = "2026-01-02T03:04:05+00:00"
PUSH_TIME = "2026-01-02T03:04:06+00:00"
LATER_TIME = "2026-01-02T03:04:07+00:00"
DEV_TOPIC = f"eu/eu_{DISHWASHER_CODE}/dev"


@pytest.fixture
async def setup_at_known_time(freezer, setup_integration):
    """Run the actual coordinator and its first HTTP poll under a UTC clock."""
    freezer.move_to(POLL_TIME)
    assert await setup_integration()


async def test_mqtt_health_only_changes_after_broker_events(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, mqtt_spy: MqttSpy
) -> None:
    mqtt_spy.auto_connect = False
    assert await setup_integration()
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["coordinator"]["push_connected"] is False

    await hass.async_add_executor_job(mqtt_spy.last.broker_connected)
    await hass.async_block_till_done()
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["coordinator"]["push_connected"] is True
    assert diagnostics["coordinator"]["last_push"] is None

    await hass.async_add_executor_job(mqtt_spy.last.broker_disconnected)
    await hass.async_block_till_done()
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["coordinator"]["push_connected"] is False


async def test_an_equal_status_frame_refreshes_only_the_sending_appliance(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
    push,
) -> None:
    cloud.add_lamp()
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    from_a = {"status": {"washingState": "2"}}
    freezer.move_to(PUSH_TIME)
    await push(DEV_TOPIC, from_a)

    freezer.move_to(LATER_TIME)
    await push(DEV_TOPIC, from_a)
    before = device_report(coordinator, DISHWASHER_CODE)
    assert before["freshness"]["last_status_push_at"] == LATER_TIME
    assert before["freshness"]["last_status_at"] == LATER_TIME
    assert before["freshness"]["last_poll_at"] == POLL_TIME
    assert device_report(coordinator, LAMP_CODE)["freshness"]["last_status_at"] == POLL_TIME

    heartbeat_time = "2026-01-02T03:04:08+00:00"
    freezer.move_to(heartbeat_time)
    await push(f"eu/eu_{LAMP_CODE}/hbt", {"hbt": 1})
    after = device_report(coordinator, DISHWASHER_CODE)
    assert after["freshness"]["last_status_at"] == LATER_TIME
    assert device_report(coordinator, LAMP_CODE)["freshness"]["last_status_at"] == POLL_TIME
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["coordinator"]["last_push"] == heartbeat_time
    assert diagnostics["coordinator"]["last_push_frame"]["channel"] == "hbt"


async def test_default_and_vendor_online_have_distinct_provenance(
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
    push,
) -> None:
    cloud.states[DISHWASHER_CODE].pop("online", None)
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    first = device_report(coordinator, DISHWASHER_CODE)
    assert first["state_online"] is True
    assert first["freshness"]["state_source"] == "http"
    assert first["freshness"]["online_source"] == "http_default"
    assert first["freshness"]["last_explicit_online"] is None

    freezer.move_to(PUSH_TIME)
    await push(f"eu/eu_{DISHWASHER_CODE}/will", {"onlineChange": {"online": 0}})
    offline = device_report(coordinator, DISHWASHER_CODE)
    assert offline["inventory_online"] is True
    assert offline["state_online"] is False
    assert offline["freshness"]["last_status_at"] == POLL_TIME
    assert offline["freshness"]["last_explicit_online"] == {
        "source": "mqtt",
        "value": False,
        "received_at": PUSH_TIME,
    }

    freezer.move_to(LATER_TIME)
    cloud.set_attr(DISHWASHER_CODE, online=0)
    await coordinator.async_refresh_now()
    polled = device_report(coordinator, DISHWASHER_CODE)
    assert polled["state_online"] is False
    assert polled["freshness"]["last_poll_at"] == LATER_TIME
    assert polled["freshness"]["online_source"] == "http"
    assert polled["freshness"]["last_explicit_online"] == {
        "source": "http",
        "value": False,
        "received_at": LATER_TIME,
    }


@pytest.mark.parametrize("wrapper", ["query", "change", "deviceStatus"])
async def test_vendor_json_string_updates_observed_appliance_values(
    freezer, setup_at_known_time, config_entry, push, wrapper,
):
    owner = config_entry.runtime_data.coordinator
    freezer.move_to(PUSH_TIME)
    await push(DEV_TOPIC, {
        wrapper: '{"washingState":"4","realTemp":"42"}',
        "msgId": 123, "thingCode": DISHWASHER_CODE,
    })
    report = device_report(owner, DISHWASHER_CODE)
    assert report["status"]["washingState"] == "4"
    assert report["status"]["realTemp"] == "42"
    assert wrapper not in report["status"]
    assert "msgId" not in report["status"]
    assert "thingCode" not in report["status"]
    assert report["freshness"]["last_status_push_at"] == PUSH_TIME
    assert report["freshness"]["state_source"] == "mqtt"


async def test_mqtt_header_and_online_change_only_update_availability(
    freezer, setup_at_known_time, config_entry, push,
):
    owner = config_entry.runtime_data.coordinator
    before = device_report(owner, DISHWASHER_CODE)
    freezer.move_to(PUSH_TIME)
    await push(DEV_TOPIC, {
        "header": {"timeStamp": "1000", "messageNo": "sample-message", "clientId": "sample-client"},
        "onlineChange": {"online": 0},
    })
    report = device_report(owner, DISHWASHER_CODE)
    assert report["state_online"] is False
    assert report["status"] == before["status"]
    assert report["freshness"]["last_status_at"] == POLL_TIME
    assert report["freshness"]["last_status_push_at"] is None
    assert report["freshness"]["last_explicit_online"] == {
        "source": "mqtt", "value": False, "received_at": PUSH_TIME,
    }


@pytest.mark.parametrize(("channel", "expected"), [("hbt", True), ("will", False)])
@pytest.mark.parametrize("body", ["empty", "conflicting", "status"])
async def test_mqtt_channel_sets_availability_without_refreshing_status(
    freezer, setup_at_known_time, config_entry, push, channel, expected, body,
):
    owner = config_entry.runtime_data.coordinator
    before = device_report(owner, DISHWASHER_CODE)
    freezer.move_to(PUSH_TIME)
    payload = {"online": not expected} if body == "conflicting" else {}
    if body == "status":
        payload = {"status": {"power": "0"}}
    await push(f"eu/eu_{DISHWASHER_CODE}/{channel}", payload)
    report = device_report(owner, DISHWASHER_CODE)
    assert report["state_online"] is expected
    assert report["status"] == before["status"]
    assert report["freshness"]["last_status_at"] == POLL_TIME
    assert report["freshness"]["last_status_push_at"] is None
    assert report["freshness"]["last_explicit_online"] == {
        "source": "mqtt", "value": expected, "received_at": PUSH_TIME,
    }


async def test_http_default_keeps_the_previous_explicit_observation(
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
) -> None:
    cloud.set_attr(DISHWASHER_CODE, online=0)
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    cloud.states[DISHWASHER_CODE].pop("online")
    freezer.move_to(PUSH_TIME)
    await coordinator.async_refresh_now()

    report = device_report(coordinator, DISHWASHER_CODE)
    assert report["state_online"] is True
    assert report["freshness"]["online_source"] == "http_default"
    assert report["freshness"]["online_at"] == PUSH_TIME
    assert report["freshness"]["last_explicit_online"] == {
        "source": "http",
        "value": False,
        "received_at": POLL_TIME,
    }


async def test_an_optimistic_command_does_not_refresh_observed_status(
    freezer,
    setup_at_known_time,
    config_entry: MockConfigEntry,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    freezer.move_to(PUSH_TIME)
    await coordinator.async_send_instruction(DISHWASHER_CODE, {"power": "0"})
    report = device_report(coordinator, DISHWASHER_CODE)
    assert report["status"]["power"] == "0"
    assert report["freshness"]["state_source"] == "optimistic"
    assert report["freshness"]["last_status_at"] == POLL_TIME
    assert report["freshness"]["last_status_push_at"] is None


@pytest.mark.parametrize("command", [False, True])
@pytest.mark.parametrize("mqtt_time", [PUSH_TIME, LATER_TIME])
async def test_poll_merges_later_push_or_command_with_the_http_snapshot(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
    mqtt_spy: MqttSpy,
    mqtt_time: str,
    command: bool,
) -> None:
    cloud.add_lamp()
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    real_query = coordinator.client.devices.async_get_state
    waiting_for_lamp = asyncio.Event()
    resume_poll = asyncio.Event()
    cloud.set_attr(DISHWASHER_CODE, totalWaterVol="2911")

    async def query(thing_code):
        if thing_code == LAMP_CODE:
            waiting_for_lamp.set()
            await resume_poll.wait()
        return await real_query(thing_code)

    freezer.move_to(PUSH_TIME)
    with patch.object(coordinator.client.devices, "async_get_state", query):
        async with asyncio.TaskGroup() as group:
            group.create_task(coordinator.async_refresh_now())
            try:
                await asyncio.wait_for(waiting_for_lamp.wait(), timeout=5)
                freezer.move_to(mqtt_time)
                if command:
                    await coordinator.async_send_instruction(
                        DISHWASHER_CODE, {"power": "0", "online": "0"}
                    )
                else:
                    await hass.async_add_executor_job(
                        mqtt_spy.last.deliver, DEV_TOPIC, {"status": {"power": "0", "online": 0}}
                    )
                await asyncio.sleep(0)
            finally:
                resume_poll.set()

    report = device_report(coordinator, DISHWASHER_CODE)
    assert report["status"]["power"] == "0"
    assert report["status"]["totalWaterVol"] == "2911"
    assert report["state_online"] is False
    expected = "optimistic" if command else "mqtt"
    assert report["freshness"]["state_source"] == expected
    assert report["freshness"]["online_source"] == expected
    assert report["freshness"]["online_at"] == mqtt_time
    assert report["freshness"]["last_poll_at"] == PUSH_TIME
    if command:
        assert report["freshness"]["last_status_push_at"] is None
        return
    assert report["freshness"]["last_status_at"] == mqtt_time
    assert report["freshness"]["last_status_push_at"] == mqtt_time
    assert report["freshness"]["last_explicit_online"] == {
        "source": "mqtt",
        "value": False,
        "received_at": mqtt_time,
    }


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        (DEV_TOPIC, {"_raw": "ff"}),
        (DEV_TOPIC, {"_value": [1, 2]}),
        (DEV_TOPIC, {"status": {}}),
        (DEV_TOPIC, {"status": "invalid"}),
        (DEV_TOPIC, {"timestamp": 12356, "status": {"online": None}}),
        (DEV_TOPIC, {"status": {"timestamp": 12356}}),
        (DEV_TOPIC, {"onlineChange": {"online": []}}),
        (DEV_TOPIC, {"onlineChange": {"online": "unknown"}}),
        (DEV_TOPIC, {"online": {"arbitrary": 0}}),
        (f"eu/eu_{DISHWASHER_CODE}/unexpected-private-topic", {"status": {"power": "0"}}),
        ("eu/eu_another-account/dev", {"status": {"power": "0"}}),
    ],
)
async def test_link_only_frames_do_not_update_cached_status(
    hass: HomeAssistant,
    freezer,
    setup_at_known_time,
    config_entry: MockConfigEntry,
    push,
    topic,
    payload,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    before = device_report(coordinator, DISHWASHER_CODE)
    freezer.move_to(PUSH_TIME)
    await push(topic, payload)
    after = device_report(coordinator, DISHWASHER_CODE)
    assert after["status"] == before["status"]
    assert after["state_online"] is True
    assert after["freshness"]["last_explicit_online"] == before["freshness"]["last_explicit_online"]
    assert after["freshness"]["last_status_at"] == POLL_TIME
    assert after["freshness"]["last_status_push_at"] is None
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["coordinator"]["last_push"] == PUSH_TIME
    assert "unexpected-private-topic" not in json.dumps(diagnostics)
    assert "another-account" not in json.dumps(diagnostics)


async def test_status_received_before_the_first_http_snapshot_has_receipt_provenance(
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
    push,
) -> None:
    cloud.add_lamp()
    del cloud.states[DISHWASHER_CODE]
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    assert device_report(coordinator, DISHWASHER_CODE)["status"] is None

    freezer.move_to(PUSH_TIME)
    await push(DEV_TOPIC, {"status": {"power": "0", "online": 0}})

    report = device_report(coordinator, DISHWASHER_CODE)
    assert report["status"] is None
    assert report["state_online"] is None
    freshness = report["freshness"]
    assert freshness["state_source"] is None
    assert freshness["online_source"] is None
    assert freshness["last_poll_at"] is None
    assert freshness["last_status_at"] == PUSH_TIME
    assert freshness["last_status_push_at"] == PUSH_TIME
    assert freshness["last_explicit_online"] == {
        "source": "mqtt",
        "value": False,
        "received_at": PUSH_TIME,
    }


@pytest.mark.parametrize("flag", [[], "unknown"])
async def test_http_malformed_online_has_default_provenance(
    flag,
    cloud: FakeCloud,
    freezer,
    setup_integration,
    config_entry: MockConfigEntry,
) -> None:
    cloud.set_attr(DISHWASHER_CODE, online=flag)
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    report = device_report(config_entry.runtime_data.coordinator, DISHWASHER_CODE)
    assert report["state_online"] is True
    assert report["freshness"]["online_source"] == "http_default"
    assert report["freshness"]["last_explicit_online"] is None


async def test_capture_keeps_redacted_frame_metadata_at_receive_time(
    hass: HomeAssistant,
    freezer,
    setup_at_known_time,
    config_entry: MockConfigEntry,
    mqtt_spy: MqttSpy,
) -> None:
    appliance = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, DISHWASHER_CODE)})
    assert appliance is not None
    freezer.move_to(PUSH_TIME)
    mqtt_spy.last.deliver(DEV_TOPIC, {"status": {"unmodelledKey": "7"}}, retain=True)
    freezer.move_to(LATER_TIME)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "capture_snapshot", {"device_id": appliance.id, "slot": "a"}, blocking=True
    )
    coordinator = config_entry.runtime_data.coordinator
    snapshot = coordinator.snapshots.export(DISHWASHER_CODE)["a"]
    assert snapshot["status"]["unmodelledKey"] == "7"
    saved = snapshot["freshness"]
    assert saved["state_source"] == "mqtt"
    assert saved["last_status_at"] == PUSH_TIME
    assert saved["last_status_frame"]["received_at"] == PUSH_TIME
    assert saved["last_status_frame"]["channel"] == "dev"
    assert saved["last_status_frame"]["retain"] is True
    assert DISHWASHER_CODE not in json.dumps(saved)


@pytest.mark.parametrize("old_event", ["broker_connected", "broker_disconnected"])
async def test_queued_events_from_replaced_generation_are_ignored(
    hass: HomeAssistant,
    freezer,
    setup_at_known_time,
    config_entry: MockConfigEntry,
    mqtt_spy: MqttSpy,
    old_event,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    old = mqtt_spy.last
    generation = object()
    replacement = coordinator._make_push_client(
        endpoint="replacement.invalid",
        port=8883,
        client_id="replacement",
        ssl_context=old.ssl_context,
        generation=generation,
    )
    # Give the late event the opposite link state to the newly activated client.
    if old_event == "broker_disconnected":
        replacement.broker_connected()
    await hass.async_block_till_done()
    assert coordinator.push_connected is True  # Allocation leaves the old client active.
    freezer.move_to(PUSH_TIME)
    getattr(old, old_event)()
    old.deliver(DEV_TOPIC, {"status": {"power": "0"}})
    coordinator._activate_push(replacement, generation)
    await hass.async_block_till_done()

    assert coordinator.push_connected is (old_event == "broker_disconnected")
    assert coordinator.last_push is None
    assert device_report(coordinator, DISHWASHER_CODE)["freshness"]["last_status_at"] == POLL_TIME


async def test_frames_and_link_events_queued_before_shutdown_are_discarded(
    hass: HomeAssistant,
    freezer,
    setup_at_known_time,
    config_entry: MockConfigEntry,
    mqtt_spy: MqttSpy,
) -> None:
    coordinator = config_entry.runtime_data.coordinator
    broker = mqtt_spy.last
    before = coordinator.data[DISHWASHER_CODE]
    freezer.move_to(PUSH_TIME)
    broker.deliver(DEV_TOPIC, {"status": {"power": "0"}})
    broker.broker_connected()
    await coordinator.async_shutdown()
    await hass.async_block_till_done()

    assert coordinator.push_connected is False
    assert coordinator.last_push is None
    assert coordinator.data[DISHWASHER_CODE] is before

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    new_coordinator = config_entry.runtime_data.coordinator
    broker.broker_connected()
    broker.deliver(DEV_TOPIC, {"status": {"power": "0"}})
    broker.broker_disconnected()
    await hass.async_block_till_done()
    assert coordinator.last_push is None
    assert coordinator.push_connected is False
    assert new_coordinator.last_push is None
    assert new_coordinator.push_connected is True


@pytest.mark.parametrize("newer", ["http", "mqtt", "optimistic"])
async def test_delayed_active_status_preserves_newer_values_and_provenance(
    newer, freezer, setup_at_known_time, config_entry, cloud, push
):
    owner = config_entry.runtime_data.coordinator
    freezer.move_to(LATER_TIME)
    if newer == "http":
        cloud.set_attr(DISHWASHER_CODE, power="1", online=1)
        await owner.async_refresh_now()
    elif newer == "mqtt":
        await push(DEV_TOPIC, {"status": {"power": "1", "online": 1}})
    else:
        await owner.async_send_instruction(DISHWASHER_CODE, {"power": "1", "online": "1"})
    freezer.move_to(PUSH_TIME)  # Receive time carried by a delayed Paho callback.
    await push(DEV_TOPIC, {"status": {"power": "0", "online": 0, "earlier": "seen"}})
    state = owner.data[DISHWASHER_CODE]
    assert state.online and state.get("power") == "1"
    assert state.get("earlier") == (None if newer == "http" else "seen")
    fresh = owner.freshness.export(DISHWASHER_CODE)
    assert fresh["state_source"] == newer and fresh["online_source"] == newer
    assert fresh["last_status_push_at"] == (LATER_TIME if newer == "mqtt" else PUSH_TIME)
    assert fresh["last_explicit_online"]["value"] is (newer != "optimistic")


async def test_only_current_devices_can_suppress_polling(
    freezer, setup_integration, config_entry, cloud, push
):
    cloud.add_lamp()
    freezer.move_to(POLL_TIME)
    assert await setup_integration()
    owner = config_entry.runtime_data.coordinator
    retired = f"eu/eu_{LAMP_CODE}/dev"
    await push(retired, {"status": {"power": "1"}})
    assert not owner._push_is_healthy()
    cloud.devices = [d for d in cloud.devices if d["thingCode"] != LAMP_CODE]
    await owner.async_scan_devices()
    await push(retired, {"status": {"power": "1"}})
    await push("eu/eu_unknown/dev", {"status": {"power": "1"}})
    assert not owner._push_is_healthy()
    queries = cloud.calls(cloud.QUERY)
    await owner.async_refresh()
    assert cloud.calls(cloud.QUERY) == queries + 1
    await push(DEV_TOPIC, {"status": {"washingState": "2"}})
    await owner.async_refresh()
    assert cloud.calls(cloud.QUERY) == queries + 1


async def test_cooperative_heartbeat_after_scheduled_poll_leaves_account_idle(
    setup_integration, config_entry, cloud, push
):
    assert await setup_integration()
    owner = config_entry.runtime_data.coordinator
    await owner.async_set_mode(MODE_COOPERATIVE)
    calls = len(cloud.requests)
    await owner.async_refresh()
    await push(f"eu/eu_{DISHWASHER_CODE}/hbt", {})
    assert len(cloud.requests) == calls


@pytest.mark.parametrize("failure", ["cloud_error", "expired"])
async def test_failed_automatic_poll_cannot_resume_account_io_after_mode_switch(
    failure, setup_integration, config_entry, hass, cloud, monkeypatch, push
):
    if failure == "expired":
        cloud.add_lamp()  # A second query or an auth retry would also spend the account.
    assert await setup_integration()
    owner = config_entry.runtime_data.coordinator
    started, release = asyncio.Event(), asyncio.Event()
    real_send = httpx.AsyncClient.send
    attempts = []

    async def hold_first_query(client, request, **kwargs):
        attempts.append(request.url.path)
        if not started.is_set() and "/appliance/query/" in request.url.path:
            started.set()
            await release.wait()
            code = 12001 if failure == "expired" else 99999
            return httpx.Response(200, json={"code": code}, request=request)
        return await real_send(client, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", hold_first_query)
    polling = asyncio.create_task(owner.async_refresh())
    try:
        await asyncio.wait_for(started.wait(), 2)
        await owner.async_set_mode(MODE_COOPERATIVE)
    finally:
        release.set()
        await polling
    await push(f"eu/eu_{DISHWASHER_CODE}/hbt", {})
    await hass.async_block_till_done()
    assert len(attempts) == 1
    assert owner.data[DISHWASHER_CODE].online
    await owner.async_refresh_now()
    assert any("/statistics/" in path for path in attempts[1:])
    assert any("/appliance/query/" in path for path in attempts[1:])


async def test_switch_cancels_automatic_consumption_before_auth_retry(
    setup_integration, config_entry, hass, cloud, monkeypatch, mqtt_spy
):
    assert await setup_integration()
    owner = config_entry.runtime_data.coordinator
    started, release = asyncio.Event(), asyncio.Event()
    real_send = httpx.AsyncClient.send
    attempts = []

    async def hold_first_report(client, request, **kwargs):
        attempts.append(request.url.path)
        if not started.is_set() and "/statistics/" in request.url.path:
            started.set()
            await release.wait()
            return httpx.Response(200, json={"code": 12001}, request=request)
        return await real_send(client, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", hold_first_report)
    owner._consumption_pending = True
    mqtt_spy.last.deliver(f"eu/eu_{DISHWASHER_CODE}/hbt", {})
    try:
        await asyncio.wait_for(started.wait(), 2)
        before = len(attempts)
        await owner.async_set_mode(MODE_COOPERATIVE)
    finally:
        release.set()
        await hass.async_block_till_done()
    assert len(attempts) == before
