"""Opt-in account owner for applications without a scheduler or an SSE reader."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from .dto.device import Device
from .dto.state import DeviceState
from .exceptions import AuthError, DollinError
from .transport.sse import SseUpdate

if TYPE_CHECKING:
    from .client import DollinClient

_TOKEN_CHECK = 60
_RENEW_BEFORE = 3600
_BUFFER = 256


@dataclass(frozen=True, slots=True)
class DeviceEvent:
    """A complete, merged snapshot at the time of this observation."""

    thing_code: str
    fields: Mapping[str, Any]
    online: bool
    source: Literal["http", "sse"]


class Connection:
    """One bounded event stream. Enter and leave through DollinClient.connect()."""

    def __init__(self, client: DollinClient, poll_interval: float | None) -> None:
        if poll_interval is not None and (
            isinstance(poll_interval, bool)
            or not math.isfinite(poll_interval)
            or poll_interval <= 0
        ):
            raise ValueError("poll_interval must be finite and positive or None")
        self._client = client
        self._interval = poll_interval
        self.devices: tuple[Device, ...] = ()
        self._inventory: dict[str, Device] = {}
        self._states: dict[str, DeviceState] = {}
        self._queue: asyncio.Queue[DeviceEvent | None] = asyncio.Queue(_BUFFER)
        self._tasks: list[asyncio.Task[None]] = []
        self._error: Exception | None = None
        self._closed = False
        self._poll_errors = self._renew_errors = self._dropped = 0

    async def _start(self) -> None:
        self.devices = tuple(await self._client.devices.async_list())
        self._inventory = {d.thing_code: d for d in self.devices if d.thing_code}
        if not self._inventory:
            raise ValueError("No appliances found")
        await self._renew()
        await self._poll()
        self._tasks = [
            asyncio.create_task(self._client.sse.async_run(self._receive)),
            asyncio.create_task(self._maintain()),
        ]
        for task in self._tasks:
            task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[None]) -> None:
        if self._closed or task.cancelled():
            return
        error = task.exception()
        if error is None and self._interval is not None:
            # Unsupported SSE region. Polling still supplies complete snapshots.
            return
        self._error = error
        self._stop()

    def _stop(self) -> None:
        if not self._closed:
            self._closed = True
            for task in self._tasks:
                task.cancel()
            self._enqueue(None)

    async def _close(self) -> None:
        self._stop()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _enqueue(self, event: DeviceEvent | None) -> None:
        if self._queue.full():
            self._queue.get_nowait()
            self._dropped += 1
        self._queue.put_nowait(event)

    def _publish(self, state: DeviceState, source: Literal["http", "sse"]) -> None:
        self._states[state.thing_code] = state
        self._enqueue(DeviceEvent(state.thing_code, state.attributes, state.online, source))

    def _receive(self, update: SseUpdate) -> bool:
        device = self._inventory.get(update.thing_code)
        if self._closed or device is None:
            return False
        state = self._states.get(update.thing_code)
        if state is None:
            state = DeviceState(update.thing_code, MappingProxyType({}), device.online)
        self._publish(state.apply_push_fields(update.fields, update.online), "sse")
        return True

    async def _renew(self) -> None:
        remaining = self._client.token_seconds_remaining()
        if remaining is not None and remaining <= _RENEW_BEFORE:
            try:
                await self._client.async_extend_token()
            except AuthError:
                raise
            except DollinError:
                self._renew_errors += 1

    async def _poll(self) -> None:
        for code in self._inventory:
            before = self._states.get(code)
            try:
                state = await self._client.devices.async_get_state(code)
            except AuthError:
                raise
            except DollinError:
                self._poll_errors += 1
                continue
            # A push received during the HTTP request is newer than its starting snapshot.
            if before is self._states.get(code):
                self._publish(state, "http")

    async def _maintain(self) -> None:
        clock = asyncio.get_running_loop().time
        renew_at = clock() + _TOKEN_CHECK
        poll_at = clock() + (self._interval or math.inf)
        while True:
            await asyncio.sleep(max(0, min(renew_at, poll_at) - clock()))
            if clock() >= renew_at:
                await self._renew()
                renew_at = clock() + _TOKEN_CHECK
            if self._interval is not None and clock() >= poll_at:
                await self._poll()
                poll_at = clock() + self._interval

    async def events(self) -> AsyncIterator[DeviceEvent]:
        """Yield initial and subsequent snapshots to one consumer until closed."""
        while not self._closed or not self._queue.empty():
            item = await self._queue.get()
            if item is None:
                break
            yield item
        if self._error is not None:
            raise self._error

    def diagnostics(self) -> dict[str, Any]:
        return {
            "sse": self._client.sse.diagnostics(),
            "poll_errors": self._poll_errors,
            "renew_errors": self._renew_errors,
            "dropped": self._dropped,
        }
