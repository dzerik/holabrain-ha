"""Versioned evidence model. A discovery never authorizes an HA write."""

import json
import re
from pathlib import Path
from typing import Any

LEVELS = ("discovered", "described", "reproduced", "observed", "confirmed")
TYPES = {"unknown", "boolean", "integer", "number", "string", "enum"}
PLATFORMS = {"sensor", "binary_sensor", "number", "select", "switch"}
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")
_PRIVATE = re.compile(
    r"password|secret|token|username|account|credential|serial|macAddress|thingCode|"
    r"applianceCode|applianceId|deviceId|deviceSN|ssid|mobilePhone|email|^sn$|^ip$|"
    r"clientId|userId|apiKey|accessKey|privateKey|^imei$|^uuid$",
    re.I,
)


def valid_key(key: Any) -> bool:
    """Drop identifiers and personal data at ingestion, including from raw HA snapshots."""
    envelope = {"messageNo", "clientId", "timeStamp", "online", "deviceType", "thingCode"}
    return (
        isinstance(key, str)
        and bool(_KEY.fullmatch(key))
        and not _PRIVATE.search(key.replace("_", ""))
        and key not in envelope
    )


def device_id(
    kind: str, model: str | None = None, subtype: str | None = None, protocol: int | None = None
) -> dict:
    if not isinstance(kind, str) or not re.fullmatch(r"0[xX][a-fA-F0-9]{2}", kind):
        raise ValueError("Expected type 0xNN")
    if model is not None and (
        not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9]{8}", model)
    ):
        raise ValueError("Expected an eight-character model (sn8)")
    if subtype is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", str(subtype)):
        raise ValueError("Invalid subtype")
    if protocol is not None and (type(protocol) is not int or protocol < 0):
        raise ValueError("Invalid protocol")
    return {
        "type": "0x" + kind[2:].upper(),
        "model": model,
        "subtype": None if subtype is None else str(subtype),
        "protocol": protocol,
    }


def read_json(path: Path) -> Any:
    def pairs(items: list) -> dict:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError(f"{path.name}: duplicate JSON key")
        return result

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    json.dumps(data, allow_nan=False)
    return data


def write_json(path: Path, data: Any) -> None:
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        file.write("\n")


class Profile:
    """One exact appliance identity. Codec arguments live in their own namespace."""

    def __init__(self, device: dict) -> None:
        self.data = {
            "schema": 1,
            "device": device_id(
                device["type"], device.get("model"), device.get("subtype"), device.get("protocol")
            ),
            "properties": {},
            "behavior": {"states": {}, "rules": [], "transitions": []},
            "commands": [],
            "capabilities": {},
            "artifacts": {},
            "warnings": [],
        }

    def note(
        self,
        key: str,
        kind: str,
        evidence: str,
        *,
        access: str = "read",
        level: str = "discovered",
        codec: bool = False,
    ) -> dict | None:
        if not valid_key(key):
            return None
        if access not in {"read", "write"} or level not in LEVELS:
            raise ValueError("Invalid evidence")
        name = "lua." + key if codec else key
        prop = self.data["properties"].setdefault(
            name,
            {
                "name": key,
                "type": "unknown",
                "access": [],
                "unit": None,
                "range": None,
                "options": {},
                "verification": "discovered",
                "platform": None,
                "sources": [],
                "conflicts": [],
            },
        )
        if access not in prop["access"]:
            prop["access"] = sorted([*prop["access"], access])
        if LEVELS.index(level) > LEVELS.index(prop["verification"]):
            prop["verification"] = level
        source = {"kind": kind, "evidence": evidence, "access": access, "level": level}
        if source not in prop["sources"]:
            prop["sources"].append(source)
        return prop

    def command(
        self,
        action: str,
        fields: list[str],
        source: str,
        evidence: str,
        requires: list[str] | None = None,
        **extra: Any,
    ) -> None:
        self.data["commands"].append(
            {
                "action": action,
                "fields": sorted(set(fields)),
                "source": source,
                "evidence": evidence,
                "requires": sorted(set(requires or [])),
                **extra,
            }
        )


def validate(profile: dict) -> None:
    """Reject invalid or inconsistent persisted profiles before export or comparison."""
    if (
        type(profile.get("schema")) is not int
        or profile["schema"] != 1
        or not isinstance(profile.get("properties"), dict)
    ):
        raise ValueError("Unsupported profile")
    for section, typ in (
        ("capabilities", dict),
        ("artifacts", dict),
        ("commands", list),
        ("warnings", list),
        ("behavior", dict),
    ):
        if not isinstance(profile.get(section), typ):
            raise ValueError(f"Invalid {section}")
    for section, typ in (("states", dict), ("rules", list), ("transitions", list)):
        if not isinstance(profile["behavior"].get(section), typ):
            raise ValueError(f"Invalid {section}")
    if Profile(profile["device"]).data["device"] != profile["device"]:
        raise ValueError("Noncanonical identity")
    for key, prop in profile["properties"].items():
        if not valid_key(key.removeprefix("lua.")) or prop["type"] not in TYPES:
            raise ValueError("Invalid property")
        if prop["verification"] not in LEVELS or not prop["sources"] or not prop["access"]:
            raise ValueError("Missing evidence")
        if set(prop["access"]) - {"read", "write"}:
            raise ValueError("Unknown access")
        if set(prop["access"]) != {s["access"] for s in prop["sources"]} or prop[
            "verification"
        ] != max((s["level"] for s in prop["sources"]), key=LEVELS.index):
            raise ValueError("Inconsistent evidence")
        platform = prop["platform"]
        if platform is None:
            continue
        if (
            platform not in PLATFORMS
            or prop["conflicts"]
            or key.startswith("lua.")
            or not profile["device"]["model"]
            or "read" not in prop["access"]
            or prop["verification"] not in ("observed", "confirmed")
        ):
            raise ValueError(f"{key}: insufficient evidence for HA")
        if platform in ("number", "switch", "select") and (
            prop["verification"] != "confirmed" or "write" not in prop["access"]
        ):
            raise ValueError(f"{key}: unverified control")
    json.dumps(profile, allow_nan=False)
