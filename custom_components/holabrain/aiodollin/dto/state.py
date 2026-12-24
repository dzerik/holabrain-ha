"""Live device state.

Status arrives from two sources with different shapes:

* a full snapshot from ``appliance/query`` (all attribute keys at once), and
* incremental push frames on MQTT (often a single changed group, e.g.
  ``{"onlineChange": {"online": 1}}``).

:class:`DeviceState` stores a flat attribute map and knows how to fold a push delta into a
new immutable state so the coordinator never mutates shared data.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

# These keys can occur both on the envelope and inside a flattened group.
_PUSH_METADATA = frozenset({
    "_raw", "_value", "clientId", "hbt", "messageNo", "metadata", "msgId", "retain",
    "thingCode", "timeStamp", "timestamp", "ts", "will",
})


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
        online = parse_online(merged.get("online"))
        return cls(thing_code, MappingProxyType(merged), online=True if online is None else online)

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
    """Extract appliance values and explicit availability from an MQTT message."""
    flat: dict[str, Any] = {}
    online = None
    for key, value in payload.items():
        if key in _PUSH_METADATA:
            continue
        if key in {"query", "change", "deviceStatus"}:
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (ValueError, RecursionError):
                    continue
            if not isinstance(value, dict):
                continue
        if key in {"status", "onlineChange"} and not isinstance(value, dict):
            continue
        if key == "onlineChange":
            online = parse_online(value.get("online"))
        elif key == "online" or not isinstance(value, dict):
            flat[key] = value
        else:
            flat.update((k, v) for k, v in value.items() if k not in _PUSH_METADATA)
    flat_online = parse_online(flat.get("online"))
    if flat_online is None:
        flat.pop("online", None)
    return flat, online if flat_online is None else flat_online


def parse_online(value: Any) -> bool | None:
    """Parse a vendor online scalar, or return None for an absent or malformed flag."""
    if isinstance(value, str):
        return {"true": True, "1": True, "false": False, "0": False}.get(value.strip().casefold())
    if isinstance(value, (bool, int, float)):
        return bool(value)
    return None
