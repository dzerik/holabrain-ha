"""Local receipt times and provenance for cached appliance observations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

StateSource = Literal["http", "mqtt", "optimistic"]
OnlineSource = Literal["http", "http_default", "mqtt", "optimistic"]
PushChannel = Literal["dev", "hbt", "will"]


@dataclass(frozen=True, slots=True)
class FrameReceipt:
    """MQTT receipt safe to export, with only the fixed channel from the topic."""

    channel: PushChannel | None
    retain: bool
    received_at: datetime

    def export(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "retain": self.retain,
            "received_at": self.received_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class OnlineObservation:
    source: Literal["http", "mqtt"]
    value: bool
    received_at: datetime

    def export(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "value": self.value,
            "received_at": self.received_at.isoformat(),
        }


@dataclass(slots=True)
class _DeviceFreshness:
    last_poll_at: datetime | None = None
    last_status_frame: FrameReceipt | None = None
    state_source: StateSource | None = None
    online_source: OnlineSource | None = None
    online_at: datetime | None = None
    last_explicit_online: OnlineObservation | None = None

    def observe_online(
        self, source: Literal["http", "mqtt"], received_at: datetime, value: bool
    ) -> None:
        previous = self.last_explicit_online
        if previous is None or received_at >= previous.received_at:
            self.last_explicit_online = OnlineObservation(source, value, received_at)


class Freshness:
    """Tracks receipts without deciding availability or initiating cloud requests."""

    def __init__(self) -> None:
        self.last_frame: FrameReceipt | None = None
        self._devices: dict[str, _DeviceFreshness] = {}

    def record_poll(
        self, thing_code: str, received_at: datetime, explicit_online: bool | None
    ) -> None:
        info = self._devices.setdefault(thing_code, _DeviceFreshness())
        info.last_poll_at = received_at
        if explicit_online is not None:
            info.observe_online("http", received_at, explicit_online)

    def apply_poll(
        self,
        thing_code: str,
        *,
        state_source: StateSource,
        online_source: OnlineSource,
        online_at: datetime,
    ) -> None:
        """Set provenance of the poll result after any newer push deltas have been merged."""
        info = self._devices.setdefault(thing_code, _DeviceFreshness())
        info.state_source = state_source
        info.online_source = online_source
        info.online_at = online_at

    def record_push(
        self, thing_code: str, receipt: FrameReceipt, *, status: bool, online: bool | None
    ) -> None:
        """Keep vendor receipt history even when newer state supersedes the delta."""
        if not status and online is None:
            return
        info = self._devices.setdefault(thing_code, _DeviceFreshness())
        previous = info.last_status_frame
        if status and (previous is None or receipt.received_at >= previous.received_at):
            info.last_status_frame = receipt
        if online is not None:
            info.observe_online("mqtt", receipt.received_at, online)

    def apply_push(
        self, thing_code: str, received_at: datetime, *, status: bool, online: bool
    ) -> None:
        """Record the source only for values applied to the live state."""
        info = self._devices.setdefault(thing_code, _DeviceFreshness())
        if status:
            info.state_source = "mqtt"
        if online:
            info.online_source = "mqtt"
            info.online_at = received_at

    def record_optimistic(
        self, thing_code: str, applied_at: datetime, *, updates_online: bool
    ) -> None:
        info = self._devices.setdefault(thing_code, _DeviceFreshness())
        info.state_source = "optimistic"
        if updates_online:
            info.online_source = "optimistic"
            info.online_at = applied_at

    def forget(self, thing_code: str) -> None:
        """Discard receipts when the appliance leaves the inventory."""
        self._devices.pop(thing_code, None)

    def export(self, thing_code: str) -> dict[str, Any]:
        """Return a separate, JSON-serializable provenance record for an appliance."""
        info = self._devices.get(thing_code) or _DeviceFreshness()
        frame = info.last_status_frame
        explicit = info.last_explicit_online
        push_at = frame.received_at if frame else None
        status_at = max((at for at in (info.last_poll_at, push_at) if at is not None), default=None)
        return {
            "last_status_at": _isoformat(status_at),
            "last_poll_at": _isoformat(info.last_poll_at),
            "last_status_push_at": _isoformat(push_at),
            "last_status_frame": frame.export() if frame else None,
            "state_source": info.state_source,
            "online_source": info.online_source,
            "online_at": _isoformat(info.online_at),
            "last_explicit_online": explicit.export() if explicit else None,
        }


def _isoformat(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
