"""Offline application screens. Presentation metadata never enables a device capability."""

import hashlib
import re
from collections import Counter, defaultdict
from pathlib import Path

_LOCALE = re.compile(r"[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,2}")
_PRIVATE = re.compile(
    r"@|://|www\.|[\x00-\x1f<>]|[0-9]{9}|[A-F0-9]{24}|password|secret|credential|token", re.I
)
_JS = re.compile(r"(?:[\w-]+/){0,12}[\w-][\w .-]{0,88}\.js")
_KINDS = {"group", "screen", "field", "option", "program"}


def _short(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 96 or _PRIVATE.search(value):
        return ""
    return " ".join(value.split())


def clean_rows(rows: list[dict], keys: set[str]) -> list[dict]:
    """Only keep bounded captions, known property references and source coordinates."""
    result = []
    seen = set()
    for item in rows:
        kind = item.get("kind")
        at = item.get("at", {})
        if kind not in _KINDS or any(
            type(at.get(k)) is not int or at[k] < 0 for k in ("line", "column")
        ):
            continue
        location = {k: at[k] for k in ("line", "column")}
        if (
            isinstance(at.get("file"), str)
            and _JS.fullmatch(at["file"])
            and not _PRIVATE.search(at["file"])
        ):
            location["file"] = at["file"]
        if type(at.get("module")) is int:
            location["module"] = at["module"]
        labels = {}
        for lang, text in item.get("labels", {}).items():
            lang = lang.replace("_", "-")
            if _LOCALE.fullmatch(lang) and (name := _short(text)):
                labels[lang] = name
        key = item.get("key")
        key = key if key in keys else ""
        screen = _short(item.get("screen"))
        group = _short(item.get("group"))
        code = item.get("code")
        code = _short(str(code)) if type(code) in (str, int, float) else ""
        if not (key or labels or (kind in ("group", "screen") and (group or screen))):
            continue
        token = (screen, group, kind, key, code, tuple(sorted(labels.items())))
        if token in seen:
            continue
        seen.add(token)
        result.append(
            dict(
                kind=kind,
                screen=screen,
                group=group,
                key=key,
                code=code,
                labels=labels,
                at=location,
            )
        )
    return result


def _weex_files(folder: Path, source: bytes, profile: dict) -> dict[str, bytes]:
    """Use only the sibling screens included in the hash-checked analysis graph."""
    files = {"weex.js": source}
    for alias, name in profile.get("screen_paths", {}).items():
        if not _JS.fullmatch(name) or _PRIVATE.search(name):
            raise ValueError("Unsafe screen path")
        path = folder / name
        if (
            path.resolve() != folder.resolve() / name
            or not path.is_file()
            or path.stat().st_size > 16 * 1024 * 1024
        ):
            raise ValueError("Missing or invalid Weex screen")
        data = source if name == "weex.js" else path.read_bytes()
        if hashlib.sha256(data).hexdigest() != profile["artifacts"][alias]:
            raise ValueError("Graph and Weex screens differ")
        files[name] = data
    return files


def build_interface(profile: dict, plugin: Path, source: bytes) -> list:
    """Keep the original screen order. A bound control may appear on several screens."""
    keys = set(profile["properties"])
    if plugin.is_dir():
        plugin = next(plugin.glob("T*/weex.js"), plugin / "index.android.bundle")
    if plugin.name == "weex.js":
        from .weex_ui import extract_weex_ui

        files = _weex_files(plugin.parent, source, profile)
        rows = extract_weex_ui(files, keys)
    else:
        from .metro_ui import extract_metro_ui

        rows = extract_metro_ui(source, keys)
    return clean_rows(rows, keys)


def captions(rows: list[dict], locale: str | None) -> dict[str, str]:
    """A card can opt into a unique, exact field title. Never use program names for it."""
    if not locale:
        return {}
    if not _LOCALE.fullmatch(locale):
        raise ValueError("Invalid locale")
    labels = defaultdict(set)
    for row in rows:
        if row["kind"] == "field" and row["key"] and locale in row["labels"]:
            labels[row["key"]].add(row["labels"][locale])
    return {k: next(iter(v)) for k, v in labels.items() if len(v) == 1}


def interface_summary(rows: list[dict]) -> dict:
    return {
        "screens": len({r["screen"] for r in rows if r["screen"]}),
        "groups": len({(r["screen"], r["group"]) for r in rows if r["group"]}),
        "fields": len({r["key"] for r in rows if r["key"]}),
        "programs": len(
            {
                (r["group"], r["code"], tuple(sorted(r["labels"].items())))
                for r in rows
                if r["kind"] == "program"
            }
        ),
        "captions": dict(Counter(lang for r in rows for lang in r["labels"])),
        "rows": len(rows),
    }
