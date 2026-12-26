"""Calendar charts and explicit consumption imports through Home Assistant."""

import asyncio
from datetime import UTC, datetime
from functools import partial

import pytest
from homeassistant.components.recorder.history import get_last_state_changes
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.holabrain.const import CONF_ACCOUNT, CONF_MODE, DOMAIN, MODE_COOPERATIVE
from tests.conftest import DISHWASHER_CODE, LAMP_CODE, FakeCloud, device_entry


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_db_url, enable_custom_integrations, monkeypatch):
    """Reserve the in-memory Recorder database before the custom component loads HA."""
    # The HA freezer also freezes the event loop clock. Keep all verification
    # reads, but never wait on a timer while asserting fixed calendar dates.
    monkeypatch.setattr("custom_components.holabrain.history._VERIFY_DELAYS", (0,) * 4)


async def test_chart_series_stay_on_live_entities_only(
    recorder_mock, hass: HomeAssistant, setup_integration, cloud: FakeCloud, entity_id_of
) -> None:
    cloud.set_consumption(
        DISHWASHER_CODE,
        "month",
        energy=1.5,
        water=0,
        detail={"2024-06-07": 1.5, "2024-06-03": 0},
    )
    cloud.consumption[(DISHWASHER_CODE, "year")] = {
        "waterDetail": [{"date": "2024-05", "value": 55}],
    }
    assert await setup_integration()
    energy_id = entity_id_of("sensor", f"{DISHWASHER_CODE}_energy_month")
    energy = hass.states.get(energy_id)
    assert energy.attributes["history_period"] == "day"
    assert energy.attributes["history_unit"] == "kWh"
    assert energy.attributes["history"] == [
        {"date": "2024-06-03", "value": 0},
        {"date": "2024-06-07", "value": 1.5},
    ]
    water = hass.states.get(entity_id_of("sensor", f"{DISHWASHER_CODE}_water_year"))
    assert water.attributes["history_period"] == "month"
    assert water.attributes["history_unit"] == "L"
    assert water.attributes["history"] == [{"date": "2024-05", "value": 55}]
    missing = hass.states.get(entity_id_of("sensor", f"{DISHWASHER_CODE}_water_month"))
    assert missing.attributes["history"] == []

    await recorder_mock.async_block_till_done()
    saved = await recorder_mock.async_add_executor_job(get_last_state_changes, hass, 1, energy_id)
    snapshot = saved[energy_id][0]
    assert snapshot.state == "1.5"
    assert not {"history", "history_period", "history_unit"} & snapshot.attributes.keys()


async def _import(
    hass: HomeAssistant, user_id: str | None = None, appliance: str = DISHWASHER_CODE
):
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, appliance)})
    assert device is not None
    return await hass.services.async_call(
        DOMAIN,
        "import_consumption_history",
        {"device_id": device.id},
        context=Context(user_id=user_id),
        blocking=True,
        return_response=True,
    )


async def test_import_needs_admin(hass, setup_integration, hass_read_only_user) -> None:
    assert await setup_integration()
    with pytest.raises(Unauthorized):
        await _import(hass, hass_read_only_user.id)


async def test_import_requires_meter_and_daily_data(hass, setup_integration, cloud) -> None:
    cloud.add_lamp()
    cloud.set_consumption(DISHWASHER_CODE, "year", energy=5, water=7, detail={"2024-06": 5})
    assert await setup_integration()
    requests = len(cloud.requests)
    for appliance in (LAMP_CODE, DISHWASHER_CODE):
        with pytest.raises(ServiceValidationError) as error:
            await _import(hass, appliance=appliance)
        assert error.value.translation_key == "history_unavailable"
    assert len(cloud.requests) == requests


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("2025-03-09", "history_recorder_unavailable"),
        ("2025-03-10", "history_unavailable"),
        ("2025-03-11", "history_unavailable"),
    ],
)
async def test_import_reports_when_nothing_can_be_written(
    hass, setup_integration, cloud, freezer, key, reason
) -> None:
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2025-03-10 12:00:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=5, water=7, detail={key: 5})
    assert await setup_integration()
    with pytest.raises(ServiceValidationError) as error:
        await _import(hass)
    assert error.value.translation_key == reason


async def test_import_uses_confirmed_days_at_fetch_time_only(
    recorder_mock, hass, cloud, setup_integration, freezer, hass_admin_user, config_entry
) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.config_entries.async_update_entry(config_entry, options={CONF_MODE: MODE_COOPERATIVE})
    # Already March 31 locally. March 30 was only 23 hours long.
    freezer.move_to("2025-03-30 22:30:00+00:00")
    cloud.consumption[(DISHWASHER_CODE, "month")] = {
        "energyDetail": [
            {"date": "2025-03-29", "value": 1.5},
            {"date": "2025-03-30", "value": 0.75},
            {"date": "2025-03-31", "value": 0.25},
        ],
        "waterDetail": [
            {"date": "2025-03-27", "value": 0},
            {"date": "2025-03-29", "value": 7},
            {"date": "2025-03-30", "value": None},
        ],
    }
    assert await setup_integration()
    requests = len(cloud.requests)
    freezer.move_to("2025-04-01 08:00:00+00:00")
    result = await _import(hass, hass_admin_user.id)
    assert len(cloud.requests) == requests
    energy = result["energy"]["statistic_id"]
    water = result["water"]["statistic_id"]
    assert energy.startswith("holabrain:") and water.startswith("holabrain:")
    assert DISHWASHER_CODE.lower() not in str(result).lower()
    assert result == {
        "energy": {"statistic_id": energy, "imported": 2, "skipped": 1},
        "water": {"statistic_id": water, "imported": 2, "skipped": 0},
    }
    meta = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={energy, water})
    )
    assert meta[energy][1]["unit_of_measurement"] == "kWh"
    assert meta[energy][1]["unit_class"] == "energy"
    assert meta[water][1]["unit_of_measurement"] == "L"
    assert meta[water][1]["unit_class"] == "volume"

    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2025, 3, 1, tzinfo=UTC),
        None,
        {energy, water},
        "hour",
        None,
        {"sum", "change"},
    )
    assert [(row["start"], row["sum"], row["change"]) for row in rows[energy]] == [
        (datetime(2025, 3, 29, 22, tzinfo=UTC).timestamp(), 1.5, 1.5),
        (datetime(2025, 3, 30, 21, tzinfo=UTC).timestamp(), 2.25, 0.75),
    ]
    assert [row["change"] for row in rows[water]] == [0, 7]


async def test_overlapping_imports_append_once_and_carry_sums_into_next_month(
    recorder_mock, hass, cloud, setup_integration, freezer, config_entry
) -> None:
    await hass.config.async_set_time_zone("Asia/Kolkata")
    freezer.move_to("2025-02-28 07:30:00+00:00")
    cloud.set_consumption(
        DISHWASHER_CODE, "month", energy=5, water=0, detail={"2025-02-26": 2, "2025-02-27": 3}
    )
    assert await setup_integration()
    results = await asyncio.gather(_import(hass), _import(hass))
    assert sorted(result["energy"]["imported"] for result in results) == [0, 2]
    energy = results[0]["energy"]["statistic_id"]
    assert results[1]["energy"]["statistic_id"] == energy

    # Moving the local clock west must not append the same day at a later UTC hour.
    await hass.config.async_set_time_zone("UTC")
    assert (await _import(hass))["energy"]["imported"] == 0
    await hass.config.async_set_time_zone("Asia/Kolkata")

    freezer.move_to("2025-03-02 07:30:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=1, water=0, detail={"2025-03-01": 1})
    await config_entry.runtime_data.coordinator.async_fetch_consumption()
    assert (await _import(hass))["energy"] == {"statistic_id": energy, "imported": 1, "skipped": 0}
    assert (await _import(hass))["energy"] == {"statistic_id": energy, "imported": 0, "skipped": 1}
    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2025, 2, 1, tzinfo=UTC),
        None,
        {energy},
        "hour",
        None,
        {"sum", "change"},
    )
    assert [row["sum"] for row in rows[energy]] == [2, 5, 6]
    assert rows[energy][-1]["start"] == datetime(2025, 3, 1, 17, tzinfo=UTC).timestamp()


async def test_existing_incompatible_unit_prevents_relabeling_history(
    recorder_mock, hass, cloud, setup_integration, freezer, config_entry
) -> None:
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2025-03-10 12:00:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=5, water=0, detail={"2025-03-06": 5})
    assert await setup_integration()
    result = await _import(hass)
    water = result["water"]["statistic_id"]
    energy = result["energy"]["statistic_id"]
    metadata = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={energy})
    )
    async_add_external_statistics(
        hass,
        {
            **metadata[energy][1],
            "statistic_id": water,
            "unit_class": "volume",
            "unit_of_measurement": "m³",
        },
        [{"start": datetime(2025, 3, 5, tzinfo=UTC), "sum": 0.1}],
    )
    await recorder_mock.async_block_till_done()
    cloud.consumption[(DISHWASHER_CODE, "month")] = {
        "energyDetail": [{"date": "2025-03-07", "value": 2}],
        "waterDetail": [{"date": "2025-03-07", "value": 20}],
    }
    await config_entry.runtime_data.coordinator.async_fetch_consumption()
    with pytest.raises(ServiceValidationError) as error:
        await _import(hass)
    assert error.value.translation_key == "history_incompatible"
    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2025, 3, 1, tzinfo=UTC),
        None,
        {energy, water},
        "hour",
        None,
        {"sum"},
    )
    assert [row["sum"] for row in rows[water]] == [0.1]
    assert [row["sum"] for row in rows[energy]] == [5]


async def test_failed_recorder_write_is_not_reported_as_imported(
    recorder_mock, hass, cloud, setup_integration, freezer, monkeypatch
) -> None:
    freezer.move_to("2025-03-10 12:00:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=5, water=0, detail={"2025-03-06": 5})
    assert await setup_integration()
    monkeypatch.setattr(
        "homeassistant.components.recorder.statistics.async_add_external_statistics",
        lambda *_: None,
    )
    with pytest.raises(HomeAssistantError) as error:
        await _import(hass)
    assert error.value.translation_key == "history_write_failed"


async def test_washer_chart_hides_future_calendar_placeholders(
    hass, cloud, setup_integration, freezer, entity_id_of
) -> None:
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2025-03-10 12:00:00+00:00")
    code = "200000000000002"
    cloud.devices.append(device_entry(code, "Washer", "0xDB", "TestWasher"))
    cloud.capabilities["TestWasher"] = []
    cloud.states[code] = {"cycle": "1"}
    cloud.set_consumption(
        code, "month", energy=5, water=0, detail={"2025-03-10": 5, "2025-03-11": 0}
    )
    cloud.set_consumption(
        code, "year", energy=15, water=0, detail={"2025-03": 15, "2025-04": 0}
    )
    assert await setup_integration()
    month = hass.states.get(entity_id_of("sensor", f"{code}_energy_month"))
    year = hass.states.get(entity_id_of("sensor", f"{code}_energy_year"))
    assert month.attributes["history"] == [{"date": "2025-03-10", "value": 5}]
    assert year.attributes["history"] == [{"date": "2025-03", "value": 15}]


async def test_import_never_guesses_between_accounts(
    recorder_mock, hass, cloud, setup_integration, config_entry, freezer
) -> None:
    freezer.move_to("2025-03-10 12:00:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=5, water=0, detail={"2025-03-06": 5})
    assert await setup_integration()
    code = "200000000000003"
    cloud.account = "second@example.invalid"
    cloud.devices.clear()
    cloud.add_dishwasher(code)
    cloud.set_consumption(code, "month", energy=7, water=0, detail={"2025-03-06": 7})
    second = MockConfigEntry(
        domain=DOMAIN,
        title=cloud.account,
        unique_id=cloud.account,
        data={**config_entry.data, CONF_ACCOUNT: cloud.account, "session": None},
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    first_total = (await _import(hass))["energy"]
    second_total = (await _import(hass, appliance=code))["energy"]
    assert first_total["imported"] == second_total["imported"] == 1
    assert first_total["statistic_id"] != second_total["statistic_id"]

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, DISHWASHER_CODE)})
    dr.async_get(hass).async_update_device(device.id, add_config_entry_id=second.entry_id)
    with pytest.raises(ServiceValidationError) as error:
        await _import(hass)
    assert error.value.translation_key == "ambiguous_device_account"


async def test_import_verifies_a_late_commit_without_reposting(
    recorder_mock, hass, cloud, setup_integration, freezer, monkeypatch
):
    from homeassistant.components.recorder import statistics

    freezer.move_to("2025-03-10 12:00:00+00:00")
    cloud.set_consumption(DISHWASHER_CODE, "month", energy=5, water=0, detail={"2025-03-06": 5})
    assert await setup_integration()
    writes = []
    late = []
    original_read = statistics.get_last_statistics
    original_write = statistics.async_add_external_statistics

    def track_write(*args):
        writes.append(args[1]["statistic_id"])
        return original_write(*args)

    def deferred_read(*args):
        if writes and not late:
            late.append(True)
            return {}
        return original_read(*args)

    monkeypatch.setattr(statistics, "get_last_statistics", deferred_read)
    monkeypatch.setattr(statistics, "async_add_external_statistics", track_write)
    assert (await _import(hass))["energy"]["imported"] == 1
    assert late and len(writes) == 1
