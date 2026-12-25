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
