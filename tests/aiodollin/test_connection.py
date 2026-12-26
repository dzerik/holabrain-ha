"""Standalone account lifetime with no Home Assistant or live network."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from custom_components.holabrain.aiodollin import (
    AuthError,
    Device,
    DeviceState,
    DollinClient,
    InMemoryTokenStore,
    NetworkError,
    Session,
)
from custom_components.holabrain.aiodollin.transport.sse import SseUpdate


@pytest.fixture
async def client(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail())) as http:
        c = DollinClient.create(http, InMemoryTokenStore(Session("test", uid="test")))
        c.devices.async_list = AsyncMock(return_value=[Device("a", "A", "0xE1", "TEST", True)])
        c.devices.async_get_state = AsyncMock(
            return_value=DeviceState.from_query("a", {"power": "0", "door": "1"})
        )

        async def hold(receive):
            await asyncio.Event().wait()

        monkeypatch.setattr(c.sse, "async_run", hold)
        yield c, http


async def test_initial_snapshot_delta_and_exit(client):
    c, http = client
    stopped = asyncio.Event()

    async def stream(receive):
        c.devices.async_get_state.assert_awaited_once_with("a")
        assert not receive(SseUpdate("other", {"door": "0"}, None, {}))
        assert receive(SseUpdate("a", {"door": "0"}, None, {}))
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    c.sse.async_run = stream
    async with asyncio.timeout(1), c.connect(poll_interval=None) as conn:
        assert conn.devices[0].thing_code == "a"
        events = conn.events()
        first, delta = await anext(events), await anext(events)
        assert (first.source, first.fields["door"]) == ("http", "1")
        assert (delta.source, delta.thing_code) == ("sse", "a")
        assert delta.fields == {"power": "0", "door": "0"}
        assert first.fields["door"] == "1"
        with pytest.raises(RuntimeError):
            async with c.connect():
                pytest.fail()
    assert stopped.is_set()
    assert await anext(events, None) is None
    assert not http.is_closed
    c.devices.async_get_state.assert_awaited_once()


async def test_poll_retries_and_does_not_overwrite_newer_sse(client):
    c, _ = client
    callbacks = []

    async def stream(receive):
        callbacks.append(receive)
        await asyncio.Event().wait()

    async def read(code):
        count = c.devices.async_get_state.await_count
        if count == 1:
            raise NetworkError("temporary")
        if count == 2:
            callbacks[0](SseUpdate("a", {"power": "1"}, True, {}))
        return DeviceState.from_query(code, {"power": str(count)})

    c.sse.async_run = stream
    c.devices.async_get_state.side_effect = read
    async with asyncio.timeout(1), c.connect(poll_interval=0.01) as conn:
        events = conn.events()
        first, second = await anext(events), await anext(events)
        assert first.source == "sse"
        assert second.source == "http" and second.fields["power"] == "3"
        assert conn.diagnostics()["poll_errors"] == 1


async def test_token_renewal_independent_of_http_polling(client, monkeypatch):
    c, _ = client
    from custom_components.holabrain.aiodollin import connection

    monkeypatch.setattr(connection, "_TOKEN_CHECK", 0.01)
    remaining = iter([7200, 60])
    c.token_seconds_remaining = lambda: next(remaining, 7200)
    c.async_extend_token = AsyncMock(return_value="renewed")
    async with asyncio.timeout(1), c.connect(poll_interval=None):
        while not c.async_extend_token.await_count:
            await asyncio.sleep(0.005)
    c.async_extend_token.assert_awaited_once()
    c.devices.async_get_state.assert_awaited_once()


async def test_failed_setup_releases_owner_and_stops_before_stream(client):
    c, _ = client
    c.devices.async_get_state.side_effect = AuthError("rejected")
    with pytest.raises(AuthError):
        async with c.connect():
            pytest.fail()
    c.devices.async_get_state.side_effect = None
    async with c.connect() as conn:
        assert (await anext(conn.events())).source == "http"


async def test_failure_during_poll_reaches_consumer(client):
    c, _ = client
    c.devices.async_get_state.side_effect = [
        DeviceState.from_query("a", {}), AuthError("lost")
    ]
    async with asyncio.timeout(1), c.connect(poll_interval=0.01) as conn:
        events = conn.events()
        await anext(events)
        with pytest.raises(AuthError):
            await anext(events)


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf"), True])
async def test_invalid_interval_never_opens_stream(client, interval):
    c, _ = client
    with pytest.raises(ValueError):
        async with c.connect(poll_interval=interval):
            pytest.fail()
    c.devices.async_list.assert_not_called()


async def test_slow_consumer_has_bounded_snapshots_and_cancellation(client, monkeypatch):
    from custom_components.holabrain.aiodollin import connection

    monkeypatch.setattr(connection, "_BUFFER", 2)
    c, _ = client
    ready = asyncio.Event()

    async def stream(receive):
        for i in range(3):
            assert receive(SseUpdate("a", {"counter": str(i)}, None, {}))
        ready.set()
        await asyncio.Event().wait()

    c.sse.async_run = stream
    async with asyncio.timeout(1), c.connect(poll_interval=None) as conn:
        await ready.wait()
        events = conn.events()
        assert conn.diagnostics()["dropped"] == 2
        assert (await anext(events)).fields["counter"] == "1"
        assert (await anext(events)).fields["counter"] == "2"
        waiter = asyncio.create_task(anext(events, None))
        await asyncio.sleep(0)
    assert await waiter is None
