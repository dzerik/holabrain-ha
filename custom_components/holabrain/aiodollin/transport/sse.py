"""Receive account events without authenticating or taking over a mobile session."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from ..auth.manager import AuthManager
from ..auth.store import Session
from ..const import APP_ID, APP_SECRET, EP_AREA_GET
from ..dto.state import push_fields
from ..exceptions import AuthError
from .http import HttpTransport

# Only this region has been verified. A cloud response must never select an arbitrary
# destination for an access token, even if it looks like a Dollin subdomain.
_HOSTS = {"eu": "eu-sse.dollin.net"}
_ACCESS = "/v2/sse/access"
_CONFIRM = "/v2/msg/confirm"
_MAX_EVENT = 128 * 1024
_CONFIRM_SECONDS = 60
_RETRY_SECONDS = 30
_RECEIVE_TIMEOUT = 120
type Receiver = Callable[[SseUpdate], bool]


class _SessionLost(Exception):
    """Wait for the normal HTTP owner to replace this session."""


def _checksum(data: str) -> str:
    """Match the app's signed-byte CRC16 over the original UTF-8 data string."""
    value = 0xFFFF
    for byte in data.encode():
        value ^= byte if byte < 128 else byte - 256
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return format(((value & 255) << 8) | ((value >> 8) & 255), "x")


@dataclass(frozen=True, slots=True)
class SseUpdate:
    thing_code: str
    fields: dict[str, Any]
    online: bool | None
    body: dict[str, Any]


def _object(raw: Any) -> dict[str, Any]:
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict):
        raise ValueError("expected an event object")
    return value


def decode_update(data: str, region: str) -> SseUpdate:
    """Unwrap only appliance blocks and cross-check explicit routing when present."""
    message = _object(data)
    code = message.get("thingCode")
    kind = message.get("messageType")
    topic = message.get("topic")
    channel = None
    if topic is not None:
        if not isinstance(topic, str) or not topic.startswith(f"{region}/{region}_"):
            raise ValueError("foreign topic")
        target, _, channel = topic.removeprefix(f"{region}/{region}_").partition("/")
        if channel not in ("dev", "hbt", "will") or (code is not None and code != target):
            raise ValueError("inconsistent topic")
        code = target
        if kind is None:
            kind = "status" if channel == "dev" else "online"
    if not isinstance(code, str) or not code.strip() or "/" in code:
        raise ValueError("invalid event address")
    payload = _object(message.get("data"))
    if kind == "online":
        flag = _object(payload.get("onlineChange")).get("online")
        if str(flag) not in ("0", "1"):
            raise ValueError("invalid availability")
        online = str(flag) == "1"
        if channel is not None and channel != ("hbt" if online else "will"):
            raise ValueError("inconsistent availability")
        return SseUpdate(code, {}, online, {"onlineChange": {"online": flag}})
    if kind != "status" or channel not in (None, "dev"):
        raise ValueError("unsupported route")
    body = {
        k: _object(payload[k])
        for k in ("fault", "query", "change", "deviceStatus")
        if payload.get(k) is not None
    }
    fields, online = push_fields(body)
    if not fields and online is None:
        raise ValueError("empty status")
    return SseUpdate(code, fields, online, body)


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    """Bound even unterminated lines. Support CR, LF and CRLF across packet boundaries."""
    raw = bytearray()
    lines = []
    size = 0
    cr = False
    async for chunk in response.aiter_bytes():
        for byte in chunk:
            if cr and byte == 10:
                cr = False
                continue
            cr = byte == 13
            size += 1
            if size > _MAX_EVENT:
                raise ValueError("oversized SSE event")
            if byte not in (10, 13):
                raw.append(byte)
                continue
            if not raw:
                if lines:
                    yield "\n".join(lines)
                    lines.clear()
                size = 0
            elif raw.startswith(b"data:"):
                lines.append(raw[5:].decode().removeprefix(" "))
            raw.clear()


class SseChannel:
    """One reader per account, with an independent, in-memory receipt cursor."""

    def __init__(self, http: HttpTransport, auth: AuthManager) -> None:
        self._http = http
        self._auth = auth
        self._cursor = 0
        self._confirmed = 0
        self._uid = ""
        self._seen: dict[tuple[int, int, bytes], None] = {}
        self._latest: dict[tuple[str, bool], int] = {}
        self._state = "off"
        self._stats = dict.fromkeys(
            (
                "connections",
                "heartbeats",
                "received",
                "accepted",
                "duplicates",
                "stale",
                "accepted_below_cursor",
                "rejected",
                "ignored",
                "confirmations",
                "errors",
            ),
            0,
        )
        self._last_event: str | None = None
        self._last_heartbeat: str | None = None
        self._last_disconnect: str | None = None
        self._running = False

    @property
    def running(self) -> bool:
        """Whether a reader owns this channel, including during reconnect backoff."""
        return self._running

    def diagnostics(self) -> dict[str, Any]:
        return {
            "state": self._state,
            "connected": self._state == "connected",
            "last_event": self._last_event,
            "last_heartbeat": self._last_heartbeat,
            "last_disconnect": self._last_disconnect,
            **self._stats,
        }

    async def _resolve(self, session: Session) -> bool:
        # Calling the raw OEM transport avoids AuthManager's login/recovery path.
        area = await self._http.oem_request(EP_AREA_GET, {}, access_token=session.access_token)
        rows = _object(area.get("data")).get("list")
        if not isinstance(rows, list):
            return False
        host = _HOSTS[self._http.region]
        domains = [
            row.get("sseDomainUrl")
            for row in rows
            if isinstance(row, dict) and row.get("countryCode") == self._auth.country.upper()
        ]
        return len(domains) == 1 and domains[0] in (
            host,
            f"https://{host}",
            f"https://{host}/",
            f"{host}/",
        )

    def _request(self, path: str, session: Session) -> httpx.Request:
        stream = path == _ACCESS
        params = {"reset": "0"} if stream else {}
        params["offset"] = str(self._cursor)
        if stream:
            params["client_type"] = "1"
        params.update(
            device_id=self._http.device_id,
            src_token="1000",
            req=uuid.uuid4().hex,
            uid=session.uid,
            token=session.access_token,
            appId=APP_ID,
            version="2.2.5",
            timestamp=time.strftime("%Y%m%d%H%M%S"),
        )
        query = "&".join(f"{key}={value}" for key, value in params.items())
        params["sign"] = hashlib.md5(
            f"{path}?{query}&{APP_SECRET}".encode(), usedforsecurity=False
        ).hexdigest()
        return httpx.Request(
            "GET" if stream else "PUT",
            f"https://{_HOSTS[self._http.region]}{path}",
            params=params,
            headers={
                "Accept": "text/event-stream" if stream else "application/json",
                "Cache-Control": "no-cache",
                "Accept-Encoding": "identity",
            },
            extensions={"timeout": httpx.Timeout(15, read=None if stream else 15).as_dict()},
        )

    async def async_run(
        self, receive: Receiver, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        """Run until cancelled. Only use a session established by normal integration I/O."""
        if self._http.region not in _HOSTS:
            self._state = "unsupported"
            return
        if self._running:
            raise RuntimeError("SSE reader already running")
        self._running = True
        blocked: Session | None = None
        resolved: Session | None = None
        session: Session | None = None
        try:
            while True:
                try:
                    session = await self._auth.async_saved_session()
                    if (
                        not session
                        or not session.uid
                        or session.region != self._http.region
                        or session == blocked
                    ):
                        self._state = "waiting"
                    else:
                        if session != resolved:
                            self._state = "resolving"
                            if not await self._resolve(session):
                                self._state = "unsupported"
                                return
                            resolved = session
                        if self._uid != session.uid:
                            self._uid = session.uid
                            self._cursor = self._confirmed = 0
                            self._seen.clear()
                            self._latest.clear()
                        if session != await self._auth.async_saved_session():
                            continue
                        self._state = "connecting"
                        if transport is not None:
                            await self._connect(transport, session, receive)
                        else:
                            # The normal HTTPX client logs URLs at INFO. These requests
                            # carry session parameters. Use the public transport directly
                            # (no URL logging, redirects, cookies or environment proxies).
                            wire = await asyncio.to_thread(
                                httpx.AsyncHTTPTransport, trust_env=False
                            )
                            async with wire:
                                await self._connect(wire, session, receive)
                        self._last_disconnect = "eof"
                        self._state = "retry"
                except (AuthError, _SessionLost):
                    self._last_disconnect = "session"
                    blocked = session
                    self._state = "waiting"
                except Exception as exc:
                    # Even exception text from an HTTP library can include a signed URL.
                    if isinstance(exc, TimeoutError):
                        self._last_disconnect = (
                            "heartbeat_timeout" if self._state == "connected" else "connect_timeout"
                        )
                    elif isinstance(exc, httpx.TransportError):
                        self._last_disconnect = "network"
                    elif isinstance(exc, ValueError):
                        self._last_disconnect = "protocol"
                    else:
                        self._last_disconnect = "internal"
                    self._stats["errors"] += 1
                    self._state = "retry"
                await asyncio.sleep(_RETRY_SECONDS)
        finally:
            self._running = False
            if self._state != "unsupported":
                self._state = "off"

    async def _connect(
        self, wire: httpx.AsyncBaseTransport, session: Session, receive: Receiver
    ) -> None:
        async with asyncio.timeout(20):
            response = await wire.handle_async_request(self._request(_ACCESS, session))
        async with aclosing(response):
            mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if response.status_code in (401, 403):
                raise _SessionLost
            if response.status_code != 200 or mime != "text/event-stream":
                if mime == "application/json":
                    await self._check_response(response)
                raise ValueError("stream unavailable")
            async with aclosing(_events(response)) as events:
                await self._read(events, session, receive, wire)

    async def _check_response(self, response: httpx.Response) -> bool:
        raw = bytearray()
        async for part in response.aiter_bytes():
            raw.extend(part)
            if len(raw) > 8192:
                return False
        code = _object(raw.decode()).get("code")
        if str(code) in ("1004", "12001", "14005"):
            raise _SessionLost
        return response.status_code == 200 and str(code) == "0"

    async def _confirm(self, wire: httpx.AsyncBaseTransport, session: Session) -> None:
        """A failed PUT must leave the last processed ID eligible for another try."""
        try:
            async with asyncio.timeout(12):
                response = await wire.handle_async_request(self._request(_CONFIRM, session))
                async with aclosing(response):
                    if response.status_code in (401, 403):
                        raise _SessionLost
                    if await self._check_response(response):
                        self._confirmed = self._cursor
                        self._stats["confirmations"] += 1
                        return
        except (ValueError, RecursionError, TimeoutError, httpx.HTTPError):
            pass
        self._stats["errors"] += 1

    async def _read(
        self,
        events: AsyncIterator[str],
        session: Session,
        receive: Receiver,
        wire: httpx.AsyncBaseTransport,
    ) -> None:
        clock = asyncio.get_running_loop().time
        deadline = clock() + 5
        heartbeat = _RECEIVE_TIMEOUT
        confirm_at = float("inf")
        while True:
            pending = asyncio.create_task(anext(events))
            try:
                while True:
                    done, _ = await asyncio.wait(
                        {pending}, timeout=max(0, min(deadline, confirm_at) - clock())
                    )
                    if clock() >= deadline:
                        raise TimeoutError
                    if await self._auth.async_saved_session() != session:
                        raise _SessionLost
                    if clock() >= confirm_at:
                        if self._cursor > self._confirmed:
                            await self._confirm(wire, session)
                        confirm_at = clock() + _CONFIRM_SECONDS
                    if done:
                        raw = pending.result()
                        break
            except StopAsyncIteration:
                return
            finally:
                if not pending.done():
                    pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            try:
                event = _object(raw)
                kind = event.get("event_type")
                if type(kind) is not int:
                    raise ValueError
                if kind == 1 and self._state == "connecting":
                    ack = _object(event.get("data"))
                    interval, cycle = ack.get("heatbeat_interval"), ack.get("heatbeat_cycle")
                    if type(interval) is int and type(cycle) is int and interval > 0 and cycle > 0:
                        heartbeat = min(300, max(5, interval * cycle / 1000))
                    self._state = "connected"
                    self._stats["connections"] += 1
                    deadline = clock() + heartbeat
                    confirm_at = clock() + _CONFIRM_SECONDS
                elif self._state != "connected":
                    raise ValueError
                elif kind == 0:
                    deadline = clock() + heartbeat
                    self._stats["heartbeats"] += 1
                    self._last_heartbeat = datetime.now(UTC).isoformat()
                elif kind == 2:
                    self._business(event, receive)
                else:
                    raise ValueError
            except (ValueError, RecursionError, OverflowError):
                self._stats["rejected"] += 1

    def _business(self, event: dict[str, Any], receive: Receiver) -> None:
        self._stats["received"] += 1
        data, mid = event.get("data"), event.get("id")
        if type(mid) is not int or mid <= 0 or not isinstance(data, str):
            raise ValueError
        if _checksum(data) != event.get("sign"):
            raise ValueError

        # The app advances a high-water mark for PUT *after* dispatch. IDs from
        # different publishers need not be consecutive or arrive in ascending order.
        stamp = event.get("timestamp")
        if type(stamp) is not int or stamp <= 0:
            stamp = 0
        key = (mid, stamp, hashlib.sha256(data.encode()).digest())
        if key in self._seen:
            self._stats["duplicates"] += 1
            return
        update = decode_update(data, self._http.region)
        # Compare server times only within this appliance and kind of observation.
        stream = (update.thing_code, bool(update.fields))
        if stamp and stamp < self._latest.get(stream, 0):
            self._stats["stale"] += 1
            return
        if not receive(update):
            self._stats["ignored"] += 1
            return
        self._seen[key] = None
        if len(self._seen) > 256:
            del self._seen[next(iter(self._seen))]
        if stamp:
            self._latest[stream] = stamp
        if mid <= self._cursor:
            self._stats["accepted_below_cursor"] += 1
        self._cursor = max(mid, self._cursor)
        self._stats["accepted"] += 1
        self._last_event = datetime.now(UTC).isoformat()
