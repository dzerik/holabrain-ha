"""E1 programme names shared by the model dictionary and appliance diagnostics."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from .dto.capability import CapabilityProfile
from .estimates import programme_estimate

_ALIASES = {"normal": "universal", "glass": "delicate", "hygiene72": "hygiene"}


def programme_name(name: str) -> str:
    """Map equivalent E1 labels without assuming their numeric code."""
    return _ALIASES.get(name, name)


def programmes(profile: CapabilityProfile | None, defaults: Mapping[str, str]) -> dict[str, str]:
    """Resolve advertised E1 programmes, retaining the device's own wire codes."""
    if profile is None:
        return dict(defaults)
    codes = profile.mode_codes()
    declared_codes = "modelValue" in profile.params or "mode_codes" in profile.params
    aliases = {programme_name(k): v for k, v in codes.items()}
    names = profile.mode_subset() or profile.option_values("mode")
    cloud = profile.option_values("cloudMode")
    if not names and "mode" not in profile.params:
        names = list(codes) if declared_codes else ([] if cloud else list(defaults))

    result: dict[str, str] = {}
    for raw in [*names, *cloud]:
        if not isinstance(raw, str):
            continue
        name = programme_name(raw)
        if name not in defaults or name in result:
            continue
        code = codes.get(raw, aliases.get(name)) if declared_codes else defaults[name]
        if code and code not in result.values():
            result[name] = code
    return result


# BDW 4138/4140 manual, pp. 24-25, and 4150 E1 index (openType 1, 2026-12-26).
# The bound 4150 lists Universal + Power Wash, omitted in the printed manual.
_STANDARD = frozenset({"intensive", "universal", "eco", "delicate", "90mins"})
_HALF_LOAD = {"extra_drying": _STANDARD, "half_load": _STANDARD | {"rapid"}}
_EXTRA_PROGRAMMES = {
    "760EY171": _HALF_LOAD,
    "760EY172": _HALF_LOAD,
    "760EY179": {
        "extra_drying": _STANDARD,
        "turbo_speed": _STANDARD,
        "power_wash": _STANDARD,
    },
}


def compatible_extra(model: str, programme: str | None, extra: str) -> bool:
    """Apply only restrictions documented for this model and extra."""
    allowed = _EXTRA_PROGRAMMES.get(model, {}).get(extra)
    return programme is None or allowed is None or programme in allowed


def _positive_number(raw: object, limit: int) -> int | None:
    value = str(raw)
    if value.isascii() and value.isdigit() and len(value) <= 4 and 0 < int(value) <= limit:
        return int(value)
    return None


def _cycle_tables(
    config: Mapping[str, object], auto_door: str | None,
) -> tuple[dict, dict, dict]:
    """Keep resource and duration estimates on the very same door profile."""
    # The switch reports 1/2, but the cloud's openType uses 1/0.
    door = {"1": "1", "2": "0"}.get(auto_door, str(config.get("openType")))
    if door not in ("1", "0"):
        return {}, {}, {}
    key = "autoOpenDoor" if door == "1" else "autoOpenDoorClose"

    def table(name: str) -> dict:
        value = config.get(name)
        return value if isinstance(value, dict) else {}

    stages = table(key + "Stage")
    blocked = table("openNotSupportAddFunc" if door == "1" else "closeNotSupportAddFunc")
    return table(key), stages, blocked


def cycle_estimates(
    config: Mapping[str, object],
    auto_door: str | None,
    model: str,
    programs: Mapping[str, str],
) -> dict[str, dict[str, dict[str, object]]]:
    """Look up only the exact E1 variants and never borrow a different door table."""
    specs, _, blocked = _cycle_tables(config, auto_door)
    if not specs and (config.get("autoOpenDoor") or config.get("autoOpenDoorClose")):
        return {}
    if not specs:
        # Cooperative mode may not have a bound profile. Manuals cover base cycles only.
        specs = {name: {"default": {}} for name in programs}
    result: dict[str, dict[str, dict[str, object]]] = {}
    for raw, variants in specs.items():
        if not isinstance(raw, str) or not isinstance(variants, dict):
            continue
        name = programme_name(raw)
        if name not in programs:
            continue
        for variant, spec in variants.items():
            if not isinstance(spec, dict) or variant == "none":
                continue
            if isinstance(blocked.get(raw), list) and variant in blocked[raw]:
                continue
            extra = "none" if variant == "default" else variant
            estimate = programme_estimate(
                "0xE1", model, name, programs[name], extra=extra, spec=spec
            )
            if estimate:
                result.setdefault(name, {})[extra] = estimate
    return result


def cycle_previews(
    config: Mapping[str, object], auto_door: str | None,
) -> dict[str, dict[str, dict[str, object]]]:
    """Project the matching E1 door table into estimates, never into write capabilities."""
    specs, stages, blocked = _cycle_tables(config, auto_door)
    result: dict[str, dict[str, dict[str, object]]] = {}
    for raw, variants in specs.items():
        if not isinstance(raw, str) or not isinstance(variants, dict):
            continue
        for extra in ("default", "power_wash", "extra_drying", "turbo_speed", "half_load"):
            spec = variants.get(extra)
            if not isinstance(spec, dict):
                continue
            if not (minutes := _positive_number(spec.get("time"), 1440)):
                continue
            row: dict[str, object] = {"minutes": minutes}
            if temp := _positive_number(spec.get("temp"), 100):
                row["temperature"] = temp
            steps = stages.get(f"{raw}-{extra}", stages.get(raw))
            if isinstance(steps, list) and 0 < len(steps) <= 10 and all(
                step in ("pre_wash", "main_wash", "rinse", "run_drying", "drying")
                for step in steps
            ):
                row["stages"] = ["drying" if step == "run_drying" else step for step in steps]
            if isinstance(blocked.get(raw), list) and "auto_open" in blocked[raw]:
                row["auto_open"] = False
            choice = "none" if extra == "default" else extra
            result.setdefault(programme_name(raw), {})[choice] = row
    return result


def validate_appointment(instruction: Mapping[str, str | int]) -> None:
    """Only allow E1 appointment fields, in the formats sent by plugin 1.0.48."""
    required = {"modeEU", "addFuncEU", "power", "orderTime", "time", "tomorrow"}
    if not required <= instruction.keys() <= required | {"washArea", "autoDoorOpen"}:
        raise ValueError("Invalid E1 appointment fields")
    clock = instruction["time"]
    delay = instruction["orderTime"]
    mode = instruction["modeEU"]
    if not (
        instruction["power"] == "2"
        and isinstance(mode, str)
        and _positive_number(mode, 255)
        and instruction["addFuncEU"] in ("0", "1", "2", "4", "6")
        and isinstance(delay, str)
        and _positive_number(delay, 1440)
        and int(delay) % 60 == 0
        and isinstance(clock, str)
        and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)
        and type(instruction["tomorrow"]) is int
        and instruction["tomorrow"] in (0, 1)
        and instruction.get("washArea", "3") in ("1", "2", "3")
        and type(instruction.get("autoDoorOpen", 1)) is int
        and instruction.get("autoDoorOpen", 1) in (1, 2)
    ):
        raise ValueError("Invalid E1 appointment values")


def appointment_time(
    now: datetime,
    *,
    delay_hours: int | None = None,
    finish_by: datetime | None = None,
    cycle_minutes: int | None = None,
) -> dict[str, str | int]:
    """Encode an elapsed delay and local clock for the same E1 appointment.

    The 4150 allows 1-24 whole hours. Rounding down avoids promising a finish
    later than requested. The plugin cannot encode DST folds or a second midnight.
    """
    if now.tzinfo is None or (delay_hours is None) == (finish_by is None):
        raise ValueError("Provide local time and exactly one scheduling mode")
    instant = now.astimezone(UTC)
    if finish_by is not None:
        if type(cycle_minutes) is not int or not 1 <= cycle_minutes <= 1440:
            raise ValueError("Missing or invalid cycle duration")
        deadline = (
            finish_by.astimezone(now.tzinfo)
            if finish_by.tzinfo else finish_by.replace(tzinfo=now.tzinfo)
        )
        if deadline.replace(fold=0).utcoffset() != deadline.replace(fold=1).utcoffset():
            raise ValueError("Missing or ambiguous local deadline")
        room = deadline.astimezone(UTC) - instant - timedelta(minutes=cycle_minutes)
        delay_hours = room // timedelta(hours=1)
    if type(delay_hours) is not int or not 1 <= delay_hours <= 24:
        raise ValueError("Delay must be 1-24 whole hours")
    start = (instant + timedelta(hours=delay_hours)).astimezone(now.tzinfo)
    days = (start.date() - now.date()).days
    if days not in (0, 1) or start.replace(fold=0).utcoffset() != start.replace(fold=1).utcoffset():
        raise ValueError("Start time cannot be represented by an E1 appointment")
    return {
        "power": "2",
        "time": start.strftime("%H:%M"),
        "tomorrow": days,
        "orderTime": str(delay_hours * 60),
    }
