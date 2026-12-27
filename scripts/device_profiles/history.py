"""Infer cycle timings from an offline HA export with no dependency on Recorder."""

from __future__ import annotations

import argparse
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .model import device_id, read_json, valid_key, write_json

_PHASES = (
    "wash_stage",
    "washing_phase",
    "cycle_phase",
    "phase",
    "stage",
    "machine_status",
    "operating_state",
    "cycle_state",
    "state",
    "power",
)
_PARALLEL = {
    *_PHASES,
    "door",
    "door_open",
    "door_lock",
    "child_lock",
    "locked",
    "running",
    "paused",
    "preheating",
    "preheat_reached",
    "heating",
    "compressor",
    "fan",
}
_TEMPERATURES = ("temperature", "working_temperature", "current_temperature", "water_temperature")
_TIMERS = {"remaining_time", "elapsed_time", "timer", "time_left", "delay", "duration"}
_ERRORS = {"fault", "error", "fault_code", "error_code", "oven_fault", "alarm"}
_SERVICE = _PARALLEL | _ERRORS | _TIMERS | set(_TEMPERATURES) | {"program"}
_INACTIVE = {
    "off",
    "power_off",
    "standby",
    "idle",
    "finished",
    "complete",
    "completed",
    "done",
    "cook_complete",
    "end",
    "delay",
    "stopped",
    "cancelled",
}
_STATES = _INACTIVE | set(
    [
        "pre_wash",
        "wash",
        "main_wash",
        "rinse",
        "drying",
        "dry",
        "auto_weight",
        "spin",
        "cooking",
        "preheating",
        "preheat_finish",
        "heating",
        "cooling",
        "running",
        "on",
        "open",
        "closed",
        "locked",
        "unlocked",
        "active",
        "paused",
        "pause",
        "fault",
        "error",
        "none",
        "filling",
        "draining",
        "soaking",
        "soak",
        "wash_dry",
    ]
)
_PROGRAMS = set(
    [
        "auto",
        "intensive",
        "universal",
        "eco",
        "delicate",
        "90mins",
        "rapid",
        "soak",
        "party",
        "hygiene",
        "self_cleaning",
        "cotton",
        "cotton_eco",
        "quick",
        "mix",
        "synthetic",
        "wool",
        "baby",
        "sport",
        "rinse_spin",
        "spin_only",
        "drum_clean",
        "steam_wash",
        "wash_dry",
        "dry",
        "my_cycle",
        "normal",
        "standard",
        "fast",
        "express",
        "bake",
        "grill",
        "heat",
        "cool",
        "fan_only",
    ]
)


def _value(key: str, raw: object, aliases: dict) -> object:
    """Only expose recognised service literals, small codes and physical measurements."""
    if raw is None:
        return None
    token = str(raw).strip().lower()
    if token in {"", "unknown", "unavailable", "offline", "null"}:
        return None
    if key not in _SERVICE:
        return raw
    if key in _TIMERS or key in _TEMPERATURES:
        try:
            number = float(token)
        except ValueError:
            return None
        low, high = (0, 604800) if key in _TIMERS else (-100, 1000)
        return number if low <= number <= high else None
    if key in _PARALLEL and token in {"true", "false"}:
        return token == "true"
    if re.fullmatch(r"[0-9]{1,3}", token):
        return token
    if token in (_PROGRAMS if key == "program" else _STATES):
        return token
    if key in _ERRORS and re.fullmatch(r"[a-z][a-z0-9]{1,3}", token):
        return token
    prefix = "program" if key == "program" else "phase" if key in _PHASES else "state"
    return aliases.setdefault(token, f"{prefix}_{len(aliases) + 1}")


def _timeline(series: dict) -> list:
    if not isinstance(series, dict) or len(series) > 256:
        raise ValueError("Expected up to 256 history series")
    frames = {}
    count = 0
    for key in sorted(k for k in series if valid_key(k)):
        samples = series[key]
        if not isinstance(samples, list):
            raise ValueError("Expected arrays of history samples")
        count += len(samples)
        if count > 200_000:
            raise ValueError("Too many history samples")
        for sample in samples:
            if not isinstance(sample, list) or len(sample) != 2:
                raise ValueError("Expected [timestamp, value]")
            timestamp, value = sample
            if not isinstance(timestamp, str) or len(timestamp) > 48:
                raise ValueError("Invalid history timestamp")
            try:
                at = datetime.fromisoformat(timestamp)
            except ValueError:
                raise ValueError("Invalid history timestamp") from None
            if at.tzinfo is None:
                raise ValueError("History timestamps need an explicit timezone")
            if (
                type(value) not in (str, bool, int, float, type(None))
                or (isinstance(value, str) and len(value) > 255)
                or (type(value) in (float, int) and not abs(value) <= 2**53 - 1)
            ):
                raise ValueError("Expected a short scalar history value")
            updates = frames.setdefault(at, {})
            if key in updates and updates[key] != value:
                raise ValueError("Conflicting history samples at one instant")
            updates[key] = value
    if not frames:
        raise ValueError("No history samples")
    timeline = sorted(frames.items())
    aliases = defaultdict(dict)
    for _, updates in timeline:
        for key, raw in updates.items():
            updates[key] = _value(key, raw, aliases[key])
            if len(aliases[key]) > 128:
                raise ValueError("Too many distinct state labels")
    return timeline


def _coalesce(frames: list, field: str | None) -> list:
    """HA records different entities in one appliance report a few milliseconds apart."""
    start, batch = frames[0]
    result = []
    for at, updates in frames:
        if result and (at - start).total_seconds() <= 0.05 and batch.keys().isdisjoint(updates):
            batch.update(updates)
            if field in updates:
                result[-1] = (at, batch)
        else:
            start, batch = at, updates
            result.append((at, batch))
    return result


def _align(frames: list, field: str | None) -> tuple[list, list]:
    """Break continuity across outages. Powering back on cannot restore a stale phase."""
    aligned = []
    labels = []
    last = {}
    pending_program = None
    for at, updates in frames:
        if aligned and (at - aligned[-1][0]).total_seconds() > 6 * 3600:
            # Close at the last observation, never add the outage to the duration.
            aligned.append((aligned[-1][0], dict.fromkeys(last)))
            labels.append(None)
            last.clear()
        # Recorder only repeats the programme when it changes. HA can briefly clear
        # the phase between idle and start while the programme stays available.
        if (
            field in updates
            and updates[field] is None
            and last.get(field) in ("idle", "standby", "delay")
            and last.get("program") is not None
        ):
            pending_program = (at, last["program"], len(aligned))
        if pending_program is not None:
            since, program, gap = pending_program
            if (
                (at - since).total_seconds() > 1
                or "program" in updates
                or updates.get("power", "on") in (None, False, "0", "off", "power_off")
                or updates.get("machine_status") in ("off", "power_off")
            ):
                pending_program = None
            elif updates.get(field) is not None:
                if updates[field] not in _INACTIVE:
                    # Undo only inferred resets. Carrying a value is not a new sample.
                    for _, interrupted in aligned[gap:]:
                        interrupted.pop("program", None)
                    last["program"] = program
                pending_program = None
        if field in updates and updates[field] is None:
            updates = {**dict.fromkeys(last), **updates}
        last.update(updates)
        label = last.get(field)
        if field is not None:
            if last.get("power") in (False, "0", "off", "power_off"):
                label = "off"
            elif last.get("machine_status") in _INACTIVE:
                label = last["machine_status"]
            elif label in (False, "0"):
                label = "idle"
            elif label is True or (field == "power" and label == "1"):
                label = "on"
            last[field] = label
        aligned.append((at, updates))
        labels.append(label)
    return aligned, labels


def _stats(values: list) -> dict | None:
    if not values:
        return None
    return {
        "min": min(values),
        "max": max(values),
        "mean": round(sum(values) / len(values), 3),
        "count": len(values),
    }


def _boundaries(frames: list, labels: list) -> list:
    """Track whether both ends were observed, excluding the closing event's new programme."""
    spans = []
    first = None
    ready = False
    program = None
    unavailable_since = None
    for i, (at, updates) in enumerate(frames):
        phase = labels[i]
        # A momentary unknown while idle can precede the first phase in an HA refresh.
        if ready and first is None and phase is None:
            unavailable_since = unavailable_since or at
            program = updates.get("program", program)
            continue
        if unavailable_since is not None:
            ready = (at - unavailable_since).total_seconds() <= 1
            unavailable_since = None
        if phase is None or phase in _INACTIVE:
            if first is not None:
                spans.append((first, i, ready and phase is not None, program))
            first = None
            ready = phase is not None
        elif first is None:
            first = i
        elif program is not None and updates.get("program", program) not in (None, program):
            spans.append((first, i, False, program))
            ready = False
            first = i
        program = updates.get("program", program)
    if first is not None:
        spans.append((first, len(frames) - 1, False, program))
    return spans


def _describe(frames: list, labels: list, temp_key: str | None, span: tuple) -> dict:
    first, end, complete, program = span
    phases = []
    started = first
    temperatures = []
    for i in range(first, end + 1):
        at, updates = frames[i]
        if labels[i] != labels[started] or i == end:
            phases.append(
                {
                    "phase": labels[started],
                    "duration_s": (at - frames[started][0]).total_seconds(),
                    "temperature": _stats(temperatures),
                    "_samples": temperatures,
                }
            )
            started = i
            temperatures = []
        if updates.get(temp_key) is not None:
            temperatures.append(updates[temp_key])
    return {
        "program": program,
        "duration_s": (frames[end][0] - frames[first][0]).total_seconds(),
        "complete": complete,
        "phases": phases,
    }


def _programs(cycles: list) -> list:
    by_program = {}
    for cycle in cycles:
        if cycle["complete"]:
            by_program.setdefault(cycle["program"], []).append(cycle)
    result = []
    for program, runs in by_program.items():
        phases = {}
        for run in runs:
            for phase in run["phases"]:
                phases.setdefault(phase["phase"], []).append(phase)
        result.append(
            {
                "program": program,
                "count": len(runs),
                "duration_s": _stats([r["duration_s"] for r in runs]),
                "phases": [
                    {
                        "phase": label,
                        "duration_s": _stats([p["duration_s"] for p in chunks]),
                        "temperature": _stats([t for p in chunks for t in p["_samples"]]),
                    }
                    for label, chunks in phases.items()
                ],
            }
        )
    for cycle in cycles:
        for phase in cycle["phases"]:
            del phase["_samples"]
    return result


def _fields(frames: list, labels: list) -> dict:
    by_phase = defaultdict(Counter)
    samples = Counter()
    changes = Counter()
    seen = defaultdict(set)
    last = {}
    for (_, updates), phase in zip(frames, labels, strict=True):
        for key, value in updates.items():
            if value is None:
                last.pop(key, None)
                continue
            if phase is not None:
                by_phase[key][phase] += 1
            samples[key] += 1
            if key in last and last[key] != value:
                changes[key] += 1
            seen[key].add(value)
            last[key] = value
    return {
        key: {
            "samples": samples[key],
            "distinct": len(seen[key]),
            "changes": changes[key],
            "dynamic": len(seen[key]) > 1,
            "by_phase": dict(by_phase[key]),
        }
        for key in sorted(seen)
    }


def _transitions(labels: list) -> dict:
    edges = Counter()
    previous = None
    for label in labels:
        if previous is not None and label is not None and previous != label:
            edges[previous, label] += 1
        previous = label
    return {
        "nodes": list(dict.fromkeys(label for label in labels if label is not None)),
        "edges": [{"from": a, "to": b, "count": n} for (a, b), n in edges.items()],
    }


def _graph(frames: list, labels: list, field: str | None) -> dict:
    tracks = defaultdict(list)
    for _, updates in frames:
        for key, value in updates.items():
            if key in _SERVICE and key != field:
                tracks[key].append(value)
    parallel = sorted(_PARALLEL.intersection(tracks))
    errors = sorted(_ERRORS.intersection(tracks))
    return {
        **_transitions(labels),
        "parallel": parallel,
        "timers": sorted(_TIMERS.intersection(tracks)),
        "errors": errors,
        "tracks": {key: _transitions(tracks[key]) for key in parallel + errors},
    }


def _episode(frames: list, labels: list, field: str, span: tuple, warnings: list) -> list:
    first, end, _, _ = span
    if end > first and frames[end][0] == frames[end - 1][0]:
        end -= 1
    keep = {first, end}
    optional = []
    seen = {}
    required = _PARALLEL | _ERRORS | {"program"}
    for i in range(end):
        updates = frames[i][1]
        keys = {k for k in updates if k in _SERVICE and updates[k] != seen.get(k)}
        seen.update(updates)
        if i <= first:
            continue
        if keys & required or labels[i] != labels[i - 1]:
            keep.add(i)
        elif keys:
            optional.append(i)
    if len(keep) > 512:
        warnings.append("episode_too_complex")
        return []
    if len(keep) + len(optional) > 512:
        warnings.append("episode_sampled")
        size = 512 - len(keep)
        optional = [optional[i * len(optional) // size] for i in range(size)]
    keep.update(optional)
    episode = []
    state = {}
    for i in range(end + 1):
        at, updates = frames[i]
        for key, value in updates.items():
            if key in _SERVICE:
                if value is None:
                    state.pop(key, None)
                else:
                    state[key] = value
        if labels[i] is not None:
            state[field] = labels[i]
        if i in keep and (not episode or state != episode[-1]["state"] or i == end):
            episode.append(
                {
                    "at_s": (at - frames[first][0]).total_seconds(),
                    "state": state.copy(),
                }
            )
    return episode


def analyze_history(data: dict) -> dict:
    """Summarise observed appliance states without proposing controls."""
    if not isinstance(data, dict) or not isinstance(data.get("device"), dict):
        raise ValueError("Expected history for one device")
    source = data["device"]
    device = device_id(
        source.get("type"), source.get("model"), source.get("subtype"), source.get("protocol")
    )
    frames = _timeline(data.get("series"))
    series = {key for _, updates in frames for key in updates}
    field = next((f for f in _PHASES if f in series), None)
    temp_key = next((f for f in _TEMPERATURES if f in series), None)
    frames, labels = _align(_coalesce(frames, field), field)
    spans = _boundaries(frames, labels)
    if len(spans) > 2048:
        raise ValueError("Too many cycles in one history report")
    cycles = [_describe(frames, labels, temp_key, s) for s in spans]
    warnings = []
    if field is None:
        warnings.append("no_phase")
    if any(not c["complete"] for c in cycles):
        warnings.append("incomplete_cycle")
    selected = max(range(len(spans)), key=lambda i: (spans[i][2], i), default=None)
    episode = (
        _episode(frames, labels, field, spans[selected], warnings)
        if selected is not None and field
        else []
    )
    return {
        "device": device,
        "phase_field": field,
        "cycles": cycles,
        "programs": _programs(cycles),
        "fields": _fields(frames, labels),
        "graph": _graph(frames, labels, field),
        "episode": episode,
        "episode_cycle": selected if episode else None,
        "warnings": warnings,
    }


def main() -> None:
    """Write a new offline report, preserving existing files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.input.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("History export exceeds 32 MiB")
        report = analyze_history(read_json(args.input))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.out, report)
    except (OSError, ValueError, RecursionError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
