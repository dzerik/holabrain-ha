"""Own the timer, candidate connection and credential slots for one config entry."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .aiodollin.certificate_schedule import CertificateValidity, retry_delay
from .aiodollin.transport.mqtt import MqttClient
from .const import MODE_EXCLUSIVE

if TYPE_CHECKING:
    from .coordinator import HolabrainCoordinator

_LOGGER = logging.getLogger(__name__)
READY_TIMEOUT = 30
MAX_TIMER_DELAY = timedelta(days=1)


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

    def diagnostics(self) -> dict[str, str | None]:
        deferred = self._owner.mode != MODE_EXCLUSIVE
        return {
            "expires_at": self._validity.expires_at.isoformat() if self._validity else None,
            "next_attempt_at": self._due.isoformat() if self._due and not deferred else None,
            "last_attempt_at": self._last_attempt.isoformat() if self._last_attempt else None,
            "last_result": self._result,
            "deferred_reason": "cooperative" if deferred else None,
        }

    def inventory_changed(self) -> None:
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

    def _record_success(self, validity: CertificateValidity | None, result: str) -> None:
        self._validity = validity
        self._failures = 0
        now = dt_util.utcnow()
        self._due = validity.renew_at(now) if validity else now + retry_delay(1)
        self._result = result if validity else "invalid_certificate"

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
        generation = object()

        def check_validity() -> None:
            if not initial and (
                validity is None or not validity.starts_at <= dt_util.utcnow() < validity.expires_at
            ):
                raise ValueError("Invalid candidate validity")

        def activate() -> None:
            nonlocal old, activated
            self._check_allowed(initial)
            check_validity()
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
            validity = CertificateValidity.from_pem(cert.certificate_pem)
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
                for code in owner.devices:
                    candidate.subscribe(owner.client.push_topics(code))
                activate()
            else:
                await self._wait_for_subscriptions(candidate, activate)
            self._record_success(validity, "started" if initial else "renewed")
        finally:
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
            candidate.connect()
            async with asyncio.timeout(READY_TIMEOUT):
                while True:
                    self._changed.clear()
                    self._check_allowed(False)
                    topics = {
                        topic for code in owner.devices for topic in owner.client.push_topics(code)
                    }
                    candidate.subscribe(topics)
                    if candidate.activate_if_subscribed(topics, activate):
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
