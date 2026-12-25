"""Model-bound command descriptions and validation for the administrator console."""

from __future__ import annotations

from typing import Any, NoReturn

from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN
from .coordinator import HolabrainCoordinator
from .dishwasher import available_extras, available_programs, build_start_instruction
from .entity import DeviceGateContext
from .helpers import number_max, select_options, supports
from .registry import get_category


def invalid_request() -> NoReturn:
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="debug_request_invalid")


def command_schema(coordinator: HolabrainCoordinator, code: str) -> dict[str, Any]:
    """Describe writable wire values only. Never infer a control from an observed key."""
    category = get_category(coordinator.devices[code].device_type)
    fields: dict[str, Any] = {}
    start: dict[str, Any] = {}
    schema: dict[str, Any] = {"fields": fields, "start": start}
    if category is None:
        return schema

    for switch in category.switches:
        if switch.capability and not supports(coordinator, code, switch.capability):
            continue
        if set(switch.on_command) == set(switch.off_command) == {switch.key}:
            fields[switch.key] = {
                "choices": {
                    "on": switch.on_command[switch.key],
                    "off": switch.off_command[switch.key],
                },
                "alone": switch.translation_key in ("power", "running"),
            }
    for number in category.numbers:
        if number.capability and not supports(coordinator, code, number.capability):
            continue
        fields[number.command_key] = {
            "min": number.native_min,
            "max": number_max(coordinator, code, number),
            "step": number.step,
        }
    for select in category.selects:
        if select.capability and not supports(coordinator, code, select.capability):
            continue
        choices = select_options(coordinator, code, select)
        if choices and not select.extra_command:
            fields[select.command_key] = {"choices": choices}

    if cfg := category.dishwasher:
        modes = available_programs(coordinator, code, cfg)
        if not modes:
            return schema
        start[cfg.mode_key] = {"choices": modes}
        extras = available_extras(coordinator, code, cfg)
        start[cfg.extra_key] = {"choices": {"none": cfg.no_extra_code, **extras}}
        schema["extras_by_program"] = {
            value: {"none": cfg.no_extra_code, **available_extras(coordinator, code, cfg, value)}
            for value in modes.values()
        }
        if supports(coordinator, code, cfg.zone_capability):
            start[cfg.zone_key] = {"choices": dict(cfg.zones)}
        schema["start_fixed"] = {cfg.power_key: cfg.start_value}

    if light := category.light:
        fields[light.power_key] = {
            "choices": {"on": light.power_on, "off": light.power_off},
            "alone": True,
        }
    if native := category.climate or category.water_heater:
        fields[native.power_key] = {"choices": {"on": "1", "off": "0"}, "alone": True}
        fields[native.target_temp_key] = {
            "min": native.min_temp,
            "max": native.max_temp,
            "step": 1,
        }
    if climate := category.climate:
        fields[climate.fan_key] = {"choices": dict(climate.fan_modes)}
    return schema


def _validate(field: dict[str, Any], value: str) -> None:
    if "choices" in field:
        if value not in field["choices"].values():
            invalid_request()
    elif (
        not value.isascii()
        or not value.isdecimal()
        or len(value) > 8
        or str(int(value)) != value
        or not field["min"] <= int(value) <= field["max"]
        or (int(value) - field["min"]) % field["step"]
    ):
        invalid_request()


def build_instruction(
    coordinator: HolabrainCoordinator, code: str, action: str, parameters: dict[str, str]
) -> dict[str, str]:
    """Resolve the current profile and recheck all guards immediately before sending."""
    category = get_category(coordinator.devices[code].device_type)
    state = (coordinator.data or {}).get(code)
    if not category or not state or not state.online or not parameters:
        invalid_request()
    schema = command_schema(coordinator, code)
    fields = schema["start" if action == "start" else "fields"]
    for key, value in parameters.items():
        field = fields.get(key)
        if not field or (field.get("alone") and len(parameters) > 1):
            invalid_request()
        _validate(field, value)

    context = DeviceGateContext(coordinator, code)
    if action == "start":
        cfg = category.dishwasher
        if not cfg or parameters.keys() != fields.keys():
            invalid_request()
        context.check_writable()
        if coordinator.machine_state(code) != "standby":
            invalid_request()
        extras = schema["extras_by_program"][parameters[cfg.mode_key]]
        if parameters[cfg.extra_key] not in extras.values():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="incompatible_extra"
            )
        return build_start_instruction(
            cfg,
            program_code=parameters[cfg.mode_key],
            extra_code=parameters[cfg.extra_key],
            zone_code=parameters.get(cfg.zone_key),
        )

    for spec in (*category.switches, *category.numbers, *category.selects):
        if getattr(spec, "command_key", spec.key) in parameters:
            context.check_writable(spec.gates)
    heater = category.water_heater
    if heater and heater.target_temp_key in parameters and heater.temp_locked_when:
        key, locked = heater.temp_locked_when
        if context.value(key) == locked:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="smart_mode_locked"
            )
    return dict(parameters)
