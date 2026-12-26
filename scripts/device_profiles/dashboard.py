"""Export an offline profile inspector and a native, explicitly bound Lovelace card."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .interface import captions, clean_rows

_SENSORS = ("sensor", "binary_sensor")
_CONTROLS = ("switch", "number", "select")
_OBJECT_ID = r"[a-z0-9]+(?:_[a-z0-9]+)*"
_HINT = (
    "Откройте index.html и укажите идентификаторы существующих сущностей Home Assistant. "
    "Затем скачайте обновлённый card.json."
)


def _domains(prop: dict) -> tuple[str, ...]:
    """Unmodelled fields may only point at an existing read-only sensor."""
    if prop.get("conflicts") or prop.get("access") == ["write"]:
        return ()
    platform = prop.get("platform")
    if platform is None:
        return _SENSORS
    if platform in _SENSORS:
        return (platform,)
    if (
        platform in _CONTROLS
        and prop.get("verification") == "confirmed"
        and "write" in prop.get("access", ())
    ):
        return (platform,)
    return ()


def _field(key: str, prop: dict, entity: str | None) -> dict:
    """Project schema metadata only. In particular never embed samples or raw frames."""
    domains = _domains(prop)
    if entity is not None:
        if not isinstance(entity, str):
            raise ValueError(f"Некорректный entity_id для {key}")
        domain, _, object_id = entity.partition(".")
        if domain not in domains or not re.fullmatch(_OBJECT_ID, object_id) or len(entity) > 255:
            raise ValueError(f"Недопустимый entity_id для {key}")
    limits = prop.get("range") or {}
    return {
        "key": key,
        "name": prop.get("name") or key,
        "type": prop.get("type"),
        "unit": prop.get("unit"),
        "range": {k: limits[k] for k in ("min", "max", "step") if k in limits},
        "options": prop.get("options") or {},
        "inference": prop.get("inference", {}),
        "when": prop.get("when") or {},
        "on": prop.get("on"),
        "off": prop.get("off"),
        "access": prop.get("access", []),
        "verification": prop.get("verification", "discovered"),
        "sources": [
            {k: s[k] for k in ("kind", "evidence", "level", "access") if k in s}
            for s in prop.get("sources", [])
        ],
        "conflicts": prop.get("conflicts", []),
        "platform": prop.get("platform"),
        "domains": domains,
        "entity": entity,
    }


def export_dashboard(
    profile: dict, out: Path, entities: dict[str, str] | None = None, *, locale: str | None = None
) -> None:
    """Write a self-contained HTML inspector and card. No HA connection is made."""
    device = profile["device"]
    title = f"HolaBrain · {device.get('model') or device['type']}"
    properties = profile["properties"]
    if entities is None:
        entities = {}
    if not isinstance(entities, dict) or entities.keys() - properties.keys():
        raise ValueError("Укажите соответствия между полями профиля и entity_id")
    fields = [_field(k, p, entities.get(k)) for k, p in sorted(properties.items())]
    rows = clean_rows(profile.get("interface", []), set(properties))
    localized = captions(rows, locale)
    for field in fields:
        if field["key"] in localized:
            field["name"] = localized[field["key"]]
    if any(v is None for v in entities.values()) or len(set(entities.values())) != len(entities):
        raise ValueError("Каждому полю нужен отдельный entity_id")

    # Disable the default switch shortcut on the icon. Commands from a profile
    # are research data and never become Lovelace service calls.
    tile = {"type": "tile", "icon_tap_action": {"action": "none"}}
    cards = [{**tile, "entity": f["entity"], "name": f["name"]} for f in fields if f["entity"]]
    template = {"type": "grid", "title": title, "columns": 1, "square": False}
    hint = {"type": "markdown", "content": _HINT}
    if not any(f["domains"] for f in fields):
        hint["content"] = (
            "Нет полей для привязки. Откройте index.html, чтобы изучить профиль "
            "и проверить возможные конфликты."
        )
    card = {**template, "cards": cards or [hint]}
    behavior = profile.get("behavior", {})
    axes = {}
    for state in behavior.get("states", {}).values():
        if isinstance(state, dict) and state.get("axis") and state.get("name"):
            axes.setdefault(state["axis"], []).append(state["name"])
    data = {
        "template": template,
        "hint": hint,
        "tile": tile,
        "objectId": _OBJECT_ID,
        "device": {k: device.get(k) for k in ("model", "type", "subtype")},
        "fields": fields,
        "interface": rows,
        "locale": locale,
        "learning": profile.get("learning"),
        "links": profile.get("links", []),
        "formulas": profile.get("formulas", []),
        "recipes": profile.get("recipes", []),
        "warnings": profile.get("warnings", []),
        "axes": axes,
        "rules": [
            {k: rule.get(k) for k in ("target", "guard", "kind", "predicate")}
            for rule in behavior.get("rules", [])
            if isinstance(rule, dict) and rule.get("target")
        ],
        "transitions": [
            {
                k: t.get(k)
                for k in ("source", "target", "event", "guard", "kind", "checks", "order", "writes")
            }
            for t in behavior.get("transitions", [])
            if isinstance(t, dict)
        ],
        "commands": [
            {k: c.get(k) for k in ("action", "fields", "source", "requires", "evidence")}
            for c in profile.get("commands", [])
        ],
        "behavior": {k: len(behavior.get(k, ())) for k in ("states", "rules", "transitions")},
    }
    # The HTML tokenizer still recognizes </script> inside application/json.
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    here = Path(__file__).parent
    html = (here / "dashboard.html").read_text(encoding="utf-8")
    # Bundle only our own interpreter. Keep plugin input inside the escaped JSON block.
    engine = (here.parent / "plugin_fsm/simulator.mjs").read_text(encoding="utf-8")
    engine += (here / "offline.mjs").read_text(encoding="utf-8")
    engine = re.sub(r"^import .*?;$", "", engine, flags=re.MULTILINE)
    html = html.replace("@@ENGINE@@", engine.replace("export function ", "function "))
    html = html.replace("@@CONTROLS@@", (here / "controls.js").read_text(encoding="utf-8"))
    html = html.replace("@@SCREENS@@", (here / "screens.js").read_text(encoding="utf-8"))
    (out / "index.html").write_text(html.replace("@@PROFILE@@", payload), encoding="utf-8")
    (out / "card.json").write_text(
        json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
