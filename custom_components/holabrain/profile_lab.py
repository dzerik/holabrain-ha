"""Entry-local, administrator controlled overlays for observed scalar fields."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .generated import _identity, _key, _parse, _text, profile_scope
from .generic import HIDDEN_LIFETIME_COUNTERS, generic_status_keys
from .registry import get_category, referenced_keys

_LOGGER = logging.getLogger(__name__)
_LOCK = f"{DOMAIN}_lab_lock"
_SENSITIVE = re.compile(
    r"address|latitude|longitude|location|phone|pass|wifi|pinCode|imei|uuid|credential|"
    r"(^|_)(id|ip|mac|sn)($|_)|Id$|Uid$|deviceCode|client|account|^serial|barcode",
    re.I,
)


def lab_store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, 1, f"{DOMAIN}.lab.{entry_id}", atomic_writes=True)


def _token(scope: dict) -> str:
    return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:24]


def _snapshot(device, state) -> dict[str, Any]:
    """Accept only short numeric data, never arbitrary appliance text or metadata."""
    category = get_category(device.device_type)
    blocked = referenced_keys(category) if category else set()
    values = {}
    if state is not None:
        for key in generic_status_keys(state.attributes):
            if key in blocked or key in HIDDEN_LIFETIME_COUNTERS or not _key(key):
                continue
            if _SENSITIVE.search(key) or not scalar(state.get(key)):
                continue
            values[key] = state.get(key)
    return values


def scalar(value: Any) -> bool:
    if type(value) is bool:
        return True
    if isinstance(value, str) and not re.fullmatch(r"-?\d{1,10}(?:\.\d{1,6})?", value):
        return False
    return (
        type(value) in (str, int, float)
        and abs(float(value) if isinstance(value, str) else value) <= 1e9
    )


def _valid_scope(device) -> bool:
    try:
        _parse({"schema": 1, "device": profile_scope(device), "entities": {}, "pending": []})
    except (ValueError, TypeError, KeyError):
        return False
    return True


def _defaults() -> dict:
    return {"automatic": False, "overlays": {}}


class LabSettings:
    """Never modify hand-written manifests or inherit commands from a catalog."""

    def __init__(self, value: dict | None = None) -> None:
        self.value = value or {"revision": "0", "current": _defaults()}
        self.current = self.value["current"]

    def entries(self, device, state, manual: dict) -> dict:
        if not (self.current["automatic"] or self.current["overlays"]):
            return manual
        if not _valid_scope(device):
            return manual
        names = self.current["overlays"].get(_token(profile_scope(device)), {})
        result = dict(manual)
        for key in _snapshot(device, state):
            if key in manual:
                if key in names and manual[key]["platform"] == "sensor":
                    result[key] = {**manual[key], "name": names[key]}
            elif key in names or self.current["automatic"]:
                result[key] = {
                    "platform": "sensor",
                    "name": names.get(key, key),
                    "when": {},
                    "managed": True,
                }
        return result

    def change(self, action: str, scope: str, fields: dict, automatic: bool | None) -> dict:
        if action == "rollback":
            if "previous" not in self.value:
                raise ValueError("No previous selection")
            return {"revision": uuid4().hex, "current": self.value["previous"]}
        overlays = self.current["overlays"].copy()
        if fields:
            overlays[scope] = fields
        else:
            overlays.pop(scope, None)
        current = {
            "automatic": self.current["automatic"] if automatic is None else automatic,
            "overlays": overlays,
        }
        return {"revision": uuid4().hex, "current": current, "previous": self.current}


def _targets(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        coordinator = entry.runtime_data.coordinator
        profiles = coordinator.generated_profiles
        settings = profiles.lab
        groups: dict[str, dict] = {}
        for code, device in coordinator.devices.items():
            state = (coordinator.data or {}).get(code)
            if not _valid_scope(device):
                continue
            ident = _identity(device)
            manual = profiles.profiles.get(ident, profiles.profiles.get((*ident[:3], None), {}))
            if manual is None:
                continue  # Conflicting files must be resolved by their owner.
            scope = profile_scope(device)
            token = _token(scope)
            group = groups.setdefault(
                token,
                {
                    "target": f"{entry.entry_id}.{token}",
                    "revision": settings.value["revision"],
                    "automatic": settings.current["automatic"],
                    "rollback": "previous" in settings.value,
                    "device": scope,
                    "name": device.name or device.model,
                    "count": 0,
                    "fields": {},
                    "selected": settings.current["overlays"].get(token, {}),
                    "platforms": {k: spec["platform"] for k, spec in manual.items()},
                },
            )
            group["count"] += 1
            for key, value in _snapshot(device, state).items():
                if key in manual and manual[key]["platform"] != "sensor":
                    continue
                source = (
                    "managed"
                    if key in group["selected"]
                    else "file"
                    if key in manual
                    else "automatic"
                    if group["automatic"]
                    else "observed"
                )
                group["fields"][key] = {
                    "name": group["selected"].get(key, manual.get(key, {}).get("name", key)),
                    "source": source,
                    "value": value if group["count"] == 1 else None,
                }
        for token, group in groups.items():
            if group["count"] > 1:
                for field in group["fields"].values():
                    field["value"] = None
            yield entry, token, group


def _report(root: Path, entry_id: str, device: dict) -> dict | None:
    """Files are local admin reports, never a source of HA entity definitions."""
    directory = root / entry_id
    if root.is_symlink() or directory.is_symlink() or not directory.is_dir():
        return None
    found = None
    for path in sorted(directory.glob("*.json"))[:128]:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024**2:
                continue
            data = json.loads(path.read_bytes())
            if data.get("format") != "holabrain.lab/v1" or data.get("device") != device:
                continue
            json.dumps(data, allow_nan=False)
            if found is not None:
                raise RuntimeError("Duplicate laboratory reports")
            found = data
        except (ValueError, RecursionError, AttributeError, OSError):
            continue
    return found


async def _change(hass: HomeAssistant, msg: dict) -> dict:
    action = msg["action"]
    target = next((t for t in _targets(hass) if msg.get("target") == t[2]["target"]), None)
    if target is None:
        raise ValueError("Model is no longer available")
    entry, scope, group = target
    if group["revision"] != msg.get("revision"):
        raise ValueError("Refresh the laboratory before editing")
    if action == "report":
        root = Path(hass.config.path("holabrain_laboratory"))
        try:
            result = await hass.async_add_executor_job(
                _report, root, entry.entry_id, group["device"]
            )
        except RuntimeError as err:
            raise ValueError("Choose one report per device scope") from err
        return {"report": result}
    fields = msg.get("fields")
    if action == "rollback":
        fields = {}
    if (
        not isinstance(fields, dict)
        or len(fields) > 256
        or not all(
            _key(key)
            and _text(name)
            and name.strip()
            and (key in group["fields"] or key in group["selected"])
            for key, name in fields.items()
        )
    ):
        raise ValueError("Select observed fields with nonempty labels")
    settings = entry.runtime_data.coordinator.generated_profiles.lab
    updated = settings.change(action, scope, fields, msg.get("automatic"))
    if action == "preview":
        platforms = group["platforms"].copy()
        for key in group["fields"]:
            if key in fields or updated["current"]["automatic"]:
                platforms.setdefault(key, "sensor")
        return {
            "card": {
                "type": "custom:holabrain-card",
                "profile": {
                    "schema": 1,
                    "device": group["device"],
                    "fields": platforms,
                },
            },
            "count": group["count"],
        }
    store = lab_store(hass, entry.entry_id)
    await store.async_save(updated)
    try:
        if not await hass.config_entries.async_reload(entry.entry_id):
            raise ValueError("Entry reload failed")
    except Exception as exc:
        await store.async_save(settings.value)
        _LOGGER.warning("Restored prior laboratory settings after failed reload")
        await hass.config_entries.async_reload(entry.entry_id)
        raise ValueError("Could not reload the integration") from exc
    return {"revision": updated["revision"]}


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/laboratory",
        vol.Required("action"): vol.In(("list", "report", "preview", "apply", "rollback")),
        vol.Optional("target"): str,
        vol.Optional("revision"): str,
        vol.Optional("automatic"): bool,
        vol.Optional("fields"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def laboratory(hass: HomeAssistant, connection, msg: dict) -> None:
    """Load state locally. An explicit installation reloads only the selected account."""
    try:
        async with hass.data.setdefault(_LOCK, asyncio.Lock()):
            result = (
                {"targets": [group for _, _, group in _targets(hass)]}
                if msg["action"] == "list"
                else await _change(hass, msg)
            )
        connection.send_result(msg["id"], result)
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid_selection", str(exc))
