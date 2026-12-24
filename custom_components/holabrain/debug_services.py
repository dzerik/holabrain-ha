"""Administrator tools inspect cloud metadata without changing attached appliances."""

from __future__ import annotations

import re

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .aiodollin.exceptions import DollinError
from .const import DOMAIN
from .redaction import redact_debug_value

_SERVICES_READY = f"{DOMAIN}_debug_services"
_MODEL = re.compile(r"[A-Z0-9]{8}")
_DEVICE_TYPE = re.compile(r"0[xX][0-9a-fA-F]{2}")


def _model(value: str) -> str:
    normalized = value.strip().upper()
    if not _MODEL.fullmatch(normalized):
        raise vol.Invalid("model must contain eight ASCII letters or digits")
    return normalized


def _device_type(value: str) -> str:
    normalized = value.strip()
    if not _DEVICE_TYPE.fullmatch(normalized):
        raise vol.Invalid("device_type must have the form 0xNN")
    return f"0x{normalized[2:].upper()}"


_INSPECT_SCHEMA = vol.Schema(
    {
        vol.Required("config_entry_id"): str,
        vol.Required("model"): vol.All(str, _model),
        vol.Required("device_type"): vol.All(str, _device_type),
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> ConfigEntry:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="debug_entry_not_found"
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="debug_entry_not_loaded"
        )
    return entry


def async_setup_debug_services(hass: HomeAssistant) -> None:
    """Keep diagnostic actions available even when an account is not loaded."""
    if hass.data.get(_SERVICES_READY):
        return

    async def inspect_model(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data["config_entry_id"])
        model = call.data["model"]
        try:
            profile = await entry.runtime_data.coordinator.client.capabilities.async_get_profile(
                model, device_type=call.data["device_type"]
            )
        except DollinError as error:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="debug_model_query_failed",
                translation_placeholders={
                    "code": str(getattr(error, "code", None) or type(error).__name__)
                },
            ) from error
        return {
            "model": model,
            "queried_at": dt_util.utcnow().isoformat(),
            "profile": redact_debug_value(profile.to_cache()),
        }

    async_register_admin_service(
        hass,
        DOMAIN,
        "inspect_model",
        inspect_model,
        schema=_INSPECT_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.data[_SERVICES_READY] = True
