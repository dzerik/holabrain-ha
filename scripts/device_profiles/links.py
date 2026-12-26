"""Read-only hypotheses across status, codec arguments and cloud capabilities.

Names and shared UI context suggest a link. Only varying, synchronous observations
can support one, and even a supported link says nothing about write access.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations, pairwise, product

from .model import valid_key

_PREFIX = {"status": "", "codec": "lua.", "cloud": "cloud."}
_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+")
_MODULE = re.compile(r"((?:[0-9a-f]{12} · )?)\b(metro|webpack) module (\d+)\b")


def _words(key: str) -> tuple[str, ...]:
    return tuple(word.lower() for word in _WORDS.findall(key))


def _name_match(left: str, right: str) -> str | None:
    if left == right:
        return "Точное совпадение имён"
    a, b = _words(left), _words(right)
    if "".join(a) == "".join(b):
        return "Совпадение без учёта регистра и разделителей"
    if sorted(a) == sorted(b) and not any(word.isdigit() for word in a):
        return "Одинаковые слова в другом порядке"
    # Keep qualifiers and indexes such as zone1/zone2 and min/max significant.
    core_a, core_b = (re.sub(r"(status|state)$", "", "".join(w)) for w in (a, b))
    if core_a == core_b and len(core_a) >= 3:
        return "Совпадение основы без суффикса state или status"
    if (
        len(a) == len(b) == 1
        and min(len(left), len(right)) >= 4
        and abs(len(left) - len(right)) >= 3
        and (a[0].startswith(b[0]) or b[0].startswith(a[0]))
    ):
        return "Возможное сокращение одного слова"
    return None


def _scalar(value: object) -> Decimal | str | None:
    """Compare numeric strings without rounding or conflating booleans with 0/1."""
    if type(value) is bool:
        return str(value).lower()
    if type(value) is float and not math.isfinite(value):
        return None
    if type(value) not in (int, float, str):
        return None
    raw = str(value)
    if not raw.strip() or len(raw) > 128:
        return None
    if type(value) is not str or re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", raw):
        return Decimal(raw)
    return raw


def _observations(pairs: list[dict] | None) -> dict[str, dict[int, Decimal | str]]:
    series = defaultdict(dict)
    if pairs is None:
        return series
    if not isinstance(pairs, list):
        raise ValueError("Expected a list of paired observations")
    for index, pair in enumerate(pairs):
        if not isinstance(pair, dict) or pair.keys() - _PREFIX.keys():
            raise ValueError("Expected paired status, codec or cloud objects")
        for channel, values in pair.items():
            if not isinstance(values, dict):
                raise ValueError("Expected a flat object for each observed channel")
            for key, value in values.items():
                if valid_key(key) and (scalar := _scalar(value)) is not None:
                    series[_PREFIX[channel] + key][index] = scalar
    return series


def _fields(profile: dict, series: dict) -> list[list[str]]:
    caps = profile.get("capabilities", {})
    params = caps.get("params", {})
    features = [*caps.get("features", []), *caps.get("config_keys", []), *params]
    if isinstance(config := params.get("sn8Config"), dict):
        features.extend(config)
    names = {f"cloud.{k}" for k in features if valid_key(k) and k != "sn8Config"}
    names.update(profile.get("properties", {}))
    names.update(series)
    return [
        sorted(k for k in names if k.startswith(prefix) and valid_key(k.removeprefix(prefix)))
        for prefix in _PREFIX.values()
    ]


def _context(prop: dict) -> set[tuple[str, str, str]]:
    # Module numbers can repeat across different bundles in the same profile.
    return {
        match.groups()
        for source in prop.get("sources", [])
        if source.get("kind") == "javascript_probe"
        and (match := _MODULE.search(source.get("evidence", "")))
    }


def _origin(key: str, prop: dict, caps: dict) -> list[str]:
    """Distinguish a plugin reference from seeing the actual codec or cloud data."""
    notes = []
    if key.startswith("cloud."):
        feature = key.removeprefix("cloud.")
        if feature in caps.get("config_keys", []):
            notes.append("Ключ конфигурации из JS плагина")
        params = caps.get("params", {})
        config = params.get("sn8Config")
        if (
            feature in caps.get("features", [])
            or feature in params
            or (isinstance(config, dict) and feature in config)
        ):
            notes.append("Признак из облачного описания модели")
    if key.startswith("lua."):
        kinds = {source.get("kind") for source in prop.get("sources", [])}
        if "weex" in kinds:
            notes.append("Аргумент вызова из Weex")
        if "lua" in kinds:
            notes.append("Поле найдено при анализе Lua")
        if "lua_probe" in kinds:
            notes.append("Поле обнаружено при пробном запуске Lua")
    return notes


def _conflict(a: dict, b: dict) -> str | None:
    if a.get("conflicts") or b.get("conflicts"):
        return "Противоречия в описании свойства"
    if a.get("unit") and b.get("unit") and a["unit"] != b["unit"]:
        return "Разные единицы измерения"
    types = {a.get("type", "unknown"), b.get("type", "unknown")}
    if len(types) > 1 and "unknown" not in types and types != {"number", "integer"}:
        return "Разные типы свойств"
    if a.get("options") and b.get("options") and not a["options"].keys() & b["options"].keys():
        return "Нет общих кодов вариантов"
    return None


def _compare(left: str, right: str, profile: dict, series: dict) -> dict | None:
    name = _name_match(left.split(".")[-1], right.split(".")[-1])
    a, b = series.get(left, {}), series.get(right, {})
    # Intersect by snapshot index. Zipping sparse series would shift missing readings.
    indexes = sorted(a.keys() & b.keys())
    values = [a[i] for i in indexes]
    distinct = len(set(values))
    changes = sum(first != second for first, second in pairwise(values))
    mismatches = sum(a[i] != b[i] for i in indexes)
    varying = len(indexes) >= 3 and distinct >= 2
    if not name and (mismatches or not varying or changes < 2):
        return None

    evidence = [name] if name else []
    props, caps = profile.get("properties", {}), profile.get("capabilities", {})
    first, second = props.get(left, {}), props.get(right, {})
    evidence.extend(_origin(left, first, caps))
    evidence.extend(_origin(right, second, caps))
    for _, runtime, module in sorted(_context(first) & _context(second)):
        evidence.append(f"Общий модуль {runtime} {module}")
    if indexes:
        evidence.append(
            f"Совпадений в парах {len(indexes) - mismatches} из {len(indexes)}, "
            f"разных значений слева {distinct}, изменений {changes}"
        )
    conflict = _conflict(first, second)
    if conflict:
        evidence.append(conflict)
    if mismatches:
        evidence.append("Значения в одновременных наблюдениях расходятся")
    confidence = "supported" if varying else "candidate"
    if conflict or mismatches:
        confidence = "conflict"
    return {"left": left, "right": right, "confidence": confidence, "evidence": evidence}


def infer_links(profile: dict, pairs: list[dict] | None = None) -> list[dict]:
    """Return deterministic hypotheses. Never promote a property or store paired values."""
    series = _observations(pairs)
    links = []
    # A status key can match both a cloud feature and a Lua argument independently.
    for left, right in combinations(_fields(profile, series), 2):
        group = [link for a, b in product(left, right) if (link := _compare(a, b, profile, series))]
        counts = Counter(
            link[side]
            for link in group
            if link["confidence"] != "conflict"
            for side in ("left", "right")
        )
        for link in group:
            alternatives = counts[link["left"]] > 1 or counts[link["right"]] > 1
            if link["confidence"] != "conflict" and alternatives:
                link["confidence"] = "ambiguous"
                link["evidence"].append("Есть другие соответствия между этими источниками")
        links.extend(group)
    return links
