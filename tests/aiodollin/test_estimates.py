"""Published cycle figures are model-specific and never grant control capabilities."""
from __future__ import annotations

import pytest

from custom_components.holabrain.aiodollin.estimates import programme_estimate


@pytest.mark.parametrize(
    ("model", "programme", "code", "water", "energy", "document"),
    [
        ("760EY171", "eco", "4", 9, 0.74, "1084161_2642752.pdf"),
        ("760EY172", "universal", "3", 13, 1.1, "1084161_2642752.pdf"),
        ("760EY173", "auto", "1", [9.8, 13.1], [0.79, 1.51], "1087755_2985960.pdf"),
        ("760EY179", "eco", "4", 8, 0.66, "instruction=166297"),
        ("760EY179", "soak", "8", 3.6, None, "instruction=166297"),
        ("760EY171", "auto", "1", [9.5, 13], [0.9, 1.3], "1084161_2642752.pdf"),
    ],
)
def test_published_consumption(model, programme, code, water, energy, document) -> None:
    row = programme_estimate("0xE1", model, programme, code)
    assert row["source"] == "manual"
    assert document in row["source_url"]
    assert row["source_url"].endswith("#page=32")
    assert row["water_l"] == water
    if energy is None:
        assert "energy_kwh" not in row
    else:
        assert row["energy_kwh"] == energy


@pytest.mark.parametrize(
    ("category", "model", "programme", "code", "extra", "spec"),
    [
        ("0xDB", "760EY179", "eco", "4", "none", {}),
        ("0xE1", "760EY180", "eco", "4", "none", {}),
        ("0xE1", "760EY173", "soak", "8", "none", {}),
        ("0xE1", "760EY179", "eco", "5", "none", {}),
        ("0xE1", "760EY179", "eco", "4", "turbo_speed", {"time": 99}),
        ("0xE1", "760EY179", "eco", "4", "none", {"time": 230}),
        ("0xE1", "760EY179", "eco", "4", "none", {"temp": 55}),
        ("0xE1", "760EY179", "eco", "4", "none", {"time": []}),
        ("0xE1", "760EY179", "eco", "4", "none", {"temp": True}),
        ("0xE1", "760EY173", "auto", "1", "none", {"time": 80}),
    ],
)
def test_no_extrapolation(category, model, programme, code, extra, spec) -> None:
    assert not programme_estimate(category, model, programme, code, extra=extra, spec=spec)


def test_matching_auto_profile_keeps_the_manual_range() -> None:
    row = programme_estimate("0xE1", "760EY179", "auto", "1", spec={"time": "80", "temp": 0})
    assert row["energy_kwh"] == [0.79, 1.51]


def test_explicit_units_on_the_exact_variant_take_precedence() -> None:
    row = programme_estimate(
        "0xE1", "760EY179", "eco", "4", spec={"waterL": 8.5, "energyKWh": [0.65, 0.7]}
    )
    assert row == {"source": "profile", "water_l": 8.5, "energy_kwh": [0.65, 0.7]}
    row = programme_estimate(
        "0xDB", "unknown", "cotton", "7", extra="short", spec={"water_l": "42.5"}
    )
    assert row == {"source": "profile", "water_l": 42.5}


@pytest.mark.parametrize(
    "value", [True, [], [9, 8], [1, "bad"], 0, float("nan"), -1, "0.66 kWh", "inf", {}]
)
def test_unitless_or_invalid_profile_data_is_not_consumption(value: object) -> None:
    spec = {"energy_kwh": value, "water": 9, "power": 800}
    assert not programme_estimate("0xE1", "unknown", "eco", "4", spec=spec)
