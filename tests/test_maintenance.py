"""Observed maintenance, local marks and account boundaries."""

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr

from custom_components.holabrain.activity import Activity
from custom_components.holabrain.const import DOMAIN
from tests.conftest import DISHWASHER_CODE as CODE

NOW = datetime(2026, 12, 1, 21, 20, tzinfo=UTC)


async def test_no_invented_refill_date_or_forecast_on_baseline_and_reset(hass):
    journal = Activity(hass, "one")

    def salt():
        return journal.care("a", "dishwasher")["refills"]["salt"]

    for raw in ("unknown", None, True, "-1", "3.2"):
        journal.observe("a", "dishwasher", {"saltTimes": raw}, NOW)
    assert not journal.care("a", "dishwasher")["refills"]
    for at, count in enumerate([8, 8, 0, 0, 1, 2, 3]):
        journal.observe("a", "dishwasher", {"saltTimes": count}, NOW + timedelta(days=at * 5))
        if at <= 3:
            assert salt()["events"] == []
        if at < 6:
            assert "next_estimate" not in salt()
    assert salt()["count"] == 3 and len(salt()["events"]) == 3
    assert datetime.fromisoformat(salt()["next_estimate"]) == NOW + timedelta(days=35)
    journal.observe("a", "dishwasher", {"saltTimes": "6"}, NOW + timedelta(days=40))
    assert salt()["events"][-1]["quantity"] == 3
    assert "next_estimate" not in salt()
    await journal.async_flush()


async def test_local_refill_and_two_reports_are_one_event(hass):
    journal = Activity(hass, "one")
    journal.observe("a", "dishwasher", {"brightenAgent": "1", "brightenAgentTimes": 2}, NOW)
    journal.record("a", "dishwasher", "rinse_aid", NOW)
    journal.observe("a", "dishwasher", {"brightenAgent": "0"}, NOW + timedelta(minutes=1))
    journal.observe("a", "dishwasher", {"brightenAgentTimes": "3"}, NOW + timedelta(minutes=3))
    await journal.async_flush()
    restored = Activity(hass, "one")
    await restored.async_load({"a"})
    rinse = restored.care("a", "dishwasher")["refills"]["rinse_aid"]
    assert rinse["low"] is False
    assert rinse["count"] == 3 and len(rinse["events"]) == 1
    assert rinse["events"][0]["source"] == "counter"
    restored.observe("a", "dishwasher", {"brightenAgent": "1"}, NOW + timedelta(days=5))
    restored.observe("a", "dishwasher", {"brightenAgent": "0"}, NOW + timedelta(days=8))
    assert (
        restored.care("a", "dishwasher")["refills"]["rinse_aid"]["events"][-1]["source"]
        == "observed"
    )
    await restored.async_flush()


async def test_cleaning_across_categories_and_counter_rollover(hass):
    journal = Activity(hass, "two")
    journal.observe("b", "washer", {"washTimeFromClean": 10, "barrelSelfClean": "1"}, NOW)
    washer = journal.care("b", "washer")
    assert washer["cycles_since_clean"] == 10 and washer["appliance_due"]
    assert not washer["refills"]
    journal.observe("a", "dishwasher", {"totalwashTimes": 57}, NOW)
    assert "cycles_since_clean" not in journal.care("a", "dishwasher")
    journal.record("a", "dishwasher", "cleaned", NOW)
    journal.record("a", "dishwasher", "reminder", NOW, cycles=2)
    journal.observe("a", "dishwasher", {"totalwashTimes": "59"}, NOW)
    assert journal.care("a", "dishwasher")["cycles_since_clean"] == 2
    assert journal.care("a", "dishwasher")["cycle_source"] == "appliance"
    journal.observe("a", "dishwasher", {"totalwashTimes": "1"}, NOW)
    journal.observe("a", "dishwasher", {"washingState": "2"}, NOW)
    journal.observe("a", "dishwasher", {"washingState": "5"}, NOW)
    after = journal.care("a", "dishwasher")
    assert after["cycles_since_clean"] == 1 and after["cycle_source"] == "observed"
    await journal.async_flush()


async def test_maintenance_on_ha_is_admin_only_local_and_persistent(
    hass, setup_integration, config_entry, cloud, entity_id_of, hass_read_only_user
):
    assert await setup_integration()
    entity_id = entity_id_of("sensor", f"{CODE}_maintenance")
    state = hass.states.get(entity_id)
    assert state.attributes["kind"] == "dishwasher"
    assert state.attributes["refills"]["salt"]["events"] == []
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, CODE)})

    async def record(action, user_id=None, **extra):
        await hass.services.async_call(
            DOMAIN,
            "record_maintenance",
            {"device_id": device.id, "action": action, **extra},
            blocking=True,
            context=Context(user_id=user_id),
        )

    before = len(cloud.requests)
    with pytest.raises(Unauthorized):
        await record("cleaned", hass_read_only_user.id)
    with pytest.raises(ServiceValidationError):
        await record("reminder")
    await record("cleaned")
    await record("salt")
    await record("reminder", cycles=2)
    state = hass.states.get(entity_id)
    assert state.attributes["cycles_since_clean"] == 0
    assert state.attributes["refills"]["salt"]["events"][0]["source"] == "manual"
    assert state.attributes["reminder_after"] == 2 and state.state == "ok"
    assert len(cloud.requests) == before
    cloud.set_attr(CODE, totalwashTimes="312")
    await config_entry.runtime_data.coordinator.async_refresh_now()
    assert hass.states.get(entity_id).state == "due"
    await record("reminder", cycles=0)
    assert hass.states.get(entity_id).state == "ok"
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["cycles_since_clean"] == 2


@pytest.mark.parametrize("exclusive", [True, False])
async def test_filter_refresh_uses_current_session_policy(
    exclusive, hass, config_entry, setup_integration, cloud, entity_id_of
):
    from custom_components.holabrain.const import CONF_MODE, MODE_COOPERATIVE

    if not exclusive:
        hass.config_entries.async_update_entry(config_entry, options={CONF_MODE: MODE_COOPERATIVE})
    cloud.fail_next("strainer", {"code": 0, "data": {"washTime": 70, "unused": 0, "level": "2"}})
    assert await setup_integration()
    assert cloud.calls("strainer") == int(exclusive)
    entity = entity_id_of("sensor", f"{CODE}_maintenance")
    if not exclusive:
        assert "wash_minutes" not in hass.states.get(entity).attributes
        await config_entry.runtime_data.coordinator.async_refresh_now()
    assert hass.states.get(entity).attributes["wash_minutes"] == 70
    assert hass.states.get(entity).state == "due"
    await config_entry.runtime_data.coordinator.async_refresh_now()
    assert hass.states.get(entity).attributes["filter_unused"] == 0
