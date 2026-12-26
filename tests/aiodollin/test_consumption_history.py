"""Calendar data used by the panel and exported into consumption statistics."""

from custom_components.holabrain.aiodollin.api.statistics import (
    PERIOD_MONTH,
    PERIOD_YEAR,
    ConsumptionPoint,
    ConsumptionReport,
)


def test_daily_series_keep_zero_and_drop_ambiguous_values_per_resource() -> None:
    report = ConsumptionReport.from_dict(
        PERIOD_MONTH,
        {
            "energyDetail": [
                {"date": "2024-02-29", "value": "0"},
                {"date": "2024-02-28", "value": 2.4},
                {"date": "2024-02-28", "value": 2.4},
                {"date": "2024-02-27", "value": 1.3},
                {"date": "2024-02-27", "value": 1.9},
                {"date": "2024-02-30", "value": 1.2},
                {"date": "2024-02", "value": 9},
                {"date": [], "value": 2},
                {"date": "2024-02-25", "value": -1},
                {"date": "2024-02-24", "value": "NaN"},
                {"date": "2024-02-23", "value": "Infinity"},
                {"date": "2024-02-22", "value": True},
            ],
            "waterDetail": [{"date": "2024-02-27", "value": 8.2}],
        },
    )
    assert report.points == (
        ConsumptionPoint("2024-02-27", water_litres=8.2),
        ConsumptionPoint("2024-02-28", energy_kwh=2.4),
        ConsumptionPoint("2024-02-29", energy_kwh=0),
    )


def test_annual_buckets_are_months_even_when_dated_on_the_first() -> None:
    report = ConsumptionReport.from_dict(
        PERIOD_YEAR,
        {
            "energyDetail": 123,
            "totalEnergy": "NaN",
            "waterDetail": [
                {"date": "2024-03", "value": 21},
                {"date": "2024-01-01", "value": 7.5},
                {"date": "2024-13", "value": 3},
            ],
        },
    )
    assert report.total_energy_kwh is None
    assert report.points == (
        ConsumptionPoint("2024-01", water_litres=7.5),
        ConsumptionPoint("2024-03", water_litres=21),
    )
