"""Observe the last command per device without retaining or replaying its payload."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

READ_AFTER = 5
VERIFY_FOR = 30
STATES = ("idle", "sending", "accepted", "confirmed", "unconfirmed", "failed")


def _expected(kind: str, instruction: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """Only status fields can provide evidence. Some action codes are momentary."""
    if kind == "0xE1":
        power = str(instruction.get("power"))
        if power == "4":
            return {"power": ("1", "5")}
        if power == "1":
            return {"power": ("1", "5")}
        if power in ("2", "3"):
            # A reservation reports a decreasing countdown, never the submitted time.
            wanted = {"power": (power,)}
            if "modeEU" in instruction:
                wanted["modeEU"] = (str(instruction["modeEU"]),)
            if power == "3":
                wanted["runState"] = ("1",)
            return wanted
    if not all(type(v) in (str, int, float) for v in instruction.values()):
        return {}
    return {key: (str(value),) for key, value in instruction.items()}


@dataclass(slots=True)
class _Ticket:
    started: datetime
    expected: dict[str, tuple[str, ...]]
    state: str = "sending"
    source: str | None = None
    read: Callable[[], None] | None = None
    expire: Callable[[], None] | None = None

    def stop(self) -> None:
        if self.read:
            self.read()
        if self.expire:
            self.expire()
        self.read = self.expire = None
        self.expected.clear()


class CommandTracker:
    """One bounded verification window per appliance, with a single optional read."""

    def __init__(
        self, hass: HomeAssistant, notify: Callable[[], None], request_read: Callable[[], None]
    ) -> None:
        self._hass = hass
        self._notify = notify
        self._request_read = request_read
        self._tickets: dict[str, _Ticket] = {}

    def begin(self, code: str, kind: str, instruction: Mapping[str, Any]) -> _Ticket:
        self.forget(code)
        ticket = _Ticket(dt_util.utcnow(), _expected(kind, instruction))
        self._tickets[code] = ticket
        self._notify()
        return ticket

    def status(self, code: str) -> str:
        ticket = self._tickets.get(code)
        return ticket.state if ticket else "idle"

    def attributes(self, code: str) -> dict[str, str]:
        if not (ticket := self._tickets.get(code)):
            return {}
        result = {"sent_at": ticket.started.isoformat()}
        if ticket.source:
            result["source"] = ticket.source
        return result

    def _finish(self, code: str, ticket: _Ticket, state: str) -> None:
        if self._tickets.get(code) is ticket:
            ticket.stop()
            ticket.state = state
            self._notify()

    def fail(self, code: str, ticket: _Ticket) -> None:
        if ticket.state == "sending":
            self._finish(code, ticket, "failed")

    def accept(self, code: str, ticket: _Ticket) -> bool:
        """Return whether a local optimistic reflection is still appropriate."""
        if self._tickets.get(code) is not ticket or ticket.state != "sending":
            return False
        ticket.state = "accepted"

        @callback
        def read(_: datetime) -> None:
            if self._tickets.get(code) is ticket and ticket.state == "accepted":
                self._request_read()

        @callback
        def expired(_: datetime) -> None:
            self._finish(code, ticket, "unconfirmed")

        if ticket.expected:
            ticket.read = async_call_later(self._hass, READ_AFTER, read)
        ticket.expire = async_call_later(self._hass, VERIFY_FOR, expired)
        self._notify()
        return True

    def observe(
        self, code: str, fields: Mapping[str, Any], source: str, observed: datetime
    ) -> None:
        """Compare a single fresh report, never a merged or optimistic snapshot."""
        ticket = self._tickets.get(code)
        if (
            source not in ("http", "sse", "mqtt")
            or ticket is None
            or not ticket.expected
            or observed < ticket.started
        ):
            return
        if all(str(fields.get(key)) in values for key, values in ticket.expected.items()):
            ticket.source = source
            self._finish(code, ticket, "confirmed")

    def forget(self, code: str) -> None:
        if ticket := self._tickets.pop(code, None):
            ticket.stop()

    def close(self) -> None:
        for code in tuple(self._tickets):
            self.forget(code)
