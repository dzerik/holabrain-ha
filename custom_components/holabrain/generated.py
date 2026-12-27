"""Opt-in, model-scoped scalar entities. Never evaluate plugin code in HA."""

from __future__ import annotations

import json
import logging
import math
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import ServiceValidationError

from .entity import HolabrainEntity
from .generic import HIDDEN_LIFETIME_COUNTERS, generic_status_keys
from .registry import get_category, referenced_keys

_LOGGER = logging.getLogger(__name__)
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")
_HIDDEN = re.compile(
    r"token|password|credential|secret|account|serial|ssid|email|deviceId|thingCode|applianceId|"
    r"userName|deviceSN|clientId|userId|apiKey|accessKey|privateKey|macAddress|applianceCode|"
    r"mobilePhone|^imei$|^uuid$|^sn$|^ip$",
    re.I,
)
_CONTROLS = {"switch", "number", "select"}
_ATTRIBUTES = {
    "sensor": "sensors",
    "binary_sensor": "binary_sensors",
    "switch": "switches",
    "select": "selects",
    "number": "numbers",
}


def _key(k: str) -> bool:
    return isinstance(k, str) and bool(_KEY.fullmatch(k)) and not _HIDDEN.search(k.replace("_", ""))


def _text(s: Any) -> bool:
    return isinstance(s, str) and 0 < len(s) <= 128 and s.isprintable()


def _numbers(spec: dict) -> dict[Decimal, str]:
    lo, hi, step = (spec["range"][k] for k in ("min", "max", "step"))
    if not all(
        type(v) in (float, int) and math.isfinite(v) and abs(v) <= 1e12 for v in (lo, hi, step)
    ):
        raise ValueError("Invalid range")
    low, high, delta = map(lambda n: Decimal(str(n)), (lo, hi, step))
    if (
        not low < high
        or delta < Decimal("1e-10")
        or (high - low) / delta > 255
        or (high - low) % delta
    ):
        raise ValueError("Invalid step")
    codes = [low + delta * i for i in range(int((high - low) / delta) + 1)]
    return {v: format(v, "f") for v in codes}


def _validate(key: str, spec: dict, protocol: int | None) -> None:
    platform = spec["platform"]
    if not _key(key) or platform not in _ATTRIBUTES or not _text(spec["name"]):
        raise ValueError("Invalid entity")
    if not all(_key(k) and _text(v) for k, v in spec["when"].items()):
        raise ValueError("Invalid guard")
    if spec.get("unit") is not None and not _text(spec["unit"]):
        raise ValueError("Invalid unit")
    # Plugin display hints are deliberately separate from a control's allowed domain.
    if "labels" in spec:
        labels = spec["labels"]
        if (
            platform != "sensor"
            or spec.get("unit")
            or spec.get("options")
            or not isinstance(labels, dict)
            or not 1 <= len(labels) <= 256
            or not all(_text(k) and _text(v) for k, v in labels.items())
            or len(set(labels.values())) != len(labels)
        ):
            raise ValueError("Invalid sensor labels")
    options = spec.get("options", {})
    if not isinstance(options, dict) or not all(_text(k) and _text(v) for k, v in options.items()):
        raise ValueError("Invalid options")
    if len(set(options.values())) != len(options):
        raise ValueError("Ambiguous option")
    if platform in {"binary_sensor", "switch"}:
        domain = {spec["on"], spec["off"]}
        if len(domain) != 2 or not all(_text(v) for v in domain):
            raise ValueError("Invalid switch codes")
    elif platform == "number":
        domain = set(_numbers(spec).values())
    else:
        domain = set(options)
    if platform in _CONTROLS and (
        protocol is None or not domain or sorted(domain) != spec.get("verified_codes")
    ):
        raise ValueError("Incomplete write evidence")


def _identity(device) -> tuple:
    subtype = next(
        (
            str(device.metadata[k])
            for k in ("deviceSubType", "subType", "subtype")
            if device.metadata.get(k) is not None
        ),
        None,
    )
    return (device.device_type, device.model, subtype, device.thing_protocol)


def profile_scope(device) -> dict[str, Any]:
    """Public model metadata for Lovelace, without an account or appliance ID."""
    kind, model, subtype, protocol = _identity(device)
    return {"type": kind, "model": model, "subtype": subtype, "protocol": protocol}


def _parse(raw: dict) -> tuple[tuple, dict]:
    device = raw["device"]
    kind, model, subtype, protocol = (device[k] for k in ("type", "model", "subtype", "protocol"))
    if (
        type(raw["schema"]) is not int
        or raw["schema"] != 1
        or not re.fullmatch("0x[0-9A-F]{2}", kind)
        or not re.fullmatch("[a-zA-Z0-9]{8}", model)
        or (subtype is not None and not re.fullmatch("[a-zA-Z0-9_-]{1,24}", subtype))
        or (protocol is not None and (type(protocol) is not int or protocol < 0))
    ):
        raise ValueError("Invalid identity")
    entities = raw["entities"]
    if not isinstance(entities, dict) or not isinstance(raw["pending"], list):
        raise ValueError("Invalid entity map")
    for key in raw["pending"]:
        if _key(key):
            entities.setdefault(key, {"platform": "sensor", "name": key, "when": {}})
    if len(entities) > 256:
        raise ValueError("Too many entities")
    for key, spec in entities.items():
        _validate(key, spec, protocol)
    return (kind, model, subtype, protocol), entities


class GeneratedProfiles:
    """One cache per config entry. Keys become eligible after a real status arrives."""

    def __init__(self) -> None:
        self.profiles: dict[tuple, dict | None] = {}
        self.lab = None
        self.seen: set[tuple[str, str]] = set()

    @classmethod
    def load(cls, folder: str) -> GeneratedProfiles:
        result = cls()
        root = Path(folder)
        if not root.is_dir() or root.is_symlink():
            return result
        for path in sorted(root.glob("*.json")):
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
                    continue
                identity, entries = _parse(json.loads(path.read_text(encoding="utf-8")))
                if identity in result.profiles:
                    result.profiles[identity] = None
                    _LOGGER.warning("Conflicting HolaBrain profiles, ignoring duplicate scope")
                else:
                    result.profiles[identity] = entries
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                ArithmeticError,
                RecursionError,
            ):
                _LOGGER.warning("Ignoring invalid HolaBrain profile %s", path.name)
        return result

    def build(self, coordinator, attribute: str) -> list:
        result = []
        if not self.profiles and not self.lab:
            return result
        for code, device in coordinator.devices.items():
            ident = _identity(device)
            entries = self.profiles.get(ident, self.profiles.get((*ident[:3], None), {}))
            state = (coordinator.data or {}).get(code)
            if self.lab and attribute == "sensors" and entries is not None:
                entries = self.lab.entries(device, state, entries)
            if not entries or not state:
                continue
            category = get_category(device.device_type)
            mapped = referenced_keys(category) | HIDDEN_LIFETIME_COUNTERS if category else set()
            for key, spec in entries.items():
                if (
                    _ATTRIBUTES[spec["platform"]] != attribute
                    or key in mapped
                    or (code, key) in self.seen
                    or not generic_status_keys([key])
                    or type(state.get(key)) not in (str, int, float, bool)
                ):
                    continue
                result.append(_TYPES[spec["platform"]](coordinator, code, key, spec))
                self.seen.add((code, key))
        return result


class _Generated(HolabrainEntity):
    def __init__(self, coordinator, code: str, key: str, spec: dict) -> None:
        super().__init__(coordinator, code, key, uid="generated_" + key)
        self.spec = spec
        self.identity = _identity(coordinator.devices[code])
        self._attr_name = spec["name"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        device = self.coordinator.devices.get(self._thing_code)
        if not device or _identity(device) != self.identity:
            return {}
        return {
            **super().extra_state_attributes,
            "holabrain_profile": profile_scope(device),
            "holabrain_field": self._key,
        }

    @property
    def available(self) -> bool:
        device = self.coordinator.devices.get(self._thing_code)
        return bool(
            device
            and _identity(device) == self.identity
            and super().available
            and type(self._value()) in (str, bool, int, float)
            and self._recognized()
            and all(
                self._value(k) is not None and str(self._value(k)) == v
                for k, v in self.spec["when"].items()
            )
        )

    def _recognized(self) -> bool:
        if self.spec["platform"] == "number":
            return self.native_value is not None
        if self.spec["platform"] in _CONTROLS:
            return str(self._value()) in self.spec["verified_codes"]
        return True

    async def _send_code(self, value: str) -> None:
        self._check_writable()
        if not self.available or value not in self.spec["verified_codes"]:
            raise ServiceValidationError("Unverified or unavailable profile command")
        await self._async_send({self._key: value})


class HolabrainProfileSensor(_Generated, SensorEntity):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self._attr_native_unit_of_measurement = self.spec.get("unit")

    @property
    def native_value(self):
        value = self._value()
        if self.spec.get("managed"):
            from .profile_lab import scalar

            if not scalar(value):
                return None
        if type(value) not in (str, bool, float, int) or len(str(value)) > 255:
            return None
        if self.spec.get("labels"):
            return self.spec["labels"].get(str(value), value)
        if self.spec.get("options"):
            return self.spec["options"].get(str(value))
        if self._attr_native_unit_of_measurement:
            try:
                num = float(value)
                return num if math.isfinite(num) else None
            except ValueError:
                return None
        return value


class _Flag(_Generated):
    @property
    def is_on(self) -> bool | None:
        return {self.spec["on"]: True, self.spec["off"]: False}.get(str(self._value()))


class HolabrainProfileBinarySensor(_Flag, BinarySensorEntity):
    pass


class HolabrainProfileSwitch(_Flag, SwitchEntity):
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send_code(self.spec["on"])

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send_code(self.spec["off"])


class HolabrainProfileSelect(_Generated, SelectEntity):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self._attr_options = list(self.spec["options"].values())

    @property
    def current_option(self) -> str | None:
        return self.spec["options"].get(str(self._value()))

    async def async_select_option(self, option: str) -> None:
        codes = {v: k for k, v in self.spec["options"].items()}
        if option not in codes:
            raise ServiceValidationError("Invalid option")
        await self._send_code(codes[option])


class HolabrainProfileNumber(_Generated, NumberEntity):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.codes = _numbers(self.spec)
        self._attr_native_unit_of_measurement = self.spec.get("unit")
        self._attr_native_min_value = self.spec["range"]["min"]
        self._attr_native_max_value = self.spec["range"]["max"]
        self._attr_native_step = self.spec["range"]["step"]

    @property
    def native_value(self) -> float | None:
        try:
            value = Decimal(str(self._value()))
            return float(value) if value.is_finite() and value in self.codes else None
        except ArithmeticError:
            return None

    async def async_set_native_value(self, value: float) -> None:
        if not math.isfinite(value) or Decimal(str(value)) not in self.codes:
            raise ServiceValidationError("Invalid numeric step")
        await self._send_code(self.codes[Decimal(str(value))])


_TYPES = {
    "sensor": HolabrainProfileSensor,
    "binary_sensor": HolabrainProfileBinarySensor,
    "switch": HolabrainProfileSwitch,
    "select": HolabrainProfileSelect,
    "number": HolabrainProfileNumber,
}
