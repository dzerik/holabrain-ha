"""Administrator console boundaries with the real cloud client and controlled broker."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.holabrain.aiodollin.trace import TraceEvent
from custom_components.holabrain.aiodollin.transport.mqtt import MqttClient
from custom_components.holabrain.const import DOMAIN
from custom_components.holabrain.debug import get_debug_manager

from .conftest import DISHWASHER_CODE


async def call(hass, service, entry=None, **data):
    assert hass.services.has_service(DOMAIN, service)
    if entry is not None:
        data["config_entry_id"] = entry.entry_id
    result = await hass.services.async_call(
        DOMAIN,
        service,
        data,
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    return result


def frame(value=1):
    return TraceEvent(
        dt_util.utcnow(), "mqtt", "rx", "in", data=json.dumps({"value": value}).encode()
    )


async def published(broker, count=1):
    async with asyncio.timeout(2):
        while len(broker.publishes) < count:
            await asyncio.sleep(0)


@pytest.mark.parametrize(
    "service,data",
    [
        ("debug_info", {}),
        ("debug_capture", {"action": "start"}),
        ("mqtt_publish", {"topic": "custom/topic", "payload": "{}"}),
        ("mqtt_subscription_probe", {}),
    ],
)
async def test_every_debug_service_rejects_nonadmin_without_io(
    hass,
    setup_integration,
    config_entry,
    cloud,
    mqtt_spy,
    hass_admin_user,
    service,
    data,
):
    assert await setup_integration()
    assert hass.services.has_service(DOMAIN, service)
    viewer = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_USER])
    assert not viewer.is_admin
    before = len(cloud.requests)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            dict(data, config_entry_id=config_entry.entry_id),
            blocking=True,
            return_response=True,
            context=Context(user_id=viewer.id),
        )
    assert len(cloud.requests) == before
    assert not mqtt_spy.last.publishes


async def test_cached_reads_capture_and_export_do_not_spend_account_requests(
    hass,
    setup_integration,
    config_entry,
    cloud,
):
    assert await setup_integration()
    await config_entry.runtime_data.coordinator.async_set_mode("cooperative")
    before = len(cloud.requests)
    accounts = await call(hass, "debug_info")
    assert accounts["entries"][0]["entry_id"] == config_entry.entry_id
    await call(hass, "debug_capture", config_entry, action="start")
    info = await call(hass, "debug_info", config_entry)
    assert info["capture"]["active"]
    assert info["status"]["mqtt_connected"]
    assert info["devices"][0]["device_id"]
    assert info["topics"]
    exported = await call(hass, "debug_info", config_entry, export=True)
    assert set(exported) == {"journal"}
    assert "topics" not in exported
    await call(hass, "debug_capture", config_entry, action="stop")
    assert len(cloud.requests) == before


async def test_real_http_pairs_redact_bodies_and_exclude_authentication(
    hass,
    setup_integration,
    config_entry,
    cloud,
):
    assert await setup_integration()
    await call(hass, "debug_capture", config_entry, action="start")
    client = config_entry.runtime_data.client
    cloud.token = "auth-token-canary"
    await client.async_login()
    await client.async_refresh_token()
    await client.certificates.async_create()
    cloud.capabilities["MODEL001"] = [{"accessToken": "dict-canary"}, "power_wash"]
    await call(hass, "inspect_model", config_entry, model="MODEL001", device_type="0xE1")
    cloud.states[DISHWASHER_CODE]["accessToken"] = "state-canary"
    await client.devices.async_get_state(DISHWASHER_CODE)
    await client.devices.async_send_instruction(
        DISHWASHER_CODE,
        {"power": "0", "password": "command-canary"},
    )
    # MockTransport does not yield to the loop as a real socket would.
    await asyncio.sleep(0)
    result = await call(hass, "debug_info", config_entry, export=True)
    wire = json.dumps(result)
    for secret in ("canary", cloud.password, "-----BEGIN", DISHWASHER_CODE):
        assert secret not in wire
    events = result["journal"]["events"]
    pairs = {}
    for event in events:
        if event.get("exchange_id"):
            pairs.setdefault(event["exchange_id"], []).append(event)
    assert len(pairs) >= 6
    model_pair = next(pair for pair in pairs.values() if pair[0].get("model") == "MODEL001")
    assert [event["kind"] for event in model_pair] == ["request", "response"]
    assert model_pair[0]["body"] == {"model": "MODEL001"}
    assert model_pair[1]["body"]["data"]
    device_pairs = [pair for pair in pairs.values() if pair[0].get("device_ref")]
    assert len(device_pairs) == 2
    assert all("body" in event for pair in device_pairs for event in pair)
    for pair in pairs.values():
        if "login" in pair[0]["path"] or "token" in pair[0]["path"] or "cert" in pair[0]["path"]:
            assert all("body" not in event for event in pair)


@pytest.mark.parametrize("period", ["day", "month", "year"])
async def test_statistics_bodies_are_visible_redacted_and_scoped_to_the_appliance(
    hass, setup_integration, config_entry, cloud, period,
):
    assert await setup_integration()
    cloud.set_consumption(DISHWASHER_CODE, period, energy=12.5, water=240.0)
    cloud.consumption[(DISHWASHER_CODE, period)]["accessToken"] = "statistics-secret-canary"
    await call(hass, "debug_capture", config_entry, action="start")
    await config_entry.runtime_data.client.statistics.async_report(DISHWASHER_CODE, period)
    await asyncio.sleep(0)
    result = await call(hass, "debug_info", config_entry, export=True)
    pair = [event for event in result["journal"]["events"]
            if event["path"] == f"/v1/statistics/data/report/{period}"]
    assert [event["kind"] for event in pair] == ["request", "response"]
    assert pair[0]["exchange_id"] == pair[1]["exchange_id"]
    assert pair[0]["device_ref"] == pair[1]["device_ref"]
    assert pair[0]["body"]["thingCode"] != DISHWASHER_CODE
    assert pair[1]["body"]["data"]["totalEnergy"] == 12.5
    assert pair[1]["body"]["data"]["totalWater"] == 240.0
    assert "statistics-secret-canary" not in json.dumps(pair)
    assert DISHWASHER_CODE not in json.dumps(pair)


@pytest.mark.parametrize("template", ["eu/midea/dev/{}", "eu/eu_{}/telemetry/nested"])
async def test_diagnostic_topic_frames_keep_the_appliance_filter(
    hass, setup_integration, config_entry, push, template,
):
    assert await setup_integration()
    await call(hass, "debug_capture", config_entry, action="start")
    await push(template.format(DISHWASHER_CODE), {"unverified": {"power": "0"}})
    info = await call(hass, "debug_info", config_entry)
    frame = next(event for event in info["journal"]["events"] if event["kind"] == "rx")
    assert frame["device_ref"] == info["devices"][0]["device_ref"]
    assert DISHWASHER_CODE not in json.dumps(frame)


async def test_trace_and_topic_index_are_isolated_between_entries(
    hass,
    setup_integration,
    config_entry,
    cloud,
    mqtt_spy,
):
    assert await setup_integration()
    other = MockConfigEntry(
        domain=DOMAIN, title="Other", unique_id="other", data=dict(config_entry.data)
    )
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    await call(hass, "debug_capture", config_entry, action="start")
    await call(hass, "debug_capture", other, action="start")
    cloud.capabilities["MODEL001"] = ["power_wash"]
    await call(hass, "inspect_model", other, model="MODEL001", device_type="0xE1")
    assert mqtt_spy.last is other.runtime_data.coordinator._mqtt
    await hass.async_add_executor_job(
        lambda: mqtt_spy.last.deliver("custom/observed", {"token": "canary", "ok": 1})
    )
    first = await call(hass, "debug_info", config_entry)
    second = await call(hass, "debug_info", other)
    assert not first["journal"]["events"]
    assert any(e.get("model") == "MODEL001" for e in second["journal"]["events"])
    assert "custom/observed" not in [t["topic"] for t in first["topics"]]
    assert "custom/observed" in [t["topic"] for t in second["topics"]]
    assert "custom/observed" not in json.dumps(second["journal"])
    generation = second["journal"]["generation"]
    await call(hass, "debug_capture", config_entry, action="clear")
    assert (await call(hass, "debug_info", other))["journal"]["generation"] == generation


async def test_starting_active_capture_preserves_expiry_topics_and_queued_frames(
    hass, setup_integration, config_entry,
):
    assert await setup_integration()
    manager = get_debug_manager(hass)
    binding = manager.bind_entry(config_entry.entry_id)
    first = manager.start(config_entry.entry_id, duration_minutes=1)
    binding.emit(TraceEvent(
        dt_util.utcnow(), "mqtt", "rx", "in", topic="demo/device/dev", data=b'{"value":1}',
    ))
    await hass.async_block_till_done()
    topics = manager.journal.topics(config_entry.entry_id)
    assert topics == ("demo/device/dev",)
    binding.emit(frame(2))
    repeated = manager.start(config_entry.entry_id, duration_minutes=15)
    await hass.async_block_till_done()
    assert repeated == first
    assert manager.journal.topics(config_entry.entry_id) == topics
    assert [
        event["body"]["value"]
        for event in manager.info(config_entry.entry_id)["journal"]["events"]
    ] == [1, 2]


async def test_session_owner_expiry_clear_and_unload_drop_queued_callbacks(
    hass,
    setup_integration,
    config_entry,
):
    assert await setup_integration()
    manager = get_debug_manager(hass)
    binding = manager.bind_entry(config_entry.entry_id)
    manager.start(config_entry.entry_id, duration_minutes=1)
    binding.emit(frame(1))
    manager.stop(config_entry.entry_id)
    manager.start(config_entry.entry_id, duration_minutes=1)
    await hass.async_block_till_done()
    assert not manager.info(config_entry.entry_id)["journal"]["events"]
    binding.emit(frame(2))
    manager.clear(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not manager.info(config_entry.entry_id)["journal"]["events"]
    replacement = manager.bind_entry(config_entry.entry_id)
    manager.start(config_entry.entry_id, duration_minutes=1)
    binding.emit(frame(3))
    replacement.emit(frame(4))
    await hass.async_block_till_done()
    assert [
        e["body"]["value"] for e in manager.info(config_entry.entry_id)["journal"]["events"]
    ] == [4]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    replacement.emit(frame(5))
    await hass.async_block_till_done()
    assert not manager.info(config_entry.entry_id)["capture"]["active"]
    assert len(manager.info(config_entry.entry_id)["journal"]["events"]) == 1
    manager.start(config_entry.entry_id)
    replacement.emit(frame(6))
    await replacement.async_close()
    await hass.async_block_till_done()
    assert not manager.info(config_entry.entry_id)["capture"]["active"]
    assert len(manager.info(config_entry.entry_id)["journal"]["events"]) == 1


async def test_closing_an_old_binding_preserves_new_owner_topics(
    hass,
    setup_integration,
    config_entry,
):
    assert await setup_integration()
    manager = get_debug_manager(hass)
    old = manager.bind_entry(config_entry.entry_id)
    new = manager.bind_entry(config_entry.entry_id)
    manager.start(config_entry.entry_id)
    new.emit(TraceEvent(dt_util.utcnow(), "mqtt", "rx", "in", topic="observed/new", data=b"{}"))
    await asyncio.sleep(0)
    await old.async_close()
    info = manager.info(config_entry.entry_id)
    assert info["capture"]["active"]
    assert "observed/new" in [topic["topic"] for topic in info["topics"]]
    await new.async_close()


async def test_failed_setup_does_not_leave_a_capture_owner_or_live_timer(
    hass,
    setup_integration,
    config_entry,
    cloud,
):
    cloud.fail_next(cloud.DEVICES, {"code": 3110, "msg": "offline"})
    assert not await setup_integration()
    manager = get_debug_manager(hass)
    assert not manager.info(None)["entries"][0]["loaded"]
    with pytest.raises(ServiceValidationError):
        manager.start(config_entry.entry_id)


@pytest.mark.parametrize(
    "payload,format_name,expected",
    [
        (' { "power": 0 } ', "json", b'{"power":0}'),
        ("точно\n", "text", "точно\n".encode()),
        ("", "text", b""),
    ],
)
@pytest.mark.parametrize("qos", [0, 1, 2])
async def test_publish_uses_active_connection_and_preserves_device_observations(
    hass,
    setup_integration,
    config_entry,
    cloud,
    mqtt_spy,
    payload,
    format_name,
    expected,
    qos,
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    before = dict(coordinator.data)
    freshness = coordinator.freshness.export(DISHWASHER_CODE)
    snapshot = coordinator.snapshots.export(DISHWASHER_CODE)
    calls = len(cloud.requests)
    topic = (await call(hass, "debug_info", config_entry))["topics"][0]["topic"]
    result = await call(
        hass,
        "mqtt_publish",
        config_entry,
        topic=topic,
        payload=payload,
        payload_format=format_name,
        qos=qos,
        retain=True,
    )
    assert result["delivery"] == ("network_sent" if qos == 0 else "broker_acknowledged")
    assert mqtt_spy.last.publishes == [(topic, expected, qos, True)]
    assert len(mqtt_spy.instances) == 1
    assert len(cloud.requests) == calls
    assert coordinator.data == before
    assert coordinator.freshness.export(DISHWASHER_CODE) == freshness
    assert coordinator.snapshots.export(DISHWASHER_CODE) == snapshot


@pytest.mark.parametrize(
    "fields",
    [
        {"topic": "wild/#"},
        {"topic": "wild/+"},
        {"topic": ""},
        {"topic": "nul\0"},
        {"topic": "x" * 1025},
        {"payload": "not-json"},
        {"payload": "x" * 65537, "payload_format": "text"},
        {"qos": 3},
        {"config_entry_id": "missing"},
    ],
    ids=["hash", "plus", "empty", "nul", "topic-size", "json", "payload-size", "qos", "entry"],
)
async def test_invalid_publish_never_reaches_broker_or_cloud(
    hass,
    setup_integration,
    config_entry,
    cloud,
    mqtt_spy,
    fields,
):
    assert await setup_integration()
    data = {
        "config_entry_id": config_entry.entry_id,
        "topic": "custom/topic",
        "payload": "{}",
    } | fields
    before = len(cloud.requests)
    with pytest.raises((ServiceValidationError, ValueError, vol.Invalid)):
        await call(hass, "mqtt_publish", **data)
    assert len(cloud.requests) == before
    assert not mqtt_spy.last.publishes


async def test_busy_replacement_disconnect_timeout_and_unload_are_bounded(
    hass,
    setup_integration,
    config_entry,
    mqtt_spy,
    monkeypatch,
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    broker = mqtt_spy.last
    broker.auto_publish_ack = False
    first = asyncio.create_task(coordinator.async_publish_mqtt("custom/topic", b"one"))
    await published(broker)
    with pytest.raises(ServiceValidationError, match=r"busy|progress"):
        await coordinator.async_publish_mqtt("custom/topic", b"two")
    # A prepared candidate must not become the sender until explicitly activated.
    candidate = coordinator._make_push_client(
        endpoint="broker.invalid",
        port=8883,
        client_id="candidate",
        ssl_context=broker.ssl_context,
        generation=object(),
    )
    assert not candidate.publishes
    coordinator._activate_push(candidate, object())
    broker.ack_publish()
    with pytest.raises(ServiceValidationError, match=r"unknown|confirm"):
        await first
    candidate.broker_connected()
    coordinator._set_push_connected(True)
    candidate.auto_publish_ack = False
    monkeypatch.setattr("custom_components.holabrain.coordinator.MQTT_PUBLISH_TIMEOUT", 0.01)
    with pytest.raises(ServiceValidationError, match=r"unknown|confirm"):
        await coordinator.async_publish_mqtt("custom/topic", b"timeout")
    candidate.broker_disconnected()
    with pytest.raises(ServiceValidationError, match="connect"):
        await coordinator.async_publish_mqtt("custom/topic", b"offline")
    candidate.broker_connected()
    coordinator._set_push_connected(True)
    monkeypatch.setattr("custom_components.holabrain.coordinator.MQTT_PUBLISH_TIMEOUT", 1)
    pending = asyncio.create_task(coordinator.async_publish_mqtt("custom/topic", b"closing"))
    await published(candidate, 2)
    closing = asyncio.create_task(coordinator.async_shutdown())
    await asyncio.sleep(0)
    assert not closing.done()
    candidate.ack_publish()
    await closing
    with pytest.raises(ServiceValidationError, match=r"unknown|confirm"):
        await pending
    assert len(broker.publishes) == 1
    broker.disconnect()


async def test_real_transport_callbacks_reach_journal_and_subscription_status(
    hass, setup_integration, config_entry,
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    manager = get_debug_manager(hass)
    manager.start(config_entry.entry_id)
    paho = MagicMock()
    paho.subscribe.return_value = (0, 7)
    generation = object()
    with (
        patch("custom_components.holabrain.coordinator.MqttClient", MqttClient),
        patch("paho.mqtt.client.Client", return_value=paho),
    ):
        candidate = coordinator._make_push_client(
            endpoint="broker.invalid", port=8883, client_id="test",
            ssl_context=MagicMock(), generation=generation,
        )
    old = coordinator._activate_push(candidate, generation)
    old.disconnect()
    topic = f"eu/eu_{DISHWASHER_CODE}/dev"

    def receive():
        candidate.set_subscriptions({topic})
        paho.on_connect(paho, None, {}, 0, None)
        paho.on_subscribe(paho, None, 7, [0], None)
        paho.on_log(paho, None, 16, "Received PINGRESP")
        paho.on_message(paho, None, SimpleNamespace(
            topic=topic, payload=b'{"power":"0"}', retain=False, qos=0, mid=9,
        ))

    await hass.async_add_executor_job(receive)
    await hass.async_block_till_done()
    info = manager.info(config_entry.entry_id)
    assert info["status"]["mqtt"]["subscriptions"]["acknowledged"] == 1
    assert info["status"]["mqtt"]["messages_received"] == 1
    mqtt_events = [event for event in info["journal"]["events"] if event["kind"] != "link"]
    assert [event["kind"] for event in mqtt_events] == [
        "subscribe", "connect", "suback", "pingresp", "rx",
    ]
    assert mqtt_events[-1]["body"] == {"power": "0"}


async def test_mqtt_trace_cannot_cross_capture_restart_or_client_generation(
    hass,
    setup_integration,
    config_entry,
    mqtt_spy,
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    manager = get_debug_manager(hass)
    manager.start(config_entry.entry_id)
    broker = mqtt_spy.last
    broker.deliver("old/session", {"value": 1})
    manager.stop(config_entry.entry_id)
    manager.start(config_entry.entry_id)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not manager.info(config_entry.entry_id)["journal"]["events"]
    broker.deliver("old/client", {"value": 2})
    token = object()
    candidate = coordinator._make_push_client(
        endpoint="broker.invalid",
        port=8883,
        client_id="candidate",
        ssl_context=broker.ssl_context,
        generation=token,
    )
    candidate.deliver("candidate/before", {"value": 3})
    coordinator._activate_push(candidate, token)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not [
        event
        for event in manager.info(config_entry.entry_id)["journal"]["events"]
        if event["kind"] == "rx"
    ]
    await hass.async_add_executor_job(lambda: candidate.deliver("new/client", {"value": 4}))
    await asyncio.sleep(0)
    assert [
        event["body"]["value"]
        for event in manager.info(config_entry.entry_id)["journal"]["events"]
        if event["kind"] == "rx"
    ] == [4]
    broker.disconnect()


async def test_cancelled_publish_keeps_busy_slot_until_its_bounded_wait_finishes(
    hass,
    setup_integration,
    config_entry,
    mqtt_spy,
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    broker = mqtt_spy.last
    broker.auto_publish_ack = False
    task = asyncio.create_task(coordinator.async_publish_mqtt("custom/topic", b"message"))
    await published(broker)
    task.cancel()
    await asyncio.sleep(0)
    with pytest.raises(ServiceValidationError, match=r"busy|progress"):
        await coordinator.async_publish_mqtt("custom/topic", b"next")
    broker.ack_publish()
    with pytest.raises(asyncio.CancelledError):
        await task
    broker.auto_publish_ack = True
    assert (await coordinator.async_publish_mqtt("custom/topic", b"next"))[
        "delivery"
    ] == "network_sent"


@pytest.mark.parametrize("qos", [True, 1.5, "invalid"])
async def test_invalid_qos_types_cannot_reach_the_broker(
    hass,
    setup_integration,
    config_entry,
    mqtt_spy,
    qos,
):
    assert await setup_integration()
    with pytest.raises((ServiceValidationError, vol.Invalid)):
        await call(hass, "mqtt_publish", config_entry, topic="custom/topic", payload="{}", qos=qos)
    assert not mqtt_spy.last.publishes


async def test_rejected_publish_reports_safe_numeric_transport_code(
    hass,
    setup_integration,
    config_entry,
    mqtt_spy,
):
    from custom_components.holabrain.aiodollin.exceptions import MqttPublishError

    assert await setup_integration()
    mqtt_spy.last.publish_error = MqttPublishError(15)
    with pytest.raises(ServiceValidationError) as error:
        await call(hass, "mqtt_publish", config_entry, topic="custom/topic", payload="{}")
    assert error.value.translation_key == "debug_publish_rejected"
    assert error.value.translation_placeholders == {"code": "15"}


async def test_deferred_observer_failure_never_logs_raw_event_or_breaks_state(
    hass,
    setup_integration,
    config_entry,
    push,
    monkeypatch,
    caplog,
):
    assert await setup_integration()
    await call(hass, "debug_capture", config_entry, action="start")
    coordinator = config_entry.runtime_data.coordinator

    def broken(event):
        raise RuntimeError("sanitizer failed")

    monkeypatch.setattr("custom_components.holabrain.debug.sanitize_trace", broken)
    caplog.clear()
    await push(
        coordinator.client.dev_topic(DISHWASHER_CODE), {"power": "1", "token": "observer-canary"}
    )
    assert coordinator.data[DISHWASHER_CODE].attributes["power"] == "1"
    assert "observer-canary" not in caplog.text
    assert not (await call(hass, "debug_info", config_entry, export=True))["journal"]["events"]
