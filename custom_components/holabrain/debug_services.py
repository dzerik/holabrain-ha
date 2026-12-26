"""Administrator-only diagnostics and explicit, validated device requests."""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .aiodollin.exceptions import DollinError
from .const import DOMAIN
from .debug import get_debug_manager
from .debug_commands import build_instruction, command_schema, invalid_request
from .redaction import redact_debug_value
from .registry import get_category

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
        vol.Optional("include_catalog", default=False): bool,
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
_REQUEST_SCHEMA = vol.Schema(
    {
        vol.Required("config_entry_id"): str,
        vol.Required("device_id"): str,
        vol.Required("action"): vol.In(("schema", "query", "wash_config", "ota", "set", "start")),
        vol.Optional("parameters", default=dict): vol.All({str: str}, vol.Length(max=16)),
        vol.Optional("confirm", default=False): bool,
    }
)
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


def _catalog(entry: ConfigEntry) -> list[dict[str, Any]]:
    """Describe types from this account's cache without probing any models."""
    coordinator = entry.runtime_data.coordinator
    bound = Counter(device.device_type.upper() for device in coordinator.devices.values())
    names: dict[str, str] = {}
    models: dict[str, set[str]] = {}
    for raw, item in coordinator.catalog.types.items():
        if not _DEVICE_TYPE.fullmatch(raw.strip()):
            continue
        code = _device_type(raw)
        if item.name and code not in names:
            names[code] = str(redact_debug_value(item.name[:256]))
        models.setdefault(code, set()).update(
            model.strip().upper() for model in item.models
            if model.isascii() and _MODEL.fullmatch(model.strip().upper())
        )
    rows = []
    for code in sorted(models):
        spec = get_category(code)
        rows.append({
            "device_type": code,
            "name": names.get(code, ""),
            "category": spec.category if spec else None,
            "supported": spec is not None,
            "bound_count": bound[code.upper()],
            "models": sorted(models[code]),
        })
    return rows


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
        options = dict(call.data)
        entry_id = options.pop("config_entry_id", None)
        include_catalog = options.pop("include_catalog")
        entry = _loaded_entry(hass, entry_id) if entry_id is not None else None
        if include_catalog and entry is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_entry_not_found"
            )
        result = get_debug_manager(hass).info(entry_id, **options)
        if include_catalog and entry and not options["export"]:
            result["catalog"] = _catalog(entry)
        return result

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

    async def debug_request(call: ServiceCall) -> ServiceResponse:
        entry = _loaded_entry(hass, call.data["config_entry_id"])
        coordinator = entry.runtime_data.coordinator
        device = dr.async_get(hass).async_get(call.data["device_id"])
        if device is None or entry.entry_id not in device.config_entries:
            invalid_request()
        codes = [
            code
            for domain, code in device.identifiers
            if domain == DOMAIN and code in coordinator.devices
        ]
        if len(codes) != 1:
            invalid_request()
        code = codes[0]
        action, params = call.data["action"], call.data["parameters"]
        if action not in ("set", "start") and params:
            invalid_request()
        if action == "schema":
            return command_schema(coordinator, code)
        try:
            if action == "ota":
                info = await coordinator.client.devices.async_get_ota_info(
                    coordinator.devices[code], language=hass.config.language
                )
                return {"response": redact_debug_value(info)}
            if action == "wash_config":
                appliance = coordinator.devices[code]
                if appliance.device_type != "0xE1":
                    invalid_request()
                config = await coordinator.async_read_wash_config(appliance)
                cached = (coordinator.data or {}).get(code)
                profile = coordinator.capability_for(code)
                keys = (
                    "modeEU",
                    "addFuncEU",
                    "autoDoorOpen",
                    "washingState",
                    "realTemp",
                    "diyWash",
                    "washTemp",
                    "rinseTemp",
                    "strength",
                    "waterLevel",
                    "remainTimeH",
                    "remainTimeL",
                    "power",
                )
                return {
                    "response": redact_debug_value(
                        {
                            "sn8Config": config,
                            "cloudMode": profile.option_values("cloudMode") if profile else [],
                            "observed": {
                                k: cached.get(k)
                                for k in keys
                                if cached is not None and cached.get(k) is not None
                            },
                        }
                    )
                }
            if action == "query":
                state = await coordinator.client.devices.async_get_state(code)
                return {"response": redact_debug_value(dict(state.attributes))}
            if not call.data["confirm"]:
                invalid_request()
            instruction = build_instruction(coordinator, code, action, params)
            await coordinator.async_send_instruction(code, instruction)
        except DollinError as error:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_request_failed"
            ) from error
        return {"accepted": True, "instruction": instruction}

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
        ("debug_request", debug_request, _REQUEST_SCHEMA, SupportsResponse.ONLY),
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
