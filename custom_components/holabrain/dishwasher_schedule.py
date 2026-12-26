"""Expose the E1 appointment actions through HA's normal entity permissions."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform, service
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .dishwasher import HolabrainDishwasherProgram

_SCHEDULE = "schedule_dishwasher"
_CANCEL = "cancel_dishwasher_schedule"
_ACTIONS = {
    _SCHEDULE: {
        vol.Exclusive("delay_hours", "when"): vol.All(int, vol.Range(min=1, max=24)),
        vol.Exclusive("finish_by", "when"): cv.datetime,
    },
    _CANCEL: {},
}


async def _async_dispatch(entity: Entity, call: ServiceCall) -> None:
    if not isinstance(entity, HolabrainDishwasherProgram):
        # Targeting a whole HA device also resolves the zone and extra selects.
        if entity.entity_id in call.data.get("entity_id", ()):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="delay_unsupported"
            )
        return
    if call.service == _CANCEL:
        await entity.async_cancel_schedule()
    else:
        await entity.async_schedule(
            delay_hours=call.data.get("delay_hours"), finish_by=call.data.get("finish_by")
        )


@callback
def async_setup_schedule_services(hass: HomeAssistant) -> None:
    """Register once during setup on HA 2025.10 and later."""
    if hasattr(service, "async_register_platform_entity_service"):
        for name, schema in _ACTIONS.items():
            service.async_register_platform_entity_service(
                hass, DOMAIN, name, entity_domain=Platform.SELECT, schema=schema,
                func=_async_dispatch,
            )


@callback
def async_setup_legacy_schedule_services() -> None:
    """HA 2025.3-9 requires registration from the select platform."""
    if not hasattr(service, "async_register_platform_entity_service"):
        platform = entity_platform.async_get_current_platform()
        for name, schema in _ACTIONS.items():
            platform.async_register_entity_service(name, schema, _async_dispatch)
