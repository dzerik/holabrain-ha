"""Price consumption in account currency without prematurely rounding small amounts."""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite

CONF_ELECTRICITY_PRICE = "electricity_price_per_kwh"
CONF_WATER_PRICE = "water_price_per_m3"


def valid_amount(value: object) -> bool:
    """An explicitly free resource is different from a missing tariff."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value < float("inf")
    )


def calculate_cost(
    options: Mapping[str, object],
    *,
    water_l: float | None = None,
    energy_kwh: float | None = None,
) -> dict[str, float]:
    """Return each priced resource and a total only when both costs are known."""
    costs: dict[str, Decimal] = {}
    for key, quantity, price, divisor in (
        ("water_cost", water_l, options.get(CONF_WATER_PRICE), 1000),
        ("energy_cost", energy_kwh, options.get(CONF_ELECTRICITY_PRICE), 1),
    ):
        if valid_amount(quantity) and valid_amount(price):
            costs[key] = Decimal(str(quantity)) * Decimal(str(price)) / divisor
    if len(costs) == 2:
        costs["total_cost"] = costs["water_cost"] + costs["energy_cost"]
    return {key: float(value) for key, value in costs.items() if isfinite(value)}


def with_costs(
    estimate: Mapping[str, object], options: Mapping[str, object], currency: str,
) -> dict[str, object]:
    """Price both ends of a range, retaining fixed amounts as scalars."""
    water = estimate.get("water_l")
    energy = estimate.get("energy_kwh")
    if not isinstance(water, list) and not isinstance(energy, list):
        costs = calculate_cost(options, water_l=water, energy_kwh=energy)
    else:
        low, high = (
            calculate_cost(
                options,
                water_l=water[index] if isinstance(water, list) else water,
                energy_kwh=energy[index] if isinstance(energy, list) else energy,
            )
            for index in (0, 1)
        )
        costs = {
            key: value if value == high[key] else [value, high[key]]
            for key, value in low.items() if key in high
        }
    if not costs:
        return dict(estimate)
    return {**estimate, **costs, "currency": currency}
