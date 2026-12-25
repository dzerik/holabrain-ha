"""Keep diagnostic exports and debug responses from exposing account material."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import Any

from .aiodollin.redact import pseudonym, redact_path
from .aiodollin.trace import TraceEvent, body_trace_allowed, trace_resource

# These names apply at any nesting depth, including fields the integration does not model.
TO_REDACT = {
    "access_token",
    "accessToken",
    "account",
    "address",
    "applianceCode",
    "barcode",
    "bssid",
    "certificatePem",
    "deviceId",
    "device_id",
    "email",
    "gatewayId",
    "ip",
    "latitude",
    "longitude",
    "mac",
    "macAddress",
    "mobile",
    "password",
    "phone",
    "privateKey",
    "refreshToken",
    "serialNumber",
    "session",
    "sn",
    "ssid",
    "thingCode",
    "token",
    "uid",
    "userId",
    "wifi_password",
    "wifiName",
}

_MASK = "**REDACTED**"


def _normalized_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


_DEBUG_PRIVATE_KEYS = {_normalized_key(key) for key in TO_REDACT} | {
    "apikey",
    "appkey",
    "appsecret",
    "authorization",
    "authtoken",
    "certificate",
    "clientsecret",
    "credential",
    "credentials",
    "key",
    "passwd",
    "pem",
    "publickey",
    "pwd",
    "applianceid",
    "btmac",
    "clientid",
    "location",
    "resourceid",
    "serial",
    "thingid",
    "username",
}


def _unicode_text(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeError:
        return "<invalid Unicode text>"
    return value


def redact_debug_value(value: object) -> object:
    """Detach JSON and bound traversal before storing or returning untrusted cloud data."""
    def walk(item: object, depth: int) -> object:
        if depth > 16:
            return "<depth limit>"
        if isinstance(item, Mapping):
            result = {}
            for index, (key, child) in enumerate(item.items()):
                if index >= 1000:
                    result["<truncated>"] = True
                    break
                name = str(key)
                normalized = _normalized_key(name)
                private = (
                    normalized in _DEBUG_PRIVATE_KEYS
                    or normalized.endswith(("token", "password", "secret", "privatekey"))
                    or normalized.startswith("certificate")
                )
                safe_name = _MASK if "-----BEGIN " in name else _unicode_text(name[:256])
                result[safe_name] = _MASK if private else walk(child, depth + 1)
            return result
        if isinstance(item, (list, tuple)):
            result = [walk(child, depth + 1) for child in item[:1000]]
            if len(item) > 1000:
                result.append("<item limit>")
            return result
        if isinstance(item, str):
            if "-----BEGIN " in item:
                return _MASK
            item = _unicode_text(item)
            if item.lstrip().startswith(("{", "[")):
                # The model dictionary nests its JSON document inside a JSON string.
                # Invalid/cut nested documents cannot safely supply a raw preview.
                if len(item) > 65536:
                    return "<oversized JSON string>"
                try:
                    nested = json.loads(item)
                except (ValueError, RecursionError):
                    return "<unparsed JSON text>"
                return json.dumps(walk(nested, depth + 1), ensure_ascii=False)
            return item if len(item) <= 16384 else item[:16384] + "<string limit>"
        if isinstance(item, float) and not math.isfinite(item):
            return None
        if item is None or isinstance(item, (bool, int, float)):
            return item
        return "<unsupported>"

    return walk(value, 0)


def json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def bound_debug_event(event: dict[str, Any], *, max_bytes: int = 8192) -> dict[str, Any]:
    safe = redact_debug_value(event)
    if len(json_bytes(safe)) > max_bytes:
        safe.pop("body", None)
        safe.update(truncated=True, body_omitted="size_limit")
    if len(json_bytes(safe)) > max_bytes:
        # Never cut serialized JSON or retain a partial raw body as a fallback.
        safe = {"kind": "truncated", "truncated": True, "reason": "event_size_limit"}
        if "id" in event:
            safe["id"] = event["id"]
    return safe


def safe_topic(topic: str) -> str:
    if re.fullmatch(r"topic-[a-f0-9]{12}", topic):
        return topic
    return "topic-" + hashlib.sha256(topic.encode("utf-8", errors="replace")).hexdigest()[:12]


def sanitize_trace(event: TraceEvent) -> dict[str, Any]:
    result = {
        "at": event.at.isoformat(), "transport": event.transport, "kind": event.kind,
        "direction": event.direction, "truncated": event.truncated,
        "level": "error" if event.kind == "error" or (event.status_code or 0) >= 400 else "debug",
    }
    for key in (
        "exchange_id", "status_code", "business_code", "elapsed_ms", "mid", "qos", "retain"
    ):
        value = getattr(event, key)
        if value is not None:
            result[key] = value
    if event.path is not None:
        path = event.path.split("?", 1)[0].split("#", 1)[0]
        resource = trace_resource(path)
        if resource and not re.fullmatch(r"appliance-[a-f0-9]{8}", resource):
            path = path.rsplit("/", 1)[0] + "/" + pseudonym(resource)
        result["path"] = redact_path(path)
    if event.topic is not None:
        result["topic"] = safe_topic(event.topic)
    if event.resource_id:
        result["device_ref"] = pseudonym(event.resource_id)
    if event.model and re.fullmatch(r"[A-Z0-9]{8}", event.model):
        result["model"] = event.model
    allowed = event.transport in ("mqtt", "sse") or (
        event.transport == "http" and body_trace_allowed(event.path or "")
    )
    if event.data is not None and allowed:
        result["data_size"] = event.data_size
        if event.truncated:
            result["body_format"] = "truncated"
        else:
            try:
                text = event.data.decode("utf-8")
            except UnicodeDecodeError:
                result["body_format"] = "binary"
            else:
                try:
                    result["body"] = json.loads(text)
                    result["body_format"] = "json"
                except (ValueError, RecursionError):
                    result["body_format"] = "text"
    return bound_debug_event(result)
