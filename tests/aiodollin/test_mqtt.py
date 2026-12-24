"""Push transport: the parts that only misbehave against a real broker.

``MqttClient`` is a thin wrapper, but the three things it does wrong are expensive: dropping
the goodbye packet (the broker then keeps the session and refuses the next connection with
the same client id), forgetting subscriptions across a reconnect (silence that looks exactly
like an idle appliance), and letting one malformed frame kill the network thread.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from custom_components.holabrain.aiodollin.transport.mqtt import MqttClient


class FakeMessage:
    def __init__(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        self.topic = topic
        self.payload = payload
        self.retain = retain


@pytest.fixture
def paho_client():
    """Replace paho's client class so no socket is opened."""
    client = MagicMock(name="paho_client")
    client.subscribe.return_value = (0, 1)
    with patch("paho.mqtt.client.Client", return_value=client):
        yield client


def _build(paho_client, received: list[tuple[str, dict[str, Any]]]) -> MqttClient:
    return MqttClient(
        endpoint="broker.invalid",
        port=8883,
        client_id="holabrain-test",
        ssl_context=MagicMock(name="ssl"),
        on_message=lambda topic, payload: received.append((topic, payload)),
    )


def test_subscription_diagnostics_distinguish_connection_from_suback(paho_client):
    client = _build(paho_client, [])
    client.set_subscriptions({"demo/device/dev"})
    paho_client.on_connect(paho_client, None, {}, 0, None)
    assert client.diagnostics()["subscriptions"] == {
        "requested": 1, "acknowledged": 0, "pending": 1, "rejected": 0,
    }
    paho_client.on_subscribe(paho_client, None, 1, [0], None)
    assert client.diagnostics()["subscriptions"]["acknowledged"] == 1
    paho_client.on_message(paho_client, None, FakeMessage("demo/device/dev", b'{"power":"1"}'))
    assert client.diagnostics()["messages_received"] == 1
    assert client.diagnostics()["last_message_at"] is not None
    paho_client.on_disconnect(paho_client, None, {}, 1, None)
    assert client.diagnostics()["subscriptions"]["acknowledged"] == 0
    paho_client.on_connect(paho_client, None, {}, 0, None)
    paho_client.on_subscribe(paho_client, None, 1, [128], None)
    assert client.diagnostics()["subscriptions"]["rejected"] == 1
    assert "demo/device" not in str(client.diagnostics())


def test_control_traces_include_only_safe_protocol_metadata(paho_client):
    traces = []
    client = MqttClient(
        endpoint="broker.invalid", port=8883, client_id="test", ssl_context=MagicMock(),
        trace_sink=traces.append,
    )
    client.set_subscriptions({"demo/device/dev"})
    paho_client.on_connect(paho_client, None, {}, 0, None)
    paho_client.on_subscribe(paho_client, None, 1, [0], None)
    paho_client.on_log(paho_client, None, 16, "Sending PINGREQ")
    paho_client.on_log(paho_client, None, 16, "Received PINGRESP")
    paho_client.on_log(paho_client, None, 16, "password=private arbitrary logger text")
    paho_client.on_disconnect(paho_client, None, {}, 1, None)
    assert [event.kind for event in traces] == [
        "subscribe", "connect", "suback", "pingreq", "pingresp", "disconnect",
    ]
    assert traces[2].mid == 1
    assert traces[2].topic == "demo/device/dev"
    assert "private" not in str(traces)


def test_the_broker_is_told_goodbye_before_the_loop_is_stopped(paho_client) -> None:
    """``disconnect()`` only queues the packet — the network loop is what sends it.

    Stopping the loop first drops it, so the broker holds the session open until it times
    out. With a client id derived from the config entry that blocks the reconnect after a
    reload for minutes.
    """
    client = _build(paho_client, [])
    client.connect()

    client.disconnect()

    names = [call[0] for call in paho_client.method_calls]
    assert names.index("disconnect") < names.index("loop_stop")


def test_subscriptions_are_restored_after_the_broker_drops_us(paho_client) -> None:
    """A reconnect that does not re-subscribe is worse than no push at all: the channel
    looks healthy, so polling stays disabled, and no status ever arrives again."""
    client = _build(paho_client, [])
    client.subscribe(["eu/eu_1/dev", "eu/eu_1/hbt"])
    paho_client.reset_mock()

    # paho signals a fresh session by calling on_connect again.
    client._handle_connect(paho_client, None, None, 0, None)

    subscribed = {call.args[0] for call in paho_client.subscribe.call_args_list}
    assert subscribed == {"eu/eu_1/dev", "eu/eu_1/hbt"}


def test_a_frame_that_is_not_json_does_not_take_the_channel_down(paho_client) -> None:
    """One appliance sending garbage must not stop the others being updated."""
    received: list[tuple[str, dict[str, Any]]] = []
    client = _build(paho_client, received)

    client._handle_message(paho_client, None, FakeMessage("eu/eu_1/dev", b"\xff\xfe not json"))
    client._handle_message(paho_client, None, FakeMessage("eu/eu_1/dev", b'{"power":"1"}'))

    assert len(received) == 2
    assert received[1] == ("eu/eu_1/dev", {"power": "1"})


def test_a_json_frame_that_is_not_an_object_is_wrapped_rather_than_dropped(
    paho_client,
) -> None:
    """The callback contract is a dict; a bare scalar must not reach it as a list or int."""
    received: list[tuple[str, dict[str, Any]]] = []
    client = _build(paho_client, received)

    client._handle_message(paho_client, None, FakeMessage("eu/eu_1/hbt", b"[1, 2]"))

    assert received == [("eu/eu_1/hbt", {"_value": [1, 2]})]


def test_connected_tracks_the_broker_ack_and_disconnect(paho_client) -> None:
    client = _build(paho_client, [])
    client.connect()
    assert client.connected is False

    paho_client.on_connect(
        paho_client, None, None, ReasonCode(PacketTypes.CONNACK, "Not authorized"), None
    )
    assert client.connected is False
    paho_client.on_connect(
        paho_client, None, None, ReasonCode(PacketTypes.CONNACK, "Success"), None
    )
    assert client.connected is True
    paho_client.on_disconnect(paho_client, None, None, 0, None)
    assert client.connected is False


def test_opt_in_frame_callback_receives_metadata_once(paho_client, freezer) -> None:
    received = []
    legacy = []
    client = MqttClient(
        endpoint="broker.invalid",
        port=8883,
        client_id="holabrain-test",
        ssl_context=MagicMock(name="ssl"),
        on_message=lambda *args: legacy.append(args),
        on_frame=received.append,
    )
    freezer.move_to("2026-01-02T03:04:05+00:00")
    client._handle_message(
        paho_client, None, FakeMessage("eu/eu_1/dev", b'{"power":"1"}', retain=True)
    )
    (frame,) = received
    assert frame.topic == "eu/eu_1/dev"
    assert frame.payload == {"power": "1"}
    assert frame.retain is True
    assert frame.received_at.isoformat() == "2026-01-02T03:04:05+00:00"
    assert legacy == []
    with pytest.raises(FrozenInstanceError):
        frame.topic = "modified"


def test_readiness_waits_for_matching_suback_after_each_connection(paho_client):
    client = _build(paho_client, [])
    topic = "eu/test/dev"
    paho_client.subscribe.side_effect = [(0, 3), (0, 4)]
    client.subscribe(topic)
    assert not client.activate_if_subscribed({topic}, lambda: None)
    client._handle_connect(paho_client, None, None, 0)
    assert not client.activate_if_subscribed({topic}, lambda: None)
    paho_client.on_subscribe(None, None, 9, [ReasonCode(PacketTypes.SUBACK, "Granted QoS 0")], None)
    assert not client.activate_if_subscribed({topic}, lambda: None)
    paho_client.on_subscribe(None, None, 3, [ReasonCode(PacketTypes.SUBACK, "Granted QoS 0")], None)
    assert client.activate_if_subscribed({topic}, lambda: None)
    client._handle_disconnect(paho_client, None, None, 0)
    client._handle_connect(paho_client, None, None, 0)
    assert not client.activate_if_subscribed({topic}, lambda: None)
    paho_client.on_subscribe(None, None, 4, [ReasonCode(PacketTypes.SUBACK, "Granted QoS 0")], None)
    assert client.activate_if_subscribed({topic}, lambda: None)
