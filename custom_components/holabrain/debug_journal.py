"""Bounded per-account views of a shared, already-sanitized debug journal."""

from __future__ import annotations

import json
import uuid
from collections import OrderedDict, defaultdict, deque
from typing import Any

from .redaction import bound_debug_event, json_bytes, safe_topic


class DebugJournal:
    def __init__(self, *, max_events: int = 1000, max_bytes: int = 4194304) -> None:
        if max_events < 1 or max_bytes < 128:
            raise ValueError("invalid journal limits")
        self._max_events = max_events
        self._max_bytes = max_bytes
        self._events: deque[tuple[str, bytes]] = deque()
        self._bytes = 0
        self._sequence = 0
        self._generations: dict[str, str] = {}
        self._dropped: dict[str, int] = defaultdict(int)
        self._topics: dict[str, OrderedDict[str, None]] = defaultdict(OrderedDict)

    def append(self, entry_id: str, event: dict[str, Any]) -> None:
        self._sequence += 1
        detached = dict(event, id=self._sequence)
        if isinstance(detached.get("topic"), str):
            detached["topic"] = safe_topic(detached["topic"])
        wire = json_bytes(bound_debug_event(detached, max_bytes=min(8192, self._max_bytes)))
        self._events.append((entry_id, wire))
        self._bytes += len(wire)
        while len(self._events) > self._max_events or self._bytes > self._max_bytes:
            owner, old = self._events.popleft()
            self._bytes -= len(old)
            self._dropped[owner] += 1

    def read(
        self, entry_id: str, *, after: int = 0, generation: str | None = None, limit: int = 200
    ) -> dict[str, Any]:
        current = self._generations.setdefault(entry_id, uuid.uuid4().hex)
        reset = generation is not None and generation != current
        cursor = 0 if reset else after
        events = []
        for owner, wire in self._events:
            if owner != entry_id:
                continue
            event = json.loads(wire)
            if event["id"] > cursor:
                events.append(event)
                if len(events) >= max(1, min(limit, 1000)):
                    break
        return {
            "generation": current, "events": events,
            "next_cursor": events[-1]["id"] if events else cursor,
            "dropped": self._dropped[entry_id], "reset": reset,
        }

    def clear(self, entry_id: str) -> None:
        self._events = deque((owner, wire) for owner, wire in self._events if owner != entry_id)
        self._bytes = sum(len(wire) for _, wire in self._events)
        self._generations[entry_id] = uuid.uuid4().hex
        self._dropped.pop(entry_id, None)
        self.forget_topics(entry_id)

    def remember_topic(self, entry_id: str, topic: str) -> None:
        try:
            if not topic or any(char in topic for char in "\0+#") or len(topic.encode()) > 1024:
                return
        except UnicodeError:
            return
        topics = self._topics[entry_id]
        topics[topic] = None
        topics.move_to_end(topic)
        if len(topics) > 1000:
            topics.popitem(last=False)

    def topics(self, entry_id: str) -> tuple[str, ...]:
        return tuple(self._topics.get(entry_id, ()))

    def forget_topics(self, entry_id: str) -> None:
        self._topics.pop(entry_id, None)
