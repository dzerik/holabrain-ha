"""Programme estimates are advisory. A manual never enables programmes or options."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

type _Amount = float | tuple[float, float]


@dataclass(frozen=True)
class _Reference:
    water_l: _Amount
    energy_kwh: _Amount | None
    minutes: _Amount
    temperature: _Amount

    def matches(self, spec: Mapping[str, object]) -> bool:
        """A model revision may reuse a programme code with a different cycle."""
        for key, expected in (("time", self.minutes), ("temp", self.temperature)):
            if key not in spec:
                continue
            actual = spec[key]
            if isinstance(actual, str) and actual.isdecimal() and len(actual) <= 4:
                actual = int(actual)
            if not isinstance(actual, (float, int)) or isinstance(actual, bool):
                return False
            low, high = expected if isinstance(expected, tuple) else (expected, expected)
            # Auto reports zero instead of a fixed wash temperature.
            if key == "temp" and isinstance(expected, tuple) and actual == 0:
                continue
            if not low <= actual <= high:
                return False
        return True


# Programme names and wire codes were checked independently of the manuals.
# See docs/research/2026-12-26-e1-diy-ota-oem.md. All three tables are on p. 32.
_BDW_4138_4140 = {
    ("auto", "1"): _Reference((9.5, 13), (0.9, 1.3), 150, (45, 55)),
    ("intensive", "2"): _Reference(16.5, 1.4, 165, 60),
    ("universal", "3"): _Reference(13, 1.1, 175, 55),
    ("eco", "4"): _Reference(9, 0.74, 205, 45),
    ("delicate", "5"): _Reference(13.5, 0.75, 125, 40),
    ("90mins", "6"): _Reference(11.5, 1.15, 90, 65),
    ("rapid", "7"): _Reference(10, 0.7, 30, 45),
}
_BDW_4573 = {
    ("auto", "1"): _Reference((9.8, 13.1), (0.79, 1.51), (85, 150), (45, 55)),
    ("intensive", "2"): _Reference(14.7, 1.01, 205, 65),
    ("universal", "3"): _Reference(11.1, 0.92, 175, 55),
    ("eco", "4"): _Reference(8, 0.66, 208, 50),
    ("delicate", "5"): _Reference(11.2, 0.91, 120, 50),
    ("90mins", "6"): _Reference(9.6, 1.12, 90, 60),
    ("rapid", "7"): _Reference(9.9, 0.81, 30, 45),
}
_BDW_4150 = {
    **_BDW_4573,
    ("auto", "1"): _Reference((9.8, 13.1), (0.79, 1.51), (80, 150), (45, 55)),
    # A slash in the energy column means no figure, not zero kWh.
    ("soak", "8"): _Reference(3.6, None, 15, 0),
}
_MANUAL_4138 = "https://manual.holod.ru/manual/216/1084161_2642752.pdf#page=32"
_MANUAL_4573 = "https://manual.holod.ru/manual/216/1087755_2985960.pdf#page=32"
_MANUAL_4150 = "https://www.weissgauff.ru/ajax/?instruction=166297&mode=instruction#page=32"
_MANUALS = {
    ("0xE1", "760EY171"): (_MANUAL_4138, _BDW_4138_4140),
    ("0xE1", "760EY172"): (_MANUAL_4138, _BDW_4138_4140),
    ("0xE1", "760EY173"): (_MANUAL_4573, _BDW_4573),
    ("0xE1", "760EY179"): (_MANUAL_4150, _BDW_4150),
}


def _profile_amount(value: object) -> float | list[float] | None:
    """Reject zero placeholders, malformed ranges and non-JSON numbers."""
    if isinstance(value, list) and len(value) != 2:
        return None
    numbers = []
    for part in value if isinstance(value, list) else [value]:
        if not isinstance(part, (int, float, str)) or isinstance(part, bool):
            return None
        try:
            number = float(part)
        except (ValueError, OverflowError):
            return None
        if not 0 < number < float("inf"):
            return None
        numbers.append(number)
    if len(numbers) == 1:
        return numbers[0]
    return numbers if numbers[0] <= numbers[1] else None


def programme_estimate(
    device_type: str,
    model: str,
    programme: str,
    code: str,
    *,
    extra: str = "none",
    spec: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Return a JSON-safe estimate for an already advertised programme."""
    # Only accept self-describing units. The observed 4150 profile has time and
    # temperature, neither of which implies litres or kWh. Never fill gaps in
    # an explicit variant with figures from a potentially different cycle.
    if spec:
        profile = {}
        for key, raw in (
            ("water_l", spec.get("water_l", spec.get("waterL"))),
            ("energy_kwh", spec.get("energy_kwh", spec.get("energyKWh"))),
        ):
            if (value := _profile_amount(raw)) is not None:
                profile[key] = value
        if profile:
            return {"source": "profile", **profile}

    manual = _MANUALS.get((device_type, model))
    if extra != "none" or not manual:
        return {}
    url, table = manual
    reference = table.get((programme, code))
    if not reference or not reference.matches(spec or {}):
        return {}
    result: dict[str, object] = {"source": "manual", "source_url": url}
    for key, amount in (("water_l", reference.water_l), ("energy_kwh", reference.energy_kwh)):
        if amount is not None:
            result[key] = list(amount) if isinstance(amount, tuple) else amount
    return result
