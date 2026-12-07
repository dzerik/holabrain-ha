"""Offline registration, broker acknowledgments and cancellation during certificate renewal."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx
import pytest
from paho.mqtt.client import MQTT_ERR_NO_CONN, MQTT_ERR_SUCCESS
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.holabrain.aiodollin.transport.mqtt import MqttClient
from custom_components.holabrain.aiodollin.transport.ssl import build_client_ssl_context
from custom_components.holabrain.const import MODE_COOPERATIVE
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

    def ack(self, mid, success=True):
        result = ReasonCode(PacketTypes.SUBACK, "Granted QoS 0" if success else "Unspecified error")
        self.on_subscribe(self, None, mid, [result], None)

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
    assert len(original_topics) == 3
    for mid in list(original_topics)[:-1]:
        candidate.ack(mid)
    await asyncio.sleep(0)
    assert not old.closed
    assert all(p.read_bytes() == contents for p, contents in original.items())
    cloud.add_lamp()
    await coordinator.async_scan_devices()
    candidate.ack(max(original_topics))
    async with asyncio.timeout(2):
        while len(candidate.topics) < 6:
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
    assert len(candidate.topics) == len(set(candidate.topics.values())) == 9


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
            broker.ack(1, success=False)
    await asyncio.wait_for(task, 2)
    assert brokers[0].connected and all(w.closed for w in brokers[1:])
    assert {p: p.read_bytes() for p in (tmp_path / ".storage").glob("*.key")} == original
    result = await report(hass, config_entry)
    assert result["last_result"] == "failed"
    assert result["expires_at"] == initial["expires_at"]
    assert datetime.fromisoformat(result["next_attempt_at"]) > datetime.now(UTC)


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
