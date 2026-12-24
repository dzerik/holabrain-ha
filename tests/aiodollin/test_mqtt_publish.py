"""Manual publication uses Paho receipts without creating another connection."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from paho.mqtt.client import MQTTMessageInfo

from custom_components.holabrain.aiodollin.exceptions import NetworkError
from custom_components.holabrain.aiodollin.transport.mqtt import MqttClient


@pytest.fixture
def mqtt():
    paho = MagicMock()
    events, received = [], []
    with patch("paho.mqtt.client.Client", return_value=paho):
        client = MqttClient(
            endpoint="broker.invalid", port=8883, client_id="test", ssl_context=MagicMock(),
            trace_sink=events.append, on_message=lambda *args: received.append(args),
        )
    paho.on_connect(paho, None, {}, 0)
    return client, paho, events, received


@pytest.mark.parametrize("qos", [0, 1, 2])
@pytest.mark.parametrize("payload", [b"", "точный текст\n".encode(), b'{"power":0}'])
def test_publish_exact_wire_and_early_ack_receipt(mqtt, qos, payload):
    client, paho, events, _ = mqtt
    info = MQTTMessageInfo(77)
    info.rc = 0
    # Completion before publish() returns is valid, including QoS0's callback race.
    info._set_as_published()
    paho.publish.return_value = info
    receipt = client.publish("known/device/status", payload, qos=qos, retain=True)
    paho.publish.assert_called_once_with("known/device/status", payload, qos=qos, retain=True)
    assert receipt.mid == 77
    assert receipt.qos == qos
    assert receipt.wait(0.01) is True
    tx = next(event for event in events if event.kind == "tx")
    assert (tx.topic, tx.data, tx.mid, tx.qos, tx.retain) == (
        "known/device/status", payload, 77, qos, True,
    )
    paho.connect.assert_not_called()


def test_unacknowledged_receipt_times_out(mqtt):
    client, paho, _, _ = mqtt
    info = MQTTMessageInfo(1)
    info.rc = 0
    paho.publish.return_value = info
    assert client.publish("custom/topic", b"message").wait(0.001) is False


@pytest.mark.parametrize("topic,payload,qos", [
    ("", b"", 0), ("a/#", b"", 0), ("a/+", b"", 0), ("a\0b", b"", 0),
    ("т" * 513, b"", 0), ("ok", b"x" * 65537, 0), ("ok", b"", 3),
    ("ok", "text", 0),
], ids=["empty", "hash", "plus", "nul", "topic-size", "payload-size", "qos", "type"])
def test_invalid_publication_never_reaches_broker(mqtt, topic, payload, qos):
    client, paho, _, _ = mqtt
    with pytest.raises(ValueError):
        client.publish(topic, payload, qos=qos)
    paho.publish.assert_not_called()


def test_publish_disconnected_and_queue_failure_are_typed(mqtt):
    client, paho, _, _ = mqtt
    paho.on_disconnect(paho, None, {}, 1)
    with pytest.raises(NetworkError):
        client.publish("topic", b"secret")
    paho.publish.assert_not_called()
    paho.on_connect(paho, None, {}, 0)
    paho.publish.return_value = SimpleNamespace(rc=15, mid=1)
    with pytest.raises(NetworkError) as err:
        client.publish("topic", b"secret")
    assert "secret" not in str(err.value)
    assert err.value.code == 15


def test_raw_trace_and_single_legacy_state_delivery(mqtt):
    _, paho, events, received = mqtt
    paho.on_message(paho, None, SimpleNamespace(
        payload=b"not-json\xff", topic="test/status", retain=False, qos=1, mid=2,
    ))
    assert received == [("test/status", {"_raw": b"not-json\xff".hex()})]
    rx = next(event for event in events if event.kind == "rx")
    assert rx.data == b"not-json\xff"
    assert (rx.qos, rx.mid, rx.retain) == (1, 2, False)


def test_mqtt_observer_error_does_not_drop_state(mqtt):
    client, paho, _, received = mqtt

    def broken(event):
        raise RuntimeError("observer")

    client._trace_sink = broken
    paho.on_message(paho, None, SimpleNamespace(
        payload=b'{"power":0}', topic="test/status", retain=True,
    ))
    assert received == [("test/status", {"power": 0})]
