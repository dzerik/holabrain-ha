"""Base entity shared by every HolaBrain platform."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .aiodollin import CapabilityProfile, Device, DeviceState
from .conditions import KEY_STAGED, KEY_STATE, NO_GATES, Gates, holds_or
from .const import DOMAIN
from .coordinator import HolabrainCoordinator
from .registry import get_category


def _fallback_name(device: Device) -> str:
    """A readable device name for an appliance the account has no name for."""
    category = get_category(device.device_type)
    if category is not None:
        return category.category.replace("_", " ").capitalize()
    return device.model or "HolaBrain appliance"


class DeviceGateContext:
    """Resolve real and virtual fields for both entity and diagnostic writes."""

    def __init__(
        self,
        coordinator: HolabrainCoordinator,
        code: str,
        program_allows: Callable[[str, str | None], bool] | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.code = code
        self._allows = program_allows

    def value(self, key: str) -> str | None:
        if key == KEY_STATE:
            return self.coordinator.machine_state(self.code)
        if key.startswith(KEY_STAGED):
            raw = self.coordinator.draft(self.code).get(key[len(KEY_STAGED) :])
        else:
            state = (self.coordinator.data or {}).get(self.code)
            raw = state.get(key) if state is not None else None
        return None if raw is None else str(raw)

    def program_allows(self, flag: str, exclusion_param: str | None) -> bool:
        return self._allows is None or self._allows(flag, exclusion_param)

    def blocked_reason(self, gates: Gates = NO_GATES) -> str | None:
        """Check the ordered category guard before control-specific blocks."""
        category = get_category(self.coordinator.devices[self.code].device_type)
        guard = category.guard if category is not None else ()
        for block in (*guard, *gates.blocks):
            if block.reason not in gates.exempt and holds_or(block.when, self, default=False):
                return block.reason
        return None

    def check_writable(self, gates: Gates = NO_GATES) -> None:
        """Always recheck in HA, regardless of the last state seen by a card."""
        if reason := self.blocked_reason(gates):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key=reason)


class HolabrainEntity(CoordinatorEntity[HolabrainCoordinator]):
    """Common device_info, availability and value access for all entities."""

    _attr_has_entity_name = True

    #: Set by platforms from the descriptor. Says when this entity's reading carries no
    #: meaning, and which writes the appliance would refuse.
    _gates: Gates = NO_GATES

    def __init__(
        self,
        coordinator: HolabrainCoordinator,
        thing_code: str,
        key: str,
        uid: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._thing_code = thing_code
        self._key = key
        device = coordinator.devices[thing_code]
        # ``uid`` separates entities that read the same status key (e.g. two pre-heat flags).
        self._attr_unique_id = f"{thing_code}_{uid or key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, thing_code)},
            # An appliance added by the vendor app without being named comes back with an
            # empty name; with ``has_entity_name`` that would produce entities called
            # " door" rather than "Dishwasher door".
            name=device.name or _fallback_name(device),
            manufacturer="HolaBrain",
            model=device.model or None,
            sw_version=device.firmware_version or None,
        )

    @property
    def _state(self) -> DeviceState | None:
        return (self.coordinator.data or {}).get(self._thing_code)

    @property
    def _capability(self) -> CapabilityProfile | None:
        return self.coordinator.capability_for(self._thing_code)

    @property
    def available(self) -> bool:
        state = self._state
        return super().available and state is not None and state.online

    def _value(self, key: str | None = None) -> Any:
        state = self._state
        if state is None:
            return None
        return state.get(key or self._key)

    # -- state gates -------------------------------------------------------------------
    @property
    def _gate_context(self) -> DeviceGateContext:
        return DeviceGateContext(self.coordinator, self._thing_code, self._program_allows)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose a stable role after entity renames and the current declarative gate."""
        attrs = {}
        if self.translation_key:
            attrs["holabrain_role"] = self.translation_key
        if (
            self.entity_id
            and self.entity_id.partition(".")[0] in {"switch", "button", "number", "select"}
            and self._thing_code in self.coordinator.devices
            and (reason := self._gate_context.blocked_reason(self._gates))
        ):
            attrs["holabrain_blocked"] = reason
        return attrs

    @property
    def _is_meaningful(self) -> bool:
        """Whether this entity's reading means anything in the appliance's current state.

        A switched-off dishwasher keeps reporting the last cycle's programme and remaining
        time; the vendor's own app refuses to show them. Platforms report ``None`` here so
        Home Assistant says "unknown" rather than presenting a leftover as live.

        Unknown falls open: a push frame carries a subset of the appliance's fields, and a
        frame that happens to omit the state keys must not blank half the device page.
        """
        return holds_or(self._gates.meaningful_when, self._gate_context, default=True)

    def _program_allows(self, flag: str, exclusion_param: str | None) -> bool:
        """Whether the composed programme accepts ``flag``. Composers override this."""
        return True

    def _check_writable(self) -> None:
        """Refuse invalid operations explicitly so automations see the reason."""
        self._gate_context.check_writable(self._gates)

    async def _async_send(self, instruction: dict[str, str]) -> None:
        await self.coordinator.async_send_instruction(self._thing_code, instruction)
