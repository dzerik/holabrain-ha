"""Offline checks for the account event stream, independent of HA."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from custom_components.holabrain.aiodollin import DollinClient, InMemoryTokenStore
from custom_components.holabrain.aiodollin.auth.store import Session
from custom_components.holabrain.aiodollin.transport.sse import decode_update


def test_status_is_nested_twice_and_excludes_metadata():
    data = json.dumps(
        {
            "messageType": "status",
            "thingCode": "314",
            "data": json.dumps(
                {
                    "header": {"clientId": "client", "other": 2},
                    "query": {"realTemp": "29"},
                    "fault": {"faultCode": "0"},
                }
            ),
        }
    )
    update = decode_update(data, "eu")
    assert update.thing_code == "314"
    assert update.fields == {"realTemp": "29", "faultCode": "0"}
    assert update.online is None


def test_explicit_topic_requires_consistent_address():
    code = "312"
    msg = {
        "thingCode": code,
        "topic": "eu/eu_314/dev",
        "messageType": "status",
        "data": {"query": {"realTemp": 12}},
    }
    with pytest.raises(ValueError):
        decode_update(json.dumps(msg), "eu")


@pytest.mark.parametrize(("flag", "online"), [(1, True), ("0", False)])
def test_availability_is_not_status(flag, online):
    event = {
        "messageType": "online",
        "thingCode": "314",
        "data": {"onlineChange": {"online": flag}, "query": {"realTemp": "40"}},
    }
    update = decode_update(json.dumps(event), "eu")
    assert update.online is online
    assert not update.fields


ACK = {"event_type": 1, "data": '{"heatbeat_cycle":2,"heatbeat_interval":60000}'}
STATUS = {
    "event_type": 2,
    "id": 13,
    "sign": "6b35",
    "data": '{"messageType":"status","thingCode":"314","data":{"query":{"realTemp":"29"}}}',
}
SESSION = Session("private-test-token", uid="314159")
HOST = "eu-sse.dollin.net"


def area(request):
    assert request.url.path == "/v1/user/area/get"
    assert request.headers["accessToken"] == SESSION.access_token
    return httpx.Response(
        200, json={"code": 0, "data": {"list": [{"countryCode": "RU", "sseDomainUrl": HOST}]}}
    )


class Feed(httpx.AsyncByteStream):
    def __init__(self, *events):
        self.events = events
        self.idle = asyncio.Event()
        self.closed = False

    async def __aiter__(self):
        for event in self.events:
            payload = b"data: " + json.dumps(event).encode() + b"\r\n\r\n"
            yield payload[:13]
            yield payload[13:-1]
            yield payload[-1:]
        self.idle.set()
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def stream(feed):
    return httpx.Response(
        200, headers={"content-type": "text/event-stream; charset=utf-8"}, stream=feed
    )


async def test_verified_status_uses_current_session_and_closes_without_leaking_url(caplog):
    feed = Feed(ACK, {"event_type": 0}, {**STATUS, "sign": "bad"}, STATUS, STATUS)
    requests = []
    updates = []

    def serve(request):
        requests.append(request)
        return stream(feed)

    caplog.set_level("DEBUG")
    async with httpx.AsyncClient(transport=httpx.MockTransport(area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION), device_id="test-id")
        task = asyncio.create_task(
            client.sse.async_run(
                lambda event: updates.append(event) is None, transport=httpx.MockTransport(serve)
            )
        )
        try:
            async with asyncio.timeout(1):
                await feed.idle.wait()
            assert client.sse.diagnostics()["connected"]
            assert client.sse.diagnostics()["heartbeats"] == 1
            assert client.sse.diagnostics()["rejected"] == 1
            assert client.sse.diagnostics()["duplicates"] == 1
            assert [update.fields for update in updates] == [{"realTemp": "29"}]
            (request,) = requests
            assert request.url.host == HOST
            assert request.url.path == "/v2/sse/access"
            params = request.url.params
            assert params["device_id"] == "test-id" and params["offset"] == "0"
            assert params["token"] == SESSION.access_token
            assert params["reset"] == "0" and params["client_type"] == "1"
            assert "sign" in params
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert feed.closed and not client.sse.diagnostics()["connected"]
        assert SESSION.access_token not in caplog.text
        assert SESSION.access_token not in repr(client.sse.diagnostics())


async def test_confirm_processed_id_and_keep_connection_after_refused_confirmation(monkeypatch):
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_CONFIRM_SECONDS", 0.02)
    feed = Feed(ACK, STATUS)
    confirms = []

    def serve(request):
        if request.method == "GET":
            return stream(feed)
        confirms.append(request)
        return httpx.Response(200, json={"code": 0 if len(confirms) > 1 else 12})

    async with httpx.AsyncClient(transport=httpx.MockTransport(area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION), device_id="test-id")
        task = asyncio.create_task(
            client.sse.async_run(lambda event: True, transport=httpx.MockTransport(serve))
        )
        try:
            async with asyncio.timeout(0.5):
                while client.sse.diagnostics()["confirmations"] < 1:
                    await asyncio.sleep(0.005)
            assert client.sse.diagnostics()["connected"]
            assert len(confirms) == 2
            for request in confirms:
                assert request.method == "PUT" and request.url.path == "/v2/msg/confirm"
                assert request.url.params["offset"] == "13"
                assert request.url.params["device_id"] == "test-id"
                assert not request.content
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "domain",
    [
        "https://eu-sse.dollin.net.evil.test",
        "http://eu-sse.dollin.net",
        "https://eu-sse.dollin.net@evil.test/",
        None,
    ],
)
async def test_never_send_session_to_an_unverified_host(domain):
    def wrong_area(request):
        return httpx.Response(
            200, json={"code": 0, "data": {"list": [{"countryCode": "RU", "sseDomainUrl": domain}]}}
        )

    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(wrong_area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION))
        async with asyncio.timeout(1):
            await client.sse.async_run(
                lambda _: True, transport=httpx.MockTransport(requests.append)
            )
        assert not requests
        assert client.sse.diagnostics()["state"] == "unsupported"


async def test_resume_only_from_applied_status_and_reject_duplicate(monkeypatch):
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_RETRY_SECONDS", 0.01)
    received, offsets = [], []
    change = {
        "event_type": 2,
        "id": 14,
        "sign": "81da",
        "data": '{"messageType":"status","thingCode":"314","data":{"change":{"realTemp":"26"}}}',
    }
    feed = Feed(ACK, STATUS, change)

    def serve(request):
        offsets.append(request.url.params["offset"])
        if len(offsets) == 1:
            raw = "".join(
                "data: " + json.dumps(e) + "\n\n"
                for e in [STATUS, ACK, STATUS, {**change, "sign": "wrong"}]
            )
            return httpx.Response(200, text=raw, headers={"content-type": "text/event-stream"})
        return stream(feed)

    async with httpx.AsyncClient(transport=httpx.MockTransport(area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION))
        task = asyncio.create_task(
            client.sse.async_run(
                lambda event: received.append(event.fields["realTemp"]) is None,
                transport=httpx.MockTransport(serve),
            )
        )
        try:
            async with asyncio.timeout(1):
                await feed.idle.wait()
            assert offsets == ["0", "13"]
            assert client.sse.diagnostics()["last_disconnect"] == "eof"
            assert received == ["29", "26"]
            assert client.sse.diagnostics()["duplicates"] == 1
            assert client.sse.diagnostics()["rejected"] == 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_account_rejection_does_not_login_or_reuse_a_rejected_token(monkeypatch):
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_RETRY_SECONDS", 0.01)
    store = InMemoryTokenStore(SESSION)
    tokens, areas = [], []
    feed = Feed(ACK)

    def lookup(request):
        areas.append(request.url.path)
        return httpx.Response(
            200, json={"code": 0, "data": {"list": [{"countryCode": "RU", "sseDomainUrl": HOST}]}}
        )

    def serve(request):
        tokens.append(request.url.params["token"])
        if len(tokens) == 1:
            return httpx.Response(200, json={"code": 1004, "message": "invalid"})
        return stream(feed)

    async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
        client = DollinClient.create(http, store, account="test", password="unused")
        task = asyncio.create_task(
            client.sse.async_run(lambda _: True, transport=httpx.MockTransport(serve))
        )
        try:
            async with asyncio.timeout(1):
                while client.sse.diagnostics()["state"] != "waiting":
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.03)
                assert tokens == [SESSION.access_token]
                await store.save(Session("new-token", uid=SESSION.uid))
                await feed.idle.wait()
            assert tokens == [SESSION.access_token, "new-token"]
            assert areas == ["/v1/user/area/get"] * 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_cursor_is_not_a_sequence_number_for_device_state(monkeypatch):
    """A later change may have a lower ID. Confirm the maximum, deliver each new frame."""
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_CONFIRM_SECONDS", 0.02)
    change = {
        "event_type": 2,
        "id": 7,
        "timestamp": 102,
        "sign": "81da",
        "data": '{"messageType":"status","thingCode":"314","data":{"change":{"realTemp":"26"}}}',
    }
    feed = Feed(
        ACK,
        {**STATUS, "timestamp": 100},
        change,
        change,
        {**STATUS, "id": 6, "timestamp": 101},
        {**STATUS, "id": 7, "timestamp": 103},
    )
    accepted, confirmed = [], []

    def serve(request):
        if request.method == "GET":
            return stream(feed)
        confirmed.append(request.url.params["offset"])
        return httpx.Response(200, json={"code": 0})

    async with httpx.AsyncClient(transport=httpx.MockTransport(area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION))
        task = asyncio.create_task(
            client.sse.async_run(
                lambda event: accepted.append(event.fields["realTemp"]) is None,
                transport=httpx.MockTransport(serve),
            )
        )
        try:
            async with asyncio.timeout(1):
                while not confirmed:
                    await asyncio.sleep(0.005)
            assert accepted == ["29", "26", "29"]
            assert confirmed == ["13"]
            assert client.sse.diagnostics()["duplicates"] == 1
            assert client.sse.diagnostics()["stale"] == 1
            assert client.sse.diagnostics()["accepted_below_cursor"] == 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TimeoutError("secret-url"), "heartbeat_timeout"),
        (httpx.ReadError("secret-url"), "network"),
        (ValueError("secret-url"), "protocol"),
    ],
)
async def test_disconnect_reason_survives_retry_without_session_data(monkeypatch, error, reason):
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_RETRY_SECONDS", 0.01)
    feed = Feed(ACK)
    attempts = 0

    async def connect(self, wire, session, receive):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            self._state = "connected"
            raise error
        feed.idle.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(sse.SseChannel, "_connect", connect)
    async with httpx.AsyncClient(transport=httpx.MockTransport(area)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION))
        task = asyncio.create_task(
            client.sse.async_run(lambda _: True, transport=httpx.MockTransport(area))
        )
        try:
            async with asyncio.timeout(1):
                await feed.idle.wait()
            stats = client.sse.diagnostics()
            assert stats["last_disconnect"] == reason
            assert stats["errors"] == 1
            assert "secret-url" not in repr(stats)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_standalone_snapshots_heartbeat_eof_resume_and_clean_exit(monkeypatch):
    from custom_components.holabrain.aiodollin.transport import sse

    monkeypatch.setattr(sse, "_RETRY_SECONDS", 0.01)
    offsets, paths = [], []
    resumed = Feed(ACK, {"event_type": 0}, STATUS)

    def serve(request):
        offsets.append(request.url.params["offset"])
        if len(offsets) == 1:
            raw = "".join(
                "data: " + json.dumps(event) + "\n\n"
                for event in (ACK, {"event_type": 0}, {"event_type": 0}, STATUS)
            )
            return httpx.Response(200, text=raw, headers={"content-type": "text/event-stream"})
        return stream(resumed)

    def api(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/home/index"):
            result = [{"thingCode": "314", "deviceType": "0xE1", "online": 1}]
        elif request.url.path.endswith("/query/314"):
            result = {"query": {"realTemp": "27", "doorstatus": "0"}}
        else:
            return area(request)
        return httpx.Response(200, json={"code": 0, "data": result})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(serve))
    async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as http:
        client = DollinClient.create(http, InMemoryTokenStore(SESSION))
        async with asyncio.timeout(2), client.connect(poll_interval=None) as conn:
            events = conn.events()
            assert (await anext(events)).fields["realTemp"] == "27"
            pushed = await anext(events)
            assert pushed.source == "sse"
            assert pushed.fields == {"realTemp": "29", "doorstatus": "0"}
            await resumed.idle.wait()
            assert paths[0].endswith("/home/index") and paths[1].endswith("/query/314")
            assert offsets == ["0", "13"]
            stats = conn.diagnostics()["sse"]
            assert stats["heartbeats"] == 3 and stats["connections"] == 2
            assert stats["last_disconnect"] == "eof"
            assert stats["duplicates"] == 1
            with pytest.raises(RuntimeError):
                await client.sse.async_run(lambda _: True)
        assert not http.is_closed and not client.sse.running and resumed.closed
