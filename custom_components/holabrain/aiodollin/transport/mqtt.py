"""Cloud-push client over AWS IoT MQTT (mutual TLS).

The device publishes JSON status frames to ``<region>/<region>_<thing_code>/dev``. This thin
wrapper runs paho's network loop on its own thread and hands decoded messages to a
caller-supplied callback. Callers using an event loop must marshal callbacks to it.

paho is imported lazily so importing aiodollin never hard-requires it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from ..exceptions import MqttPublishError, NetworkError
from ..redact import redact_path
from ..trace import TraceEvent, TraceSink, emit_trace

_LOGGER = logging.getLogger(__name__)

MessageCallback = Callable[[str, dict[str, Any]], None]
StateCallback = Callable[[Any], None]


@dataclass(frozen=True, slots=True)
class MqttFrame:
    """Decoded payload and receive metadata from the local MQTT client."""

    topic: str
    payload: dict[str, Any]
    retain: bool
    received_at: datetime


FrameCallback = Callable[[MqttFrame], None]


class PublishReceipt:
    """Paho owns completion state, including acknowledgements before publish returns."""

    def __init__(self, info: Any, qos: int) -> None:
        self._info = info
        self.mid: int = info.mid
        self.qos = qos

    def wait(self, timeout: float) -> bool:
        try:
            self._info.wait_for_publish(timeout=timeout)
            return bool(self._info.is_published())
        except (ValueError, RuntimeError, OSError):
            return False


class MqttClient:
    """A reconnecting AWS IoT MQTT subscriber with mutual-TLS auth."""

    def __init__(
        self,
        *,
        endpoint: str,
        port: int,
        client_id: str,
        ssl_context: Any,
        on_message: MessageCallback | None = None,
        on_frame: FrameCallback | None = None,
        on_connect: StateCallback | None = None,
        on_disconnect: StateCallback | None = None,
        trace_sink: TraceSink | None = None,
    ) -> None:
        import paho.mqtt.client as mqtt

        self._on_message = on_message
        self._trace_sink = trace_sink
        self._on_frame = on_frame
        self._connected = False
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._endpoint = endpoint
        self._port = port
        self._lock = Lock()
        self._subscriptions: set[str] = set()
        self._acknowledged: set[str] = set()
        self._pending: dict[int, str] = {}
        self._rejected: set[str] = set()
        self._connection_failed = False
        self._notify: Callable[[], None] | None = None
        self._messages_received = 0
        self._last_message_at: datetime | None = None

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=True,
        )
        self._client.tls_set_context(ssl_context)
        self._client.reconnect_delay_set(min_delay=1, max_delay=60)
        self._client.on_message = self._handle_message
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_subscribe = self._handle_subscribe
        self._client.on_log = self._handle_log

    @property
    def connected(self) -> bool:
        """Whether the broker has accepted the current connection."""
        return self._connected

    def subscription_status(self, topic: str) -> str:
        """Read a subscription acknowledgement without adding a connection or request."""
        with self._lock:
            if not self._connected:
                return "disconnected"
            if topic in self._acknowledged:
                return "accepted"
            if topic in self._rejected:
                return "rejected"
            return "pending" if topic in self._subscriptions else "unsubscribed"

    def diagnostics(self) -> dict[str, Any]:
        """Return cached transport health without exposing topics or connection secrets."""
        with self._lock:
            return {
                "subscriptions": {
                    "requested": len(self._subscriptions),
                    "acknowledged": len(self._acknowledged),
                    "pending": len(self._pending),
                    "rejected": len(self._rejected),
                },
                "messages_received": self._messages_received,
                "last_message_at": (
                    self._last_message_at.isoformat() if self._last_message_at else None
                ),
            }

    def _trace_control(
        self, kind: str, direction: str, *, topic: str | None = None,
        mid: int | None = None, code: int | None = None,
    ) -> None:
        emit_trace(self._trace_sink, TraceEvent(
            datetime.now(UTC), "mqtt", kind, direction, topic=topic, mid=mid,
            data=json.dumps({"code": code}).encode() if type(code) is int else None,
        ))

    def _handle_log(self, _client: Any, _userdata: Any, _level: int, message: str) -> None:
        # Never forward arbitrary Paho log text: it can contain client IDs and payloads.
        if message == "Sending PINGREQ":
            self._trace_control("pingreq", "out")
        elif message == "Received PINGRESP":
            self._trace_control("pingresp", "in")

    def publish(
        self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False
    ) -> PublishReceipt:
        if (
            not isinstance(topic, str) or not topic or any(char in topic for char in "\0+#")
            or len(topic.encode("utf-8")) > 1024
        ):
            raise ValueError("invalid MQTT publish topic")
        if not isinstance(payload, bytes) or len(payload) > 65536:
            raise ValueError("invalid MQTT payload")
        if type(qos) is not int or qos not in (0, 1, 2) or type(retain) is not bool:
            raise ValueError("invalid MQTT publish options")
        if not self.connected:
            raise NetworkError("MQTT is disconnected")
        try:
            info = self._client.publish(topic, payload, qos=qos, retain=retain)
        except (ValueError, RuntimeError, OSError) as err:
            raise NetworkError("MQTT publish failed") from err
        if info.rc != 0:
            raise MqttPublishError(int(info.rc))
        emit_trace(self._trace_sink, TraceEvent(
            datetime.now(UTC), "mqtt", "tx", "out", topic=topic, data=payload,
            mid=info.mid, qos=qos, retain=retain,
        ))
        return PublishReceipt(info, qos)

    def connect(self) -> None:
        """Start the background network loop and connect asynchronously."""
        self._client.connect_async(self._endpoint, self._port, keepalive=60)
        self._client.loop_start()

    def subscribe(self, topics: str | Iterable[str]) -> None:
        """Remember each topic once. CONNACK submits any pre-connect subscriptions."""
        if isinstance(topics, str):
            topics = [topics]
        with self._lock:
            self._add_subscriptions(topics)

    def set_subscriptions(self, topics: set[str]) -> None:
        """Synchronize the broker and reconnect list to the current inventory."""
        with self._lock:
            removed = self._subscriptions - topics
            if removed:
                self._subscriptions.difference_update(removed)
                self._acknowledged.difference_update(removed)
                self._rejected.difference_update(removed)
                # Retired SUBACKs must not grant readiness after removal and re-add.
                self._pending = {
                    mid: topic for mid, topic in self._pending.items() if topic not in removed
                }
                if self._connected:
                    for topic in removed:
                        self._client.unsubscribe(topic)
            self._add_subscriptions(topics)

    def _add_subscriptions(self, topics: Iterable[str]) -> None:
        for topic in topics:
            if topic not in self._subscriptions:
                self._subscriptions.add(topic)
                if self._connected:
                    self._submit(topic)

    def _submit(self, topic: str) -> None:
        # Keep the lock across submission and MID registration: Paho's network thread
        # can receive a SUBACK before subscribe() returns to the HA thread.
        rc, mid = self._client.subscribe(topic, qos=0)
        if rc == 0:
            self._pending[mid] = topic
        else:
            self._rejected.add(topic)
        self._trace_control("subscribe", "out", topic=topic, mid=mid, code=int(rc))

    def set_readiness_callback(self, notify: Callable[[], None] | None) -> None:
        """Wake a candidate's owner when the broker changes its handshake state."""
        with self._lock:
            self._notify = notify

    def activate_if_subscribed(self, required: set[str], activate: Callable[[], None]) -> bool:
        """Activate synchronously while the broker state still satisfies the handoff."""
        with self._lock:
            if self._connection_failed or self._rejected & required:
                raise ConnectionError("Broker rejected the connection or a required subscription")
            if not self._connected or not required <= self._acknowledged:
                return False
            activate()
            return True

    def _handle_subscribe(
        self, _client: Any, _userdata: Any, mid: int, reasons: list[Any], _properties: Any
    ) -> None:
        with self._lock:
            topic = self._pending.pop(mid, None)
            if topic is None:
                return
            # One filter per SUBSCRIBE, hence exactly one granted QoS or failure.
            if len(reasons) == 1 and reasons[0] in (0, 1, 2):
                self._acknowledged.add(topic)
            else:
                self._rejected.add(topic)
            code = getattr(reasons[0], "value", reasons[0]) if len(reasons) == 1 else None
            self._trace_control("suback", "in", topic=topic, mid=mid, code=code)
            if self._notify is not None:
                self._notify()

    def disconnect(self) -> None:
        """Say goodbye to the broker, then stop the network loop.

        The order matters: ``disconnect()`` only queues a DISCONNECT packet, and it is the
        network loop that puts it on the wire. Stopping the loop first would drop the packet
        and leave the broker holding the session open until it times out — which, with a
        client id derived from the config entry, blocks the *next* connection after a reload.
        """
        try:
            self._client.disconnect()
        finally:
            self._client.loop_stop()
            self._connected = False

    # -- paho callbacks (run on paho's network thread) ---------------------------------
    def _handle_message(self, _client: Any, _userdata: Any, message: Any) -> None:
        received_at = datetime.now(UTC)
        with self._lock:
            self._messages_received += 1
            self._last_message_at = received_at
        emit_trace(self._trace_sink, TraceEvent(
            received_at, "mqtt", "rx", "in", topic=message.topic, data=message.payload,
            retain=message.retain, qos=getattr(message, "qos", None),
            mid=getattr(message, "mid", None),
        ))
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            # Keep the pipeline alive on a malformed frame instead of crashing the loop.
            _LOGGER.debug(
                "push frame on %s was not JSON (%s bytes), passing it through raw",
                redact_path(message.topic),
                len(message.payload),
            )
            payload = {"_raw": message.payload[:256].hex()}
        if not isinstance(payload, dict):
            payload = {"_value": payload}
        if self._on_frame is not None:
            self._on_frame(MqttFrame(message.topic, payload, message.retain, received_at))
        elif self._on_message is not None:
            self._on_message(message.topic, payload)

    def _handle_connect(
        self, client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None
    ) -> None:
        with self._lock:
            self._connected = reason_code == 0
            self._connection_failed = not self._connected
            self._acknowledged.clear()
            self._rejected.clear()
            self._pending.clear()
            if self._connected:
                for topic in self._subscriptions:
                    self._submit(topic)
            if self._notify is not None:
                self._notify()
        _LOGGER.debug("push connect result (%s)", reason_code)
        self._trace_control("connect", "in", code=getattr(reason_code, "value", reason_code))
        if self._on_connect is not None:
            self._on_connect(reason_code)

    def _handle_disconnect(
        self, _client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None
    ) -> None:
        with self._lock:
            self._connected = False
            self._acknowledged.clear()
            self._pending.clear()
            self._connection_failed = True
            if self._notify is not None:
                self._notify()
        _LOGGER.debug("push disconnected (%s)", reason_code)
        self._trace_control("disconnect", "in", code=getattr(reason_code, "value", reason_code))
        if self._on_disconnect is not None:
            self._on_disconnect(reason_code)
