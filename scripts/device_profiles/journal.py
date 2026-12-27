"""Learn from the HA debug export, never from a transport connection.

Only observations affect read-only discovery. Time correlation is evidence for review,
never proof of causation or a substitute for an explicitly verified trace.
"""

import math
import re
from collections import Counter, defaultdict
from datetime import datetime

from .model import Profile, valid_key

_REF = re.compile(r"appliance-[a-f0-9]{8}")
_ROUTES = {
    "/midea/open/business/v1/appliance/query": "query",
    "/v1/appliance/deviceCommands/query": "query",
    "/midea/open/business/v1/device/command": "command",
    "/v1/appliance/deviceCommands/requestNoReply": "command",
}
_MAX_BASELINE = 90
_MAX_FOLLOWUP = 30


def journal_target(device: dict, diagnostics: list[dict], ref: str | None) -> str:
    """Bind the account diagnostics pseudonym locally. A model alone cannot identify a unit."""
    if not device["model"]:
        raise ValueError("A journal requires a specific model")
    for report in diagnostics:
        body = report.get("data", report)
        if "devices" not in body:
            continue
        candidates = set()
        for key, row in body["devices"].items():
            if row.get("model") != device["model"] or row.get("device_type") != device["type"]:
                continue
            raw = row.get("raw") or {}
            subtype = next(
                (
                    str(raw[k])
                    for k in ("deviceSubType", "subType", "subtype")
                    if raw.get(k) is not None
                ),
                None,
            )
            if device["subtype"] == subtype and device["protocol"] == row.get("thing_protocol"):
                candidates.add(key)
        if ref is None and len(candidates) == 1:
            ref = next(iter(candidates))
        if ref not in candidates:
            raise ValueError("Journal target does not match the selected diagnostic device")
    if not isinstance(ref, str) or not _REF.fullmatch(ref):
        raise ValueError(
            "Use account diagnostics or supply the journal pseudonym with --device-ref"
        )
    return ref


def _scalar(v: object) -> bool:
    if type(v) in (bool, int, float):
        return abs(v) <= 2**53 - 1 and math.isfinite(v)
    return (
        isinstance(v, str)
        and 0 < len(v) <= 128
        and v.isprintable()
        and v.strip().lower()
        not in ("", "null", "none", "unknown", "unavailable", "***", "[hidden]")
        and "**" not in v
        and "redact" not in v.lower()
        and not v.lstrip().startswith(("<", "{", "["))
    )


def _incomplete(body: dict, depth: int = 0) -> bool:
    """Redaction may cut a nested query or instruction without setting event.truncated."""
    return (
        depth > 16
        or "<truncated>" in body
        or any(_incomplete(value, depth + 1) for value in body.values() if isinstance(value, dict))
    )


def _fields(data: dict) -> dict:
    return {
        k: v
        for k, v in data.items()
        if valid_key(k)
        and k not in {"header", "query", "change", "deviceStatus", "fault", "instruction"}
        and _scalar(v)
    }


def _status(body: dict, transport: str) -> dict:
    if transport == "http":
        data = body.get("data")
        if not isinstance(data, dict):
            return {}
        attrs = data.get("query", data)
        if not isinstance(attrs, dict):
            return {}
        fault = data.get("fault")
        return _fields({**(fault if isinstance(fault, dict) else {}), **attrs})
    # The coordinator has already decoded and validated these four SSE blocks.
    attrs = {}
    for key, block in body.items():
        if key in {"query", "change", "deviceStatus", "fault"} and isinstance(block, dict):
            attrs.update(block)
    return _fields(attrs)


def _ok(event: dict) -> bool:
    status = event.get("status_code")
    if type(status) is not int or not 200 <= status < 300:
        return False
    codes = [v for v in (event.get("business_code"), event["body"].get("code")) if v is not None]
    return bool(codes) and all(type(v) in (str, int) and str(v) == "0" for v in codes)


def _time(event: dict) -> float:
    try:
        dt = datetime.fromisoformat(event["at"])
        if dt.tzinfo is None:
            raise ValueError
        return dt.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as err:
        raise ValueError("Missing or invalid event timestamp") from err


class _Recorder:
    def __init__(self) -> None:
        self.frames = Counter()
        self.skipped = Counter()
        self.commands = []
        self.values = defaultdict(dict)
        self.fields = defaultdict(Counter)
        self.dropped = 0
        self.events = 0

    def _observe(self, channel: str, now: float, start: float, data: dict) -> None:
        if not data:
            self.skipped["empty_status"] += 1
            return
        self.frames[channel] += 1
        for key, value in data.items():
            previous = self.last.get(key)
            self.fields[key][channel] += 1
            if previous and str(value) != str(previous[0]):
                self.fields[key]["changes"] += 1
            self.values[key][type(value), value] = value
            self.last[key] = (value, now)
            if key not in self.pending:
                continue
            row, target, receipt = self.pending.pop(key)
            if receipt is None or start <= receipt:
                row["outcome"] = "overlap"
            elif now - receipt > _MAX_FOLLOWUP:
                row["outcome"] = "late"
            else:
                row.update(
                    outcome="matched" if str(value) == target else "different",
                    via=channel,
                    lag_ms=round((now - receipt) * 1000),
                )

    def _request(self, event: dict, now: float, route: str) -> dict:
        if route == "query":
            return {}
        # A second instruction can invalidate effects of the first, even on another field.
        for previous, _, _ in self.pending.values():
            previous["outcome"] = "superseded"
        self.pending.clear()
        cmd = event["body"].get("instruction")
        safe = _fields(cmd) if isinstance(cmd, dict) else {}
        row = {"fields": sorted(safe), "accepted": False, "outcome": "no_response"}
        self.commands.append(row)
        if not safe or len(safe) != len(cmd):
            row["outcome"] = "invalid_command"
        elif len(safe) > 1:
            row["outcome"] = "compound"
        else:
            key, value = next(iter(safe.items()))
            before = self.last.get(key)
            if not before or before[1] <= self.last_write or now - before[1] > _MAX_BASELINE:
                row["outcome"] = "no_baseline"
            elif str(before[0]) == str(value):
                row["outcome"] = "unchanged"
            else:
                self.pending[key] = (row, str(value), None)
        self.last_write = now
        return row

    def _receipt(self, row: dict, now: float, ok: bool) -> None:
        row["accepted"] = ok
        if not ok:
            row["outcome"] = "rejected"
        for key, (item, value, _) in list(self.pending.items()):
            if item is row:
                if ok:
                    row["outcome"] = "no_followup"
                    self.pending[key] = (row, value, now)
                else:
                    del self.pending[key]

    def _barrier(self, reason: str) -> None:
        self.skipped[reason] += 1
        for row, _, _ in self.pending.values():
            row["outcome"] = "interrupted"
        self.pending.clear()
        self.last.clear()
        self.requests.clear()

    def session(self, journal: dict, ref: str, model: str) -> None:
        # Never carry a before-state, request or pending write into another export.
        self.pending = {}
        self.last = {}
        self.requests = {}
        self.last_write = -math.inf
        rows = journal["events"]
        drop = journal.get("dropped", 0)
        if not isinstance(rows, list) or len(rows) > 1000 or type(drop) is not int or drop < 0:
            raise ValueError("Invalid journal size or drop count")
        self.dropped += drop
        self.events += len(rows)
        seen = set()
        found = False
        last_id = 0
        last_time = None
        for e in rows:
            if not isinstance(e, dict) or type(e.get("id")) is not int or e["id"] <= last_id:
                raise ValueError("Journal events must have increasing IDs")
            last_id = e["id"]
            if e.get("device_ref") != ref:
                if not e.get("device_ref") and (e.get("kind") == "truncated" or e.get("truncated")):
                    self._barrier("omitted")
                else:
                    self.skipped["unrelated"] += 1
                continue
            found = True
            if e.get("model") not in (None, model):
                raise ValueError("Journal model mismatch")
            channel, kind = e.get("transport"), e.get("kind")
            if kind == "truncated":
                self._barrier("omitted")
                continue
            if channel not in {"http", "sse"}:
                self.skipped["unrelated"] += 1
                continue
            now = _time(e)
            if last_time is not None and now < last_time:
                raise ValueError("Out-of-order journal timestamps")
            last_time = now
            if (
                e.get("truncated")
                or e.get("body_format") != "json"
                or not isinstance(e.get("body"), dict)
                or _incomplete(e["body"])
            ):
                self._barrier("omitted")
                continue
            if channel == "sse":
                flag = e["body"].get("onlineChange")
                if kind == "status" and e.get("direction") == "in":
                    if any(
                        isinstance(block, dict) and str(block.get("online")) == "0"
                        for block in e["body"].values()
                    ):
                        self._barrier("offline")
                    else:
                        self._observe("sse", now, now, _status(e["body"], "sse"))
                elif (
                    kind == "availability"
                    and isinstance(flag, dict)
                    and str(flag.get("online")) == "0"
                ):
                    self._barrier("offline")
                else:
                    self.skipped["availability"] += 1
                continue
            path, _, target = str(e.get("path", "")).rpartition("/")
            route = _ROUTES.get(path)
            if not route or target != ref:
                self._barrier("route")
                continue
            xid = e.get("exchange_id")
            if not isinstance(xid, str) or not xid:
                self._barrier("unpaired")
                continue
            if kind == "request" and e.get("direction") == "out":
                if xid in seen:
                    raise ValueError("Reused journal exchange ID")
                seen.add(xid)
                self.requests[xid] = (path, now, self._request(e, now, route))
                continue
            request = self.requests.pop(xid, None)
            if (
                not request
                or request[0] != path
                or kind != "response"
                or e.get("direction") != "in"
            ):
                self._barrier("unpaired")
                continue
            if route == "command":
                self._receipt(request[2], now, _ok(e))
            elif _ok(e):
                if request[1] <= self.last_write:
                    self._barrier("overlapping_query")
                    continue
                self._observe("http", now, request[1], _status(e["body"], "http"))
            else:
                self._barrier("query_rejected")
        if not found:
            raise ValueError("Journal does not contain the selected device")


def learn(p: Profile, logs: list[dict], ref: str) -> dict[str, list]:
    """Record aggregate provenance only. Raw typed values stay in memory for resolve()."""
    recorder = _Recorder()
    sessions = set()
    for payload in logs:
        journal = payload.get("journal", payload)
        if not isinstance(journal, dict) or "events" not in journal:
            raise ValueError("Missing journal events")
        generation = journal.get("generation")
        if not isinstance(generation, str) or not generation or generation in sessions:
            raise ValueError("Expected unique journal generations, use one export per recording")
        sessions.add(generation)
        recorder.session(journal, ref, p.data["device"]["model"])
    props = {}
    for key, counts in recorder.fields.items():
        props[key] = {**counts, "distinct": len(recorder.values[key])}
        for source in ("http", "sse"):
            if counts[source]:
                p.note(key, source, f"journal · {counts[source]}", level="observed")
    for row in recorder.commands:
        if row["accepted"] and row["outcome"] != "invalid_command":
            for key in row["fields"]:
                if key in props:
                    p.note(key, "http", "accepted instruction in journal", access="write")
    p.data["learning"] = {
        "sessions": len(sessions),
        "events": recorder.events,
        "dropped": recorder.dropped,
        "skipped": dict(recorder.skipped),
        "frames": dict(recorder.frames),
        "fields": props,
        "commands": recorder.commands,
        "outcomes": dict(Counter(row["outcome"] for row in recorder.commands)),
    }
    return {k: list(v.values()) for k, v in recorder.values.items()}
