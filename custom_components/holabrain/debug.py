"""Capture ownership and cached administrator views without account requests."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .aiodollin.redact import pseudonym
from .aiodollin.trace import TraceEvent
from .const import DOMAIN
from .debug_journal import DebugJournal
from .diagnostics import device_report
from .redaction import sanitize_trace

_DATA_KEY = f"{DOMAIN}_debug_manager"
_LOGGER = logging.getLogger(__name__)


@dataclass
class _Capture:
    token: object
    expires: datetime
    cancel: Callable[[], None] | None = None


class DebugBinding:
    def __init__(self, manager: DebugManager, entry_id: str) -> None:
        self.manager = manager
        self.entry_id = entry_id
        self.closed = False
        self.capture: _Capture | None = None

    def emit(self, event: TraceEvent, *, valid: Callable[[], bool] | None = None) -> None:
        with self.manager.lock:
            capture = self.capture
            if (
                self.closed
                or self.manager.bindings.get(self.entry_id) is not self
                or capture is None
                or capture.expires <= dt_util.utcnow()
            ):
                return
            token = capture.token
        self.manager.hass.loop.call_soon_threadsafe(self.manager.accept, self, token, event, valid)

    async def async_close(self) -> None:
        self.manager.close(self)


class DebugManager:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.lock = Lock()
        self.bindings: dict[str, DebugBinding] = {}
        self.journal = DebugJournal()

    def bind_entry(self, entry_id: str) -> DebugBinding:
        if old := self.bindings.get(entry_id):
            self.close(old)
        binding = DebugBinding(self, entry_id)
        with self.lock:
            self.bindings[entry_id] = binding
        return binding

    def close(self, binding: DebugBinding) -> None:
        with self.lock:
            binding.closed = True
            capture, binding.capture = binding.capture, None
            current = self.bindings.get(binding.entry_id) is binding
            if current:
                self.bindings.pop(binding.entry_id)
        if capture is not None and capture.cancel is not None:
            capture.cancel()
        if current:
            self.journal.forget_topics(binding.entry_id)

    def _binding(self, entry_id: str) -> DebugBinding:
        binding = self.bindings.get(entry_id)
        if binding is None or binding.closed:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_entry_not_loaded"
            )
        return binding

    def _start_until(self, entry_id: str, expires: datetime) -> None:
        self.stop(entry_id)
        binding = self._binding(entry_id)
        capture = _Capture(object(), expires)
        with self.lock:
            binding.capture = capture

        @callback
        def expire(_now: datetime) -> None:
            if binding.capture is capture:
                self.stop(entry_id)

        capture.cancel = async_call_later(
            self.hass, max(0, (expires - dt_util.utcnow()).total_seconds()), expire
        )

    def start(self, entry_id: str, *, duration_minutes: int = 15) -> dict[str, Any]:
        if type(duration_minutes) is not int or not 1 <= duration_minutes <= 60:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_invalid_duration"
            )
        if not self.capture_info(entry_id)["active"]:
            self._start_until(entry_id, dt_util.utcnow() + timedelta(minutes=duration_minutes))
        return self.capture_info(entry_id)

    def stop(self, entry_id: str) -> None:
        with self.lock:
            binding = self.bindings.get(entry_id)
            capture = binding.capture if binding is not None else None
            if binding is not None:
                binding.capture = None
        if capture is not None and capture.cancel is not None:
            capture.cancel()
        self.journal.forget_topics(entry_id)

    def clear(self, entry_id: str) -> None:
        binding = self.bindings.get(entry_id)
        capture = binding.capture if binding is not None else None
        if capture is not None:
            # Clearing changes the capture token as well as the journal generation.
            self._start_until(entry_id, capture.expires)
        self.journal.clear(entry_id)

    def capture_info(self, entry_id: str) -> dict[str, Any]:
        binding = self.bindings.get(entry_id)
        capture = binding.capture if binding is not None else None
        active = capture is not None and capture.expires > dt_util.utcnow()
        return {"active": active, "expires_at": capture.expires.isoformat() if active else None}

    @callback
    def accept(
        self,
        binding: DebugBinding,
        token: object,
        event: TraceEvent,
        valid: Callable[[], bool] | None = None,
    ) -> None:
        try:
            self._accept(binding, token, event, valid)
        except Exception as error:
            # asyncio logs callback arguments on failure; those still contain raw bytes.
            _LOGGER.debug("Could not record debug event (%s)", type(error).__name__)

    @callback
    def _accept(
        self,
        binding: DebugBinding,
        token: object,
        event: TraceEvent,
        valid: Callable[[], bool] | None = None,
    ) -> None:
        with self.lock:
            capture = binding.capture
            if (
                binding.closed
                or self.bindings.get(binding.entry_id) is not binding
                or capture is None
                or capture.token is not token
                or capture.expires <= dt_util.utcnow()
            ):
                return
        if valid is not None and not valid():
            return
        safe = sanitize_trace(event)
        if event.topic is not None:
            self.journal.remember_topic(binding.entry_id, event.topic)
            entry = self.hass.config_entries.async_get_entry(binding.entry_id)
            if entry is not None and entry.state is ConfigEntryState.LOADED:
                coordinator = entry.runtime_data.coordinator
                for code in coordinator.devices:
                    topics = (
                        coordinator.client.push_topics(code)
                        + coordinator.client.diagnostic_topics(code)
                    )
                    if any(
                        event.topic == topic or (
                            topic.endswith("/#") and (
                                event.topic == topic[:-2] or event.topic.startswith(topic[:-1])
                            )
                        )
                        for topic in topics
                    ):
                        safe["device_ref"] = pseudonym(code)
                        break
        self.journal.append(binding.entry_id, safe)

    def info(
        self,
        entry_id: str | None,
        *,
        after: int = 0,
        generation: str | None = None,
        limit: int = 200,
        export: bool = False,
    ) -> dict[str, Any]:
        if export:
            if entry_id is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="debug_entry_not_found"
                )
            return {"journal": self.journal.read(entry_id, after=0, limit=1000)}
        entries = self.hass.config_entries.async_entries(DOMAIN)
        result = {
            "entries": [
                {
                    "entry_id": e.entry_id,
                    "title": e.title,
                    "loaded": e.state is ConfigEntryState.LOADED,
                }
                for e in entries
            ]
        }
        if entry_id is None:
            return result
        result["capture"] = self.capture_info(entry_id)
        result["journal"] = self.journal.read(
            entry_id, after=after, generation=generation, limit=limit
        )
        result.update(status={}, devices=[], topics=[])
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return result
        coordinator = entry.runtime_data.coordinator
        frame = coordinator.freshness.last_frame
        result["status"] = {
            "mqtt_connected": coordinator.push_connected,
            "sse": coordinator.client.sse.diagnostics(),
            "mqtt": coordinator._mqtt.diagnostics() if coordinator._mqtt is not None else None,
            "mode": coordinator.mode,
            "last_push": coordinator.last_push.isoformat() if coordinator.last_push else None,
            "last_frame": frame.export() if frame else None,
            "certificate": coordinator.push_certificate.diagnostics(),
        }
        registry = dr.async_get(self.hass)
        device_ids = {
            code: device.id
            for device in dr.async_entries_for_config_entry(registry, entry_id)
            for domain, code in device.identifiers
            if domain == DOMAIN
        }
        known = {}
        for code, device in coordinator.devices.items():
            report = device_report(coordinator, code)
            reference = pseudonym(code)
            result["devices"].append(
                {
                    "device_ref": reference,
                    "device_id": device_ids.get(code),
                    "name": device.name,
                    "model": device.model,
                    "device_type": device.device_type,
                    "freshness": report["freshness"],
                    "online": report["state_online"],
                }
            )
            for topic in coordinator.client.push_topics(code):
                known[topic] = {
                    "topic": topic,
                    "device_ref": reference,
                    "channel": topic.rsplit("/", 1)[-1],
                    "source": "inventory",
                }
            for topic in coordinator.client.diagnostic_topics(code):
                known[topic] = {
                    "topic": topic,
                    "device_ref": reference,
                    "channel": "device/#" if topic.endswith("/#") else "midea/dev",
                    "source": "diagnostic",
                }
        for topic in self.journal.topics(entry_id):
            known.setdefault(topic, {"topic": topic, "source": "observed"})
        result["topics"] = list(known.values())
        return result


@callback
def get_debug_manager(hass: HomeAssistant) -> DebugManager:
    if _DATA_KEY not in hass.data:
        hass.data[_DATA_KEY] = DebugManager(hass)
    return hass.data[_DATA_KEY]
