"""Opt-in import of appliance consumption into Home Assistant statistics."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from hashlib import blake2s
from math import isclose, isfinite

import voluptuous as vol
from homeassistant.components import recorder
from homeassistant.components.recorder import models, statistics
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

from .aiodollin.api.statistics import PERIOD_MONTH, ConsumptionReport
from .const import DOMAIN
from .consumption import ENERGY, WATER, ConsumptionMetric
from .registry import METERED_CATEGORIES, get_category
from .services import ATTR_DEVICE_ID, _target_appliance

SERVICE_IMPORT_HISTORY = "import_consumption_history"
_VERIFY_DELAYS = (0, 0.05, 0.2, 0.5)


def _metadata(metric: ConsumptionMetric, code: str, name: str) -> models.StatisticMetaData:
    """Keep the series stable on rename or re-pairing without publishing the cloud id."""
    digest = blake2s(code.encode(), digest_size=12).hexdigest()
    metadata = models.StatisticMetaData(
        statistic_id=f"{DOMAIN}:{metric.key}_{digest}",
        source=DOMAIN,
        name=f"{name} ({metric.unit})",
        unit_of_measurement=metric.unit,
        has_sum=True,
    )
    if hasattr(models, "StatisticMeanType"):
        metadata["mean_type"] = models.StatisticMeanType.NONE
    else:  # HA 2025.3
        metadata["has_mean"] = False
    if "unit_class" in models.StatisticMetaData.__annotations__:
        converter = EnergyConverter if metric == ENERGY else VolumeConverter
        metadata["unit_class"] = converter.UNIT_CLASS
    return metadata


def _last_hour(day: date) -> datetime:
    """Book a daily total once, in the final complete UTC hour of the local day."""
    midnight = dt_util.start_of_local_day(day + timedelta(days=1)).astimezone(UTC)
    return midnight.replace(minute=0) - timedelta(hours=1)


def _new_rows(
    hass: HomeAssistant,
    metadata: models.StatisticMetaData,
    series: list[tuple[str, float]],
    cutoff: date,
) -> list[models.StatisticData]:
    """Plan a strictly append-only update using the original Recorder units."""
    if not series:
        return []
    statistic_id = metadata["statistic_id"]
    stored = statistics.get_metadata(hass, statistic_ids={statistic_id}).get(statistic_id)
    if stored and any(
        stored[1].get(key) != metadata.get(key)
        for key in ("source", "has_sum", "unit_of_measurement", "unit_class")
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="history_incompatible"
        )
    previous = statistics.get_last_statistics(hass, 1, statistic_id, False, {"sum"}).get(
        statistic_id
    )
    total = previous[0].get("sum") if previous else 0.0
    last_day = (
        dt_util.as_local(dt_util.utc_from_timestamp(previous[0]["start"])).date()
        if previous
        else None
    )
    if total is None or not isfinite(total) or total < 0:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="history_incompatible"
        )
    rows: list[models.StatisticData] = []
    for key, value in series:
        day = date.fromisoformat(key)
        # Compare calendar days, not UTC hours, even if HA changed time zone.
        # Inserting earlier readings would invalidate all following sums.
        if day >= cutoff or (last_day is not None and day <= last_day):
            continue
        total += value
        if not isfinite(total):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="history_incompatible"
            )
        rows.append(models.StatisticData(start=_last_hour(day), state=total, sum=total))
    return rows


async def _async_append(
    hass: HomeAssistant, report: ConsumptionReport, cutoff: date, code: str, name: str
) -> ServiceResponse:
    instance = recorder.get_instance(hass) if recorder.DOMAIN in hass.config.components else None
    if instance is None or not instance.enabled or not instance.is_alive():
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="history_recorder_unavailable"
        )
    summary = {}
    pending = []
    # Validate both resources before queuing any writes.
    for metric in (ENERGY, WATER):
        metadata = _metadata(metric, code, name)
        series = metric.series(report)
        rows = await instance.async_add_executor_job(_new_rows, hass, metadata, series, cutoff)
        if rows:
            pending.append((metadata, rows))
        summary[metric.key] = {
            "statistic_id": metadata["statistic_id"],
            "imported": len(rows),
            "skipped": len(series) - len(rows),
        }
    for metadata, rows in pending:
        statistics.async_add_external_statistics(hass, metadata, rows)
    if pending:
        await instance.async_block_till_done()
    # Recorder queues writes and cannot report a failed transaction to the caller.
    for metadata, rows in pending:
        statistic_id = metadata["statistic_id"]
        # The recorder queue can be empty while its last task is committing.
        # Retry the read only. Never enqueue the same statistics twice.
        for delay in _VERIFY_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            stored = await instance.async_add_executor_job(
                statistics.get_last_statistics, hass, len(rows), statistic_id, False, {"sum"}
            )
            totals = {row["start"]: row.get("sum") for row in stored.get(statistic_id, [])}
            if all(
                (total := totals.get(row["start"].timestamp())) is not None
                and isclose(total, row["sum"])
                for row in rows
            ):
                break
        else:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="history_write_failed"
            )
    return summary


@callback
def async_setup_history_services(hass: HomeAssistant) -> None:
    """Register once for all entries, including when Recorder is disabled."""
    import_lock = asyncio.Lock()

    async def _import(call: ServiceCall) -> ServiceResponse:
        # HA 2025.3's async_register_admin_service discards the response.
        if user_id := call.context.user_id:
            user = await hass.auth.async_get_user(user_id)
            if user is None:
                raise UnknownUser(context=call.context)
            if not user.is_admin:
                raise Unauthorized(context=call.context)
        entry, thing_code = _target_appliance(hass, call, require_unique_account=True)
        coordinator = entry.runtime_data.coordinator
        device = coordinator.devices.get(thing_code)
        category = get_category(device.device_type) if device else None
        report = coordinator.consumption(thing_code, PERIOD_MONTH)
        # Cached data does not become final just because midnight has passed since setup.
        cutoff = (
            min(dt_util.as_local(report.requested_at).date(), dt_util.now().date())
            if report and report.requested_at
            else None
        )
        if (
            category is None
            or category.category not in METERED_CATEGORIES
            or report is None
            or report.period != PERIOD_MONTH
            or cutoff is None
            or not any(point.date < cutoff.isoformat() for point in report.points)
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="history_unavailable"
            )
        async with import_lock:
            return await _async_append(hass, report, cutoff, thing_code, device.name or "HolaBrain")

    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_HISTORY,
        _import,
        schema=vol.Schema({vol.Required(ATTR_DEVICE_ID): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )
