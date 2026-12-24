"""Diagnostics for a HolaBrain config entry and its devices.

Two audiences are served by the same dump:

* a user reporting a problem, who needs the state the integration actually saw, and
* the maintainer adding support for an appliance category, who needs the raw cloud payload
  for that appliance — the device record as the account returns it, the resolved capability
  profile and every status key the appliance reports.

Everything that identifies the account or the hardware is redacted. Appliance ids are not
merely dropped but replaced by a stable per-report pseudonym, so a report stays internally
consistent (a device section can be matched to its status) without carrying a serial number
that can be traced back to a household.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import DOMAIN
from .registry import get_category

if TYPE_CHECKING:
    from . import HolabrainConfigEntry
    from .coordinator import HolabrainCoordinator

# Config-entry keys plus every credential-ish key seen in cloud payloads. The set is
# matched by key name at any depth, so a field this integration does not model yet is
# still redacted as long as it is named recognisably.
TO_REDACT = {
    "access_token",
    "accessToken",
    "account",
    "address",
    "applianceCode",
    "barcode",
    "bssid",
    "certificatePem",
    "deviceId",
    "device_id",
    "email",
    "gatewayId",
    "ip",
    "latitude",
    "longitude",
    "mac",
    "macAddress",
    "mobile",
    "password",
    "phone",
    "privateKey",
    "refreshToken",
    "serialNumber",
    "session",
    "sn",
    "ssid",
    "thingCode",
    "token",
    "uid",
    "userId",
    "wifi_password",
    "wifiName",
}


def _pseudonym(thing_code: str) -> str:
    """Stable, non-reversible stand-in for an appliance id.

    Hashing rather than numbering keeps the same appliance recognisable across two reports
    from the same user, which is what makes a "it broke again after the update" report
    useful.
    """
    return f"appliance-{hashlib.sha256(thing_code.encode()).hexdigest()[:8]}"


def device_report(coordinator: HolabrainCoordinator, thing_code: str) -> dict[str, Any]:
    """Build the redacted cached observation shared by diagnostics and snapshots."""
    device = coordinator.devices[thing_code]
    category = get_category(device.device_type)
    profile = coordinator.capability_for(thing_code)
    state = (coordinator.data or {}).get(thing_code)

    return async_redact_data(
        {
            "device_type": device.device_type,
            "category": category.category if category is not None else None,
            "supported": category is not None,
            "model": device.model,
            "firmware_version": device.firmware_version,
            "plugin_type": device.plugin_type,
            "thing_protocol": device.thing_protocol,
            "online": device.online,
            "inventory_online": device.online,
            "state_online": state.online if state is not None else None,
            "freshness": coordinator.freshness.export(thing_code),
            # The account record is the only place unmodelled metadata can show up.
            "raw": dict(device.metadata),
            "capabilities": profile.to_cache() if profile is not None else None,
            "status": dict(state.attributes) if state is not None else None,
            "staged": dict(coordinator.drafts.get(thing_code, {})),
        },
        TO_REDACT,
    )


def _device_diagnostics(coordinator: HolabrainCoordinator, thing_code: str) -> dict[str, Any]:
    return {
        **device_report(coordinator, thing_code),
        "snapshots": coordinator.snapshots.export(thing_code),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HolabrainConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the account and every appliance on it."""
    coordinator = entry.runtime_data.coordinator
    push_frame = coordinator.freshness.last_frame
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "update_interval": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            # Push health explains the two reports that look identical otherwise: stale
            # values because the channel died, and stale values because polling is off.
            "push_connected": coordinator.push_connected,
            "push_certificate": coordinator.push_certificate.diagnostics(),
            "last_push": (
                coordinator.last_push.isoformat() if coordinator.last_push else None
            ),
            "last_push_frame": push_frame.export() if push_frame is not None else None,
            "device_count": len(coordinator.devices),
            "mode": coordinator.mode,
        },
        # What the ecosystem calls each appliance type. Included because it is what turns a
        # report about an unsupported appliance into something actionable: the type code
        # alone says nothing, and the model list is how its plugin is addressed.
        "catalog": coordinator.catalog.to_dict(),
        "devices": {
            _pseudonym(thing_code): _device_diagnostics(coordinator, thing_code)
            for thing_code in coordinator.devices
        },
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: HolabrainConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a single appliance."""
    coordinator = entry.runtime_data.coordinator
    thing_code = next(
        (
            identifier
            for domain, identifier in device.identifiers
            if domain == DOMAIN and identifier in coordinator.devices
        ),
        None,
    )
    if thing_code is None:
        # The device registry entry outlived the appliance (unbound while unavailable).
        return {"error": "this appliance is no longer on the account"}
    return {
        "id": _pseudonym(thing_code),
        **_device_diagnostics(coordinator, thing_code),
    }
