"""Keep diagnostic exports and debug responses from exposing account material."""

from __future__ import annotations

from collections.abc import Mapping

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
}


def redact_debug_value(value: object) -> object:
    """Return a detached JSON value with normalized secret fields and PEM hidden."""
    if isinstance(value, Mapping):
        return {
            str(key): _MASK
            if _normalized_key(str(key)) in _DEBUG_PRIVATE_KEYS
            else redact_debug_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_debug_value(item) for item in value]
    if isinstance(value, str):
        return _MASK if "-----BEGIN " in value else value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "<unsupported>"
