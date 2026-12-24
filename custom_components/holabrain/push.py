"""Own the timer, candidate connection and credential slots for one config entry."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from threading import Lock
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .aiodollin.certificate_schedule import CertificateValidity, retry_delay
from .aiodollin.transport.mqtt import MqttClient
from .const import MODE_EXCLUSIVE
from .freshness import FrameReceipt

if TYPE_CHECKING:
    from .coordinator import HolabrainCoordinator

_LOGGER = logging.getLogger(__name__)
READY_TIMEOUT = 30
MAX_TIMER_DELAY = timedelta(days=1)
MAX_HANDOFF_FRAMES = 128


@dataclass(slots=True)
class GapFrame:
    """A normalized status delta withheld until the candidate is accepted."""

    code: str
    receipt: FrameReceipt
    fields: dict[str, Any]
    online: bool | None
    latest_link: bool = True
    latest_source: bool = True
    fill_missing: bool = False
    reported_status: bool = field(init=False)
    reported_online: bool | None = field(init=False)

    def __post_init__(self) -> None:
        self.reported_status = bool(self.fields.keys() - {"online"})
        self.reported_online = self.online


@dataclass(frozen=True, slots=True)
class _Observation:
    code: str | None
    received_at: datetime
    fields: frozenset[str] | None
    online: bool
    mqtt: bool

    def supersede(self, frame: GapFrame) -> None:
        if self.mqtt:
            frame.latest_link = False
        if self.code != frame.code:
            return
        if self.fields is None:  # A full HTTP snapshot supersedes every field.
            frame.fields.clear()
        else:
            for key in self.fields:
                frame.fields.pop(key, None)
        if self.fields is None or self.online:
            frame.online = None
            frame.fields.pop("online", None)
        # HTTP defaults and optimistic writes can change the live flag; only an
        # explicit vendor observation displaces a confirmed MQTT online receipt.
        if self.online and (self.fields is None or self.mqtt):
            frame.reported_online = None
        if not self.mqtt or self.fields is None or self.fields - {"online"}:
            frame.latest_source = False
            if self.mqtt:
                frame.reported_status = False


class PushHandoff:
    """Hold candidate deltas until broker readiness, excluding fields superseded in the meantime."""

    def __init__(self, generation: object, incumbent: MqttClient | None) -> None:
        self.generation = generation
        self.incumbent = incumbent
        self._lock = Lock()
        self._frames: list[GapFrame] = []
        self._observations: deque[_Observation] = deque(maxlen=MAX_HANDOFF_FRAMES)
        self._discarded_until: datetime | None = None
        self._sealed = False
        self._overflow = False

    def buffer(self, frame: GapFrame) -> bool:
        """Capture on Paho's thread before it can process the final SUBACK."""
        with self._lock:
            if self._sealed:
                return False
            at = frame.receipt.received_at
            if self._discarded_until and at < self._discarded_until:
                self._overflow = True  # Cannot order this frame against evicted observations.
                return True
            for event in self._observations:
                if event.received_at > at:
                    event.supersede(frame)
            if len(self._frames) == MAX_HANDOFF_FRAMES:
                self._overflow = True
            else:
                self._frames.append(frame)
            return True

    def observe(
        self,
        code: str | None,
        at: datetime,
        fields: dict[str, Any] | None,
        *,
        online: bool,
        mqtt: bool = False,
    ) -> None:
        event = _Observation(
            code, at, frozenset(fields) if fields is not None else None, online, mqtt
        )
        with self._lock:
            if len(self._observations) == self._observations.maxlen:
                evicted = self._observations[0].received_at
                self._discarded_until = max(self._discarded_until or evicted, evicted)
            self._observations.append(event)
            for frame in self._frames:
                # A tied UTC timestamp is resolved in actual acceptance order.
                if at >= frame.receipt.received_at:
                    event.supersede(frame)

    def forget(self, code: str) -> None:
        with self._lock:
            self._frames = [frame for frame in self._frames if frame.code != code]

    def seal(self) -> list[GapFrame]:
        with self._lock:
            if self._overflow:
                raise BufferError("MQTT handoff has incomplete observation history")
            self._sealed = True
            return self._frames


class PushCertificate:
    def __init__(self, owner: HolabrainCoordinator) -> None:
        self._owner = owner
        self._validity: CertificateValidity | None = None
        self._alternate = False
        self._due: datetime | None = None
        self._last_attempt: datetime | None = None
        self._result: str | None = None
        self._failures = 0
        self._timer: Callable[[], None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._changed = asyncio.Event()
        self.handoff: PushHandoff | None = None
        self._candidate: MqttClient | None = None

    def diagnostics(self) -> dict[str, str | None]:
        deferred = self._owner.mode != MODE_EXCLUSIVE
        return {
            "expires_at": self._validity.expires_at.isoformat() if self._validity else None,
            "next_attempt_at": self._due.isoformat() if self._due and not deferred else None,
            "last_attempt_at": self._last_attempt.isoformat() if self._last_attempt else None,
            "last_result": self._result,
            "deferred_reason": "cooperative" if deferred else None,
        }

    def _required_topics(self) -> set[str]:
        return {
            topic for code in self._owner.devices for topic in self._owner.client.push_topics(code)
        }

    def _topics(self) -> set[str]:
        return self._required_topics() | {
            topic
            for code in self._owner.devices
            for topic in self._owner.client.diagnostic_topics(code)
        }

    def inventory_changed(self) -> None:
        topics = self._topics()
        for client in (self._owner._mqtt, self._candidate):
            if client is not None:
                client.set_subscriptions(topics)
        self._changed.set()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    def _arm(self) -> None:
        self._cancel_timer()
        if self._owner._closed or self._owner.mode != MODE_EXCLUSIVE or self._due is None:
            return
        # A long-lived cert gets a local clock check at least daily, without a cloud call.
        wake = min(self._due, dt_util.utcnow() + MAX_TIMER_DELAY)
        self._timer = async_track_point_in_utc_time(self._owner.hass, self._wake, wake)

    @callback
    def _wake(self, _now: datetime) -> None:
        self._timer = None
        if self._due is not None and dt_util.utcnow() >= self._due:
            self.request_renewal()
        else:
            self._arm()

    def _record_success(self, validity: CertificateValidity, result: str) -> None:
        self._validity = validity
        self._failures = 0
        now = dt_util.utcnow()
        self._due = validity.renew_at(now)
        self._result = result

    def _record_failure(self, error: Exception) -> None:
        self._failures += 1
        self._due = dt_util.utcnow() + retry_delay(self._failures)
        self._result = "failed"
        # Provider exception text can include private material or account details.
        _LOGGER.warning("MQTT certificate attempt failed (%s)", type(error).__name__)

    async def _executor[T](self, operation: Callable[..., T], *args: Any) -> T:
        # Cancelling an asyncio future does not stop its worker. Join before releasing
        # the slot so a late writer cannot recreate discarded credentials.
        future = self._owner.hass.async_add_executor_job(operation, *args)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            await future
            raise

    async def async_start(self) -> None:
        """Initial entry setup is explicit and does not wait for an asynchronous CONNACK."""
        self._last_attempt = dt_util.utcnow()
        try:
            await self._replace(initial=True)
        except Exception as err:
            self._record_failure(err)
        self._arm()

    def request_renewal(self) -> asyncio.Task[None] | None:
        if self._owner._closed or self._owner.mode != MODE_EXCLUSIVE:
            return None
        if self._task is None or self._task.done():
            self._cancel_timer()
            self._task = self._owner.hass.async_create_background_task(
                self._renew(), "HolaBrain MQTT certificate renewal", eager_start=False
            )
        return self._task

    async def _renew(self) -> None:
        self._last_attempt = dt_util.utcnow()
        self._due = None
        try:
            await self._replace(initial=False)
        except asyncio.CancelledError:
            if self._due is None:
                self._result = "cancelled"
                self._due = dt_util.utcnow() + retry_delay(1)
            raise
        except Exception as err:
            self._record_failure(err)
        finally:
            self._arm()

    def _check_allowed(self, initial: bool) -> None:
        if self._owner._closed or (not initial and self._owner.mode != MODE_EXCLUSIVE):
            raise asyncio.CancelledError

    async def _replace(self, *, initial: bool) -> None:
        owner = self._owner
        slot = False if initial else not self._alternate
        candidate: MqttClient | None = None
        old: MqttClient | None = None
        activated = False
        recovered: list[GapFrame] = []
        generation = object()

        def check_validity() -> None:
            if not validity.starts_at <= dt_util.utcnow() < validity.expires_at:
                raise ValueError("Invalid candidate validity")

        def activate() -> None:
            nonlocal old, activated, recovered
            self._check_allowed(initial)
            check_validity()
            if self.handoff is not None:
                recovered = self.handoff.seal()
            old = owner._activate_push(candidate, generation)
            self._alternate = slot
            activated = True

        try:
            if initial:
                # Clean a previous interrupted run even when certificate creation fails.
                await self._executor(owner._retire_push, None, not slot)
            self._check_allowed(initial)
            cert = await owner.client.certificates.async_create()
            self._check_allowed(initial)
            parsed = CertificateValidity.from_pem(cert.certificate_pem)
            if parsed is None:
                raise ValueError("Unreadable candidate certificate")
            validity = parsed
            check_validity()
            context = await self._executor(owner._prepare_push_tls, cert, slot)
            self._check_allowed(initial)
            candidate = owner._make_push_client(
                endpoint=cert.endpoint,
                port=cert.port,
                client_id=f"holabrain-{owner.config_entry.entry_id[:12]}{'b' if slot else ''}",
                ssl_context=context,
                generation=generation,
            )
            if initial:
                candidate.connect()
                candidate.set_subscriptions(self._topics())
                activate()
            else:
                self.handoff = PushHandoff(generation, owner._mqtt)
                self._candidate = candidate
                await self._wait_for_subscriptions(candidate, activate)
                owner._recover_push(recovered)
            self._record_success(validity, "started" if initial else "renewed")
        finally:
            self._candidate = None
            self.handoff = None
            if not activated:
                await self._executor(owner._retire_push, candidate, slot)
            elif not initial:
                await self._executor(owner._retire_push, old, not slot)

    async def _wait_for_subscriptions(
        self, candidate: MqttClient, activate: Callable[[], None]
    ) -> None:
        owner = self._owner
        loop = owner.hass.loop
        candidate.set_readiness_callback(lambda: loop.call_soon_threadsafe(self._changed.set))
        try:
            candidate.set_subscriptions(self._topics())
            candidate.connect()
            async with asyncio.timeout(READY_TIMEOUT):
                while True:
                    self._changed.clear()
                    self._check_allowed(False)
                    if candidate.activate_if_subscribed(self._required_topics(), activate):
                        return
                    await self._changed.wait()
        finally:
            candidate.set_readiness_callback(None)

    async def async_mode_changed(self) -> None:
        if self._owner.mode == MODE_EXCLUSIVE:
            self._arm()
        else:
            await self.async_stop()

    async def async_stop(self) -> None:
        self._cancel_timer()
        task = self._task
        if task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def async_close(self, active: MqttClient | None) -> None:
        await self.async_stop()
        await self._executor(self._owner._retire_push, active, self._alternate)
