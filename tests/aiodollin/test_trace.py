"""Transport observation must preserve wire behavior and exclude authentication bodies."""

from __future__ import annotations

import asyncio
import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import httpx
import pytest

from custom_components.holabrain.aiodollin.exceptions import ApiError, AuthError, NetworkError
from custom_components.holabrain.aiodollin.trace import TraceEvent, body_trace_allowed
from custom_components.holabrain.aiodollin.transport.http import HttpTransport

DICT = "/v1/product/function/dict/get"
DEVICE = "/midea/open/business/v1/appliance/query/device-test"
ALLOWED = [
    "/v1/statistics/data/report/day",
    "/v1/statistics/data/report/month",
    "/v1/statistics/data/report/year",
    DICT,
    DEVICE,
    "/midea/open/business/v1/device/command/device-test",
    "/v1/appliance/deviceCommands/requestNoReply/device-test",
    "/v1/appliance/deviceCommands/query/device-test",
]
FORBIDDEN = [
    "/v1/statistics/data/report/export",
    "/v1/user/login/new", "/v1/user/token/refresh", "/v1/mqtt/certificate/get",
    "/v1/unknown/device-test", DICT + "/extra", DICT + "?secret=x",
    "/midea/open/business/v1/appliance/query/", DEVICE + "/extra",
]


@pytest.mark.parametrize("path", ALLOWED + FORBIDDEN)
def test_body_policy_is_explicit(path):
    assert body_trace_allowed(path) is (path in ALLOWED)


def test_event_detaches_and_caps_bytes():
    source = bytearray(b"x" * 70000)
    event = TraceEvent(datetime.now(UTC), "mqtt", "rx", "in", data=source)
    source[0] = 0
    assert event.data == b"x" * 65536
    assert event.truncated
    assert event.data_size == 70000
    with pytest.raises(FrozenInstanceError):
        event.kind = "tx"


@pytest.mark.parametrize("path", ALLOWED + FORBIDDEN)
@pytest.mark.parametrize("status", [200, 403, 500])
async def test_http_bodies_obey_policy_even_on_errors(path, status):
    events = []
    wire = {"code": 0 if status == 200 else 3110, "data": {"token": "response-secret"}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(status, json=wire)
    )) as client:
        transport = HttpTransport(client, trace_sink=events.append)
        if status == 200:
            assert await transport.oem_request(path, {"model": "MODEL001"}) == wire
        else:
            with pytest.raises((ApiError, AuthError)):
                await transport.oem_request(path, {"model": "MODEL001"})
    assert [event.kind for event in events] == ["request", "response"]
    request, response = events
    assert request.exchange_id == response.exchange_id
    assert request.exchange_id
    assert response.status_code == status
    assert response.business_code == wire["code"]
    assert response.elapsed_ms >= 0
    assert all(not hasattr(event, "headers") for event in events)
    if path in ALLOWED:
        assert json.loads(request.data) == {"model": "MODEL001"}
        assert json.loads(response.data) == wire
    else:
        assert request.data is response.data is None


async def test_concurrent_exchanges_keep_model_and_appliance_identity():
    events = []
    first_started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        body = json.loads(request.content)
        if body.get("model") == "MODEL001":
            first_started.set()
            await release.wait()
        return httpx.Response(200, json={"code": 0, "data": body})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = HttpTransport(client, trace_sink=events.append)
        slow = asyncio.create_task(transport.oem_request(DICT, {"model": "MODEL001"}))
        await first_started.wait()
        await transport.oem_request(DICT, {"model": "MODEL002"})
        await transport.oem_request(DEVICE, {"command": {"power": 0}})
        release.set()
        await slow
    pairs = {}
    for event in events:
        pairs.setdefault(event.exchange_id, []).append(event)
    assert len(pairs) == 3
    assert {pair[0].model for pair in pairs.values()} == {None, "MODEL001", "MODEL002"}
    for request, response in pairs.values():
        assert request.model == response.model
        assert request.resource_id == response.resource_id
        assert json.loads(response.data)["data"] == json.loads(request.data)
    appliance = next(pair for pair in pairs.values() if pair[0].resource_id)
    assert appliance[0].resource_id == "device-test"
    assert "device-test" not in appliance[0].path


async def test_bad_json_and_network_failure_still_trace_without_changing_errors():
    events = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(502, content=b"not-json")
    )) as client:
        with pytest.raises(ApiError, match="non-JSON"):
            await HttpTransport(client, trace_sink=events.append).oem_request(DEVICE)
    assert events[-1].data == b"not-json"
    events.clear()

    def offline(req):
        raise httpx.ConnectError("wire-secret", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as client:
        with pytest.raises(NetworkError):
            await HttpTransport(client, trace_sink=events.append).oem_request(DEVICE)
    assert events[-1].kind == "error"
    assert events[-1].data is None
    assert "wire-secret" not in repr(events)


async def test_observer_failure_does_not_change_success_or_business_error():
    def broken(event):
        raise RuntimeError("observer")

    for code in (0, 3110):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req, code=code: httpx.Response(200, json={"code": code})
        )) as client:
            transport = HttpTransport(client, trace_sink=broken)
            if code:
                with pytest.raises(ApiError) as err:
                    await transport.oem_request(DICT)
                assert err.value.code == code
            else:
                assert await transport.oem_request(DICT) == {"code": 0}
