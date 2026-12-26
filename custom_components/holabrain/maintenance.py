"""Local maintenance records shared by appliances with known counters."""

from __future__ import annotations

from typing import Any, ClassVar

import voluptuous as vol
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .care import COUNTERS, REFILLS
from .const import DOMAIN
from .coordinator import HolabrainCoordinator
from .entity import HolabrainEntity
from .registry import get_category
from .services import ATTR_DEVICE_ID, _target_appliance


def _summary(coordinator: HolabrainCoordinator, code: str, kind: str) -> dict[str, Any]:
    summary = coordinator.activity.care(code, kind)
    profile = coordinator.capabilities.get(code)
    if profile:
        for key in REFILLS[kind]:
            if profile.supports(key):
                summary["refills"].setdefault(key, {"events": []})
    summary.update(coordinator.strainers.get(code, {}))
    if "filter_level" in summary:
        summary["appliance_due"] = summary["filter_level"] == 2
    return summary


class HolabrainMaintenance(HolabrainEntity, SensorEntity):
    """Report a cleaning reminder independently of consumable warnings."""

    _attr_translation_key = "maintenance"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = ["ok", "due"]
    _unrecorded_attributes: ClassVar[frozenset[str]] = frozenset({"refills"})

    def __init__(self, coordinator: HolabrainCoordinator, code: str, kind: str) -> None:
        super().__init__(coordinator, code, "maintenance")
        self.kind = kind

    @property
    def native_value(self) -> str | None:
        data = self.extra_state_attributes
        cycles = data.get("cycles_since_clean")
        threshold = data["reminder_after"]
        if data.get("appliance_due") or (threshold and cycles is not None and cycles >= threshold):
            return "due"
        if "appliance_due" in data or cycles is not None:
            return "ok"
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return _summary(self.coordinator, self._thing_code, self.kind)


def build_maintenance_entities(
    coordinator: HolabrainCoordinator, seen: set[str]
) -> list[HolabrainMaintenance]:
    return [
        HolabrainMaintenance(coordinator, code, category.category)
        for code, device in coordinator.devices.items()
        if code not in seen
        and (category := get_category(device.device_type))
        and category.category in COUNTERS
    ]


@callback
def async_setup_maintenance(hass: HomeAssistant) -> None:
    """Register a local-only, administrator action. No commands or cloud resets."""

    async def record(call: ServiceCall) -> None:
        entry, code = _target_appliance(hass, call, require_unique_account=True)
        coordinator = entry.runtime_data.coordinator
        device = coordinator.devices.get(code)
        spec = get_category(device.device_type) if device else None
        kind = spec.category if spec else ""
        action = call.data["action"]
        cycles = call.data.get("cycles")
        if (
            kind not in COUNTERS
            or (action == "reminder") != (cycles is not None)
            or isinstance(cycles, bool)
            or (
                action not in ("cleaned", "reminder")
                and action not in _summary(coordinator, code, kind)["refills"]
            )
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_maintenance"
            )
        coordinator.activity.record(code, kind, action, dt_util.utcnow(), cycles=cycles or 0)
        await coordinator.activity.async_flush()
        coordinator.async_update_listeners()

    async_register_admin_service(
        hass,
        DOMAIN,
        "record_maintenance",
        record,
        schema=vol.Schema(
            {
                vol.Required(ATTR_DEVICE_ID): cv.string,
                vol.Required("action"): vol.In({"cleaned", "reminder", "salt", "rinse_aid"}),
                vol.Optional("cycles"): vol.All(int, vol.Range(min=0, max=999)),
            }
        ),
    )
