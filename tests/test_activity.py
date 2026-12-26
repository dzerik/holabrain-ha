"""Only appliance reports create cycle history, independent of transport."""

from datetime import UTC, datetime, timedelta

from tests.conftest import DISHWASHER_CODE as CODE

NOW = datetime(2026, 12, 1, 21, 20, tzinfo=UTC)


async def test_usage_tracks_finished_cycles_per_device(hass):
    from custom_components.holabrain.activity import Activity

    activity = Activity(hass, "account")
    await activity.async_load({"first", "second"})
    activity.observe("first", "dishwasher", {"washingState": "5"}, NOW)
    assert not activity.cycles("first")
    activity.observe("first", "dishwasher", {"washingState": "2", "modeEU": "4"}, NOW)
    activity.observe("second", "washer", {"runState": "2", "cycle": "0"}, NOW)
    activity.observe("first", "dishwasher", {"washingState": "5", "modeEU": "0"}, NOW)
    activity.observe("first", "dishwasher", {"washingState": "5"}, NOW)
    assert [row["program"] for row in activity.cycles("first")] == ["eco"]
    assert not activity.cycles("second")
    activity.observe("second", "washer", {"runState": "4"}, NOW)
    assert activity.cycles("second")[0]["program"] == "cotton"
    await activity.async_flush()
    restored = Activity(hass, "account")
    await restored.async_load({"first"})
    assert restored.cycles("first") == activity.cycles("first")
    assert restored.cycles("second") == []
    await restored.async_flush()


async def test_stopped_cycle_not_in_history(hass):
    from custom_components.holabrain.activity import Activity

    activity = Activity(hass, "kitchen")
    activity.observe("a", "oven", {"devstatus": "3"}, NOW)
    activity.observe("a", "oven", {"devstatus": "1"}, NOW)
    activity.observe("a", "oven", {"devstatus": "4"}, NOW)
    assert not activity.cycles("a")
    for n in range(120):
        start = NOW + timedelta(hours=2 * n)
        activity.observe("a", "oven", {"devstatus": "3"}, start)
        activity.observe("a", "oven", {"devstatus": "4"}, start + timedelta(hours=1))
    assert 0 < len(activity.cycles("a")) < 120
    assert activity.completed("a") == 120
    activity.forget("a")
    assert activity.completed("a") == 0
    await activity.async_flush()


async def test_cycle_sensor_and_deduplication(
    hass, setup_integration, config_entry, push, entity_id_of
):
    await setup_integration()
    entity = entity_id_of("sensor", f"{CODE}_observed_cycles")
    assert entity
    coordinator = config_entry.runtime_data.coordinator
    await coordinator.async_send_instruction(CODE, {"washingState": "5"})
    assert hass.states.get(entity).state == "0"
    topic = f"eu/eu_{CODE}/dev"
    await push(topic, {"status": {"washingState": "5"}})
    assert hass.states.get(entity).state == "1"
    assert hass.states.get(entity).attributes["cycles"][-1]["program"] == "eco"


async def test_standby_and_power_off_delta_cannot_complete_old_cycle(hass):
    from custom_components.holabrain.activity import Activity

    activity = Activity(hass, "test")
    for power in ("0", "1", "2", "5"):
        activity.observe("a", "dishwasher", {"power": power, "washingState": "2"}, NOW)
        activity.observe("a", "dishwasher", {"washingState": "5"}, NOW)
    activity.observe("a", "dishwasher", {"washingState": "2"}, NOW)
    activity.observe("a", "dishwasher", {"power": "0"}, NOW)
    activity.observe("a", "dishwasher", {"washingState": "5"}, NOW)
    assert activity.completed("a") == 0
    await activity.async_flush()
