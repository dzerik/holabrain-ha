"""Transport contracts and an isolated, deterministic appliance replay."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from ..const import DEFAULT_REGION, MQTT_CHANNELS, MQTT_TOPIC_TEMPLATE
from ..dto.state import DeviceState, parse_online
from .mqtt import MqttFrame
from .sse import SseUpdate

_PRIVATE = re.compile(
    r"token|password|credential|secret|account|serial|ssid|email|deviceId|thingCode|applianceId|"
    r"userName|deviceSN|clientId|userId|apiKey|accessKey|privateKey|macAddress|applianceCode|"
    r"mobilePhone|^imei$|^uuid$|^sn$|^ip$",
    re.I,
)


@runtime_checkable
class DeviceTransport(Protocol):
    """The subset shared by DeviceApi, replay, and external transport implementations."""

    async def async_get_state(self, thing_code: str) -> DeviceState: ...

    async def async_send_instruction(
        self, thing_code: str, instruction: dict[str, Any]
    ) -> None: ...


class LanTransport(DeviceTransport, Protocol):
    """Optional LAN extension point. The library never discovers or opens a LAN session."""

    def updates(self, thing_code: str) -> AsyncIterator[DeviceState]: ...


def apply_observation(
    current: DeviceState,
    update: DeviceState | SseUpdate | MqttFrame,
    *,
    region: str = DEFAULT_REGION,
) -> DeviceState:
    """Fold an already received observation for one device, never acquiring a session."""
    if isinstance(update, MqttFrame):
        topics = {
            MQTT_TOPIC_TEMPLATE.format(region=region, thing_code=current.thing_code, channel=c): c
            for c in MQTT_CHANNELS
        }
        channel = topics.get(update.topic)
        if not channel:
            raise ValueError("Unexpected observation topic")
        if update.retain:
            return current
        if channel in {"hbt", "will"}:
            return current.apply_push_fields({}, channel == "hbt")
        return current.apply_push(update.payload)
    if update.thing_code != current.thing_code:
        raise ValueError("Unexpected observation device")
    if isinstance(update, SseUpdate):
        return current.apply_push_fields(update.fields, update.online)
    return update


def _key(key: object) -> bool:
    return (
        isinstance(key, str)
        and bool(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,79}", key))
        and not _PRIVATE.search(key.replace("_", ""))
    )


def _snapshot(thing_code: str, state: dict) -> DeviceState:
    if len(state) > 256 or not all(_key(k) for k in state):
        raise ValueError("Invalid snapshot fields")
    if "online" in state and parse_online(state["online"]) is None:
        raise ValueError("Unknown availability")
    for value in state.values():
        if (
            type(value) not in (str, bool, int, float, type(None))
            or (isinstance(value, str) and len(value) > 255)
            or (type(value) in (float, int) and not abs(value) <= 2**53 - 1)
        ):
            raise ValueError("Expected short scalar values")
    return DeviceState.from_query(thing_code, state)


def _seconds(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 2**53 - 1:
        raise ValueError("Invalid virtual time")
    return float(value)


def _text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable()


def _domain(spec: dict) -> set[str]:
    if spec["platform"] == "switch":
        on, off = spec.get("on"), spec.get("off")
        if not _text(on) or not _text(off) or on == off:
            raise ValueError("Invalid polarity")
        return {on, off}
    if spec["platform"] == "select":
        options = spec.get("options")
        if not isinstance(options, dict) or not all(_text(v) for v in options.values()):
            raise ValueError("Invalid options")
        if len(set(options.values())) != len(options):
            raise ValueError("Ambiguous options")
        return set(options)
    bounds = spec.get("range")
    if not isinstance(bounds, dict):
        raise ValueError("Missing range")
    values = [bounds.get(k) for k in ("min", "max", "step")]
    if not all(type(v) in (float, int) and abs(v) <= 1e12 for v in values):
        raise ValueError("Invalid range")
    low, high, step = (Decimal(str(v)) for v in values)
    if not low < high or step < Decimal("1e-10") or high - low > step * 255 or (high - low) % step:
        raise ValueError("Invalid step")
    return {format(low + i * step, "f") for i in range(int((high - low) / step) + 1)}


def _controls(manifest: dict | None) -> dict[str, tuple[set[str], dict]]:
    """Check the wire domain without importing the Home Assistant loader."""
    if manifest is None:
        return {}
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int:
        raise ValueError("Invalid manifest")
    device = manifest.get("device")
    entities = manifest.get("entities")
    if (
        manifest["schema"] != 1
        or not isinstance(device, dict)
        or not isinstance(entities, dict)
        or len(entities) > 256
    ):
        raise ValueError("Invalid manifest")
    controls = {}
    for key, spec in entities.items():
        if not _key(key) or not isinstance(spec, dict) or not _text(spec.get("platform")):
            raise ValueError("Invalid entity")
        if spec.get("platform") not in {"switch", "select", "number"}:
            continue
        if (
            not re.fullmatch(r"0x[0-9A-F]{2}", str(device.get("type")))
            or not isinstance(device.get("model"), str)
            or not re.fullmatch(r"[a-zA-Z0-9]{8}", device["model"])
            or type(device.get("protocol")) is not int
            or device["protocol"] < 0
            or (
                device.get("subtype") is not None
                and (
                    not isinstance(device["subtype"], str)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", device["subtype"])
                )
            )
        ):
            raise ValueError("Missing control scope")
        when = spec.get("when")
        if not isinstance(when, dict) or not all(_key(k) and _text(v) for k, v in when.items()):
            raise ValueError("Invalid guard")
        codes = _domain(spec)
        if not codes or not all(map(_text, codes)) or sorted(codes) != spec.get("verified_codes"):
            raise ValueError("Incomplete write evidence")
        controls[key] = codes, when.copy()
    return controls


class ReplayTransport:
    """A single device advancing only on explicit virtual time changes."""

    def __init__(
        self, episode: list[dict], *, manifest: dict | None = None, thing_code: str = "replay"
    ) -> None:
        self._controls = _controls(manifest)
        if not isinstance(episode, list) or not 1 <= len(episode) <= 512:
            raise ValueError("Expected 1 to 512 snapshots")
        self._frames: list[tuple[float, DeviceState]] = []
        for frame in episode:
            if not isinstance(frame, dict) or not isinstance(frame.get("state"), dict):
                raise ValueError("Expected a complete frame")
            at = _seconds(frame.get("at_s"))
            if (not self._frames and at != 0) or (self._frames and at <= self._frames[-1][0]):
                raise ValueError("Frame times must increase strictly from zero")
            self._frames.append((at, _snapshot(thing_code, frame["state"])))
        self._index = 0
        self._now = 0.0

    @property
    def state(self) -> DeviceState:
        return self._frames[self._index][1]

    @property
    def now(self) -> float:
        return self._now

    def advance_to(self, at_s: float) -> DeviceState:
        at = _seconds(at_s)
        if at < self.now:
            raise ValueError("Virtual time cannot move backwards")
        self._now = at
        while self._index + 1 < len(self._frames) and self._frames[self._index + 1][0] <= at:
            self._index += 1
        return self.state

    def advance(self, seconds: float) -> DeviceState:
        return self.advance_to(self.now + _seconds(seconds))

    async def async_get_state(self, thing_code: str) -> DeviceState:
        if thing_code != self.state.thing_code:
            raise ValueError("Unknown replay device")
        return self.state

    def rejection(self, instruction: dict[str, Any]) -> str | None:
        """Return a stable diagnostic reason, without predicting a device response."""
        if self.now > self._frames[-1][0]:
            return "outside_episode"
        if not isinstance(instruction, dict) or len(instruction) != 1:
            return "invalid_instruction"
        key, value = next(iter(instruction.items()))
        if key not in self._controls:
            return "unverified"
        codes, guards = self._controls[key]
        if not isinstance(value, str) or value not in codes:
            return "unknown_code"
        if not self.state.online:
            return "offline"
        if any(self.state.get(k) is None or str(self.state.get(k)) != v for k, v in guards.items()):
            return "guard"
        return None

    async def async_send_instruction(self, thing_code: str, instruction: dict[str, Any]) -> None:
        """Run a local trial. Only an observed frame can change the stored state."""
        await self.async_get_state(thing_code)
        if reason := self.rejection(instruction):
            raise ValueError(reason)


def replay_episode(
    episode: list[dict], *, manifest: dict | None = None, commands: list[dict] | None = None
) -> dict:
    """Check time-ordered trials against an observation episode, without any I/O."""
    twin = ReplayTransport(episode, manifest=manifest)
    if commands is None:
        commands = []
    if not isinstance(commands, list) or len(commands) > 4096:
        raise ValueError("Expected up to 4096 command trials")
    results = []
    for trial in commands:
        if not isinstance(trial, dict) or "instruction" not in trial:
            raise ValueError("Expected a timed instruction")
        at = _seconds(trial.get("at_s"))
        if at > episode[-1]["at_s"]:
            raise ValueError("Trial outside the recorded interval")
        twin.advance_to(at)
        reason = twin.rejection(trial["instruction"])
        results.append({"at_s": at, "accepted": reason is None, "reason": reason})
    accepted = sum(row["accepted"] for row in results)
    return {
        "schema": 1,
        "frames": [{"at_s": f["at_s"], "state": f["state"].copy()} for f in episode],
        "commands": results,
        "totals": {
            "frames": len(episode),
            "commands": len(results),
            "accepted": accepted,
            "rejected": len(results) - accepted,
        },
    }
