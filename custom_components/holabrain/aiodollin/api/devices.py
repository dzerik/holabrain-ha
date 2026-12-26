"""Device listing, status and control."""

from __future__ import annotations

import json
import logging
from typing import Any

from ..auth.manager import AuthManager
from ..const import (
    EP_APPLIANCE_QUERY,
    EP_APPLIANCE_QUERY_ALT,
    EP_DEVICE_COMMAND,
    EP_DEVICE_COMMAND_ALT,
    EP_DISHWASHER_APPOINTMENT,
    EP_DISHWASHER_INDEX,
    EP_DISHWASHER_STRAINER,
    EP_FIRMWARE_LATEST,
    EP_HOME_INDEX,
    EP_OTA_STATUS,
    THING_PROTOCOL_DIRECT,
)
from ..dishwasher import validate_appointment
from ..dto.device import Device
from ..dto.state import DeviceState
from ..exceptions import ApiError, RateLimitError
from ..redact import pseudonym

_LOGGER = logging.getLogger(__name__)


class DeviceApi:
    """List devices, read status, and send control instructions.

    Appliances speak one of two command dialects, announced per device as ``thingProtocol``.
    Protocol 1 ("direct") is signed and sent through the ToB scheme; every other protocol
    uses a different pair of paths signed with the OEM scheme instead — this is not just a
    different URL, the signature and headers differ too, confirmed against the vendor's own
    per-model plugin bundle. The protocol of every listed device is remembered here so
    callers can keep passing a plain thing code.
    """

    def __init__(self, auth: AuthManager) -> None:
        self._auth = auth
        self._protocols: dict[str, int] = {}

    async def async_list(self) -> list[Device]:
        """Return every appliance bound to the account."""
        data = await self._auth.oem(EP_HOME_INDEX)
        items = data.get("data")
        if not isinstance(items, list):
            return []
        devices = [Device.from_dict(item) for item in items if isinstance(item, dict)]
        self._protocols = {d.thing_code: d.thing_protocol for d in devices}
        return devices

    def _dialect(self, thing_code: str) -> bool:
        """Return whether this device speaks the direct dialect, and record the choice.

        Which dialect a device gets is decided from a field the account listing reported,
        so when the answer is wrong nothing in the failure names it: the request simply goes
        to the wrong endpoint under the wrong signature. Logging the decision turns "the
        cloud could not be reached" into a one-step diagnosis.
        """
        direct = self._is_direct(thing_code)
        _LOGGER.debug(
            "%s speaks the %s dialect (thingProtocol %s), signing with %s",
            pseudonym(thing_code),
            "direct" if direct else "alternate",
            self._protocols.get(thing_code, "unreported"),
            "ToB" if direct else "OEM",
        )
        return direct

    def _is_direct(self, thing_code: str) -> bool:
        # Unknown devices fall back to the direct dialect: it is the one verified against
        # hardware, and an unlisted device is the exception rather than the rule.
        return self._protocols.get(thing_code, THING_PROTOCOL_DIRECT) == THING_PROTOCOL_DIRECT

    async def async_get_state(self, thing_code: str) -> DeviceState:
        """Read the full current status of one device."""
        if self._dialect(thing_code):
            path = EP_APPLIANCE_QUERY.format(thing_code=thing_code)
            data = await self._auth.tob(path, {"query": "1"})
        else:
            path = EP_APPLIANCE_QUERY_ALT.format(thing_code=thing_code)
            data = await self._auth.oem(path, {"query": "1"})
        body = data.get("data")
        if not isinstance(body, dict):
            raise ApiError(f"query for {pseudonym(thing_code)} returned no status body")
        return DeviceState.from_query(thing_code, body)

    async def async_get_wash_config(self, device: Device) -> dict[str, Any]:
        """Read the E1 plugin's programme tables for one bound dishwasher."""
        if device.device_type != "0xE1":
            raise ApiError("Only dishwashers have E1 programme tables")
        response = await self._auth.tob(EP_DISHWASHER_INDEX, {"applianceCode": device.thing_code})
        data = response.get("data")
        config = data.get("sn8Config") if isinstance(data, dict) else None
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except (ValueError, RecursionError) as err:
                raise ApiError("Invalid dishwasher programme configuration") from err
        if not isinstance(config, dict):
            raise ApiError("No dishwasher programme configuration")
        keys = (
            "openType",
            "autoOpenDoor",
            "autoOpenDoorClose",
            "autoOpenDoorStage",
            "autoOpenDoorCloseStage",
            "openNotSupportAddFunc",
            "closeNotSupportAddFunc",
            "moduleParams",
        )
        return {key: config[key] for key in keys if key in config}

    async def async_get_strainer(self, thing_code: str) -> dict[str, int]:
        """Read the E1 plugin's filter card. A missing field is never a reset."""
        response = await self._auth.tob(EP_DISHWASHER_STRAINER, {"applianceCode": thing_code})
        data = response.get("data") if isinstance(response, dict) else None
        result: dict[str, int] = {}
        if isinstance(data, dict):
            for field, key, upper in (
                ("level", "filter_level", 2),
                ("unused", "filter_unused", 100),
                ("washTime", "wash_minutes", 2**31 - 1),
            ):
                value = str(data.get(field))
                if (len(value) <= 10 and value.isascii() and value.isdigit()
                        and int(value) <= upper):
                    result[key] = int(value)
        if not result:
            raise ApiError("No dishwasher filter readings")
        return result

    async def async_schedule_dishwasher(
        self, thing_code: str, instruction: dict[str, str | int]
    ) -> None:
        """Submit an E1 appointment, without the regular command envelope."""
        validate_appointment(instruction)
        await self._auth.tob(
            EP_DISHWASHER_APPOINTMENT, {"applianceCode": thing_code, **instruction}
        )

    async def async_get_ota_info(self, device: Device, *, language: str = "en") -> dict[str, Any]:
        """Read OTA eligibility and release notes. Never fetch an image or start an update."""
        info: dict[str, Any] = {"current": device.firmware_version, "available": None}
        try:
            status = await self._auth.tob(
                EP_OTA_STATUS,
                {"applianceCode": device.thing_code, "thingProtocol": device.thing_protocol},
            )
        except RateLimitError:
            raise
        except ApiError as err:
            info["status_error"] = err.code or "unavailable"
        else:
            body = status.get("data")
            flag = body.get("needUpgrade") if isinstance(body, dict) else None
            if flag in (True, 1, "1", "true"):
                info["available"] = True
            elif flag in (False, 0, "0", "false"):
                info["available"] = False

        if not device.model or not device.firmware_version:
            return info
        try:
            release = await self._auth.oem(
                EP_FIRMWARE_LATEST,
                {
                    "version": device.firmware_version,
                    "type": device.device_type,
                    "model": device.model,
                    "language": language,
                    "thingCode": device.thing_code,
                },
            )
        except RateLimitError:
            raise
        except ApiError as err:
            info["release_error"] = err.code or "unavailable"
            return info

        data = release.get("data")
        if isinstance(data, dict):
            for source, target in (
                ("version", "latest"),
                ("body", "description"),
                ("firmwareType", "component"),
            ):
                value = data.get(source)
                if isinstance(value, (str, int)) and value != "":
                    info[target] = str(value)[:4096]
        return info

    async def async_send_instruction(
        self, thing_code: str, instruction: dict[str, Any]
    ) -> None:
        """Send a control instruction. Raises on a non-success cloud code."""
        if self._dialect(thing_code):
            path = EP_DEVICE_COMMAND.format(thing_code=thing_code)
            await self._auth.tob(path, {"instruction": instruction})
        else:
            path = EP_DEVICE_COMMAND_ALT.format(thing_code=thing_code)
            await self._auth.oem(path, {"instruction": instruction})
