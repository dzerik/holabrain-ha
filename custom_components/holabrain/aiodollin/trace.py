"""Opt-in transport evidence, with authentication bodies excluded at the source."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime

from .const import (
    EP_APPLIANCE_QUERY,
    EP_APPLIANCE_QUERY_ALT,
    EP_DEVICE_COMMAND,
    EP_DEVICE_COMMAND_ALT,
    EP_FUNCTION_DICT,
)

_DEVICE_PATHS = tuple(
    re.compile(re.escape(route).replace(re.escape("{thing_code}"), r"([^/?#]+)"))
    for route in (
        EP_APPLIANCE_QUERY, EP_APPLIANCE_QUERY_ALT, EP_DEVICE_COMMAND, EP_DEVICE_COMMAND_ALT,
    )
)
MAX_TRACE_BYTES = 65536
STATISTICS_TRACE_PATHS = frozenset(
    f"/v1/statistics/data/report/{period}" for period in ("day", "month", "year")
)


def trace_resource(path: str) -> str | None:
    for route in _DEVICE_PATHS:
        if match := route.fullmatch(path):
            return match[1]
    return None


def body_trace_allowed(path: str) -> bool:
    return (
        path == EP_FUNCTION_DICT or path in STATISTICS_TRACE_PATHS
        or trace_resource(path) is not None
    )


@dataclass(frozen=True)
class TraceEvent:
    at: datetime
    transport: str
    kind: str
    direction: str
    exchange_id: str | None = None
    path: str | None = None
    topic: str | None = None
    data: bytes | None = None
    status_code: int | None = None
    business_code: int | str | None = None
    elapsed_ms: float | None = None
    mid: int | None = None
    qos: int | None = None
    retain: bool | None = None
    resource_id: str | None = None
    model: str | None = None
    truncated: bool = False
    data_size: int = 0

    def __post_init__(self) -> None:
        if self.data is not None:
            data = bytes(self.data)
            object.__setattr__(self, "data_size", len(data))
            object.__setattr__(self, "data", data[:MAX_TRACE_BYTES])
            object.__setattr__(self, "truncated", self.truncated or len(data) > MAX_TRACE_BYTES)


TraceSink = Callable[[TraceEvent], None]


def emit_trace(sink: TraceSink | None, event: TraceEvent) -> None:
    if sink is not None:
        # Observation must never break account requests or Paho's network thread.
        with suppress(Exception):
            sink(event)
