"""Administrator tools inspect cloud metadata without changing attached appliances."""

from __future__ import annotations

import json
import re

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .aiodollin.exceptions import DollinError
from .const import DOMAIN
from .debug import get_debug_manager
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


def _topic(value: str) -> str:
    try:
        invalid = not value or any(char in value for char in "\0+#") or len(value.encode()) > 1024
    except UnicodeError as error:
        raise vol.Invalid("invalid MQTT topic") from error
    if invalid:
        raise vol.Invalid("invalid MQTT topic")
    return value


def _qos(value: object) -> int:
    if isinstance(value, bool) or str(value) not in ("0", "1", "2"):
        raise vol.Invalid("invalid MQTT QoS")
    return int(value)


_INFO_SCHEMA = vol.Schema(
    {
        vol.Optional("config_entry_id"): str,
        vol.Optional("after", default=0): vol.All(int, vol.Range(min=0)),
        vol.Optional("generation"): str,
        vol.Optional("limit", default=200): vol.All(int, vol.Range(min=1, max=1000)),
        vol.Optional("export", default=False): bool,
    }
)
_CAPTURE_SCHEMA = vol.Schema(
    {
        vol.Required("config_entry_id"): str,
        vol.Required("action"): vol.In(("start", "stop", "clear")),
        vol.Optional("duration_minutes", default=15): vol.All(int, vol.Range(min=1, max=60)),
    }
)
_PROBE_SCHEMA = vol.Schema({vol.Required("config_entry_id"): str})
_PUBLISH_SCHEMA = vol.Schema(
    {
        vol.Required("config_entry_id"): str,
        vol.Required("topic"): vol.All(str, _topic),
        vol.Required("payload"): str,
        vol.Optional("payload_format", default="json"): vol.In(("json", "text")),
        vol.Optional("qos", default=0): _qos,
        vol.Optional("retain", default=False): bool,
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

    async def debug_info(call: ServiceCall) -> ServiceResponse:
        entry_id = call.data.get("config_entry_id")
        if entry_id is not None:
            _loaded_entry(hass, entry_id)
        return get_debug_manager(hass).info(
            entry_id, **{key: value for key, value in call.data.items() if key != "config_entry_id"}
        )

    async def debug_capture(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data["config_entry_id"])
        manager = get_debug_manager(hass)
        if call.data["action"] == "start":
            return manager.start(entry.entry_id, duration_minutes=call.data["duration_minutes"])
        if call.data["action"] == "stop":
            manager.stop(entry.entry_id)
        else:
            manager.clear(entry.entry_id)
        return manager.capture_info(entry.entry_id)

    async def mqtt_subscription_probe(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data["config_entry_id"])
        return await entry.runtime_data.coordinator.async_probe_mqtt_subscription()

    async def mqtt_publish(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data["config_entry_id"])
        try:
            text = call.data["payload"]
            if len(text.encode()) > 65536:
                raise ValueError("payload too large")
            if call.data["payload_format"] == "json":
                text = json.dumps(
                    json.loads(text), ensure_ascii=False, separators=(",", ":"), allow_nan=False
                )
            payload = text.encode()
            if len(payload) > 65536:
                raise ValueError("payload too large")
        except (ValueError, RecursionError, UnicodeError) as error:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_invalid_payload"
            ) from error
        return await entry.runtime_data.coordinator.async_publish_mqtt(
            call.data["topic"],
            payload,
            qos=call.data["qos"],
            retain=call.data["retain"],
        )

    for service, handler, schema, response in (
        ("debug_info", debug_info, _INFO_SCHEMA, SupportsResponse.ONLY),
        ("debug_capture", debug_capture, _CAPTURE_SCHEMA, SupportsResponse.OPTIONAL),
        ("mqtt_publish", mqtt_publish, _PUBLISH_SCHEMA, SupportsResponse.OPTIONAL),
        ("mqtt_subscription_probe", mqtt_subscription_probe, _PROBE_SCHEMA, SupportsResponse.ONLY),
    ):
        async_register_admin_service(
            hass,
            DOMAIN,
            service,
            handler,
            schema=schema,
            supports_response=response,
        )
    hass.data[_SERVICES_READY] = True
