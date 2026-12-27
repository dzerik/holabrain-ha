"""Replay sanitized HA journal events without connecting to a real account."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.audit import audit
from scripts.device_profiles.journal import journal_target, learn
from scripts.device_profiles.model import Profile, device_id

from custom_components.holabrain.aiodollin.redact import pseudonym
from custom_components.holabrain.aiodollin.trace import TraceEvent
from custom_components.holabrain.aiodollin.transport.sse import decode_update
from custom_components.holabrain.redaction import sanitize_trace

MODEL = "TEST0001"
REF = pseudonym("314")
START = datetime(2025, 1, 1, tzinfo=UTC)
DEVICE = device_id("0xF9", MODEL)


def sse(t: int, change: dict, *, online: bool = False) -> dict:
    update = decode_update(
        json.dumps(
            {
                "thingCode": "314",
                "messageType": "online" if online else "status",
                "data": json.dumps({"onlineChange" if online else "change": change}),
            }
        ),
        "eu",
    )
    return sanitize_trace(
        TraceEvent(
            START + timedelta(seconds=t),
            "sse",
            "status" if update.fields else "availability",
            "in",
            resource_id=update.thing_code,
            data=json.dumps(update.body).encode(),
        )
    )


def http(t: int, fields: dict, *, write: bool = False, code: int = 0) -> list:
    route = "device/command" if write else "appliance/query"
    bodies = [
        {"instruction": fields} if write else {"query": "1"},
        {"code": code, "data": {} if write else {"query": fields, "fault": {"faultCode": "0"}}},
    ]
    return [
        sanitize_trace(
            TraceEvent(
                START + timedelta(seconds=t + i),
                "http",
                "response" if i else "request",
                "in" if i else "out",
                path=f"/midea/open/business/v1/{route}/314",
                exchange_id=f"request-{t}",
                status_code=200 if i else None,
                business_code=code if i else None,
                resource_id="314",
                model=MODEL,
                data=json.dumps(body).encode(),
            )
        )
        for i, body in enumerate(bodies)
    ]


def session(events: list, generation: str = "PRIVATE", **kw) -> dict:
    return {
        "generation": generation,
        "events": [dict(e, id=i) for i, e in enumerate(events, 1)],
        **kw,
    }


def review(*logs: dict) -> dict:
    p = Profile(DEVICE.copy())
    learn(p, list(logs), REF)
    return p.data["learning"]


def test_round_trip_cli_receipts_and_status_only_make_sensors(tmp_path: Path):
    log = tmp_path / "events.json"
    out = tmp_path / "output"
    events = [
        *http(0, {"power": "0", "messageNo": "PRIVATE", "api_key": "PRIVATE"}),
        *http(2, {"power": "1"}, write=True),
        sse(4, {"power": "1", "someText": "sensitive-value"}),
        *http(5, {"power": "0"}, write=True),
        *http(7, {"power": "0"}),
        dict(sse(9, {"foreign": "1"}), device_ref=pseudonym("987")),
        dict(sse(10, {"other": "1"}), transport="mqtt"),
    ]
    log.write_text(json.dumps({"journal": session(events, dropped=3)}))
    args = [
        "build",
        "--type",
        "0xF9",
        "--model",
        MODEL,
        "--protocol",
        "2",
        "--journal",
        str(log),
        "--out",
        str(out),
    ]
    with pytest.raises(SystemExit):
        main(args)
    assert not out.exists()
    assert main([*args, "--device-ref", REF]) == 0
    p = json.loads((out / "profile.json").read_text())
    assert set(p["properties"]) == {"power", "faultCode", "someText"}
    assert p["properties"]["power"]["platform"] == "sensor"
    assert p["properties"]["power"]["verification"] == "observed"
    assert not p["commands"]
    learned = p["learning"]
    assert learned["fields"]["power"] == {"http": 2, "sse": 1, "changes": 2, "distinct": 2}
    assert learned["commands"] == [
        {"fields": ["power"], "accepted": True, "outcome": "matched", "via": via, "lag_ms": ms}
        for via, ms in [("sse", 1000), ("http", 2000)]
    ]
    report = audit(p)["learning"]
    assert report["accepted"] == 2 and report["varying_keys"] == ["power"]
    assert report["frames"] == {"http": 2, "sse": 1} and report["dropped"] == 3
    assert report["skipped"] == {"unrelated": 2}
    for path in out.iterdir():
        for raw in (REF, "sensitive-value", "PRIVATE", START.isoformat(), "request-5"):
            assert raw not in path.read_text()


def test_account_binds_only_selected_device(tmp_path: Path):
    row = {"device_type": "0xF9", "model": MODEL, "thing_protocol": 1, "raw": {"deviceSubType": 3}}
    devices = {REF: row}
    doc = {"data": {"devices": devices}}
    device = {**DEVICE, "protocol": 1, "subtype": "3"}
    assert journal_target(device, [doc], None) == REF
    devices["appliance-99999999"] = row
    with pytest.raises(ValueError):
        journal_target(device, [doc], None)
    assert journal_target(device, [doc], REF) == REF
    with pytest.raises(ValueError):
        journal_target({**device, "protocol": 2}, [doc], REF)
    with pytest.raises(ValueError):
        journal_target({**device, "model": None}, [], REF)
    with pytest.raises(ValueError):
        journal_target(device, [], "314")
    (tmp_path / "d").write_text(json.dumps(doc))
    (tmp_path / "j").write_text(json.dumps(session([sse(1, {"power": 0})])))
    out = tmp_path / "out"
    assert (
        main(
            [
                "build",
                "--diagnostics",
                str(tmp_path / "d"),
                "--device-ref",
                REF,
                "--journal",
                str(tmp_path / "j"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    assert json.loads((out / "profile.json").read_text())["device"] == device


@pytest.mark.parametrize(
    ("events", "result"),
    [
        (http(1, {"power": "1"}, write=True), "no_followup"),
        (http(1, {"power": "1"}, write=True)[:1], "no_response"),
        (http(1, {"power": "1"}, write=True, code=7), "rejected"),
        (http(1, {"power": "0"}, write=True), "unchanged"),
        (http(1, {"power": "1", "zone": "2"}, write=True), "compound"),
        (http(1, {"power": "1", "other": None}, write=True), "invalid_command"),
        (http(91, {"power": "1"}, write=True), "no_baseline"),
        ([*http(1, {"power": "1"}, write=True), sse(33, {"power": "1"})], "late"),
        ([*http(1, {"power": "1"}, write=True), sse(2, {"power": "1"})], "overlap"),
        (
            [*http(1, {"power": "1"}, write=True), sse(3, {"power": 0}), sse(4, {"power": 1})],
            "different",
        ),
        ([*http(1, {"power": "1"}, write=True), *http(3, {"other": 2}, write=True)], "superseded"),
        (
            [*http(1, {"power": "1"}, write=True), sse(3, {"online": "0"}, online=True)],
            "interrupted",
        ),
        (
            [*http(1, {"power": "1"}, write=True), dict(sse(3, {"power": 1}), truncated=True)],
            "interrupted",
        ),
    ],
)
def test_command_requires_independent_evidence(events: list, result: str):
    info = review(session([sse(0, {"power": "0"}), *events]))
    assert info["commands"][0]["outcome"] == result
    assert "matched" not in info["outcomes"]


def test_repeated_commands_and_recording_boundaries():
    info = review(
        session([sse(0, {"power": "0"}), *http(2, {"power": "1"}, write=True)]),
        session(
            [
                sse(4, {"power": "1"}),
                *http(5, {"power": "0"}, write=True),
                *http(7, {"power": "0"}, write=True),
                sse(9, {"power": "0"}),
            ],
            "next",
        ),
    )
    assert info["outcomes"] == {"no_followup": 1, "superseded": 1, "no_baseline": 1}
    assert info["fields"]["power"]["changes"] == 1


def test_outdated_or_unpaired_http_replies_do_not_teach_fields():
    before, after = http(0, {"stale": 1})
    events = [before, *http(0, {"power": 1}, write=True), after]
    events[1]["exchange_id"] = events[2]["exchange_id"] = "other"
    info = review(
        session(
            [
                *events,
                *http(4, {"broken": 1}, code=1),
                http(7, {"orphan": 1})[1],
                dict(http(9, {"wrong": 1})[0], path="/foreign"),
            ]
        )
    )
    assert not info["fields"]
    assert info["skipped"] == {
        "overlapping_query": 1,
        "query_rejected": 1,
        "unpaired": 1,
        "route": 1,
    }


def test_malformed_and_replayed_logs_fail_closed():
    status = sse(0, {"power": "0"})
    log = session([status])
    for logs in [
        [log, log],
        [session([])],
        [session([dict(status, model="OTHER123")])],
        [session([dict(status, at="yesterday")])],
        [session([sse(1, {"power": 1}), status])],
        [session([dict(status, device_ref="appliance-aabbccdd")])],
        [session([status] * 1001)],
        [session([status], dropped=-1)],
        [session([http(2, {})[0]] * 2)],
        [dict(log, events=log["events"] * 2)],
    ]:
        with pytest.raises(ValueError):
            review(*logs)


def test_ignore_incomplete_nested_status_and_masked_fields():
    log = session(
        [
            *http(0, {"fresh": 1, "<truncated>": True}),
            sse(2, {"hidden": "**REDACTED**", "other": "<unparsed JSON text>", "valid": 0}),
            *http(3, {"valid": 1}, write=True),
            sse(5, {"online": "0", "valid": 1}),
        ]
    )
    report = review(log)
    assert report["fields"] == {"valid": {"sse": 1, "distinct": 1}}
    assert report["skipped"] == {"omitted": 1, "offline": 1}
    assert report["outcomes"] == {"interrupted": 1}


def test_alternate_route_flat_query_and_failed_ack():
    query = http(0, {})
    query[1]["body"]["data"] = {"power": "0"}
    for e in query:
        e["path"] = "/v1/appliance/deviceCommands/query/" + REF
    command = http(2, {"power": "1"}, write=True)
    for e in command:
        e["path"] = "/v1/appliance/deviceCommands/requestNoReply/" + REF
    command[1]["status_code"] = 500
    report = review(session([*query, *command, sse(4, {"power": "1"})]))
    assert report["fields"]["power"]["changes"] == 1
    assert report["outcomes"] == {"rejected": 1}
    assert not report["commands"][0]["accepted"]
