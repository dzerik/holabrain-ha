"""Water and energy consumption, as the cloud aggregates it.

The appliance itself cannot answer "how much energy did you use last August" — the cloud
books each finished cycle against the calendar and serves the totals back. That makes this
a genuinely separate source from the status snapshot, with three useful properties:

* the figures are already in kilowatt-hours and litres, so nothing has to be scaled or
  guessed at;
* they survive re-pairing, because they belong to the appliance's record rather than to the
  current binding; and
* they only change when a cycle finishes, so one request per wash keeps them current.

That last point matters more than it sounds: every request competes for the account's single
session. Daily granularity means there is nothing to gain from asking more often.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from math import isfinite
from typing import Any

from ..auth.manager import AuthManager

#: Report windows the cloud offers. ``day`` is the last seven days, not today alone.
PERIOD_DAY = "day"
PERIOD_MONTH = "month"
PERIOD_YEAR = "year"

_PATH = "/v1/statistics/data/report/{period}"


@dataclass(frozen=True)
class ConsumptionPoint:
    """One bucket of the report: a date (``YYYY-MM-DD`` or ``YYYY-MM``) and its value."""

    date: str
    energy_kwh: float | None = None
    water_litres: float | None = None


@dataclass(frozen=True)
class ConsumptionReport:
    """Totals for one window, plus the buckets that make them up."""

    period: str
    total_energy_kwh: float | None = None
    total_water_litres: float | None = None
    points: tuple[ConsumptionPoint, ...] = field(default_factory=tuple)
    requested_at: datetime | None = field(default=None, compare=False)

    @classmethod
    def from_dict(cls, period: str, payload: Any) -> ConsumptionReport:
        if not isinstance(payload, dict):
            return cls(period=period)
        energy = _series(payload.get("energyDetail"), period)
        water = _series(payload.get("waterDetail"), period)
        return cls(
            period=period,
            total_energy_kwh=_number(payload.get("totalEnergy")),
            total_water_litres=_number(payload.get("totalWater")),
            points=tuple(
                ConsumptionPoint(key, energy.get(key), water.get(key))
                for key in sorted(energy.keys() | water.keys())
            ),
    )

    def value_on(self, date: str) -> ConsumptionPoint | None:
        """The bucket for ``date``, if the report covers it."""
        for point in self.points:
            if point.date == date:
                return point
        return None


def _number(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) and value >= 0 else None


def _series(detail: Any, period: str) -> dict[str, float]:
    """Quarantine conflicting duplicates for this resource only."""
    if not isinstance(detail, list):
        return {}
    values: dict[str, float | None] = {}
    for item in detail:
        if not isinstance(item, dict) or not isinstance(key := item.get("date"), str):
            continue
        if period == PERIOD_YEAR and len(key) == 7:
            key += "-01"
        try:
            if date.fromisoformat(key).isoformat() != key:
                continue
        except ValueError:
            continue
        if period == PERIOD_YEAR:
            key = key[:7]
        value = _number(item.get("value"))
        if values.setdefault(key, value) != value:
            values[key] = None
    return {key: value for key, value in values.items() if value is not None}


class StatisticsApi:
    """Consumption reports for one appliance."""

    def __init__(self, auth: AuthManager) -> None:
        self._auth = auth

    async def async_report(self, thing_code: str, period: str) -> ConsumptionReport:
        """Fetch one window. ``period`` is ``day``, ``month`` or ``year``."""
        # A request crossing midnight may still contain the previous day's partial total.
        requested_at = datetime.now(UTC)
        response = await self._auth.oem(
            _PATH.format(period=period), {"thingCode": thing_code}
        )
        report = ConsumptionReport.from_dict(period, response.get("data"))
        return replace(report, requested_at=requested_at)
