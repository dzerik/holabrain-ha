"""Tariffs price measured consumption and previews in the same units."""
from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.holabrain.const import CONF_PANEL
from custom_components.holabrain.estimates import calculate_cost
from tests.conftest import DISHWASHER_CODE, DISHWASHER_MODEL, FakeCloud

TARIFFS = {"electricity_price_per_kwh": 6.5, "water_price_per_m3": 50}
PROGRAMME = "select.dishwasher_programme"


def test_cost_converts_litres_and_preserves_subcent_amounts() -> None:
    assert calculate_cost(TARIFFS, water_l=8.1, energy_kwh=0.66) == {
        "energy_cost": 4.29,
        "water_cost": 0.405,
        "total_cost": 4.695,
    }


@pytest.mark.parametrize("invalid", [None, -1, "bad", float("inf"), float("nan"), True])
def test_missing_or_invalid_cost_never_looks_like_a_total(invalid: object) -> None:
    assert calculate_cost({}, water_l=10, energy_kwh=1) == {}
    assert calculate_cost(TARIFFS, water_l=3.6) == {"water_cost": 0.18}
    options = {"water_price_per_m3": invalid, "electricity_price_per_kwh": 0}
    assert calculate_cost(options, water_l=10, energy_kwh=1) == {"energy_cost": 0}
    assert calculate_cost(TARIFFS, water_l=invalid, energy_kwh=0) == {"energy_cost": 0}


async def test_account_tariffs_can_be_saved_independently_and_cleared(
    hass: HomeAssistant, config_entry: MockConfigEntry, setup_integration
) -> None:
    assert await setup_integration()
    other_options = {**config_entry.options, CONF_PANEL: True}
    hass.config_entries.async_update_entry(config_entry, options=other_options)
    for prices in (TARIFFS, {"electricity_price_per_kwh": 0}, {}):
        manager = hass.config_entries.options
        menu = await manager.async_init(config_entry.entry_id)
        assert "tariffs" in menu["menu_options"]
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "tariffs"})
        assert form["step_id"] == "tariffs"
        assert form["data_schema"](prices) == prices
        result = await manager.async_configure(form["flow_id"], prices)
        await hass.async_block_till_done()
        assert result["type"] == "create_entry"
        assert config_entry.options == {**other_options, **prices}


async def test_manual_estimates_use_advertised_programmes_and_live_tariffs(
    hass: HomeAssistant, cloud: FakeCloud, setup_integration, config_entry: MockConfigEntry
) -> None:
    cloud.capabilities[DISHWASHER_MODEL] = [{"mode": ["auto", "soak", "eco"]}]
    assert await setup_integration()
    estimates = hass.states.get(PROGRAMME).attributes["cycle_estimates"]
    assert set(estimates) == {"auto", "soak", "eco"}
    assert "total_cost" not in estimates["eco"]["none"]

    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, **TARIFFS}
    )
    await hass.async_block_till_done()
    estimates = hass.states.get(PROGRAMME).attributes["cycle_estimates"]
    assert estimates["eco"]["none"]["total_cost"] == 4.69
    assert estimates["auto"]["none"]["total_cost"] == [5.625, 10.47]
    assert estimates["auto"]["none"]["currency"] == hass.config.currency
    assert estimates["soak"]["none"]["water_cost"] == 0.18
    assert "total_cost" not in estimates["soak"]["none"]


async def test_exact_profile_and_wash_zone_gate(
    hass: HomeAssistant, cloud: FakeCloud, setup_integration
) -> None:
    cloud.capabilities[DISHWASHER_MODEL] = [
        {"mode": ["eco", "rapid"]},
        {"alternate_wash": ["upper", "lower", "upper_and_lower"]},
        "turbo_speed",
        "auto_open",
    ]
    cloud.set_attr(DISHWASHER_CODE, autoDoorOpen="1", washArea="3")
    config = {
        "autoOpenDoor": {
            "eco": {
                "default": {"time": 208, "waterL": 8.2, "energyKWh": 0.7},
                "power_wash": {"time": 230, "waterL": 12},
                "turbo_speed": {"time": 99},
            },
            "rapid": {"default": {"time": 35}},
        },
        "autoOpenDoorClose": {"eco": {"default": {"time": 208, "waterL": 7}}},
    }
    cloud.fail_next("wash_config", {"code": 0, "data": {"sn8Config": config}})
    assert await setup_integration()
    estimates = hass.states.get(PROGRAMME).attributes["cycle_estimates"]
    assert estimates == {
        "eco": {"none": {"source": "profile", "water_l": 8.2, "energy_kwh": 0.7}},
    }
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.dishwasher_wash_zone", "option": "upper"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert "cycle_estimates" not in hass.states.get(PROGRAMME).attributes
