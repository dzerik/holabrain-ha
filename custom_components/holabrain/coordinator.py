"""Coordinator: one poll/push data pump shared by every platform.

Status arrives two ways:

* **push** — an AWS IoT MQTT subscription per device delivers JSON frames the moment state
  changes (near-instant, low traffic); and
* **poll** — a periodic ``appliance/query`` snapshot as a fallback and to pick up anything
  push missed.

Capability profiles
-------------------
Entity generation is capability-gated, so every device needs a resolved profile before the
platforms are forwarded. Profiles come from the ``aiodollin`` resolver chain (which merges
the cloud capability dictionary, the packed descriptor, per-model tables and status-field
presence) and are cached in HA storage — not in the config entry, which holds credentials
only. The cache is kept fresh three ways:

* **TTL** — a profile older than :data:`CAPABILITY_TTL` is re-resolved, checked periodically;
* **on demand** — :meth:`HolabrainCoordinator.async_refresh_capabilities`, exposed as the
  ``holabrain.refresh_capabilities`` service;
* **lazily** — every status snapshot feeds the keys a device actually reported back into its
  profile, which is how presence-gated entities appear.

When a refresh changes what a device advertises, the config entry is reloaded so the entity
set is rebuilt.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timedelta
from ssl import SSLContext
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .activity import Activity, activity_store
from .aiodollin import (
    AuthError,
    CapabilityProfile,
    Certificate,
    Device,
    DeviceState,
    DollinClient,
    DollinError,
    RateLimitError,
    SessionTakeoverError,
    TokenExpiredError,
)
from .aiodollin.api.catalog import DeviceCatalog
from .aiodollin.api.statistics import PERIOD_MONTH, PERIOD_YEAR, ConsumptionReport
from .aiodollin.const import MQTT_CHANNELS
from .aiodollin.dto.state import parse_online, push_fields
from .aiodollin.exceptions import MqttPublishError
from .aiodollin.trace import TraceEvent
from .aiodollin.transport.mqtt import MqttClient, MqttFrame
from .aiodollin.transport.sse import SseUpdate
from .aiodollin.transport.ssl import build_client_ssl_context
from .command_tracking import CommandTracker
from .conditions import resolve_state
from .const import (
    CONF_MODE,
    DEFAULT_MODE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MODE_COOPERATIVE,
    MODE_EXCLUSIVE,
)
from .freshness import FrameReceipt, Freshness, OnlineSource, PushChannel, StateSource
from .push import GapFrame, PushCertificate
from .registry import CATEGORIES, METERED_CATEGORIES, get_category
from .snapshots import SnapshotStore

if TYPE_CHECKING:
    from .debug import DebugBinding

MQTT_PUBLISH_TIMEOUT = 10.0
MQTT_PROBE_TIMEOUT = 3.0


@dataclass(slots=True)
class _OrderedState:
    """A full HTTP base plus the deltas accepted for each field since that read."""

    state: DeviceState
    received_at: datetime
    online_source: OnlineSource
    online_at: datetime
    state_source: StateSource = "http"
    field_times: dict[str, datetime] = field(default_factory=dict)
    state_at: datetime = field(init=False)

    def __post_init__(self) -> None:
        self.state_at = self.received_at

    def apply_delta(
        self,
        attributes: dict[str, Any],
        online: bool | None,
        at: datetime,
        source: Literal["mqtt", "sse", "optimistic"],
        *,
        latest_source: bool,
        fill_missing: bool,
    ) -> None:
        # HTTP replaces the entire state, including fields omitted from the response.
        if at < self.received_at:
            return
        if fill_missing:
            # A retained replay received during overlap can complete a partial map.
            # The broker does not say when it originally stored those values.
            attributes = {
                key: value for key, value in attributes.items() if key not in self.state.attributes
            }
            online = None
        accepted = {
            key: value for key, value in attributes.items()
            if key != "online" and at >= self.field_times.get(key, self.received_at)
        }
        self.field_times.update(dict.fromkeys(accepted, at))
        if online is not None and at >= self.online_at:
            self.online_source = source
            self.online_at = at
            if "online" in attributes:
                accepted["online"] = attributes["online"]
        else:
            online = None
        has_status = bool(accepted.keys() - {"online"})
        if latest_source and at >= self.state_at and (
            has_status or (online is not None and source == "optimistic")
        ):
            self.state_source = source
            self.state_at = at
        self.state = self.state.apply_push_fields(accepted, online)

    def record_sources(self, freshness: Freshness) -> None:
        freshness.apply_state(
            self.state.thing_code,
            state_source=self.state_source,
            online_source=self.online_source,
            online_at=self.online_at,
        )


class _SnapshotContext:
    """Condition context for resolving the state machine itself.

    Deliberately raw: only status keys the appliance reported. ``@state`` resolves to
    nothing here, so a rule cannot refer to the state it is helping to decide.
    """

    __slots__ = ("_state",)

    def __init__(self, state: DeviceState) -> None:
        self._state = state

    def value(self, key: str) -> str | None:
        raw = self._state.get(key)
        return None if raw is None else str(raw)

    def program_allows(self, flag: str, exclusion_param: str | None) -> bool:
        # Programme scope belongs to an entity's composer, not to the appliance's state.
        return True


def resolve_machine_state(device_type: str, state: DeviceState | None) -> str | None:
    """The category's state-machine state for one snapshot, or ``None`` if undecidable."""
    if state is None:
        return None
    category = get_category(device_type)
    if category is None or not category.states:
        return None
    return resolve_state(category.states, _SnapshotContext(state))

_LOGGER = logging.getLogger(__name__)

# Former location of the profile cache; migrated into HA storage on first run.
_LEGACY_CAPABILITY_CACHE = "capability_cache"

CAPABILITY_STORAGE_VERSION = 1
CAPABILITY_STORAGE_KEY = f"{DOMAIN}.capabilities"

# A profile older than this is re-resolved from the cloud.
CAPABILITY_TTL = timedelta(days=7)
# How often staleness is checked. Cheap: nothing happens unless a profile is actually stale.
CAPABILITY_REVALIDATE_INTERVAL = timedelta(hours=6)

# How long the push channel may stay silent before the poll is used again. The broker keeps
# sending heartbeats, so silence means the channel is really gone rather than merely idle.
PUSH_SILENCE_LIMIT = timedelta(minutes=20)
# Debounce for persisting lazily-discovered status keys.
CAPABILITY_SAVE_DELAY = 30

# How many consecutive cycles may fail for *every* appliance before the entities are marked
# unavailable. One is the cloud having a bad minute; several in a row is an outage the user
# has to be able to see.
POLL_FAILURE_GRACE = 2

# Prolong the session this long before its token expires, so a scheduled poll never trips the
# expiry-and-relogin path (a relogin evicts the mobile app; `token/extend` does not). Tokens
# live about a day, so at a 60 s poll this fires roughly once per token, not every cycle.
TOKEN_EXTEND_MARGIN_SECONDS = 3600

# Repair issue raised for an appliance category the integration does not model yet.
ISSUE_UNSUPPORTED = "unsupported_category"
UNSUPPORTED_HELP_URL = "https://github.com/dzerik/holabrain-ha/issues"


class HolabrainCoordinator(DataUpdateCoordinator[dict[str, DeviceState]]):
    """Owns the cloud client, device inventory, capabilities and the push connection."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: DollinClient,
        *, debug_binding: DebugBinding | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            # Passed explicitly rather than picked up from the setup context: it is what
            # lets the coordinator start the re-authentication flow when the cloud rejects
            # the credentials, and it works the same when a coordinator is built outside a
            # config-entry setup (tests, diagnostics).
            config_entry=entry,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self._entry = entry
        self._client = client
        self._debug_binding = debug_binding
        self._publish_waiter: asyncio.Future[bool] | None = None
        self._mqtt_probe_active = False
        self.devices: dict[str, Device] = {}
        self.capabilities: dict[str, CapabilityProfile] = {}
        self.drafts: dict[str, dict[str, str]] = {}
        self.wash_configs: dict[str, dict[str, Any]] = {}
        self.strainers: dict[str, dict[str, int]] = {}
        self.snapshots = SnapshotStore()
        self.freshness = Freshness()
        self.activity = Activity(hass, entry.entry_id)
        self.commands = CommandTracker(hass, self.async_update_listeners, self._verify_command)
        self._published: dict[str, _OrderedState] = {}
        self._exclusive_tasks: set[asyncio.Task[Any]] = set()
        self._sse_generation: object | None = None
        self._active_polls: dict[object, dict[str, _OrderedState]] = {}
        self._mqtt: MqttClient | None = None
        self._mqtt_generation: object | None = None
        self._push_connected = False
        self._connection_receipts: dict[str, datetime] = {}
        self._closed = False
        self.push_certificate = PushCertificate(self)
        self._store: Store[dict[str, Any]] = Store(
            hass,
            CAPABILITY_STORAGE_VERSION,
            f"{CAPABILITY_STORAGE_KEY}_{entry.entry_id}",
        )
        self._gating_tokens: frozenset[str] = _gating_tokens()
        self._unsub_revalidate: Any = None
        self._setup_done = False
        self._failed_polls = 0
        self._unsupported: set[str] = set()
        self._snapshot_due = False
        self._machine_states: dict[str, tuple[DeviceState, str | None]] = {}
        self._explicit_refresh = False
        self._consumption: dict[tuple[str, str], ConsumptionReport] = {}
        # What the ecosystem calls each appliance type. Only ever used to describe an
        # appliance to a human, so an empty catalogue degrades to the raw type code.
        self._catalog = DeviceCatalog()
        # Tied to the first successful poll rather than to setup: widening the capability
        # profile reloads the entry, and a fetch done during the discarded setup would be
        # lost with the coordinator that made it.
        self._consumption_pending = True
        self._last_report_fetch: datetime | None = None

    @property
    def client(self) -> DollinClient:
        return self._client

    @callback
    def _emit_debug(self, event: TraceEvent) -> None:
        if self._debug_binding is not None:
            self._debug_binding.emit(event)

    def _debug_link(self, state: str) -> None:
        self._emit_debug(TraceEvent(
            dt_util.utcnow(), "mqtt", "link", "internal",
            data=json.dumps({"state": state}).encode(),
        ))

    async def async_probe_mqtt_subscription(self) -> dict[str, Any]:
        """Test SUBACK on one synthetic topic, then remove the temporary subscription."""
        if self._mqtt_probe_active:
            return {"topic": None, "result": "busy"}
        mqtt, generation = self._mqtt, self._mqtt_generation
        if self._closed or mqtt is None or not mqtt.connected or not self.push_connected:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="debug_mqtt_disconnected"
            )
        topic = f"{self.client.region}/midea/dev/holabrain-probe-{uuid4().hex}"
        self._mqtt_probe_active = True
        try:
            mqtt.subscribe([topic])
            try:
                async with asyncio.timeout(MQTT_PROBE_TIMEOUT):
                    while True:
                        if (
                            self._closed or mqtt is not self._mqtt
                            or generation is not self._mqtt_generation
                        ):
                            return {"topic": topic, "result": "connection_changed"}
                        result = mqtt.subscription_status(topic)
                        if result != "pending":
                            return {"topic": topic, "result": result}
                        await asyncio.sleep(0.05)
            except TimeoutError:
                return {"topic": topic, "result": "timeout"}
        finally:
            self._mqtt_probe_active = False
            mqtt.set_subscriptions(self.push_certificate._topics())

    async def async_publish_mqtt(
        self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False
    ) -> dict[str, Any]:
        def invalid(key: str) -> ServiceValidationError:
            return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)

        if self._publish_waiter is not None:
            raise invalid("debug_publish_busy")
        mqtt, generation = self._mqtt, self._mqtt_generation
        if self._closed or mqtt is None or not mqtt.connected or not self.push_connected:
            raise invalid("debug_mqtt_disconnected")
        try:
            receipt = mqtt.publish(topic, payload, qos=qos, retain=retain)
        except ValueError as error:
            raise invalid("debug_invalid_payload") from error
        except DollinError as error:
            if isinstance(error, MqttPublishError):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="debug_publish_rejected",
                    translation_placeholders={"code": str(error.code)},
                ) from error
            raise invalid("debug_publish_unknown") from error
        waiter = self.hass.async_add_executor_job(receipt.wait, MQTT_PUBLISH_TIMEOUT)
        self._publish_waiter = waiter
        try:
            try:
                confirmed = await asyncio.shield(waiter)
            except asyncio.CancelledError:
                # Cancellation must not release the one-publish slot while Paho still waits.
                await asyncio.shield(waiter)
                raise
            if (
                not confirmed or self._closed or self._mqtt is not mqtt
                or self._mqtt_generation is not generation or not mqtt.connected
            ):
                raise invalid("debug_publish_unknown")
            return {
                "mid": receipt.mid, "qos": qos, "retain": retain,
                "delivery": "network_sent" if qos == 0 else "broker_acknowledged",
            }
        finally:
            self._publish_waiter = None

    @property
    def push_connected(self) -> bool:
        """Whether a push connection is currently established."""
        return self._push_connected

    @property
    def last_push(self) -> datetime | None:
        """When the push channel last delivered anything (heartbeats included)."""
        frame = self.freshness.last_frame
        return frame.received_at if frame is not None else None

    def machine_state(self, thing_code: str) -> str | None:
        """The category's state-machine state for a device, or ``None`` if undecidable.

        Resolved once per snapshot and cached against its identity: every gated entity on
        the device asks for this on every update, and the appliance families need several
        status keys combined to answer it.
        """
        state = (self.data or {}).get(thing_code)
        if state is None:
            return None
        cached = self._machine_states.get(thing_code)
        if cached is not None and cached[0] is state:
            return cached[1]
        device = self.devices.get(thing_code)
        name = resolve_machine_state(device.device_type, state) if device is not None else None
        self._machine_states[thing_code] = (state, name)
        return name

    def profile_key(self, device: Device) -> str:
        """Cache key for a device's profile: its model, or the device id if it has none."""
        return device.model or device.thing_code

    def capability_for(self, thing_code: str) -> CapabilityProfile | None:
        """Return the capability profile for a device's model, if known."""
        device = self.devices.get(thing_code)
        if device is None:
            return None
        return self.capabilities.get(self.profile_key(device))

    async def _async_setup(self) -> None:
        """One-time setup: inventory, capabilities and the push connection."""
        try:
            devices = await self._client.devices.async_list()
        except SessionTakeoverError as err:
            # The vendor app is holding the session. Nothing is wrong with the credentials,
            # so this is a retry, not a re-authentication prompt.
            raise ConfigEntryNotReady(str(err)) from err
        except TokenExpiredError as err:
            # A token that reached the end of its life, not credentials the cloud refuses.
            # AuthManager already tries a silent relogin for this (see
            # AuthManager._async_authenticated); reaching here means either that relogin's
            # retry was refused again too — most plausibly another client claimed the
            # session in the gap — or there was no cached session at all yet. Neither is
            # proof the password is wrong, so this is a retry, not a re-authentication
            # prompt.
            raise ConfigEntryNotReady(str(err)) from err
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DollinError as err:
            raise ConfigEntryNotReady(str(err)) from err
        self.devices = {d.thing_code: d for d in devices}
        await self.activity.async_load(set(self.devices))
        # The inventory just read is authoritative, so anything left in the registry from a
        # previous run — an appliance unbound while Home Assistant was down — is stale.
        self._async_prune_registry()
        self._async_report_unsupported()
        await self._async_load_capabilities()
        await self.push_certificate.async_start()
        self._unsub_revalidate = async_track_time_interval(
            self.hass, self._async_revalidate, CAPABILITY_REVALIDATE_INTERVAL
        )
        self._setup_done = True

    async def async_scan_devices(self) -> tuple[int, int]:
        """Re-read the account inventory and return ``(added, removed)``.

        Listing the account needs the account session, and claiming that session logs the
        vendor's mobile app out (the cloud allows only one). Monitoring deliberately avoids
        it, so this runs **only when the user asks for it** — from the integration options,
        the panel, or the ``holabrain.scan_devices`` service.

        New devices get their capability profile resolved before any entity is built for
        them, otherwise the first pass would gate every optional feature off.
        """
        devices = await self._client.devices.async_list()

        latest = {d.thing_code: d for d in devices}
        if set(latest) == set(self.devices):
            self.devices = latest  # names / firmware may still have changed
            return (0, 0)

        added = set(latest) - set(self.devices)
        removed = set(self.devices) - set(latest)
        self.devices = latest
        self.push_certificate.inventory_changed()
        # Reconcile removals before any capability read can be cancelled.
        if removed:
            _LOGGER.info("%s appliance(s) are no longer bound to the account", len(removed))
            self._async_forget_devices(removed)
        if added:
            self._consumption_pending = True
            await self._async_load_capabilities()
            _LOGGER.info("discovered %s new appliance(s) on the account", len(added))
        self._async_report_unsupported()
        # Platforms build their entities from this inventory, so they have to be told the
        # moment it changes rather than waiting for the next status snapshot.
        self.async_update_listeners()
        return (len(added), len(removed))

    def _push_is_healthy(self) -> bool:
        """Skip polling only while every appliance delivers fresh status on this connection."""
        if not self.push_connected or not self.devices or not self.data:
            return False
        now = dt_util.utcnow()
        return all(
            (at := self._connection_receipts.get(code)) is not None
            and now - at < PUSH_SILENCE_LIMIT
            for code in self.devices
        )

    @property
    def catalog(self) -> DeviceCatalog:
        """The ecosystem's appliance-type catalogue, empty until it has been fetched."""
        return self._catalog

    def consumption(self, thing_code: str, period: str) -> ConsumptionReport | None:
        """The last consumption report fetched for a device, if any."""
        return self._consumption.get((thing_code, period))

    async def async_read_wash_config(self, device: Device) -> dict[str, Any]:
        """Share a successful diagnostic read with the programme selector for this device."""
        config = await self._client.devices.async_get_wash_config(device)
        if not self._closed and self.devices.get(device.thing_code) == device:
            self.wash_configs[device.thing_code] = config
            self.async_update_listeners()
        return config

    async def _async_load_wash_config(self, device: Device) -> None:
        """One best-effort attempt per binding. Diagnostics can explicitly retry."""
        try:
            await self.async_read_wash_config(device)
        except asyncio.CancelledError:
            if not self.wash_configs.get(device.thing_code):
                self.wash_configs.pop(device.thing_code, None)
            raise
        except Exception as err:
            # The background task must never interfere with status, controls or setup.
            _LOGGER.debug("Dishwasher cycle estimates unavailable: %s", type(err).__name__)

    def _start_exclusive_task[T](self, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        """Keep automatic account work cancellable, including retries inside the client."""
        task = self.hass.async_create_task(work, eager_start=False)
        self._exclusive_tasks.add(task)
        task.add_done_callback(self._exclusive_tasks.discard)
        return task

    def _start_sse(self) -> None:
        """Only the account owner may open a session-backed event stream."""
        if self._closed or self.mode != MODE_EXCLUSIVE or self._sse_generation is not None:
            return
        generation = self._sse_generation = object()

        @callback
        def receive(update: SseUpdate) -> bool:
            if (
                self._closed
                or self.mode != MODE_EXCLUSIVE
                or self._sse_generation is not generation
                or update.thing_code not in self.devices
            ):
                return False
            now = dt_util.utcnow()
            self.freshness.record_sse(
                update.thing_code, now, status=bool(update.fields.keys() - {"online"}),
                online=update.online,
            )
            self._apply_delta(update.thing_code, now, update.fields, update.online, "sse")
            self._emit_debug(TraceEvent(
                now, "sse", "status" if update.fields else "availability", "in",
                resource_id=update.thing_code, data=json.dumps(update.body).encode(),
            ))
            return True

        # A long-lived stream must not block Home Assistant startup or shutdown.
        task = self.hass.async_create_background_task(
            self._client.sse.async_run(receive), "HolaBrain SSE", eager_start=False,
        )
        self._exclusive_tasks.add(task)
        task.add_done_callback(self._exclusive_tasks.discard)

    def _cancel_exclusive_tasks(self) -> tuple[asyncio.Task[Any], ...]:
        self._sse_generation = None
        tasks = tuple(self._exclusive_tasks)
        for task in tasks:
            task.cancel()
        return tasks

    @callback
    def _async_fetch_consumption_once(self, *, setup: bool = False) -> None:
        """Fetch pending reports during user-initiated setup or exclusive monitoring."""
        if not self._consumption_pending or (not setup and self.mode != MODE_EXCLUSIVE):
            return
        self._consumption_pending = False
        if setup:
            self.hass.async_create_task(self.async_fetch_consumption())
        else:
            self._start_exclusive_task(self.async_fetch_consumption())

    async def async_fetch_consumption(self, *, explicit: bool = False) -> None:
        """Refresh the consumption reports for every metering appliance.

        Failure is swallowed on purpose. These figures are a nicety measured in calendar
        days: losing a race for the account session here must not surface as an error, and
        the next attempt will pick the numbers up unchanged.
        """
        self._consumption_pending = False
        self._last_report_fetch = dt_util.utcnow()
        if not self._catalog.types:
            try:
                self._catalog = await self._client.catalog.async_tree()
            # Deliberately broad. This runs in a background task, and anything that escapes
            # it becomes an "exception was never retrieved" traceback in the user's log —
            # about a decorative label, on a path that has no bearing on control or state.
            except Exception as err:
                _LOGGER.debug("appliance-type catalogue unavailable: %s", err)
            else:
                # Names change what an unsupported appliance is called, so re-issue.
                self._unsupported = set()
                self._async_report_unsupported()
        for thing_code, device in list(self.devices.items()):
            category = get_category(device.device_type)
            if category is None or category.category not in METERED_CATEGORIES:
                continue
            for period in (PERIOD_MONTH, PERIOD_YEAR):
                try:
                    report = await self._client.statistics.async_report(thing_code, period)
                # Broad for the same reason as the catalogue above: a background task that
                # raises is a traceback in the log about figures nobody is waiting for.
                except Exception as err:
                    _LOGGER.debug("consumption (%s) unavailable: %s", period, err)
                    if isinstance(err, (AuthError, RateLimitError, SessionTakeoverError)):
                        self.async_update_listeners()
                        return
                    continue
                if thing_code not in self.devices or self._closed:
                    break
                self._consumption[(thing_code, period)] = report
            if (category.category == "dishwasher" and thing_code in self.devices
                    and not self._closed and (explicit or self.mode == MODE_EXCLUSIVE)):
                try:
                    details = await self._client.devices.async_get_strainer(thing_code)
                except (AuthError, RateLimitError, SessionTakeoverError):
                    break
                except Exception as err:
                    _LOGGER.debug("Filter details unavailable: %s", type(err).__name__)
                else:
                    if not self._closed and thing_code in self.devices:
                        self.strainers[thing_code] = details
        self.async_update_listeners()

    @property
    def mode(self) -> str:
        """Whether the integration shares the account or takes it over."""
        return self.config_entry.options.get(CONF_MODE, DEFAULT_MODE)

    async def async_set_mode(self, mode: str) -> None:
        """Switch modes without reloading: the entities are the same either way."""
        if mode == self.mode:
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry, options={**self.config_entry.options, CONF_MODE: mode}
        )
        # Cancel before yielding, so an in-flight response cannot start a login or retry.
        cancelled = self._cancel_exclusive_tasks() if mode == MODE_COOPERATIVE else ()
        await self.push_certificate.async_mode_changed()
        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)
        if mode == MODE_EXCLUSIVE:
            # Taking over means answering for the data straight away rather than waiting
            # for the next tick to notice the mode changed.
            await self.async_refresh_now()
            self._start_sse()
        else:
            self.async_update_listeners()

    async def async_refresh_now(self) -> None:
        """Poll once because a person asked, whatever the mode says.

        Cooperative mode forbids polling on our own initiative, not on the user's: someone
        pressing "refresh" has decided that this answer is worth the mobile app's session.
        """
        self._explicit_refresh = True
        await self.async_request_refresh()
        await self.async_fetch_consumption(explicit=True)

    async def async_refresh_token(self) -> None:
        """Sign in again with the stored credentials, whatever the current session says.

        This is the escape hatch for a session that is wedged: the cloud is holding a token
        it will not accept and nothing the integration does on its own is dislodging it.
        Deliberately does not poll afterwards — `async_refresh_now` already exists for that,
        and one button doing two account-costing things hides which one failed.
        """
        try:
            await self._client.async_refresh_token()
        except DollinError as err:
            if isinstance(err, AuthError):
                # The credentials themselves are the problem, so no amount of retrying
                # helps. Home Assistant's re-authentication flow is the only way out.
                self.config_entry.async_start_reauth(self.hass)
            # Raised either way: the caller pressed a button and deserves an answer.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="token_refresh_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        _LOGGER.info(
            "account token refreshed by request for entry %s", self.config_entry.entry_id
        )

    async def _async_maybe_extend_token(self, explicit: bool) -> None:
        """Prolong the session before it expires, so the poll never trips the expiry path.

        Extending is an account request, so cooperative mode must not spend one on its own
        initiative — it runs only in exclusive mode or when the user forced this poll. It
        keeps the same session alive (unlike a relogin, which would evict the mobile app), so
        it is the gentle way to stay authenticated. Best-effort: a failure is swallowed and
        the poll's own retry still handles a token that turns out unusable.
        """
        if not (explicit or self.mode == MODE_EXCLUSIVE):
            return
        remaining = self._client.token_seconds_remaining()
        if remaining is None or remaining > TOKEN_EXTEND_MARGIN_SECONDS:
            return
        try:
            await self._client.async_extend_token()
        except DollinError as err:
            _LOGGER.debug("pre-poll token extend failed, continuing: %s", err)

    async def _async_update_data(self) -> dict[str, DeviceState]:
        """Refresh device status.

        Polling costs an account request, and every account request can hit a session that
        another client has taken over — which would make Home Assistant log in again and
        take the session back from that client. The push channel authenticates with its own
        certificate and is unaffected by that, so while it is delivering, the poll is
        skipped entirely and the integration stops competing for the account.

        Cooperative mode goes further and skips the scheduled poll unconditionally, even
        with the push channel silent: in that mode a stale reading is the accepted price of
        leaving the account alone, and the way out is the refresh button rather than a
        tug-of-war nobody asked for.
        """
        explicit = self._explicit_refresh
        self._explicit_refresh = False
        setup = self.data is None
        if not explicit:
            # With nothing cached yet the poll always runs, whatever the mode: setting the
            # integration up is itself the user asking for its data, and refusing here
            # would leave every entity unknown with no way to find out why.
            if not setup and self.mode == MODE_COOPERATIVE:
                return dict(self.data)
            # Keep reports current even if no end-of-cycle push arrives.
            if not setup and self._last_report_fetch and (
                dt_util.utcnow() - self._last_report_fetch >= timedelta(hours=6)
            ):
                self._consumption_pending = True
                self._async_fetch_consumption_once()
            if self._push_is_healthy() and not self._snapshot_due:
                return dict(self.data)
        # One snapshot settles every pending trigger; clear it before the request so a
        # failure does not leave the flag latched into a poll on every tick.
        self._snapshot_due = False

        poll_id = object()
        polled: dict[str, _OrderedState] = {}
        self._active_polls[poll_id] = polled
        try:
            read = self._async_poll_devices(polled, explicit=explicit)
            if explicit or setup:  # Setup and user refresh authorize their own I/O.
                errors = await read
            else:
                task = self._start_exclusive_task(read)
                try:
                    errors = await task
                except asyncio.CancelledError:
                    if self._closed or asyncio.current_task().cancelling():
                        raise
                    # A mode switch stopped the background poll. Publish completed reads.
                    if not polled:
                        return dict(self.data)
                    errors = 0
        finally:
            del self._active_polls[poll_id]

        # Keep any push updates received for unpolled appliances while HTTP was in flight.
        states = {code: state for code, state in (self.data or {}).items() if code in self.devices}
        polled = {code: result for code, result in polled.items() if code in self.devices}
        states.update({code: result.state for code, result in polled.items()})
        if errors and errors >= len(self.devices):
            self._failed_polls += 1
            # A single failed cycle is normal: the cloud answers one query with an error
            # several times a day. Reporting that as a failed update would flicker every
            # entity to unavailable for a minute. A cloud that is *gone*, on the other hand,
            # must be visible — keeping hours-old values while pretending everything is fine
            # is how an automation ends up acting on a state from last night.
            if self._failed_polls > POLL_FAILURE_GRACE or not states:
                raise UpdateFailed(
                    f"the cloud could not be reached for any appliance "
                    f"({self._failed_polls} cycle(s) in a row)"
                )
            _LOGGER.debug(
                "poll cycle %s of %s failed for every appliance; keeping the last known "
                "state for now",
                self._failed_polls,
                POLL_FAILURE_GRACE,
            )
        else:
            self._failed_polls = 0
            if not explicit or setup:
                self._async_fetch_consumption_once(setup=setup)
            if self.mode == MODE_EXCLUSIVE and not self._closed:
                for code, device in self.devices.items():
                    if device.device_type == "0xE1" and code not in self.wash_configs:
                        self.wash_configs[code] = {}
                        self._start_exclusive_task(self._async_load_wash_config(device))
        for code, result in polled.items():
            self._published[code] = result
            result.record_sources(self.freshness)
        self._absorb_status_fields(states)
        if setup:
            self._start_sse()
        return states

    async def _async_poll_devices(
        self, polled: dict[str, _OrderedState], *, explicit: bool
    ) -> int:
        """Read each appliance, allowing MQTT deltas into completed device reads."""
        await self._async_maybe_extend_token(explicit)
        errors = 0
        for thing_code in tuple(self.devices):
            started = dt_util.utcnow()
            try:
                state = await self._client.devices.async_get_state(thing_code)
            except SessionTakeoverError as err:
                # The vendor app holds the account's single session. Nothing is wrong with
                # the credentials and there is nothing for the user to do, so this must not
                # turn into a re-authentication prompt; the auth manager reclaims the
                # session on its own once the other client goes idle.
                errors = len(self.devices)
                _LOGGER.debug("poll skipped, the account session is elsewhere: %s", err)
                break
            except TokenExpiredError as err:
                # A token that reached the end of its life, not credentials the cloud
                # refuses. AuthManager already tries a silent relogin for this (see
                # AuthManager._async_authenticated); reaching here means either that
                # relogin's retry was refused again too — most plausibly another client
                # claimed the session in the gap — or there was no cached session at all
                # yet. Neither is proof the password is wrong, so this is treated as
                # transient, exactly like a takeover, rather than prompting for one.
                errors = len(self.devices)
                _LOGGER.debug("poll skipped, the renewed token was refused again: %s", err)
                break
            except AuthError as err:
                # Credentials the cloud refuses (typically a password changed in the app).
                # Retrying would keep failing and eventually lock the account, so hand it
                # straight to Home Assistant, which starts the re-authentication flow.
                raise ConfigEntryAuthFailed(str(err)) from err
            except RateLimitError as err:
                # Throttling is per account, so polling the remaining devices would only
                # dig the hole deeper.
                errors = len(self.devices)
                _LOGGER.debug("poll stopped, the cloud is rate limiting us: %s", err)
                break
            except DollinError as err:
                errors += 1
                _LOGGER.debug("poll failed for %s: %s", thing_code, err)
            else:
                if thing_code not in self.devices:
                    continue
                received_at = dt_util.utcnow()
                online = parse_online(state.attributes.get("online"))
                if online is not False and state.online:
                    self.commands.observe(thing_code, state.attributes, "http", started)
                    prior = self._published.get(thing_code)
                    if prior is None or all(t <= started for t in prior.field_times.values()):
                        self._observe_activity(thing_code, state.attributes, received_at)
                source = "http_default" if online is None else "http"
                polled[thing_code] = _OrderedState(state, received_at, source, received_at)
                self.freshness.record_poll(thing_code, received_at, online)
                if handoff := self.push_certificate.handoff:
                    handoff.observe(thing_code, received_at, None, online=online is not None)
        return errors

    @callback
    def _async_report_unsupported(self) -> None:
        """Raise a repair issue per appliance category this version does not model.

        An unsupported appliance is otherwise completely silent: it produces no device, no
        entity and no log line the user would ever look at, so "the integration ignores my
        oven" looks like a bug in the setup. The issue names the category token, which is
        the one piece of information needed to add support for it.
        """
        unsupported = {
            device.device_type
            for device in self.devices.values()
            if get_category(device.device_type) is None and device.device_type
        }
        for device_type in unsupported - self._unsupported:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_UNSUPPORTED}_{device_type}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_UNSUPPORTED,
                translation_placeholders={
                    "device_type": self._catalog.describe(device_type),
                    "models": ", ".join(
                        sorted(
                            device.model or "?"
                            for device in self.devices.values()
                            if device.device_type == device_type
                        )
                    ),
                },
                learn_more_url=UNSUPPORTED_HELP_URL,
            )
        for device_type in self._unsupported - unsupported:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{ISSUE_UNSUPPORTED}_{device_type}"
            )
        self._unsupported = unsupported

    @callback
    def _async_prune_registry(self) -> None:
        """Drop registry devices the account no longer lists.

        Removal detected while running is handled by the scan, but an appliance unbound
        while Home Assistant was down leaves a device nothing will ever match again: the
        coordinator never knew it, so it cannot notice it disappearing. Reconciling against
        a freshly read inventory is the only way to clear those.
        """
        registry = dr.async_get(self.hass)
        stale = {
            identifier[1]
            for device in dr.async_entries_for_config_entry(
                registry, self._entry.entry_id
            )
            for identifier in device.identifiers
            if identifier[0] == DOMAIN and identifier[1] not in self.devices
        }
        if stale:
            _LOGGER.info("removing %s appliance(s) no longer on the account", len(stale))
            self._async_forget_devices(stale)

    @callback
    def _async_forget_devices(self, thing_codes: set[str]) -> None:
        """Delete appliances the account no longer has.

        A device that was unbound in the vendor app is never coming back under that id, so
        leaving it behind would leave a permanently unavailable device and a dozen dead
        entities that still show up in pickers, dashboards and automations. Deleting the
        device registry entry cascades to its entities.

        This only runs after a *successful* inventory read: a failed scan raises, and an
        unknown inventory must never be mistaken for an empty one.
        """
        registry = dr.async_get(self.hass)
        for thing_code in thing_codes:
            self.snapshots.forget(thing_code)
            self.wash_configs.pop(thing_code, None)
            self.strainers.pop(thing_code, None)
            self.freshness.forget(thing_code)
            self.commands.forget(thing_code)
            self.activity.forget(thing_code)
            for period in (PERIOD_MONTH, PERIOD_YEAR):
                self._consumption.pop((thing_code, period), None)
            self._published.pop(thing_code, None)
            self._connection_receipts.pop(thing_code, None)
            if handoff := self.push_certificate.handoff:
                handoff.forget(thing_code)
            for polled in self._active_polls.values():
                polled.pop(thing_code, None)
            device = registry.async_get_device(identifiers={(DOMAIN, thing_code)})
            if device is None:
                continue
            registry.async_update_device(
                device.id, remove_config_entry_id=self._entry.entry_id
            )
            self.drafts.pop(thing_code, None)

    @callback
    def _verify_command(self) -> None:
        if not self._closed and self.mode == MODE_EXCLUSIVE:
            self._snapshot_due = True
            self.hass.async_create_task(self.async_request_refresh())

    async def async_schedule_dishwasher(
        self, thing_code: str, instruction: dict[str, str | int]
    ) -> None:
        """A reservation never starts the appliance locally."""
        await self._send_tracked(
            thing_code, instruction,
            self._client.devices.async_schedule_dishwasher(thing_code, instruction),
        )

    async def _send_tracked(
        self, thing_code: str, instruction: dict[str, Any], send: Coroutine[Any, Any, Any]
    ) -> bool:
        device = self.devices.get(thing_code)
        ticket = self.commands.begin(thing_code, device.device_type if device else "", instruction)
        try:
            await send
        except (Exception, asyncio.CancelledError):
            self.commands.fail(thing_code, ticket)
            raise
        return self.commands.accept(thing_code, ticket)

    async def async_send_instruction(
        self, thing_code: str, instruction: dict[str, Any]
    ) -> None:
        """Send a control instruction and optimistically reflect it locally."""
        if not await self._send_tracked(
            thing_code, instruction,
            self._client.devices.async_send_instruction(thing_code, instruction),
        ):
            return
        if (
            instruction.get("power") == "4"
            and (device := self.devices.get(thing_code))
            and device.device_type == "0xE1"
        ):
            return
        # Structured payloads (e.g. a cook programme's step list) are not status attributes.
        if thing_code in self.devices and all(isinstance(v, str) for v in instruction.values()):
            attributes, online = push_fields(instruction)
            if attributes or online is not None:
                now = dt_util.utcnow()
                if handoff := self.push_certificate.handoff:
                    handoff.observe(thing_code, now, attributes, online=online is not None)
                self._apply_delta(thing_code, now, attributes, online, "optimistic")

    # -- staged (draft) values ---------------------------------------------------------
    def draft(self, thing_code: str) -> dict[str, str]:
        """Values staged for a command the appliance only accepts as a whole."""
        return self.drafts.setdefault(thing_code, {})

    @callback
    def async_stage(self, thing_code: str, values: dict[str, str]) -> None:
        """Buffer values locally and refresh the entities that render them."""
        self.draft(thing_code).update(values)
        self.async_update_listeners()

    @callback
    def async_clear_draft(self, thing_code: str) -> None:
        """Drop staged values so entities fall back to what the appliance reports."""
        if self.drafts.pop(thing_code, None):
            self.async_update_listeners()

    # -- capabilities ------------------------------------------------------------------
    async def _async_load_capabilities(self) -> None:
        """Populate :attr:`capabilities` from the cache, resolving what is missing or stale."""
        cache = await self._async_read_cache()
        self.capabilities = {
            key: CapabilityProfile.from_cache(key, record)
            for key, record in cache.items()
            if isinstance(record, dict)
        }
        await self._async_resolve_devices(force=False)

    async def async_refresh_capabilities(self, *, force: bool = True) -> bool:
        """Re-resolve every device's capabilities. Returns True if anything changed.

        A change means the entity set may differ, so the config entry is reloaded.
        """
        changed = await self._async_resolve_devices(force=force)
        if changed and self._setup_done:
            _LOGGER.info("capabilities changed, reloading %s", DOMAIN)
            self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
        return changed

    async def _async_revalidate(self, _now: Any = None) -> None:
        """Periodic TTL check — re-resolves only profiles that are actually stale."""
        try:
            await self.async_refresh_capabilities(force=False)
        except Exception:
            _LOGGER.exception("capability revalidation failed")

    async def _async_resolve_devices(self, *, force: bool) -> bool:
        """Resolve profiles for all devices; persist and report whether gating changed."""
        now = time.time()
        ttl = CAPABILITY_TTL.total_seconds()
        changed = False
        seen: set[str] = set()

        for thing_code, device in self.devices.items():
            key = self.profile_key(device)
            if key in seen:
                continue
            seen.add(key)
            cached = self.capabilities.get(key)
            if not force and cached is not None and not cached.is_stale(now, ttl):
                continue

            try:
                profile = await self._client.capabilities.async_resolve(
                    device_type=device.device_type,
                    model=device.model,
                    thing_code=thing_code,
                    metadata=device.metadata,
                    status=self._known_status(thing_code),
                )
            except DollinError as err:
                if cached is not None:
                    _LOGGER.debug("keeping cached capabilities for %s (%s)", key, err)
                else:
                    _LOGGER.warning("no capabilities for %s: %s", key, err)
                continue

            # The cache owns the timestamp: a profile is exactly as old as the moment it was
            # resolved here, whatever clock the resolver chain used.
            profile = replace(profile, fetched_at=now)
            if cached is not None:
                # Field discovery is monotonic: never let a truncated response drop entities.
                profile = profile.with_fields(cached.present_fields)
                if profile.fingerprint() != cached.fingerprint() or self._gating_differs(
                    cached, profile
                ):
                    changed = True
            else:
                changed = True
            self.capabilities[key] = profile

        if self.capabilities:
            await self._async_save_cache()
        return changed

    def _known_status(self, thing_code: str) -> dict[str, Any]:
        """The last status we saw, so presence-based resolution needs no extra request."""
        state = (self.data or {}).get(thing_code)
        return dict(state.attributes) if state is not None else {}

    def _absorb_status_fields(self, states: dict[str, DeviceState]) -> None:
        """Feed reported status keys back into the profiles (presence-based gating).

        Only keys some registry descriptor gates on can change the entity set, so a reload is
        scheduled just for those; everything else is merely persisted.
        """
        dirty = False
        needs_reload = False
        for thing_code, state in states.items():
            device = self.devices.get(thing_code)
            if device is None:
                continue
            key = self.profile_key(device)
            profile = self.capabilities.get(key)
            if profile is None:
                continue
            updated = profile.with_fields(state.attributes.keys())
            if updated is profile:
                continue
            self.capabilities[key] = updated
            dirty = True
            if self._gating_differs(profile, updated):
                needs_reload = True

        if dirty:
            self._store.async_delay_save(self._cache_snapshot, CAPABILITY_SAVE_DELAY)
        if needs_reload and self._setup_done:
            _LOGGER.info("new gated attributes reported, reloading %s", DOMAIN)
            self.hass.config_entries.async_schedule_reload(self._entry.entry_id)

    def _gating_differs(
        self, before: CapabilityProfile, after: CapabilityProfile
    ) -> bool:
        """True if the profile gained or lost something an entity descriptor gates on."""
        before_tokens = (before.features | before.present_fields) & self._gating_tokens
        after_tokens = (after.features | after.present_fields) & self._gating_tokens
        return before_tokens != after_tokens

    # -- capability cache persistence --------------------------------------------------
    async def _async_read_cache(self) -> dict[str, Any]:
        """Load the stored cache, migrating the legacy config-entry copy once."""
        stored = await self._store.async_load()
        if isinstance(stored, dict) and stored:
            return stored

        legacy = self._entry.data.get(_LEGACY_CAPABILITY_CACHE)
        if isinstance(legacy, dict) and legacy:
            _LOGGER.debug("migrating the capability cache out of the config entry")
            data = {
                k: v for k, v in self._entry.data.items() if k != _LEGACY_CAPABILITY_CACHE
            }
            self.hass.config_entries.async_update_entry(self._entry, data=data)
            await self._store.async_save(dict(legacy))
            return dict(legacy)
        return {}

    def _cache_snapshot(self) -> dict[str, Any]:
        return {key: profile.to_cache() for key, profile in self.capabilities.items()}

    async def _async_save_cache(self) -> None:
        await self._store.async_save(self._cache_snapshot())

    # -- push (MQTT) -------------------------------------------------------------------
    def _prepare_push_tls(self, certificate: Certificate, alternate: bool) -> SSLContext:
        """Write only the candidate's credential slot. Called in an executor."""
        cert_path, key_path = cert_file_paths(self.hass, self._entry.entry_id, alternate)
        _write_private(key_path, certificate.private_key)
        _write_private(cert_path, certificate.certificate_pem)
        return build_client_ssl_context(cert_path, key_path)

    def _retire_push(self, client: MqttClient | None, alternate: bool) -> None:
        try:
            if client is not None:
                client.disconnect()
        except Exception as err:
            # A failed goodbye must not invalidate an already completed handoff.
            _LOGGER.warning("Could not close the retired MQTT connection (%s)", type(err).__name__)
        finally:
            _remove_files(cert_file_paths(self.hass, self._entry.entry_id, alternate))

    def _make_push_client(
        self,
        *,
        endpoint: str,
        port: int,
        client_id: str,
        ssl_context: SSLContext,
        generation: object,
    ) -> MqttClient:
        """Build a client whose events are scoped to a single connection generation."""
        self._debug_link("client_prepared")

        def enqueue(handler: Callable[..., None], *args: Any) -> None:
            # A queued event can outlive the connection that produced it.
            active = self._mqtt_generation
            if self._closed or (active is not None and generation is not active):
                return
            self.hass.loop.call_soon_threadsafe(
                self._dispatch_push_event, generation, handler, *args
            )

        def receive(frame: MqttFrame) -> None:
            handoff = self.push_certificate.handoff
            if (
                handoff is not None
                and generation is handoff.generation
                and generation is not self._mqtt_generation
            ):
                if self._closed:
                    return
                code, receipt, fields, online = self._decode_push(frame)
                if code not in self.devices or (not fields and online is None):
                    return
                delta = GapFrame(code, receipt, fields, online)
                if frame.retain and handoff.incumbent is not None and handoff.incumbent.connected:
                    # Freeze the published field set now. A disconnect or pending HTTP
                    # read omitting a known field cannot turn this replay into a live update.
                    baseline = self._published.get(code)
                    if baseline is not None:
                        known = baseline.state.attributes
                        delta.fill_missing = True
                        delta.fields = {
                            key: value for key, value in fields.items()
                            if key != "online" and key not in known
                        }
                        delta.online = None
                if not handoff.buffer(delta):
                    # Sealing and activation run together on HA's loop. A concurrent
                    # frame is safe to dispatch once that loop checks the new token.
                    self.hass.loop.call_soon_threadsafe(
                        self._dispatch_push_event, generation, self._recover_push, [delta]
                    )
                return
            enqueue(self._handle_push, frame)

        def trace(event: TraceEvent) -> None:
            def current() -> bool:
                return not self._closed and generation is self._mqtt_generation

            if self._debug_binding is not None and current():
                # Capture ownership is frozen on receipt; MQTT ownership is checked
                # again on the HA loop, just like the adjacent state dispatch.
                self._debug_binding.emit(event, valid=current)

        return MqttClient(
            endpoint=endpoint,
            port=port,
            client_id=client_id,
            ssl_context=ssl_context,
            on_frame=receive,
            trace_sink=trace,
            on_connect=lambda reason: enqueue(self._set_push_connected, reason == 0),
            on_disconnect=lambda _reason: enqueue(self._set_push_connected, False),
        )

    @callback
    def _activate_push(
        self, mqtt: MqttClient | None, generation: object | None
    ) -> MqttClient | None:
        """Change the active client on HA's loop and return the displaced client."""
        previous, self._mqtt = self._mqtt, mqtt
        self._mqtt_generation = generation
        self._push_connected = mqtt is not None and mqtt.connected
        self._connection_receipts.clear()
        self._debug_link("client_activated" if mqtt is not None else "client_closed")
        return previous

    @callback
    def _dispatch_push_event(
        self, generation: object, handler: Callable[..., None], *args: Any
    ) -> None:
        # Recheck on the loop: a queued callback may outlive its connection.
        if not self._closed and generation is self._mqtt_generation:
            handler(*args)
        else:
            self._debug_link("inactive_callback_ignored")

    @callback
    def _set_push_connected(self, connected: bool) -> None:
        self._push_connected = connected
        if not connected:
            self._connection_receipts.clear()

    @callback
    def _handle_push(self, frame: MqttFrame) -> None:
        code, receipt, fields, online = self._decode_push(frame)
        self.freshness.record_link(receipt)
        if handoff := self.push_certificate.handoff:
            handoff.observe(code, receipt.received_at, fields, online=online is not None, mqtt=True)
        if code in self.devices:
            status = bool(fields.keys() - {"online"})
            self._record_connection_receipt(code, receipt, status=status)
            self.freshness.record_push(
                code, receipt, status=status, online=online
            )
            self._apply_delta(
                code, receipt.received_at, fields, online, "mqtt", retained=receipt.retain
            )

    def _decode_push(
        self, frame: MqttFrame
    ) -> tuple[str | None, FrameReceipt, dict[str, Any], bool | None]:
        code, channel = _push_address(frame.topic, self._client.region)
        receipt = FrameReceipt(channel, frame.retain, frame.received_at)
        if code is None:
            return None, receipt, {}, None
        if channel in {"hbt", "will"}:
            return code, receipt, {}, channel == "hbt"
        fields, online = push_fields(frame.payload)
        return code, receipt, fields, online

    def _recover_push(self, frames: list[GapFrame]) -> None:
        for frame in frames:
            if frame.code not in self.devices:
                continue
            if frame.latest_link:
                self.freshness.record_link(frame.receipt)
            self._record_connection_receipt(
                frame.code, frame.receipt, status=frame.reported_status
            )
            self.freshness.record_push(
                frame.code,
                frame.receipt,
                status=frame.reported_status,
                online=frame.reported_online,
            )
            if frame.fields or frame.online is not None:
                self._apply_delta(
                    frame.code,
                    frame.receipt.received_at,
                    frame.fields,
                    frame.online,
                    "mqtt",
                    latest_source=frame.latest_source,
                    fill_missing=frame.fill_missing,
                    retained=frame.receipt.retain,
                )

    def _record_connection_receipt(
        self, code: str, receipt: FrameReceipt, *, status: bool
    ) -> None:
        # A heartbeat, availability event or retained replay is not current value delivery.
        if not status or receipt.retain:
            return
        at = receipt.received_at
        self._connection_receipts[code] = max(at, self._connection_receipts.get(code, at))

    def _apply_delta(
        self,
        thing_code: str,
        at: datetime,
        fields: dict[str, Any],
        online: bool | None,
        source: Literal["mqtt", "sse", "optimistic"],
        *,
        latest_source: bool = True,
        fill_missing: bool = False,
        retained: bool = False,
    ) -> None:
        if fields or online is not None:
            for polled in self._active_polls.values():
                if result := polled.get(thing_code):
                    result.apply_delta(
                        fields, online, at, source,
                        latest_source=latest_source, fill_missing=fill_missing,
                    )
            if published := self._published.get(thing_code):
                before = published.state
                published.apply_delta(
                    fields, online, at, source,
                    latest_source=latest_source, fill_missing=fill_missing,
                )
                published.record_sources(self.freshness)
                updated = published.state
                if (
                    source != "optimistic" and not retained and latest_source
                    and not fill_missing and updated.online
                ):
                    accepted = {
                        k: v for k, v in fields.items() if published.field_times.get(k) == at
                    }
                    self.commands.observe(thing_code, accepted, source, at)
                    self._observe_activity(thing_code, accepted, at)
                if updated is not before:
                    if source in ("mqtt", "sse"):
                        self._absorb_status_fields({thing_code: updated})
                    data = {**self.data, thing_code: updated}
                    if source == "sse":
                        # async_set_updated_data resets the HTTP timer and marks a failed
                        # poll healthy. SSE often follows our own query and proves neither.
                        self.data = data
                        self.async_update_listeners()
                    else:
                        self.async_set_updated_data(data)
                    if source in ("mqtt", "sse"):
                        self._note_snapshot_trigger(thing_code, before, updated)
        if source == "mqtt" and thing_code in self._published:
            self._async_fetch_consumption_once()

    def _observe_activity(self, code: str, fields: dict[str, Any], at: datetime) -> None:
        device = self.devices.get(code)
        if device and (spec := get_category(device.device_type)):
            self.activity.observe(code, spec.category, fields, at)

    def _note_snapshot_trigger(
        self, thing_code: str, before: DeviceState, after: DeviceState
    ) -> None:
        """Ask for a full snapshot if this frame says a cycle just finished.

        The counters the snapshot carries are written by the appliance at that moment, so
        this is the one instant where polling buys something the push channel cannot give.
        """
        device = self.devices.get(thing_code)
        category = get_category(device.device_type) if device is not None else None
        trigger = getattr(category, "snapshot_after", None)
        if trigger is None:
            return
        if trigger.fires(before.attributes.get(trigger.key), after.attributes.get(trigger.key)):
            self._snapshot_due = True
            self.hass.async_create_task(self.async_request_refresh())
            if self.mode == MODE_EXCLUSIVE:
                # The consumption figures move exactly here and nowhere else, so this is
                # the one moment a request buys something. Cooperative mode still declines:
                # the user asked for the account to be left alone, and a stale total is a
                # smaller price than an app that keeps signing out.
                self._start_exclusive_task(self.async_fetch_consumption())

    async def async_shutdown(self) -> None:
        """Invalidate callbacks and join renewal before removing active credentials."""
        self._closed = True
        self.commands.close()
        if self._debug_binding is not None:
            await self._debug_binding.async_close()
        cancelled = self._cancel_exclusive_tasks()
        mqtt = self._activate_push(None, None)
        self.snapshots.clear()
        if self._unsub_revalidate is not None:
            self._unsub_revalidate()
            self._unsub_revalidate = None
        await self.push_certificate.async_close(mqtt)
        if self._publish_waiter is not None:
            await asyncio.shield(self._publish_waiter)
        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)
        await self.activity.async_flush()
        await super().async_shutdown()


def cert_file_paths(
    hass: HomeAssistant, entry_id: str, alternate: bool = False
) -> tuple[str, str]:
    """The entry has two private slots so preparing a candidate never overwrites its peer."""
    suffix = ".renewal" if alternate else ""
    base = hass.config.path(".storage", f"{DOMAIN}_{entry_id}{suffix}")
    return f"{base}.crt", f"{base}.key"


def _write_private(path: str, content: str) -> None:
    """Write a file only its owner can read, replacing any previous content."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(content)
    # An existing file keeps its old mode when re-opened, so tighten it explicitly.
    os.chmod(path, 0o600)


async def async_cleanup_entry_storage(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the capability cache and the push certificate belonging to an entry."""
    store: Store[dict[str, Any]] = Store(
        hass, CAPABILITY_STORAGE_VERSION, f"{CAPABILITY_STORAGE_KEY}_{entry_id}"
    )
    await store.async_remove()
    await activity_store(hass, entry_id).async_remove()
    paths = (*cert_file_paths(hass, entry_id), *cert_file_paths(hass, entry_id, True))
    await hass.async_add_executor_job(_remove_files, paths)


def _remove_files(paths: Iterable[str]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _gating_tokens() -> frozenset[str]:
    """Every capability token some registry descriptor gates on.

    Used to decide whether a newly discovered status key can change the entity set — most
    cannot, and reloading the entry for those would be pure churn.
    """
    tokens: set[str] = set()
    for category in CATEGORIES.values():
        for spec_field in fields(category):
            value = getattr(category, spec_field.name, None)
            if not isinstance(value, tuple):
                continue
            for spec in value:
                for attribute in ("capability", "options_from_capability"):
                    token = getattr(spec, attribute, None)
                    if token:
                        tokens.add(token)
                tokens.update(getattr(spec, "requires_any", ()) or ())
    return frozenset(tokens)


def _push_address(topic: str, region: str) -> tuple[str | None, PushChannel | None]:
    """Accept only the subscribed topic shape and the fixed vendor channel names."""
    parts = topic.split("/")
    prefix = f"{region}_"
    if (
        len(parts) != 3
        or parts[0] != region
        or not parts[1].startswith(prefix)
        or parts[2] not in MQTT_CHANNELS
    ):
        return None, None
    thing_code = parts[1][len(prefix):]
    return thing_code or None, cast(PushChannel, parts[2])
