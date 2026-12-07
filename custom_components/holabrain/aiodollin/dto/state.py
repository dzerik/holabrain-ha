"""Live device state.

Status arrives from two sources with different shapes:

* a full snapshot from ``appliance/query`` (all attribute keys at once), and
* incremental push frames on MQTT (often a single changed group, e.g.
  ``{"onlineChange": {"online": 1}}``).

:class:`DeviceState` stores a flat attribute map and knows how to fold a push delta into a
new immutable state so the coordinator never mutates shared data.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True, slots=True)
class DeviceState:
    """Immutable snapshot of one device's reported attributes."""

    thing_code: str
    attributes: MappingProxyType
    online: bool = True

    @classmethod
    def from_query(cls, thing_code: str, data: dict[str, Any]) -> DeviceState:
        """Build a state from an ``appliance/query`` payload.

        The status body is sometimes nested under a ``query`` key and sometimes returned
        flat; both are accepted. A sibling ``fault`` object (when present) is folded into
        the same flat attribute map, because fault codes are reported there rather than
        inside the status body.
        """
        attrs = data.get("query") if isinstance(data.get("query"), dict) else data
        merged = dict(attrs)
        fault = data.get("fault")
        if isinstance(fault, dict):
            for key, value in fault.items():
                merged.setdefault(key, value)
        online = _coerce_online(merged.get("online"), default=True)
        return cls(thing_code, MappingProxyType(merged), online=online)

    def get(self, key: str, default: Any = None) -> Any:
        return self.attributes.get(key, default)

    def apply_push(self, payload: dict[str, Any]) -> DeviceState:
        """Fold the decoded attributes and optional online flag into cached state."""
        return self.apply_push_fields(*push_fields(payload))

    def apply_push_fields(self, attributes: dict[str, Any], online: bool | None) -> DeviceState:
        """Fold an already parsed delta into cached state."""
        online = self.online if online is None else online
        if not attributes and online == self.online:
            return self
        merged = {**self.attributes, **attributes}
        return replace(self, attributes=MappingProxyType(merged), online=online)


def push_fields(payload: dict[str, Any]) -> tuple[dict[str, Any], bool | None]:
    """Flatten one level of MQTT groups and return the explicit online flag, if any."""
    flat: dict[str, Any] = {}
    online = None
    for key, value in payload.items():
        if key == "onlineChange" and isinstance(value, dict):
            online = value.get("online")
        elif isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    if flat.get("online") is not None:
        online = flat["online"]
    return flat, _coerce_online(online, default=False) if online is not None else None


def _coerce_online(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value not in ("0", "", "false", "False")
    return bool(value)
