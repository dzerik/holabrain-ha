"""Paired snapshots preserve cached observations without contacting the account."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.holabrain.const import CONF_ACCOUNT, DOMAIN
from custom_components.holabrain.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)
from custom_components.holabrain.snapshots import SnapshotStore
from tests.conftest import DISHWASHER_CODE, LAMP_CODE, FakeCloud


def _appliance(hass: HomeAssistant, thing_code: str = DISHWASHER_CODE) -> dr.DeviceEntry:
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, thing_code)})
    assert device is not None
    return device


async def _capture(
    hass: HomeAssistant,
    device_id: str,
    slot: str = "a",
    *,
    return_response: bool = True,
    **data: Any,
) -> dict[str, Any] | None:
    return await hass.services.async_call(
        DOMAIN,
        "capture_snapshot",
        {"device_id": device_id, "slot": slot, **data},
        blocking=True,
        return_response=return_response,
    )


async def _setup_second_account(
    hass: HomeAssistant, first_entry: MockConfigEntry, cloud: FakeCloud
) -> MockConfigEntry:
    cloud.account = "second@example.invalid"
    cloud.devices.clear()
    cloud.add_lamp()
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        title=cloud.account,
        unique_id=cloud.account,
        data={**first_entry.data, CONF_ACCOUNT: cloud.account, "session": None},
        options=first_entry.options,
    )
    second_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second_entry.entry_id)
    await hass.async_block_till_done()
    return second_entry


def test_snapshot_isolated_from_nested_input_and_export_mutation() -> None:
    store = SnapshotStore()
    original = {
        "captured_at": "2026-01-01T00:00:00+00:00",
        "label": "idle",
        "status": {"power": "0"},
    }
    confirmation = store.capture("device-1", "a", original)
    original["status"]["power"] = "1"
    confirmation["label"] = "changed"
    exported = store.export("device-1")
    assert exported["a"]["label"] == "idle"
    assert exported["a"]["status"]["power"] == "0"
    exported["a"]["status"]["power"] = "2"
    assert store.export("device-1")["a"]["status"]["power"] == "0"


def test_snapshot_diff_preserves_null_and_replaces_only_the_named_slot() -> None:
    store = SnapshotStore()
    first = {
        "label": "idle",
        "status": {"power": "0", "removed": None, "stable": "1", "nullified": "x"},
    }
    second = {
        "label": "running",
        "status": {"power": "1", "added": None, "stable": "1", "nullified": None},
    }
    store.capture("device-1", "b", second)
    assert store.export("device-1") == {"a": None, "b": second, "changes": {}}
    store.capture("device-1", "a", first)
    assert store.export("device-1")["changes"] == {
        "added": {"b": None},
        "nullified": {"a": "x", "b": None},
        "power": {"a": "0", "b": "1"},
        "removed": {"a": None},
    }
    store.capture("device-1", "a", {"label": "still running", "status": second["status"]})
    assert store.export("device-1")["b"] == second
    assert store.export("device-1")["changes"] == {}


def test_snapshot_without_cached_status_is_not_compared() -> None:
    store = SnapshotStore()
    store.capture("device-1", "a", {"status": None})
    store.capture("device-1", "b", {"status": {"power": "1"}})
    assert store.export("device-1")["changes"] == {}


def test_store_rejects_an_unknown_slot_before_mutation() -> None:
    store = SnapshotStore()
    store.capture("device-1", "a", {"status": {"power": "0"}})
    with pytest.raises(ValueError):
        store.capture("device-1", "another-slot", {"status": {"power": "1"}})
    assert store.export("device-1")["a"] == {"status": {"power": "0"}}


async def test_capture_uses_cached_status_and_exports_device_and_account_reports(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    assert await setup_integration()
    device = _appliance(hass)
    calls = len(cloud.requests)

    # A vendor-side change is only visible after the coordinator receives a new status.
    cloud.set_attr(DISHWASHER_CODE, washingState="3")
    response = await _capture(hass, device.id, label="before")
    assert response is not None
    assert set(response) == {"slot", "captured_at", "label"}
    assert response["slot"] == "a"
    assert response["label"] == "before"
    assert datetime.fromisoformat(response["captured_at"]).utcoffset() == timedelta(0)
    assert len(cloud.requests) == calls

    await config_entry.runtime_data.coordinator.async_refresh_now()
    calls = len(cloud.requests)
    assert await _capture(hass, device.id, "b", return_response=False) is None
    assert len(cloud.requests) == calls

    report = await async_get_device_diagnostics(hass, config_entry, device)
    snapshots = report["snapshots"]
    assert report["status"]["washingState"] == "3"
    assert snapshots["a"]["status"]["washingState"] == "2"
    assert snapshots["a"]["captured_at"] == response["captured_at"]
    assert snapshots["a"]["capabilities"]["device_type"] == "0xE1"
    assert snapshots["a"]["inventory_online"] is True
    assert snapshots["a"]["state_online"] is True
    assert snapshots["b"]["label"] == ""
    assert snapshots["b"]["status"]["washingState"] == "3"
    assert snapshots["changes"] == {"washingState": {"a": "2", "b": "3"}}
    assert "snapshots" not in snapshots["b"]
    account_report = await async_get_config_entry_diagnostics(hass, config_entry)
    assert account_report["devices"][report["id"]]["snapshots"] == snapshots


async def test_nested_identifiers_are_redacted_before_capture(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    cloud.devices[0]["extra"] = [{"serialNumber": "synthetic-serial", "feature": True}]
    cloud.set_attr(
        DISHWASHER_CODE,
        statusExtra={"nested": [{"password": "synthetic-password", "temperature": 42}]},
    )
    assert await setup_integration()
    device = _appliance(hass)
    await _capture(hass, device.id)

    coordinator = config_entry.runtime_data.coordinator
    snapshots = coordinator.snapshots.export(DISHWASHER_CODE)
    stored = snapshots["a"]
    assert stored["raw"]["extra"] == [{"serialNumber": "**REDACTED**", "feature": True}]
    assert stored["status"]["statusExtra"] == {
        "nested": [{"password": "**REDACTED**", "temperature": 42}],
    }
    report = await async_get_device_diagnostics(hass, config_entry, device)
    assert report["snapshots"] == snapshots
    dump = json.dumps(report)
    for redacted in ("synthetic-serial", "synthetic-password", DISHWASHER_CODE):
        assert redacted not in dump


@pytest.mark.parametrize(
    "fields",
    [{}, {"slot": "c"}, {"slot": "b", "label": "x" * 81}, {"slot": "b", "label": 42}],
)
async def test_capture_validates_fields_before_replacing_a_snapshot(
    hass: HomeAssistant,
    setup_integration,
    config_entry: MockConfigEntry,
    fields: dict[str, Any],
) -> None:
    assert await setup_integration()
    device = _appliance(hass)
    await _capture(hass, device.id, "b", label="x" * 80)
    store = config_entry.runtime_data.coordinator.snapshots
    before = store.export(DISHWASHER_CODE)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "capture_snapshot", {"device_id": device.id, **fields}, blocking=True
        )
    assert store.export(DISHWASHER_CODE) == before


async def test_capture_rejects_unknown_and_stale_device_targets(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry
) -> None:
    assert await setup_integration()
    with pytest.raises(ServiceValidationError) as err:
        await _capture(hass, "unknown-device")
    assert err.value.translation_key == "unknown_device"

    stale_code = "stale-appliance"
    stale = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, stale_code)}
    )
    with pytest.raises(ServiceValidationError) as err:
        await _capture(hass, stale.id)
    assert err.value.translation_key == "snapshot_device_not_found"
    assert config_entry.runtime_data.coordinator.snapshots.export(stale_code)["a"] is None


async def test_capture_keeps_multiple_accounts_isolated(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    assert await setup_integration()
    first = config_entry.runtime_data.coordinator
    await _capture(hass, _appliance(hass).id, label="first account")

    second_entry = await _setup_second_account(hass, config_entry, cloud)
    second = second_entry.runtime_data.coordinator
    await _capture(hass, _appliance(hass, LAMP_CODE).id, label="second account")
    assert first.snapshots.export(DISHWASHER_CODE)["a"]["label"] == "first account"
    assert first.snapshots.export(LAMP_CODE)["a"] is None
    assert second.snapshots.export(LAMP_CODE)["a"]["label"] == "second account"
    assert second.snapshots.export(DISHWASHER_CODE)["a"] is None

    # A registry device can be linked to two accounts during a transfer.
    device = _appliance(hass)
    dr.async_get(hass).async_update_device(device.id, add_config_entry_id=second_entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await _capture(hass, device.id, label="ambiguous target")
    assert err.value.translation_key == "ambiguous_device_account"
    assert first.snapshots.export(DISHWASHER_CODE)["a"]["label"] == "first account"
    assert second.snapshots.export(DISHWASHER_CODE)["a"] is None


@pytest.mark.parametrize(
    ("service", "data", "expected_name"),
    [
        ("rename_device", {"name": "Renamed dishwasher"}, "Renamed dishwasher"),
        ("unbind_device", {"confirm": True}, None),
    ],
)
async def test_legacy_actions_keep_first_account_for_a_shared_device(
    hass: HomeAssistant,
    setup_integration,
    config_entry: MockConfigEntry,
    cloud: FakeCloud,
    service: str,
    data: dict[str, Any],
    expected_name: str | None,
) -> None:
    assert await setup_integration()
    device = _appliance(hass)
    first_inventory = list(cloud.devices)
    second_entry = await _setup_second_account(hass, config_entry, cloud)
    dr.async_get(hass).async_update_device(device.id, add_config_entry_id=second_entry.entry_id)
    cloud.devices[:] = first_inventory

    await hass.services.async_call(DOMAIN, service, {"device_id": device.id, **data}, blocking=True)

    appliance = config_entry.runtime_data.coordinator.devices.get(DISHWASHER_CODE)
    assert (appliance.name if appliance is not None else None) == expected_name
    assert set(second_entry.runtime_data.coordinator.devices) == {LAMP_CODE}


async def test_removed_appliance_snapshots_are_forgotten_without_a_registry_record(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    cloud.add_lamp()
    assert await setup_integration()
    device = _appliance(hass)
    await _capture(hass, device.id)
    await _capture(hass, _appliance(hass, LAMP_CODE).id)
    dr.async_get(hass).async_remove_device(device.id)
    cloud.devices[:] = [row for row in cloud.devices if row["thingCode"] != DISHWASHER_CODE]
    coordinator = config_entry.runtime_data.coordinator
    assert await coordinator.async_scan_devices() == (0, 1)
    assert coordinator.snapshots.export(DISHWASHER_CODE) == {
        "a": None, "b": None, "changes": {},
    }
    assert coordinator.snapshots.export(LAMP_CODE)["a"] is not None


async def test_cancelled_inventory_scan_forgets_removed_appliance_snapshots(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    assert await setup_integration()
    await _capture(hass, _appliance(hass).id)
    coordinator = config_entry.runtime_data.coordinator
    old_appliance = cloud.devices.pop()
    cloud.add_lamp()
    cache_read_started = asyncio.Event()

    async def pause_cache_read() -> dict[str, Any]:
        cache_read_started.set()
        return await asyncio.Future()

    with patch.object(coordinator, "_async_read_cache", pause_cache_read):
        async with asyncio.TaskGroup() as group:
            scan = group.create_task(coordinator.async_scan_devices())
            await asyncio.wait_for(cache_read_started.wait(), timeout=5)
            scan.cancel()
            with pytest.raises(asyncio.CancelledError):
                await scan

    assert await coordinator.async_scan_devices() == (0, 0)
    cloud.devices.append(old_appliance)
    assert await coordinator.async_scan_devices() == (1, 0)
    assert coordinator.snapshots.export(DISHWASHER_CODE) == {
        "a": None, "b": None, "changes": {},
    }
    assert coordinator.freshness.export(DISHWASHER_CODE)["last_status_at"] is None


async def test_unloading_entry_clears_its_snapshots(
    hass: HomeAssistant, setup_integration, config_entry: MockConfigEntry
) -> None:
    assert await setup_integration()
    await _capture(hass, _appliance(hass).id, "a")
    await _capture(hass, _appliance(hass).id, "b")
    store = config_entry.runtime_data.coordinator.snapshots

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert store.export(DISHWASHER_CODE) == {"a": None, "b": None, "changes": {}}


def test_diff_distinguishes_json_booleans_from_numbers_at_any_depth():
    store = SnapshotStore()
    a = {"flag": False, "nested": [{"value": True}], "number": 2}
    b = {"flag": 0, "nested": [{"value": 1}], "number": 2.0}
    store.capture("unit", "a", {"status": a})
    store.capture("unit", "b", {"status": b})
    assert set(store.export("unit")["changes"]) == {"flag", "nested"}
