"""Bounded appliance history, populated by device observations only."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .care import care_summary, observe_care, record_care
from .const import DOMAIN
from .registry import DISHWASHER_PROGRAMS, OVEN_PROGRAMS, WASHER_PROGRAMS

MAX_CYCLES = 60


@dataclass(frozen=True)
class CycleSpec:
    phase: str
    active: tuple[str, ...]
    finished: str
    program: str
    programs: Mapping[str, str]
    paused: str | None = None


CYCLE_SPECS = {
    "dishwasher": CycleSpec(
        "washingState",
        ("1", "2", "3", "4"),
        "5",
        "modeEU",
        DISHWASHER_PROGRAMS,
    ),
    "washer": CycleSpec(
        "runState",
        ("2",),
        "4",
        "cycle",
        WASHER_PROGRAMS,
        "3",
    ),
    "oven": CycleSpec(
        "devstatus",
        ("3",),
        "4",
        "cookMode",
        {k: v.code for k, v in OVEN_PROGRAMS.items()},
        "6",
    ),
}


def activity_store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, 1, f"{DOMAIN}.activity_{entry_id}", private=True)


class Activity:
    """One local journal per account. Keep private identifiers out of entity attributes."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store = activity_store(hass, entry_id)
        self._data: dict[str, dict[str, Any]] = {}
        self._dirty = False

    async def async_load(self, codes: set[str]) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._data = {k: v for k, v in data.items() if k in codes and isinstance(v, dict)}
            if len(data) != len(self._data):
                self._changed()

    async def async_flush(self) -> None:
        if self._dirty:
            await self._store.async_save(self._data)
            self._dirty = False

    def _changed(self) -> None:
        self._dirty = True
        self._store.async_delay_save(lambda: self._data, 10)

    def forget(self, code: str) -> None:
        if self._data.pop(code, None) is not None:
            self._changed()

    def completed(self, code: str) -> int:
        return self._data.get(code, {}).get("completed", 0)

    def cycles(self, code: str) -> list[dict[str, str]]:
        return list(self._data.get(code, {}).get("cycles", []))

    def record(
        self, code: str, kind: str, action: str, at: datetime, *, cycles: int = 0
    ) -> None:
        state = self._data.setdefault(code, {}).setdefault("care", {})
        record_care(state, action, at, self.completed(code), cycles)
        self._changed()

    def care(self, code: str, kind: str) -> dict[str, Any]:
        state = self._data.get(code, {}).get("care", {})
        return care_summary(state, kind, self.completed(code))

    def observe(self, code: str, kind: str, fields: Mapping[str, Any], at: datetime) -> None:
        care = self._data.setdefault(code, {}).setdefault("care", {})
        if observe_care(care, kind, fields, at):
            self._changed()
        spec = CYCLE_SPECS.get(kind)
        if spec is None:
            return
        phase = fields.get(spec.phase)
        state = self._data.setdefault(code, {})
        program = str(fields.get(spec.program))
        name = next((k for k, v in spec.programs.items() if v == program), None)
        # A standby snapshot can carry the last stage for hours. A power-only
        # cancellation must also drop the pending programme.
        power = str(fields.get("power"))
        if (kind == "dishwasher" and power in {"0", "1", "2", "5"}) or (
            kind == "washer" and power == "0"
        ):
            if state.pop("active", None) is not None:
                self._changed()
            return
        if phase is None and not ("active" in state and name):
            return
        if str(phase) in spec.active or phase is None:
            if "active" not in state or (name and state["active"] != name):
                state["active"] = name or "unknown"
                self._changed()
        elif "active" in state and str(phase) != spec.paused:
            active = state.pop("active")
            if str(phase) == spec.finished:
                state["completed"] = self.completed(code) + 1
                state["cycles"] = [
                    *self.cycles(code),
                    {
                        "finished": dt_util.as_local(at).isoformat(timespec="seconds"),
                        "program": active,
                    },
                ][-MAX_CYCLES:]
            self._changed()
