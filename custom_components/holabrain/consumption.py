"""Water and energy consumption sensors, fed by the cloud's own aggregation.

The appliance reports lifetime counters in its status, but the vendor's app never reads
them — it asks a separate endpoint that returns the figures already bucketed by day, month
and year, in kilowatt-hours and litres. That source is better in every way that matters
here: correct units without guesswork, history that survives re-pairing, and no dependency
on the appliance being switched on.

It costs one account request, so it is fetched only when there is something new to fetch:
when a cycle finishes, and once at start-up. Between those, the numbers cannot have moved —
the buckets are calendar days.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .aiodollin.api.statistics import PERIOD_MONTH, PERIOD_YEAR, ConsumptionPoint, ConsumptionReport
from .coordinator import HolabrainCoordinator
from .entity import HolabrainEntity
from .estimates import calculate_cost
from .registry import METERED_CATEGORIES, get_category


def build_consumption_entities(
    coordinator: HolabrainCoordinator, seen: set[str] | None = None
) -> list[Entity]:
    """One energy and one water sensor per metering appliance, for month and year."""
    entities: list[Entity] = []
    for thing_code, device in coordinator.devices.items():
        if seen is not None and thing_code in seen:
            continue
        category = get_category(device.device_type)
        if category is None or category.category not in METERED_CATEGORIES:
            continue
        for period in (PERIOD_MONTH, PERIOD_YEAR):
            entities.append(HolabrainEnergySensor(coordinator, thing_code, period))
            entities.append(HolabrainWaterSensor(coordinator, thing_code, period))
    return entities


@dataclass(frozen=True)
class ConsumptionMetric:
    """Keep resource names, cloud units and missing values consistent across exports."""

    key: str
    unit: str
    reading: Callable[[ConsumptionPoint], float | None]

    def series(self, report: ConsumptionReport) -> list[tuple[str, float]]:
        return [
            (point.date, value)
            for point in report.points
            if (value := self.reading(point)) is not None
        ]


ENERGY = ConsumptionMetric("energy", UnitOfEnergy.KILO_WATT_HOUR, lambda point: point.energy_kwh)
WATER = ConsumptionMetric("water", UnitOfVolume.LITERS, lambda point: point.water_litres)


class _ConsumptionSensor(HolabrainEntity, SensorEntity):
    """Shared plumbing for a consumption total over one reporting window."""

    # TOTAL rather than TOTAL_INCREASING: these reset when the calendar rolls over, and
    # TOTAL_INCREASING would read each reset as a meter replacement and spike the graph.
    _attr_state_class = SensorStateClass.TOTAL
    _unrecorded_attributes = frozenset({
        "history", "history_period", "history_unit", "history_costs", "history_as_of",
        "period_cost", "currency",
    })
    metric: ConsumptionMetric

    def __init__(
        self, coordinator: HolabrainCoordinator, thing_code: str, period: str
    ) -> None:
        key = f"{self.metric.key}_{period}"
        super().__init__(coordinator, thing_code, "@consumption", uid=key)
        self._period = period
        self._attr_translation_key = key
        self._attr_native_unit_of_measurement = self.metric.unit

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose the cloud's own series, independent of HA display-unit conversions."""
        report = self.coordinator.consumption(self._thing_code, self._period)
        series = self.metric.series(report) if report else []
        if report and report.requested_at:
            # ISO year-month keys compare before any day in that same month.
            latest = dt_util.as_local(report.requested_at).date().isoformat()
            series = [(key, value) for key, value in series if key <= latest]
        def cost(value: float | None) -> float | None:
            quantity = {"energy_kwh": value} if self.metric is ENERGY else {"water_l": value}
            costs = calculate_cost(self.coordinator.config_entry.options, **quantity)
            return costs.get(f"{self.metric.key}_cost")

        result: dict[str, object] = {
            **super().extra_state_attributes,
            "history_period": "day" if self._period == PERIOD_MONTH else "month",
            "history_unit": self.metric.unit,
            "history": [{"date": key, "value": value} for key, value in series],
            "currency": self.hass.config.currency,
        }
        if report and report.requested_at:
            result["history_as_of"] = latest
        if (total := cost(self.native_value)) is not None:
            result["period_cost"] = total
        if prices := {k: c for k, v in series if (c := cost(v)) is not None}:
            result["history_costs"] = prices
        return result

    @property
    def available(self) -> bool:
        # Consumption comes from the account rather than from the appliance, so it stays
        # readable while the appliance itself is unreachable.
        return self.coordinator.last_update_success


class HolabrainEnergySensor(_ConsumptionSensor):
    """Electricity used over the reporting window."""

    metric = ENERGY
    _attr_device_class = SensorDeviceClass.ENERGY

    @property
    def native_value(self) -> float | None:
        report = self.coordinator.consumption(self._thing_code, self._period)
        return None if report is None else report.total_energy_kwh


class HolabrainWaterSensor(_ConsumptionSensor):
    """Water used over the reporting window."""

    metric = WATER
    _attr_device_class = SensorDeviceClass.WATER

    @property
    def native_value(self) -> float | None:
        report = self.coordinator.consumption(self._thing_code, self._period)
        return None if report is None else report.total_water_litres


async def async_setup_consumption(
    hass: HomeAssistant,
    coordinator: HolabrainCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the consumption sensors for every metering appliance on the account."""
    async_add_entities(build_consumption_entities(coordinator))
