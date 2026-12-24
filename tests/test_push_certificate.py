"""Offline registration, broker acknowledgments and cancellation during certificate renewal."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from paho.mqtt.client import MQTT_ERR_NO_CONN, MQTT_ERR_SUCCESS
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.holabrain.aiodollin.transport.mqtt import MqttClient
from custom_components.holabrain.aiodollin.transport.ssl import build_client_ssl_context
from custom_components.holabrain.const import CONF_MODE, MODE_COOPERATIVE, MODE_EXCLUSIVE
from custom_components.holabrain.coordinator import cert_file_paths
from custom_components.holabrain.diagnostics import async_get_config_entry_diagnostics
from tests.certificate_material import material
from tests.conftest import BOILER_CODE, DISHWASHER_CODE, LAMP_CODE


class Wire:
    """The broker decides when to accept the connection and each subscription."""

    def __init__(self, client_id):
        self.client_id = client_id
        self.connected = False
        self.closed = False
        self.topics = {}
        self.unsubscribed = set()
        self.auto = False

    def tls_set_context(self, ctx):
        pass

    def reconnect_delay_set(self, **kwargs):
        pass

    def connect_async(self, *args, **kwargs):
        pass

    def loop_start(self):
        if self.auto:
            self.connack()

    def connack(self, code="Success"):
        self.connected = code == "Success"
        self.on_connect(self, None, {}, ReasonCode(PacketTypes.CONNACK, code), None)

    def subscribe(self, topic, qos):
        if not self.connected:
            return MQTT_ERR_NO_CONN, None
        mid = len(self.topics) + 1
        self.topics[mid] = topic
        return MQTT_ERR_SUCCESS, mid

    def unsubscribe(self, topic):
        self.unsubscribed.add(topic)
        return MQTT_ERR_SUCCESS, None

    def ack(self, mid, success=True):
        result = ReasonCode(PacketTypes.SUBACK, "Granted QoS 0" if success else "Unspecified error")
        self.on_subscribe(self, None, mid, [result], None)

    def deliver(self, code, attributes, *, retain=False):
        self.on_message(
            self,
            None,
            SimpleNamespace(
                topic=f"eu/eu_{code}/dev",
                retain=retain,
                payload=json.dumps({"status": attributes}).encode(),
            ),
        )

    def disconnect(self):
        self.connected = False
        self.on_disconnect(self, None, {}, 0, None)

    def loop_stop(self):
        self.closed = True


@pytest.fixture
async def wires(patched_cloud, setup_integration):
    now = datetime.now(UTC)
    cert, key = material(now - timedelta(days=1), now + timedelta(days=7))
    patched_cloud.certificate.update(certificatePem=cert, privateKey=key)
    instances = []
    started = asyncio.Event()

    def build(**kwargs):
        wire = Wire(kwargs["client_id"])
        wire.auto = not instances
        instances.append(wire)
        if len(instances) > 1:
            started.set()
        return wire

    with (
        patch("paho.mqtt.client.Client", build),
        patch(
            "custom_components.holabrain.coordinator.build_client_ssl_context",
            build_client_ssl_context,
        ),
        patch("custom_components.holabrain.coordinator.MqttClient", MqttClient),
    ):
        assert await setup_integration()
        yield instances, started


async def report(hass, entry):
    diag = await async_get_config_entry_diagnostics(hass, entry)
    return diag["coordinator"]["push_certificate"]


async def test_swap_waits_for_current_inventory_and_ignores_late_old_callbacks(
    wires, hass, config_entry, cloud, tmp_path
):
    brokers, started = wires
    old = brokers[0]
    coordinator = config_entry.runtime_data.coordinator
    initial = await report(hass, config_entry)
    assert initial["expires_at"] and initial["next_attempt_at"]
    original = {p: p.read_bytes() for p in (tmp_path / ".storage").glob("*.key")}
    assert len(original) == 1
    now = datetime.now(UTC)
    cert, key = material(now, now + timedelta(days=21))
    cloud.certificate.update(certificatePem=cert, privateKey=key)
    task = coordinator.push_certificate.request_renewal()
    assert coordinator.push_certificate.request_renewal() is task
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    assert candidate.client_id != old.client_id
    assert old.connected and not task.done()
    candidate.connack()
    original_topics = dict(candidate.topics)
    assert len(original_topics) == 5
    required = set(coordinator.client.push_topics(DISHWASHER_CODE))
    required_mids = [mid for mid, topic in original_topics.items() if topic in required]
    for mid in required_mids[:-1]:
        candidate.ack(mid)
    await asyncio.sleep(0)
    assert not old.closed
    assert all(p.read_bytes() == contents for p, contents in original.items())
    cloud.add_lamp()
    await coordinator.async_scan_devices()
    candidate.ack(required_mids[-1])
    async with asyncio.timeout(2):
        while len(candidate.topics) < 10:
            await asyncio.sleep(0)
    assert not old.closed
    assert set(coordinator.client.push_topics(LAMP_CODE)) <= set(candidate.topics.values())
    for mid in candidate.topics.keys() - original_topics.keys():
        candidate.ack(mid)
    await task
    assert old.closed and candidate.connected
    assert not any(p.exists() for p in original)
    remaining = list((tmp_path / ".storage").glob("*.key"))
    assert len(remaining) == 1 and remaining[0].read_text() == key
    assert remaining[0].stat().st_mode & 0o777 == 0o600
    old.connack("Not authorized")
    await hass.async_block_till_done()
    assert coordinator.push_connected
    updated = await report(hass, config_entry)
    assert updated["last_result"] == "renewed" and updated["expires_at"] != initial["expires_at"]
    assert cloud.calls(cloud.CERTIFICATE) == 2
    cloud.add_boiler()
    await coordinator.async_scan_devices()
    assert set(coordinator.client.push_topics(BOILER_CODE)) <= set(candidate.topics.values())
    assert len(candidate.topics) == len(set(candidate.topics.values())) == 15


@pytest.mark.parametrize("fail", ["create", "connack", "suback", "timeout", "invalid", "tls"])
async def test_failed_renewal_retains_active_connection_credentials_and_retries(
    fail, wires, hass, config_entry, cloud, tmp_path, monkeypatch
):
    brokers, started = wires
    initial = await report(hass, config_entry)
    original = {p: p.read_bytes() for p in (tmp_path / ".storage").glob("*.key")}
    assert len(original) == 1
    if fail == "create":
        cloud.certificate = None
    elif fail == "invalid":
        cloud.certificate["certificatePem"] = "invalid"
    elif fail == "tls":
        cloud.certificate["privateKey"] = "invalid synthetic key"
    elif fail == "timeout":
        monkeypatch.setattr("custom_components.holabrain.push.READY_TIMEOUT", 0.02)
    task = config_entry.runtime_data.coordinator.push_certificate.request_renewal()
    if fail not in ("create", "invalid", "tls"):
        await asyncio.wait_for(started.wait(), 2)
        broker = brokers[1]
        if fail == "connack":
            broker.connack("Not authorized")
        elif fail == "suback":
            broker.connack()
            required_mid = next(
                mid for mid, topic in broker.topics.items()
                if topic.endswith(("/dev", "/hbt", "/will"))
            )
            broker.ack(required_mid, success=False)
    await asyncio.wait_for(task, 2)
    assert brokers[0].connected and all(w.closed for w in brokers[1:])
    assert {p: p.read_bytes() for p in (tmp_path / ".storage").glob("*.key")} == original
    result = await report(hass, config_entry)
    assert result["last_result"] == "failed"
    assert result["expires_at"] == initial["expires_at"]
    assert datetime.fromisoformat(result["next_attempt_at"]) > datetime.now(UTC)


@pytest.mark.parametrize("kind", ["midea", "namespace"])
async def test_optional_midea_subscription_rejection_does_not_block_renewal(
    wires, config_entry, kind,
):
    brokers, started = wires
    owner = config_entry.runtime_data.coordinator
    task = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    diagnostic = (
        f"eu/midea/dev/{DISHWASHER_CODE}" if kind == "midea"
        else f"eu/eu_{DISHWASHER_CODE}/#"
    )
    assert diagnostic in candidate.topics.values()
    for mid, topic in candidate.topics.items():
        candidate.ack(mid, success=topic != diagnostic)
    await asyncio.wait_for(task, 2)
    assert brokers[0].closed
    assert owner.push_connected
    assert owner.push_certificate.diagnostics()["last_result"] == "renewed"


@pytest.mark.parametrize(("success", "expected"), [(True, "accepted"), (False, "rejected")])
async def test_synthetic_subscription_probe_uses_active_connection_and_cleans_up(
    wires, hass, config_entry, cloud, success, expected,
):
    brokers, _started = wires
    broker = brokers[0]
    owner = config_entry.runtime_data.coordinator
    before = len(cloud.requests)
    task = hass.async_create_task(hass.services.async_call(
        "holabrain", "mqtt_subscription_probe", {"config_entry_id": config_entry.entry_id},
        blocking=True, return_response=True,
    ))
    await asyncio.sleep(0)
    probes = {mid: topic for mid, topic in broker.topics.items()
              if topic.startswith("eu/midea/dev/holabrain-probe-")}
    assert len(probes) == 1
    mid, topic = next(iter(probes.items()))
    broker.ack(mid, success=success)
    result = await task
    assert result == {"topic": topic, "result": expected}
    assert topic in broker.unsubscribed
    assert len(brokers) == 1
    assert owner._mqtt.diagnostics()["subscriptions"]["requested"] == 5
    assert len(cloud.requests) == before


async def test_synthetic_subscription_probe_timeout_is_bounded_and_removes_subscription(
    wires, hass, config_entry, monkeypatch,
):
    brokers, _started = wires
    monkeypatch.setattr("custom_components.holabrain.coordinator.MQTT_PROBE_TIMEOUT", 0.02)
    result = await hass.services.async_call(
        "holabrain", "mqtt_subscription_probe", {"config_entry_id": config_entry.entry_id},
        blocking=True, return_response=True,
    )
    assert result["result"] == "timeout"
    assert result["topic"] in brokers[0].unsubscribed
    owner = config_entry.runtime_data.coordinator
    assert owner._mqtt.diagnostics()["subscriptions"]["requested"] == 5


async def test_cancelled_subscription_probe_releases_the_busy_slot_and_removes_its_topic(
    wires, hass, config_entry, monkeypatch,
):
    brokers, _started = wires
    task = hass.async_create_task(hass.services.async_call(
        "holabrain", "mqtt_subscription_probe", {"config_entry_id": config_entry.entry_id},
        blocking=True, return_response=True,
    ))
    await asyncio.sleep(0)
    busy = await hass.services.async_call(
        "holabrain", "mqtt_subscription_probe", {"config_entry_id": config_entry.entry_id},
        blocking=True, return_response=True,
    )
    assert busy == {"topic": None, "result": "busy"}
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(brokers[0].unsubscribed) == 1
    monkeypatch.setattr("custom_components.holabrain.coordinator.MQTT_PROBE_TIMEOUT", 0.02)
    next_result = await hass.services.async_call(
        "holabrain", "mqtt_subscription_probe", {"config_entry_id": config_entry.entry_id},
        blocking=True, return_response=True,
    )
    assert next_result["result"] == "timeout"
    assert len(brokers[0].unsubscribed) == 2


async def test_cooperative_deferral_avoids_auto_requests_and_allows_reload(
    wires, hass, config_entry, cloud
):
    coordinator = config_entry.runtime_data.coordinator
    await coordinator.async_set_mode(MODE_COOPERATIVE)
    assert coordinator.push_certificate.request_renewal() is None
    result = await report(hass, config_entry)
    assert result["deferred_reason"] == "cooperative" and result["next_attempt_at"] is None
    assert cloud.calls(cloud.CERTIFICATE) == 1
    await hass.config_entries.async_reload(config_entry.entry_id)
    assert cloud.calls(cloud.CERTIFICATE) == 2


@pytest.mark.parametrize("action", ["cooperative", "unload"])
async def test_cancel_pending_candidate_and_drop_late_ack(action, wires, hass, config_entry, cloud):
    brokers, started = wires
    coordinator = config_entry.runtime_data.coordinator
    coordinator.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    if action == "cooperative":
        await coordinator.async_set_mode(MODE_COOPERATIVE)
    else:
        await hass.config_entries.async_unload(config_entry.entry_id)
    for mid in candidate.topics:
        candidate.ack(mid)
    await hass.async_block_till_done()
    assert candidate.closed and brokers[0].connected == (action == "cooperative")
    assert coordinator.push_connected == (action == "cooperative")
    assert cloud.calls(cloud.CERTIFICATE) == 2


async def test_mode_change_during_certificate_http_prevents_recovery_login(
    wires, hass, config_entry, cloud, monkeypatch
):
    coordinator = config_entry.runtime_data.coordinator
    entered = asyncio.Event()
    release = asyncio.Event()
    real_send = httpx.AsyncClient.send

    async def delayed_send(client, request, **kwargs):
        if request.url.path.endswith("/create/app/cert"):
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"code": 12001}, request=request)
        return await real_send(client, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", delayed_send)
    initial_logins = cloud.logins
    coordinator.push_certificate.request_renewal()
    await asyncio.wait_for(entered.wait(), 2)
    await coordinator.async_set_mode(MODE_COOPERATIVE)
    release.set()
    await hass.async_block_till_done()
    assert cloud.logins == initial_logins
    assert (await report(hass, config_entry))["deferred_reason"] == "cooperative"


async def test_real_timer_rechecks_locally_before_renewing_at_the_deadline(
    wires, freezer, hass, config_entry, cloud
):
    brokers, started = wires
    deadline = datetime.fromisoformat((await report(hass, config_entry))["next_attempt_at"])
    freezer.move_to(datetime.now(UTC) + timedelta(days=1, seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert cloud.calls(cloud.CERTIFICATE) == 1

    freezer.move_to(deadline + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await asyncio.wait_for(started.wait(), 2)
    assert brokers[0].connected and cloud.calls(cloud.CERTIFICATE) == 2
    await hass.config_entries.async_unload(config_entry.entry_id)
    freezer.move_to(deadline + timedelta(days=7))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert cloud.calls(cloud.CERTIFICATE) == 2


async def test_cancel_joins_the_executor_writer_before_releasing_its_slot(
    wires, hass, config_entry, tmp_path, monkeypatch
):
    brokers, _ = wires
    owner = config_entry.runtime_data.coordinator
    entered = asyncio.Event()
    release = Event()
    prepare = owner._prepare_push_tls

    def slow_prepare(cert, slot):
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return prepare(cert, slot)

    original = set((tmp_path / ".storage").glob("*.key"))
    monkeypatch.setattr(owner, "_prepare_push_tls", slow_prepare)
    owner.push_certificate.request_renewal()
    await asyncio.wait_for(entered.wait(), 2)
    change = asyncio.create_task(owner.async_set_mode(MODE_COOPERATIVE))
    try:
        await asyncio.sleep(0)
        assert not change.done()
    finally:
        release.set()
    await change
    assert len(brokers) == 1 and brokers[0].connected
    assert set((tmp_path / ".storage").glob("*.key")) == original


async def test_expiry_while_waiting_for_suback_preserves_the_old_connection(
    wires, freezer, hass, config_entry, cloud
):
    brokers, started = wires
    now = datetime.now(UTC)
    cert, key = material(now - timedelta(seconds=5), now + timedelta(seconds=5))
    cloud.certificate.update(certificatePem=cert, privateKey=key)
    task = config_entry.runtime_data.coordinator.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    brokers[1].connack()
    freezer.move_to(now + timedelta(seconds=6))
    for mid in brokers[1].topics:
        brokers[1].ack(mid)
    await task
    assert brokers[0].connected and brokers[1].closed
    assert (await report(hass, config_entry))["last_result"] == "failed"


async def test_frames_from_before_candidate_activation_do_not_replay_after_swap(
    hass, setup_integration, config_entry, mqtt_spy
):
    assert await setup_integration()
    owner = config_entry.runtime_data.coordinator
    token = object()
    replacement = owner._make_push_client(
        endpoint="replacement.invalid",
        port=8883,
        client_id="replacement",
        ssl_context=mqtt_spy.last.ssl_context,
        generation=token,
    )
    replacement.broker_connected()
    replacement.deliver(f"eu/eu_{DISHWASHER_CODE}/dev", {"status": {"power": "0"}})
    old = owner._activate_push(replacement, token)
    await hass.async_add_executor_job(old.disconnect)
    await hass.async_block_till_done()
    assert owner.last_push is None


async def test_old_disconnect_failure_does_not_repeat_a_successful_renewal(
    wires, hass, config_entry, monkeypatch
):
    brokers, started = wires
    old = brokers[0]

    def failed_goodbye():
        raise OSError("old network socket is already gone")

    monkeypatch.setattr(old, "disconnect", failed_goodbye)
    renewal = config_entry.runtime_data.coordinator.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    brokers[1].connack()
    for mid in brokers[1].topics:
        brokers[1].ack(mid)
    await renewal
    assert old.closed and brokers[1].connected
    result = await report(hass, config_entry)
    assert result["last_result"] == "renewed"
    assert datetime.fromisoformat(result["next_attempt_at"]) > datetime.now(UTC) + timedelta(days=1)


async def test_failed_setup_discards_stale_slots_left_by_an_interrupted_run(
    hass, config_entry, patched_cloud, setup_integration, tmp_path
):
    storage = tmp_path / ".storage"
    storage.mkdir(exist_ok=True)
    for slot in (False, True):
        for path in cert_file_paths(hass, config_entry.entry_id, slot):
            Path(path).write_text("stale synthetic material")
    unrelated = storage / "other_entry.crt"
    unrelated.write_text("synthetic")
    patched_cloud.certificate = None

    assert await setup_integration()
    result = await report(hass, config_entry)
    assert result["last_result"] == "failed" and result["next_attempt_at"]
    assert {p for p in storage.iterdir() if p.suffix in {".crt", ".key"}} == {unrelated}


@pytest.mark.parametrize("cooperative", [True, False])
@pytest.mark.parametrize("interval", ["future", "expired"])
async def test_initial_invalid_validity_falls_back_to_http_and_mode_policy(
    interval,
    cooperative,
    freezer,
    hass,
    config_entry,
    patched_cloud,
    setup_integration,
    mqtt_spy,
):
    now = datetime.now(UTC)
    first, last = (1, 120) if interval == "future" else (-120, -1)
    cert, key = material(now + timedelta(days=first), now + timedelta(days=last))
    patched_cloud.certificate.update(certificatePem=cert, privateKey=key)
    mode = MODE_COOPERATIVE if cooperative else MODE_EXCLUSIVE
    hass.config_entries.async_update_entry(config_entry, options={CONF_MODE: mode})
    assert await setup_integration()
    data = config_entry.runtime_data.coordinator.data[DISHWASHER_CODE]
    assert data.attributes["washingState"] == patched_cloud.states[DISHWASHER_CODE]["washingState"]
    assert not mqtt_spy.instances
    result = await report(hass, config_entry)
    assert result["last_result"] == "failed" and result["expires_at"] is None
    if cooperative:
        assert result["deferred_reason"] == "cooperative"
        assert result["next_attempt_at"] is None
    else:
        retry = datetime.fromisoformat(result["next_attempt_at"])
        assert now + timedelta(minutes=1) <= retry <= now + timedelta(hours=1)


async def start_gap(wires, hass, coordinator):
    brokers, started = wires
    old = brokers[0]
    old.disconnect()
    await hass.async_block_till_done()
    renewal = coordinator.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    dev_mid = next(
        mid for mid, topic in candidate.topics.items() if topic.endswith(f"_{DISHWASHER_CODE}/dev")
    )
    candidate.ack(dev_mid)
    return renewal, candidate, candidate.topics.keys() - {dev_mid}


async def test_only_status_in_disconnected_gap_is_published_after_last_suback(
    wires, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    original = owner.data[DISHWASHER_CODE]
    await hass.async_add_executor_job(
        lambda: candidate.deliver(
            DISHWASHER_CODE, {"washingState": "4", "gapOnly": "observed"}, retain=True
        )
    )
    await hass.async_block_till_done()
    assert owner.data[DISHWASHER_CODE] is original
    for mid in remaining:
        candidate.ack(mid)
    await renewal
    updated = owner.data[DISHWASHER_CODE].attributes
    assert updated["washingState"] == "4" and updated["gapOnly"] == "observed"
    assert updated["totalWaterVol"] == original.attributes["totalWaterVol"]
    assert owner.freshness.export(DISHWASHER_CODE)["last_status_frame"]["retain"] is True


@pytest.mark.parametrize("newer", ["http", "old_client", "optimistic"])
async def test_newer_observation_wins_over_gap_delta_at_equal_utc(
    newer, wires, freezer, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    candidate.deliver(DISHWASHER_CODE, {"power": "0", "gapOnly": "observed", "online": 0})
    await hass.async_block_till_done()
    if newer == "http":
        cloud.set_attr(DISHWASHER_CODE, power="1", online=1, totalWaterVol="100000")
        await owner.async_refresh_now()
    elif newer == "old_client":
        old = wires[0][0]
        old.connack()
        old.deliver(DISHWASHER_CODE, {"power": "1", "online": 1})
        await hass.async_block_till_done()
    else:
        await owner.async_send_instruction(DISHWASHER_CODE, {"power": "1", "online": "1"})
    for mid in remaining:
        candidate.ack(mid)
    await renewal
    state = owner.data[DISHWASHER_CODE]
    assert state.attributes["power"] == "1" and state.online
    if newer == "http":
        assert state.attributes["totalWaterVol"] == "100000"
        assert "gapOnly" not in state.attributes
        assert owner.freshness.export(DISHWASHER_CODE)["state_source"] == "http"
    else:
        assert state.attributes["gapOnly"] == "observed"
        assert owner.freshness.export(DISHWASHER_CODE)["state_source"] == (
            "mqtt" if newer == "old_client" else "optimistic"
        )


@pytest.mark.parametrize("outcome", ["reject", "cancel"])
async def test_failed_candidate_discards_its_gap_observations(outcome, wires, hass, config_entry):
    owner = config_entry.runtime_data.coordinator
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    candidate.deliver(DISHWASHER_CODE, {"gapOnly": "discard"})
    await hass.async_block_till_done()
    if outcome == "reject":
        candidate.ack(next(iter(remaining)), success=False)
        await renewal
    else:
        await owner.async_set_mode(MODE_COOPERATIVE)
    candidate.deliver(DISHWASHER_CODE, {"gapOnly": "late"})
    await hass.async_block_till_done()
    assert "gapOnly" not in owner.data[DISHWASHER_CODE].attributes
    assert owner.last_push is None

    if outcome == "cancel":
        await owner.async_set_mode(MODE_EXCLUSIVE)
    brokers, started = wires
    started.clear()
    fresh_attempt = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    replacement = brokers[-1]
    replacement.connack()
    for mid in replacement.topics:
        replacement.ack(mid)
    await fresh_attempt
    assert owner.push_connected and "gapOnly" not in owner.data[DISHWASHER_CODE].attributes


async def test_incomplete_gap_history_fails_the_handoff_instead_of_publishing_partial_state(
    wires, hass, config_entry
):
    owner = config_entry.runtime_data.coordinator
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    for count in range(129):
        candidate.deliver(DISHWASHER_CODE, {"gapOnly": str(count)})
    for mid in remaining:
        candidate.ack(mid)
    await renewal
    assert candidate.closed and "gapOnly" not in owner.data[DISHWASHER_CODE].attributes
    assert (await report(hass, config_entry))["last_result"] == "failed"


@pytest.mark.parametrize("count", [128, 129])
async def test_delayed_gap_status_requires_complete_observation_history(
    count, wires, freezer, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    cloud.add_lamp()
    await owner.async_scan_devices()
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    old = wires[0][0]
    earlier = datetime.now(UTC) + timedelta(seconds=2)
    freezer.move_to(earlier + timedelta(seconds=1))
    old.connack()
    for _ in range(count):
        old.deliver(LAMP_CODE, {"power": "1"})
    await hass.async_block_till_done()
    old.disconnect()
    await hass.async_block_till_done()
    freezer.move_to(earlier)
    candidate.deliver(DISHWASHER_CODE, {"gapOnly": "delayed"})
    for mid in remaining:
        candidate.ack(mid)
    await renewal

    result = await report(hass, config_entry)
    if count == 128:
        assert old.closed and candidate.connected
        assert owner.data[DISHWASHER_CODE].attributes["gapOnly"] == "delayed"
        assert result["last_result"] == "renewed"
    else:
        assert candidate.closed and not old.closed
        assert "gapOnly" not in owner.data[DISHWASHER_CODE].attributes
        assert result["last_result"] == "failed" and result["next_attempt_at"]


@pytest.mark.parametrize(
    "newer",
    [
        "http_default",
        "delayed_frame",
        "http_explicit",
        "mqtt_tie",
        "mqtt_later",
        "mqtt_status_only",
    ],
)
async def test_confirmed_receipt_survives_http_without_overwriting_more_recent_observations(
    newer, wires, freezer, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    renewal, candidate, remaining = await start_gap(wires, hass, owner)
    gap_time = datetime.now(UTC) + timedelta(seconds=2)
    freezer.move_to(gap_time)

    def send_gap():
        candidate.deliver(DISHWASHER_CODE, {"power": "0", "online": 0}, retain=True)

    before = owner.freshness.export(DISHWASHER_CODE)
    if newer != "delayed_frame":
        send_gap()
    assert owner.freshness.export(DISHWASHER_CODE) == before
    status_time = gap_time
    if newer.startswith("mqtt"):
        if newer == "mqtt_later":
            status_time += timedelta(seconds=1)
            freezer.move_to(status_time)
        old = wires[0][0]
        old.connack()
        fields = {"power": "1"}
        if newer != "mqtt_status_only":
            fields["online"] = 1
        old.deliver(DISHWASHER_CODE, fields)
        await hass.async_block_till_done()

    if newer == "delayed_frame":
        freezer.move_to(gap_time + timedelta(seconds=1))
    states = cloud.states[DISHWASHER_CODE]
    states["power"] = "1"
    if newer == "http_explicit":
        states["online"] = 1
    else:
        states.pop("online", None)
    await owner.async_refresh_now()
    if newer == "delayed_frame":
        freezer.move_to(gap_time)
        send_gap()
    for mid in remaining:
        candidate.ack(mid)
    await renewal

    assert (await report(hass, config_entry))["last_result"] == "renewed"
    state = owner.data[DISHWASHER_CODE]
    assert state.online and state.attributes["power"] == "1"
    fresh = owner.freshness.export(DISHWASHER_CODE)
    assert fresh["state_source"] == "http"
    assert fresh["online_source"] == ("http" if newer == "http_explicit" else "http_default")
    assert fresh["last_status_push_at"] == status_time.isoformat()
    assert fresh["last_status_frame"]["retain"] == (not newer.startswith("mqtt"))
    assert owner.freshness.last_frame.export() == fresh["last_status_frame"]
    explicit = fresh["last_explicit_online"]
    if newer in {"mqtt_tie", "mqtt_later"}:
        assert explicit == {"source": "mqtt", "value": True, "received_at": status_time.isoformat()}
    elif newer == "http_explicit":
        assert explicit == {"source": "http", "value": True, "received_at": gap_time.isoformat()}
    else:
        assert explicit == {"source": "mqtt", "value": False, "received_at": gap_time.isoformat()}


@pytest.mark.parametrize("incumbent_first", [False, True])
async def test_overlapping_connections_preserve_single_cycle_completion(
    incumbent_first, freezer, wires, hass, config_entry
):
    owner = config_entry.runtime_data.coordinator
    brokers, started = wires
    old = brokers[0]
    old.deliver(DISHWASHER_CODE, {"washingState": "4"})
    await hass.async_block_till_done()
    renewal = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    dev_mid = next(mid for mid, topic in candidate.topics.items() if topic.endswith("/dev"))
    candidate.ack(dev_mid)
    final = {"washingState": "5", "online": 0}
    with patch.object(owner, "async_request_refresh") as refresh:
        candidate.deliver(DISHWASHER_CODE, final)
        assert owner.data[DISHWASHER_CODE].get("washingState") == "4"
        if incumbent_first:
            old.deliver(DISHWASHER_CODE, final)
            await hass.async_block_till_done()
        for mid in candidate.topics.keys() - {dev_mid}:
            candidate.ack(mid)
        await renewal
        old.deliver(DISHWASHER_CODE, final)
        await hass.async_block_till_done()
        assert owner.data[DISHWASHER_CODE].online is False
        assert owner.data[DISHWASHER_CODE].get("washingState") == "5"
        refresh.assert_awaited_once()


async def test_inventory_removal_during_preparation_retires_both_topic_sets(
    wires, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    cloud.add_lamp()
    await owner.async_scan_devices()
    brokers, started = wires
    old = brokers[0]
    renewal = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    original = dict(candidate.topics)
    retired = set(owner.client.push_topics(LAMP_CODE)) | set(
        owner.client.diagnostic_topics(LAMP_CODE)
    )
    cloud.devices = [d for d in cloud.devices if d["thingCode"] != LAMP_CODE]
    await owner.async_scan_devices()
    await asyncio.sleep(0)
    try:
        assert old.unsubscribed == candidate.unsubscribed == retired
        old.disconnect()
        before = set(old.topics)
        old.connack()
        assert {old.topics[mid] for mid in old.topics.keys() - before}.isdisjoint(retired)
        for mid, topic in original.items():
            if topic not in retired:
                candidate.ack(mid)
        await asyncio.wait_for(renewal, 2)
        assert old.closed
        candidate.disconnect()
        before = set(candidate.topics)
        candidate.connack()
        assert {candidate.topics[mid] for mid in candidate.topics.keys() - before} == (
            set(original.values()) - retired
        )
    finally:
        if not renewal.done():
            await owner.push_certificate.async_stop()


async def test_retired_suback_cannot_confirm_readded_topics(wires, config_entry, cloud):
    owner = config_entry.runtime_data.coordinator
    cloud.add_lamp()
    await owner.async_scan_devices()
    brokers, started = wires
    renewal = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    orig = set(candidate.topics)
    cloud.devices = [d for d in cloud.devices if d["thingCode"] != LAMP_CODE]
    await owner.async_scan_devices()
    cloud.add_lamp()
    await owner.async_scan_devices()
    try:
        for mid in orig:
            candidate.ack(mid)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert owner.push_certificate.handoff is not None and not brokers[0].closed
        for mid in candidate.topics.keys() - orig:
            candidate.ack(mid)
        await asyncio.wait_for(renewal, 2)
        assert brokers[0].closed
    finally:
        if not renewal.done():
            await owner.push_certificate.async_stop()


@pytest.mark.parametrize("disconnect_after_replay", [False, True])
async def test_retained_snapshot_during_healthy_handoff(
    disconnect_after_replay, freezer, wires, hass, config_entry
):
    owner = config_entry.runtime_data.coordinator
    brokers, started = wires
    old = brokers[0]
    old.deliver(DISHWASHER_CODE, {"washingState": "4", "online": 1})
    await hass.async_block_till_done()
    assert owner.data[DISHWASHER_CODE].get("washingState") == "4"
    renewal = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    replacement = brokers[1]
    replacement.connack()
    freezer.tick(timedelta(seconds=1))
    with patch.object(owner, "async_request_refresh") as refresh:
        replacement.deliver(
            DISHWASHER_CODE, {"washingState": "5", "online": 0, "missing": "seen"}, retain=True
        )
        if disconnect_after_replay:
            old.disconnect()
            await hass.async_block_till_done()
        for mid in replacement.topics:
            replacement.ack(mid)
        await renewal
        await hass.async_block_till_done()
        state = owner.data[DISHWASHER_CODE]
        assert state.get("washingState") == "4" and state.online
        assert state.get("missing") == "seen"
        fresh = owner.freshness.export(DISHWASHER_CODE)
        assert fresh["last_status_frame"]["retain"] is True
        assert fresh["last_explicit_online"]["value"] is False
        refresh.assert_not_awaited()


async def test_retained_snapshot_keeps_http_default_online_in_healthy_handoff(
    freezer, wires, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    cloud.states[DISHWASHER_CODE].pop("online", None)
    await owner.async_refresh_now()
    brokers, started = wires
    renewal = owner.push_certificate.request_renewal()
    await asyncio.wait_for(started.wait(), 2)
    candidate = brokers[1]
    candidate.connack()
    freezer.tick(timedelta(seconds=1))
    candidate.deliver(DISHWASHER_CODE, {"online": 0}, retain=True)
    for mid in candidate.topics:
        candidate.ack(mid)
    await renewal
    assert owner.data[DISHWASHER_CODE].online
    assert owner.freshness.export(DISHWASHER_CODE)["online_source"] == "http_default"


async def test_retained_replay_cannot_restore_published_field_omitted_from_pending_http(
    freezer, wires, hass, config_entry, cloud
):
    owner = config_entry.runtime_data.coordinator
    brokers, started = wires
    cloud.add_lamp()
    await owner.async_scan_devices()
    brokers[0].deliver(DISHWASHER_CODE, {"washingState": "4"})
    await hass.async_block_till_done()
    cloud.states[DISHWASHER_CODE].pop("washingState")
    first_read, release = asyncio.Event(), asyncio.Event()
    real_query = owner.client.devices.async_get_state

    async def hold_second(code):
        if code == LAMP_CODE:
            first_read.set()
            await release.wait()
        return await real_query(code)

    with patch.object(owner.client.devices, "async_get_state", hold_second):
        polling = asyncio.create_task(owner.async_refresh_now())
        try:
            await asyncio.wait_for(first_read.wait(), 2)
            renewal = owner.push_certificate.request_renewal()
            await asyncio.wait_for(started.wait(), 2)
            candidate = brokers[1]
            candidate.connack()
            freezer.tick(timedelta(seconds=1))
            candidate.deliver(
                DISHWASHER_CODE, {"washingState": "5", "missing": "seen"}, retain=True
            )
            for mid in candidate.topics:
                candidate.ack(mid)
            await renewal
            assert owner.data[DISHWASHER_CODE].get("washingState") == "4"
        finally:
            release.set()
            await polling
    assert "washingState" not in owner.data[DISHWASHER_CODE].attributes
    assert owner.data[DISHWASHER_CODE].get("missing") == "seen"
