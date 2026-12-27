"""Explore uncertain profile fields without granting any permissions."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path

from .model import TYPES, read_json, valid_key, validate, write_json

_LIMIT = 512 * 1024
_SOURCES = {
    "graph",
    "js",
    "state_axis",
    "weex",
    "lua",
    "lua_probe",
    "javascript_probe",
    "status",
    "trace",
    "http",
    "sse",
    "cloud",
}
# The model gets vocabulary matches only. Even a well-formed identifier, translated
# caption or source coordinate may contain a private device name or a local path.
_TAGS = {
    "temperature": {"temperature", "temp", "температура"},
    "power": {"power", "питание", "включение"},
    "time": {"time", "timer", "remaining", "время", "таймер", "остаток"},
    "mode": {"mode", "режим", "program", "программа"},
    "fan": {"fan", "speed", "вентилятор", "скорость"},
    "lock": {"lock", "блокировка"},
    "water": {"water", "вода", "воды"},
    "error": {"error", "fault", "ошибка"},
    "state": {"state", "status", "статус", "состояние"},
    "target": {"target", "set", "целевая"},
    "measured": {"real", "actual", "current", "измеренная"},
    "wash": {"wash", "мойка", "мойки", "стирка"},
    "rinse": {"rinse", "ополаскивание", "полоскание"},
    "dry": {"dry", "drying", "сушка"},
    "humidity": {"humidity", "влажность"},
    "storage": {"storage", "storagestate", "хранение"},
    "level": {"level", "уровень"},
    "uv": {"uv", "ультрафиолет"},
    "intensity": {"strength", "intensity", "интенсивность"},
    "diy": {"diy", "custom", "пользовательская"},
    "door": {"door", "дверца"},
}
_LINKS = {
    "candidate": "Возможное соответствие пока не проверено на разных значениях.",
    "ambiguous": "Есть несколько соответствий. Сравните синхронные снимки.",
    "conflict": "Источники расходятся. Проверьте кодировку и единицы в парных снимках.",
    "supported": "Парные снимки поддерживают связь. Проверьте её в другом режиме.",
    "formula": "Поля участвуют в общей формуле интерфейса. Сверьте результат по экрану.",
    "requires": "Обработчик содержит условие. Сравните доступность в разных состояниях.",
}
_PROMPT = (
    "Проанализируй признаки устройства. Предложи возможный смысл полей, связи "
    "или пассивные наблюдения. Исключи команды, код или изменение прав. "
    "Верни только JSON без Markdown, до 32 гипотез. Скопируй request_id. "
    'Формат: {"request_id":"...","hypotheses":[{"kind":"field",'
    '"fields":["f1"],"text":"Краткое обоснование на русском языке"}]}. '
    "kind: field (одно поле), relation (2-8 полей), experiment (1-8 полей). "
    "Используй только идентификаторы из fields. text до 500 знаков в одну строку."
)


def _tags(text: str) -> list[str]:
    words = set(re.findall(r"[^\W\d_]+", re.sub("([a-z])([A-Z])", r"\1 \2", text).lower()))
    return sorted(tag for tag, terms in _TAGS.items() if terms & words)


class _Review:
    """Keep local paths and property names separate from the model's vocabulary."""

    def __init__(self, profile: dict) -> None:
        validate(profile)
        self.rows: list[dict] = []
        self.fields: dict[str, dict] = {}
        self.relations: list[dict] = []
        self.names: dict[str, str] = {}
        self.aliases: dict[str, str] = {}
        self.relation_paths: dict[frozenset[str], list[str]] = defaultdict(list)
        self.sources: dict[str, list[str]] = {}
        interface = defaultdict(list)
        for i, row in enumerate(profile.get("interface", [])):
            if row.get("kind") == "field":
                interface[row.get("key")].append((i, row.get("labels", {})))
        counts = profile.get("learning", {}).get("fields", {})
        for key, prop in sorted(profile["properties"].items()):
            self._field(key, prop, interface[key], counts.get(key, {}))
        for i, link in enumerate(profile.get("links", [])):
            kind = link["confidence"]
            if kind in {"ambiguous", "conflict", "candidate", "supported"}:
                self._relation([link["left"], link["right"]], kind, f"/links/{i}")
        for i, formula in enumerate(profile.get("formulas", [])):
            self._relation(formula["inputs"], "formula", f"/formulas/{i}")
        for i, command in enumerate(profile["commands"]):
            for key in command["fields"]:
                for guard in command.get("requires", []):
                    self._relation([key, guard], "requires", f"/commands/{i}")

    def _suggest(self, kind: str, keys: list[str], text: str, paths: list[str]) -> None:
        self.rows.append(dict(kind=kind, fields=keys, text=text, sources=paths, origin="rules"))

    def _field(self, key: str, prop: dict, interface: list, counts: dict) -> None:
        path = f"/properties/{key}"
        refs = [f"{path}/sources"]
        kinds = {s["kind"] for s in prop["sources"]} & _SOURCES
        labels = defaultdict(set)
        for i, translations in interface:
            refs.append(f"/interface/{i}")
            for locale, name in translations.items():
                labels[locale].add(name)
        ambiguous = any(len(options) > 1 for options in labels.values())
        tags = _tags(" ".join([key, *(t for names in labels.values() for t in names)]))
        hints = {}
        for channel in ("definition", "status", "command"):
            hint = prop.get("inference", {}).get(channel)
            if hint:
                refs.append(f"{path}/inference/{channel}")
                hints[channel] = {
                    "type": hint["type"] if hint.get("type") in TYPES else "unknown",
                    "ambiguous": bool(hint.get("ambiguous")),
                    "examples": min(len(hint.get("values", [])), 100),
                    "options": min(len(hint.get("options", {})), 100),
                }
        observations = {
            k: min(counts[k], 100)
            for k in ("distinct", "changes", "http", "sse")
            if type(counts.get(k)) is int and counts[k] >= 0
        }
        if observations:
            refs.append(f"/learning/fields/{key}")
        conflict = bool(prop["conflicts"])
        if conflict:
            refs.append(f"{path}/conflicts")
        alias = f"f{len(self.fields) + 1}"
        self.names[alias] = key
        self.aliases[key] = alias
        self.sources[alias] = refs
        self.fields[alias] = {
            "namespace": "lua" if key.startswith("lua.") else "property",
            "type": prop["type"],
            "sources": sorted(kinds),
            "tags": tags,
            "verification": prop["verification"],
            "inference": hints,
            "conflicts": conflict,
            "observations": observations,
            "ambiguous_labels": ambiguous,
            "has_labels": bool(labels),
        }
        problems = []
        if conflict:
            problems.append("данные противоречат описанию")
        if ambiguous:
            problems.append("разные подписи в одном языке")
        if any(h["ambiguous"] for h in hints.values()):
            problems.append("несколько определений в плагине")
        status = hints.get("status", {}).get("type", "unknown")
        command = hints.get("command", {}).get("type", "unknown")
        if status != command and "unknown" not in (status, command):
            problems.append(f"разные типы статуса ({status}) и команды ({command})")
        if problems:
            self._suggest("field", [key], "Неоднозначность — " + ", ".join(problems), refs)
            self._suggest(
                "experiment",
                [key],
                "Сопоставьте подписи и показания для каждого "
                "режима отдельно. Проверьте единицы и коды в описании.",
                refs,
            )
        elif prop["verification"] not in ("observed", "confirmed"):
            hint = hints.get("definition") or hints.get("status") or hints.get("command")
            meaning = hint["type"] if hint else prop["type"]
            self._suggest(
                "field",
                [key],
                f"Предварительный тип {meaning}. Нет подтверждения на устройстве.",
                refs,
            )
            self._suggest(
                "experiment",
                [key],
                "Сравните снимки статуса до и после "
                "естественной смены состояния и показания на экране.",
                refs,
            )
        if observations.get("distinct") == 1:
            self._suggest(
                "experiment",
                [key],
                "Журнал содержит одно значение. Проверьте показания в другой фазе работы.",
                refs,
            )

    def _relation(self, keys: list[str], kind: str, ref: str) -> None:
        keys = list(dict.fromkeys(keys))
        if len(keys) < 2:
            return
        aliases = self.aliases
        for key in keys:
            if key not in aliases:
                if not key.startswith("cloud.") or not valid_key(key[6:]):
                    return
                alias = f"f{len(self.fields) + 1}"
                self.names[alias] = key
                aliases[key] = alias
                self.sources[alias] = [ref]
                self.fields[alias] = {"namespace": "cloud", "tags": _tags(key)}
        ids = [aliases[k] for k in keys]
        self.relations.append({"kind": kind, "fields": ids})
        self.relation_paths[frozenset(ids)].append(ref)
        self._suggest("relation", keys, _LINKS[kind], [ref])

    def signals(self) -> dict:
        data = {"fields": self.fields, "relations": self.relations}
        encoded = json.dumps(data, sort_keys=True).encode()
        if len(encoded) > _LIMIT:
            raise ValueError("Too many signals for manual or model exchange")
        return {"request_id": hashlib.sha256(encoded).hexdigest()[:12], **data}


def _review(profile: dict) -> _Review:
    try:
        return _Review(profile)
    except (AttributeError, TypeError, KeyError, ValueError, RecursionError):
        raise ValueError("Invalid device profile") from None


def _request(signals: dict) -> dict:
    return {
        "messages": [
            {"role": "system", "content": _PROMPT},
            {"role": "user", "content": json.dumps(signals, sort_keys=True)},
        ]
    }


def export_request(profile: dict) -> dict:
    """Return exactly the messages sent by the optional Chat Completions client."""
    return _request(_review(profile).signals())


def _read_answer(answer: dict, request_id: str, review: _Review) -> list[dict]:
    if (
        not isinstance(answer, dict)
        or set(answer) != {"request_id", "hypotheses"}
        or answer["request_id"] != request_id
        or not isinstance(answer["hypotheses"], list)
        or len(answer["hypotheses"]) > 32
    ):
        raise ValueError("Invalid answer or mismatched request_id")
    rows = []
    for item in answer["hypotheses"]:
        if not isinstance(item, dict) or set(item) != {"kind", "fields", "text"}:
            raise ValueError("Expected kind, fields and text only")
        kind, refs, text = item["kind"], item["fields"], item["text"]
        if (
            kind not in ("field", "relation", "experiment")
            or not isinstance(refs, list)
            or not 1 <= len(refs) <= 8
            or not all(isinstance(r, str) and r in review.names for r in refs)
            or len(set(refs)) != len(refs)
            or (kind == "field" and len(refs) != 1)
            or (kind == "relation" and len(refs) < 2)
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 500
            or not text.isprintable()
            or "<" in text
            or ">" in text
        ):
            raise ValueError("Invalid hypothesis or unknown field reference")
        evidence = {path for r in refs for path in review.sources[r]}
        evidence.update(review.relation_paths.get(frozenset(refs), []))
        rows.append(
            {
                "kind": kind,
                "fields": [review.names[r] for r in refs],
                "text": text.strip(),
                "origin": "model",
                "sources": sorted(evidence),
            }
        )
    return rows


def _query(
    signals: dict,
    endpoint: str,
    model: str,
    allow_remote: bool,
    key_env: str | None,
) -> dict:
    import httpx

    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL:
        raise ValueError("Invalid endpoint") from None
    if (
        not url.host
        or url.scheme not in ("http", "https")
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ValueError("Use an HTTP(S) endpoint without credentials, query or fragment")
    if url.host not in ("localhost", "127.0.0.1", "::1") and (
        allow_remote is not True or url.scheme != "https"
    ):
        raise ValueError("Remote endpoints require HTTPS and --allow-remote")
    headers = {"Accept-Encoding": "identity"}
    key = None
    if key_env is not None:
        key = os.environ.get(key_env)
        if not key or not re.fullmatch(r"[!-~]+", key):
            raise ValueError("Missing or invalid API key in the selected environment variable")
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": model, **_request(signals)}
    try:
        with (
            httpx.Client(timeout=60, trust_env=False, follow_redirects=False) as client,
            client.stream("POST", url, headers=headers, json=payload) as reply,
        ):
            reply.raise_for_status()
            body = bytearray()
            for chunk in reply.iter_bytes():
                if len(body) + len(chunk) > _LIMIT:
                    raise ValueError("Model response too large")
                body.extend(chunk)
        message = json.loads(body)["choices"][0]["message"]
        if "tool_calls" in message or "function_call" in message:
            raise ValueError("Unexpected tool call")
        answer = json.loads(message["content"])
        if key and key in json.dumps(answer, ensure_ascii=False):
            raise ValueError("API key in response")
        return answer
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        # Server error text and HTTP headers may include sensitive values.
        raise ValueError("Model request failed or invalid Chat Completions response") from None


def advise(
    profile: dict,
    *,
    response: dict | None = None,
    endpoint: str | None = None,
    model: str | None = None,
    allow_remote: bool = False,
    key_env: str | None = None,
) -> dict:
    """Make an independent report. Suggestions are never fed back into a profile."""
    review = _review(profile)
    mode = "offline"
    if endpoint is not None:
        if response is not None or not model:
            raise ValueError("Provide --model and no imported response with --endpoint")
        mode = "model"
        signals = review.signals()
        response = _query(signals, endpoint, model, allow_remote, key_env)
    elif model is not None or key_env is not None or allow_remote:
        raise ValueError("Model options require --endpoint")
    elif response is not None:
        mode = "import"
        signals = review.signals()
    if mode != "offline":
        review.rows.extend(_read_answer(response, signals["request_id"], review))
    return {"mode": mode, "hypotheses": review.rows}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("profile", type=Path)
    parser.add_argument("-o", "--out", type=Path, help="New report file (default: stdout)")
    parser.add_argument("--export", type=Path, help="New file for sanitized messages")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--import", dest="answer", type=Path, help="Manual answer JSON")
    mode.add_argument("--endpoint", help="Full Chat Completions URL")
    parser.add_argument("--model")
    parser.add_argument("--allow-remote", action="store_true", help="Allow remote HTTPS endpoint")
    parser.add_argument("--key-env", help="Environment variable containing the API key")


def run(args: argparse.Namespace) -> int:
    profile = read_json(args.profile)
    if args.out and (args.out.exists() or args.out == args.export):
        raise ValueError("Choose a new report file")
    response = None
    if args.answer:
        if args.answer.stat().st_size > _LIMIT:
            raise ValueError("Answer too large")
        response = read_json(args.answer)
        if not isinstance(response, dict):
            raise ValueError("Expected a JSON answer object")
    if args.export:
        write_json(args.export, export_request(profile))
    result = advise(
        profile,
        response=response,
        endpoint=args.endpoint,
        model=args.model,
        allow_remote=args.allow_remote,
        key_env=args.key_env,
    )
    if args.out:
        write_json(args.out, result)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    try:
        return run(parser.parse_args(argv))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
