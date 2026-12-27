"""Assemble the same data-only review for an offline browser or an HA administrator."""

from __future__ import annotations

import base64
import json
import re
from argparse import Namespace
from pathlib import Path

from .actions import action_summary, analyze_actions
from .advisor import advise, export_request
from .cards import _WWW, _module
from .catalog import compare, inventory
from .history import analyze_history
from .model import read_json, valid_key, validate, write_json


def _graph(behavior: dict) -> dict:
    """Keep local UI edges distinct from hardware observations and omit guard source."""

    def identifier(value) -> str:
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_.$:-]{0,159}", value):
            return value
        return "?"

    return {
        "states": len(behavior["states"]),
        "rules": len(behavior["rules"]),
        "transitions": len(behavior["transitions"]),
        "edges": [
            {
                **{k: identifier(t.get(k)) for k in ("source", "event", "target")},
                "guarded": bool(t.get("guard") or t.get("checks")),
            }
            for t in behavior["transitions"]
        ],
    }


def _html(reports: list[dict]) -> str:
    """Embed our own modules only. Never interpolate appliance fields into executable code."""
    lit = _module("vendor/lit.js")
    episode = (_WWW / "components/holabrain-episode.js").read_text(encoding="utf-8")
    bundle = base64.b64encode(episode.replace("../vendor/lit.js", lit).encode()).decode()
    source = (_WWW / "holabrain-laboratory.js").read_text(encoding="utf-8")
    source = source.replace("./vendor/lit.js", lit).replace(
        "./components/holabrain-episode.js", "data:text/javascript;base64," + bundle
    )
    template = Path(__file__).with_name("laboratory.html").read_text(encoding="utf-8")
    payload = json.dumps(reports, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    return template.replace("@@SOURCE@@", source).replace("@@REPORTS@@", payload)


def export_laboratory(
    folder: Path, args: Namespace, profiles: list[dict], rows: list[dict]
) -> None:
    if len(profiles) != 1 and (args.scenario or args.answer or args.endpoint):
        raise ValueError("Select exactly one profile for scenarios or a model response")
    baselines = [read_json(f) for f in args.compare]
    for base in baselines:
        validate(base)
        if not any(p["device"]["type"] == base["device"]["type"] for p in profiles):
            raise ValueError("Comparison type missing from this batch")
    histories = {}
    for path in args.history:
        history = analyze_history(read_json(path))
        key = json.dumps(history["device"], sort_keys=True)
        if key in histories or not any(p["device"] == history["device"] for p in profiles):
            raise ValueError("History requires one matching, unambiguous device scope")
        histories[key] = history
    destination = folder / "laboratory"
    destination.mkdir()
    requests = folder / "requests"
    requests.mkdir()
    reports = []
    for index, (profile, row) in enumerate(zip(profiles, rows, strict=True)):
        device = profile["device"]
        stem = f"{index + 1:02d}-{device['type']}-{device['model'] or 'template'}"
        history = histories.get(json.dumps(device, sort_keys=True))
        analysis = analyze_actions(profile, scenarios=[read_json(f) for f in args.scenario])
        if any(not s["ok"] for s in analysis["scenarios"]):
            raise ValueError("An offline scenario failed, package not installed")
        advice = advise(
            profile,
            response=read_json(args.answer) if args.answer else None,
            endpoint=args.endpoint,
            model=args.model_name,
            allow_remote=args.allow_remote,
            key_env=args.key_env,
        )
        write_json(requests / (stem + ".json"), export_request(profile))
        comparisons = [
            compare(base, profile)
            for base in [*baselines, *profiles]
            if base is not profile and base["device"]["type"] == device["type"]
        ]
        actions = action_summary(analysis)
        for compact, action in zip(actions["actions"], analysis["actions"], strict=True):
            compact["keys"] = [
                k
                for k in action["fields"]
                if isinstance(k, str) and valid_key(k.removeprefix("lua."))
            ]
            compact["guards"] = [k for k in action["dependencies"] if valid_key(k)]
        report = {
            "format": "holabrain.lab/v1",
            **row,
            "history": history,
            "advice": advice,
            "comparisons": comparisons,
            "actions": actions,
            "card": read_json(folder / "cards" / row["card"]) if row.get("card") else None,
            "graph": _graph(profile["behavior"]),
        }
        if history and history["episode"]:
            from custom_components.holabrain.aiodollin.transport.replay import replay_episode

            report["replay"] = replay_episode(history["episode"])["totals"]
        write_json(destination / (stem + ".json"), report)
        reports.append(report)
    write_json(folder / "catalog.json", inventory(profiles))
    (folder / "lab.html").write_text(_html(reports), encoding="utf-8")
