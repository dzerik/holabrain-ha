"""E1 programme names shared by the model dictionary and appliance diagnostics."""

from __future__ import annotations

from collections.abc import Mapping

from .dto.capability import CapabilityProfile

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


def cycle_previews(
    config: Mapping[str, object], auto_door: str | None,
) -> dict[str, dict[str, dict[str, object]]]:
    """Project the matching E1 door table into estimates, never into write capabilities."""
    # The switch reports 1/2, but the cloud's openType uses 1/0.
    door = {"1": "1", "2": "0"}.get(auto_door, str(config.get("openType")))
    if door not in ("1", "0"):
        return {}
    key = "autoOpenDoor" if door == "1" else "autoOpenDoorClose"

    def table(name: str) -> dict:
        value = config.get(name)
        return value if isinstance(value, dict) else {}

    stages = table(key + "Stage")
    blocked = table("openNotSupportAddFunc" if door == "1" else "closeNotSupportAddFunc")
    result: dict[str, dict[str, dict[str, object]]] = {}
    for raw, variants in table(key).items():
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
