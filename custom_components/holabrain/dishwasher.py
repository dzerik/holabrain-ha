"""Dishwasher cycle composer.

Starting a wash is not a single toggle: the appliance accepts the programme, the extra
option, the wash zone and the run state as **one** instruction. Sending them separately does
nothing useful — an intermediate command either has no effect or is refused.

So the controls stage their values locally (in the coordinator's per-device draft) and the
*start* button submits them together, the same way the oven composes a cook. Everything the
model does not advertise is simply absent: a machine without an upper/lower option has no
zone control, and only the extras it supports appear in the list.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.button import ButtonEntity
from homeassistant.components.select import SelectEntity
from homeassistant.const import Platform
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .aiodollin.dishwasher import (
    appointment_time,
    compatible_extra,
    cycle_estimates,
    cycle_previews,
    programmes,
)
from .const import DOMAIN
from .coordinator import HolabrainCoordinator
from .entity import HolabrainEntity
from .estimates import with_costs
from .helpers import iter_configs, supports
from .registry import DishwasherConfig

# The appliance refuses a start while the door is open, and the status reports it.
DOOR_KEY = "doorstatus"
DOOR_OPEN = "0"


def build_start_instruction(
    cfg: DishwasherConfig,
    *,
    program_code: str,
    extra_code: str,
    zone_code: str | None,
) -> dict[str, str]:
    """Assemble the one instruction that starts a wash.

    ``zone_code`` is ``None`` on models without the upper/lower option; the key is then left
    out entirely rather than sent with a default, because an unsupported key is rejected.
    """
    instruction = {
        cfg.mode_key: program_code,
        cfg.extra_key: extra_code,
        cfg.power_key: cfg.start_value,
    }
    if zone_code is not None:
        instruction[cfg.zone_key] = zone_code
    return instruction


def available_programs(
    coordinator: HolabrainCoordinator, thing_code: str, cfg: DishwasherConfig
) -> dict[str, str]:
    """Limit the category table to the programme names and codes from this profile."""
    return programmes(coordinator.capability_for(thing_code), cfg.programs)


def build_dishwasher_entities(
    coordinator: HolabrainCoordinator, platform: Platform, seen: set[str] | None = None
) -> list[Entity]:
    """Build the cycle-composer entities of one platform for every dishwasher."""
    entities: list[Entity] = []
    for thing_code, cfg in iter_configs(coordinator, "dishwasher"):
        if seen is not None and thing_code in seen:
            continue
        if platform is Platform.SELECT:
            entities.append(HolabrainDishwasherProgram(coordinator, thing_code, cfg))
            if available_extras(coordinator, thing_code, cfg):
                entities.append(HolabrainDishwasherExtra(coordinator, thing_code, cfg))
            if supports(coordinator, thing_code, cfg.zone_capability):
                entities.append(HolabrainDishwasherZone(coordinator, thing_code, cfg))
        elif platform is Platform.BUTTON:
            entities.append(HolabrainDishwasherStart(coordinator, thing_code, cfg))
    return entities


def available_extras(
    coordinator: HolabrainCoordinator,
    thing_code: str,
    cfg: DishwasherConfig,
    program_code: str | None = None,
) -> dict[str, str]:
    """Filter advertised extras by the selected programme when one is known."""
    programme = None
    if program_code is not None:
        modes = available_programs(coordinator, thing_code, cfg)
        programme = next((name for name, value in modes.items() if value == program_code), None)
    model = coordinator.devices[thing_code].model
    return {
        label: code
        for label, (code, capability) in cfg.extras.items()
        if supports(coordinator, thing_code, capability)
        and compatible_extra(model, programme, label)
    }


class _DishwasherEntity(HolabrainEntity):
    """Shared access to the staged cycle."""

    def __init__(
        self,
        coordinator: HolabrainCoordinator,
        thing_code: str,
        cfg: DishwasherConfig,
        key: str,
        uid: str,
    ) -> None:
        super().__init__(coordinator, thing_code, key, uid=uid)
        self._cfg = cfg

    @property
    def _staged(self) -> dict[str, str]:
        return self.coordinator.draft(self._thing_code)

    def _staged_or_reported(self, key: str) -> str | None:
        raw = self._staged.get(key, self._value(key))
        return None if raw is None else str(raw)

    def _stage(self, values: dict[str, str]) -> None:
        self.coordinator.async_stage(self._thing_code, values)

    def _programs(self) -> dict[str, str]:
        return available_programs(self.coordinator, self._thing_code, self._cfg)

    def _extras(self, program_code: str | None) -> dict[str, str]:
        return {
            "none": self._cfg.no_extra_code,
            **available_extras(self.coordinator, self._thing_code, self._cfg, program_code),
        }

    def _cycle_instruction(self) -> dict[str, str]:
        program_code = self._staged_or_reported(self._cfg.mode_key)
        if program_code not in self._programs().values():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_program"
            )
        if str(self._value(DOOR_KEY)) == DOOR_OPEN:
            # The appliance refuses to start with the door open; saying so is far better
            # than a generic cloud error a few seconds later.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="door_open"
            )

        extra = self._staged_or_reported(self._cfg.extra_key) or self._cfg.no_extra_code
        if extra not in self._extras(program_code).values():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="incompatible_extra"
            )

        zone_code = None
        if supports(self.coordinator, self._thing_code, self._cfg.zone_capability):
            zone_code = self._staged_or_reported(self._cfg.zone_key) or self._cfg.default_zone

        return build_start_instruction(
            self._cfg,
            program_code=program_code,
            extra_code=extra,
            zone_code=zone_code,
        )


class HolabrainDishwasherProgram(_DishwasherEntity, SelectEntity):
    """The wash programme to run."""

    _attr_translation_key = "program_select"
    _unrecorded_attributes = frozenset({
        "cycle_previews", "reported_cycle_stages", "delay_remaining", "cycle_estimates",
    })

    def __init__(self, coordinator, thing_code: str, cfg: DishwasherConfig) -> None:
        super().__init__(coordinator, thing_code, cfg, cfg.mode_key, "program_select")

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Only publish estimates for choices the appliance already advertises."""
        attributes: dict[str, object] = super().extra_state_attributes
        if self._supports_delay:
            attributes["delay_supported"] = True
            active = self.coordinator.machine_state(self._thing_code) == "delay"
            attributes["delay_active"] = active
            remaining = str(self._value("orderCountDown"))
            if active and remaining.isascii() and remaining.isdigit() and len(remaining) <= 4:
                minutes = int(remaining)
                if minutes <= 1440:
                    attributes["delay_remaining"] = minutes
        config = self.coordinator.wash_configs.get(self._thing_code, {})
        door = self._staged_or_reported("autoDoorOpen")
        table = cycle_previews(config, door)
        programs = self._programs()
        zone = self._staged_or_reported(self._cfg.zone_key) or self._cfg.default_zone
        resources = {}
        if zone == self._cfg.default_zone or not supports(
            self.coordinator, self._thing_code, self._cfg.zone_capability
        ):
            model = self.coordinator.devices[self._thing_code].model
            resources = cycle_estimates(config, door, model, programs)
        estimates = {}
        previews = {}
        live = self.coordinator.machine_state(self._thing_code) in ("running", "pause")
        mode = str(self._value(self._cfg.mode_key))
        extra = str(self._value(self._cfg.extra_key))
        for name, code in programs.items():
            choices = self._extras(code)
            for label, estimate in resources.get(name, {}).items():
                if label in choices:
                    estimates.setdefault(name, {})[label] = with_costs(
                        estimate, self.coordinator.config_entry.options, self.hass.config.currency
                    )
            if name in table:
                rows = {k: v for k, v in table[name].items() if k in choices}
                if rows:
                    previews[name] = rows
                # Staging a different next wash must not change the live progress bar.
                if live and mode == code:
                    for label, row in rows.items():
                        if choices[label] == extra and "stages" in row:
                            attributes["reported_cycle_stages"] = row["stages"]
        if previews:
            attributes["cycle_previews"] = previews
        if estimates:
            attributes["cycle_estimates"] = estimates
        return attributes

    @property
    def options(self) -> list[str]:
        return list(self._programs())

    @property
    def current_option(self) -> str | None:
        code = self._staged_or_reported(self._cfg.mode_key)
        if code is None:
            return None
        for label, value in self._programs().items():
            if value == code:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        code = self._programs().get(option)
        if code is not None:
            values = {self._cfg.mode_key: code}
            extra = self._staged_or_reported(self._cfg.extra_key)
            if extra and extra not in self._extras(code).values():
                values[self._cfg.extra_key] = self._cfg.no_extra_code
            self._stage(values)

    @property
    def _supports_delay(self) -> bool:
        # A stale timer or a similarly named status field cannot grant write access.
        return self._capability is not None and "delay" in self._capability.features

    def _check_schedule(self, *, cancel: bool) -> None:
        if not self._supports_delay:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="delay_unsupported"
            )
        self._check_writable()
        if str(self._value("remoteControl")) == "0":
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="write_blocked"
            )
        if self.coordinator.machine_state(self._thing_code) != ("delay" if cancel else "standby"):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="delay_inactive" if cancel else "delay_not_standby",
            )

    def _selected_preview(self, cycle: dict[str, str]) -> dict[str, object]:
        config = self.coordinator.wash_configs.get(self._thing_code)
        if not config:
            return {}
        program = cycle[self._cfg.mode_key]
        extra = cycle[self._cfg.extra_key]
        choice = next(name for name, code in self._extras(program).items() if code == extra)
        table = cycle_previews(config, str(self._value("autoDoorOpen")))
        return table.get(self.current_option, {}).get(choice, {})

    async def async_schedule(
        self, *, delay_hours: int | None, finish_by: datetime | None
    ) -> None:
        """Submit the staged cycle to the appliance's own timer."""
        self._check_schedule(cancel=False)
        cycle = self._cycle_instruction()
        if cycle.get(self._cfg.zone_key, self._cfg.default_zone) not in self._cfg.zones.values():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="write_blocked"
            )
        row = self._selected_preview(cycle)
        minutes = row.get("minutes")
        if finish_by is not None and not isinstance(minutes, int):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="delay_no_duration"
            )
        try:
            when = appointment_time(
                dt_util.now(), delay_hours=delay_hours, finish_by=finish_by,
                cycle_minutes=minutes if isinstance(minutes, int) else None,
            )
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="delay_invalid"
            ) from err
        door = str(self._value("autoDoorOpen"))
        if (
            row and row.get("auto_open") is not False and door in ("1", "2")
            and supports(self.coordinator, self._thing_code, "auto_open")
        ):
            when["autoDoorOpen"] = int(door)
        await self.coordinator.async_schedule_dishwasher(self._thing_code, cycle | when)
        self.coordinator.async_clear_draft(self._thing_code)
        await self.coordinator.async_request_refresh()

    async def async_cancel_schedule(self) -> None:
        """Cancel the pending timer. Power 3 with orderTime 0 starts immediately."""
        self._check_schedule(cancel=True)
        await self._async_send({"power": "4", "orderTime": "0"})
        await self.coordinator.async_request_refresh()


class HolabrainDishwasherExtra(_DishwasherEntity, SelectEntity):
    """The extra option to run the programme with.

    The appliance takes one value here rather than a set of flags, so this is a choice, not
    a group of switches. ``none`` is always available — it is how you clear the option.
    """

    _attr_translation_key = "extra_option"

    def __init__(self, coordinator, thing_code: str, cfg: DishwasherConfig) -> None:
        super().__init__(coordinator, thing_code, cfg, cfg.extra_key, "extra_option")

    def _choices(self) -> dict[str, str]:
        return self._extras(self._staged_or_reported(self._cfg.mode_key))

    @property
    def options(self) -> list[str]:
        return list(self._choices())

    @property
    def current_option(self) -> str | None:
        code = self._staged_or_reported(self._cfg.extra_key)
        if code is None:
            return None
        for label, value in self._choices().items():
            if value == code:
                return label
        # A code the model never advertised is reported as nothing rather than as a lie.
        return None

    async def async_select_option(self, option: str) -> None:
        code = self._choices().get(option)
        if code is not None:
            self._stage({self._cfg.extra_key: code})


class HolabrainDishwasherZone(_DishwasherEntity, SelectEntity):
    """Which basket to wash — only on models with the alternating-wash option."""

    _attr_translation_key = "wash_zone"

    def __init__(self, coordinator, thing_code: str, cfg: DishwasherConfig) -> None:
        super().__init__(coordinator, thing_code, cfg, cfg.zone_key, "wash_zone")
        self._attr_options = list(cfg.zones)

    @property
    def current_option(self) -> str | None:
        code = self._staged_or_reported(self._cfg.zone_key)
        if code is None:
            return None
        for label, value in self._cfg.zones.items():
            if value == code:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        code = self._cfg.zones.get(option)
        if code is not None:
            self._stage({self._cfg.zone_key: code})


class HolabrainDishwasherStart(_DishwasherEntity, ButtonEntity):
    """Submit the composed cycle as the one instruction that starts a wash."""

    _attr_translation_key = "start_cycle"

    def __init__(self, coordinator, thing_code: str, cfg: DishwasherConfig) -> None:
        super().__init__(coordinator, thing_code, cfg, cfg.mode_key, "start_cycle")

    async def async_press(self) -> None:
        await self._async_send(self._cycle_instruction())
        # The appliance owns the cycle now: drop the draft and read the result back.
        self.coordinator.async_clear_draft(self._thing_code)
        await self.coordinator.async_request_refresh()
