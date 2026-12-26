"""Bounded maintenance observations. No device writes, timers or network calls."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Any

from homeassistant.util import dt as dt_util

# A category must opt in and name the fields it actually reports.
REFILLS = {
    "dishwasher": {
        "salt": ("salt", "saltTimes"),
        "rinse_aid": ("brightenAgent", "brightenAgentTimes"),
    },
    "washer": {},
}
COUNTERS = {"dishwasher": "totalwashTimes", "washer": "washTimeFromClean"}
MAX_REFILLS = 12
_PRIORITY = {"observed": 0, "manual": 1, "counter": 2}


def _reading(value: Any) -> int | None:
    raw = str(value)
    return int(raw) if len(raw) <= 10 and raw.isascii() and raw.isdigit() else None


def _stamp(at: datetime) -> str:
    return dt_util.as_local(at).isoformat(timespec="seconds")


def _event(item: dict, at: datetime, source: str, quantity: int = 1) -> None:
    events = item.setdefault("events", [])
    event = {"at": _stamp(at), "source": source, "quantity": quantity}
    if events:
        previous = events[-1]
        delta = at - datetime.fromisoformat(previous["at"])
        # One refill can cause a manual mark, a flag change and a delayed count.
        if delta < timedelta(hours=24):
            if source == previous["source"] == "counter":
                event["quantity"] += previous["quantity"]
            elif _PRIORITY[source] <= _PRIORITY[previous["source"]]:
                return
            events[-1] = event
            return
    events.append(event)
    del events[:-MAX_REFILLS]


def _predict(events: list[dict]) -> str | None:
    """Only estimate after two separate, unambiguous refill intervals."""
    intervals = []
    for left, right in reversed(list(pairwise(events))):
        if left["quantity"] != 1 or right["quantity"] != 1:
            break
        intervals.append(datetime.fromisoformat(right["at"]) - datetime.fromisoformat(left["at"]))
    if len(intervals) < 2:
        return None
    return _stamp(datetime.fromisoformat(events[-1]["at"]) + median(intervals))


def observe_care(state: dict, kind: str, fields: Mapping[str, Any], at: datetime) -> bool:
    """Fold partial snapshots into the journal, leaving absent readings alone."""
    if kind not in COUNTERS:
        return False
    changed = False
    total = _reading(fields.get(COUNTERS[kind]))
    if total is not None and total != state.get("counter"):
        if total < state.get("counter", 0):
            state.pop("baseline", None)
        state["counter"] = total
        changed = True
    if kind == "washer" and (flag := _reading(fields.get("barrelSelfClean"))) in (0, 1):
        changed |= state.get("appliance_due") != bool(flag)
        state["appliance_due"] = bool(flag)
    for key, (warning, count) in REFILLS[kind].items():
        low = _reading(fields.get(warning))
        value = _reading(fields.get(count))
        if low not in (0, 1) and value is None:
            continue
        item = state.setdefault("refills", {}).setdefault(key, {"events": []})
        if low in (0, 1) and item.get("low") != bool(low):
            if item.get("low") and not low:
                _event(item, at, "observed")
            item["low"] = bool(low)
            changed = True
        if value is not None and value != item.get("count"):
            before = item.get("count")
            if before is not None and value > before:
                _event(item, at, "counter", value - before)
            item["count"] = value
            changed = True
    return changed


def record_care(state: dict, action: str, at: datetime, completed: int, cycles: int) -> None:
    """Save local marks independently from the cloud filter estimate."""
    if action == "reminder":
        state["reminder_after"] = cycles
    elif action == "cleaned":
        state.update(
            cleaned_at=_stamp(at), baseline_observed=completed, baseline=state.get("counter")
        )
    else:
        _event(state.setdefault("refills", {}).setdefault(action, {}), at, "manual")


def care_summary(state: dict, kind: str, completed: int) -> dict[str, Any]:
    summary = {"kind": kind, "reminder_after": state.get("reminder_after", 0), "refills": {}}
    if "appliance_due" in state:
        summary["appliance_due"] = state["appliance_due"]
    if "cleaned_at" in state:
        summary["cleaned_at"] = state["cleaned_at"]
        if state.get("baseline") is not None:
            summary.update(
                cycles_since_clean=state["counter"] - state["baseline"], cycle_source="appliance"
            )
        else:
            summary.update(
                cycles_since_clean=completed - state["baseline_observed"], cycle_source="observed"
            )
    elif kind == "washer" and "counter" in state:
        summary.update(cycles_since_clean=state["counter"], cycle_source="appliance")
    for key, item in state.get("refills", {}).items():
        detail = {**item, "events": [dict(row) for row in item["events"]]}
        if prediction := _predict(detail["events"]):
            detail["next_estimate"] = prediction
        summary["refills"][key] = detail
    return summary
