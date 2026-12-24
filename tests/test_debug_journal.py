"""Exercise the journal's public storage boundary, including privacy and cursors."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from custom_components.holabrain.aiodollin.trace import TraceEvent
from custom_components.holabrain.debug_journal import DebugJournal
from custom_components.holabrain.redaction import sanitize_trace


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def test_eviction_and_clear_are_entry_scoped():
    journal = DebugJournal(max_events=2, max_bytes=4096)
    journal.append("a", {"kind": "rx", "value": 1})
    journal.append("b", {"kind": "rx", "value": 2})
    journal.append("a", {"kind": "rx", "value": 3})
    a = journal.read("a")
    assert [e["value"] for e in a["events"]] == [3]
    assert a["dropped"] == 1
    journal.clear("a")
    assert [e["value"] for e in journal.read("b")["events"]] == [2]
    reset = journal.read("a", after=a["next_cursor"], generation=a["generation"])
    assert reset["reset"]
    assert reset["generation"] != a["generation"]
    assert reset["dropped"] == 0
    journal.append("a", {"value": 4})
    assert journal.read("a", after=a["next_cursor"], generation=a["generation"])["events"]


def test_selected_entry_paging_never_skips_an_event():
    journal = DebugJournal()
    for i in range(10):
        journal.append("a", {"value": i})
        journal.append("b", {"value": i + 100})
    cursor, values, generation = 0, [], None
    for _ in range(5):
        page = journal.read("a", after=cursor, generation=generation, limit=2)
        values.extend(e["value"] for e in page["events"])
        assert page["next_cursor"] > cursor
        cursor, generation = page["next_cursor"], page["generation"]
    assert values == list(range(10))
    assert not journal.read("a", after=cursor)["events"]


def test_append_and_read_are_detached_and_redacted():
    journal = DebugJournal()
    value = {"nested": [{"ACCESS-TOKEN": "token-canary", "Pass_Word": "pw-canary",
                          "certificate": "cert-canary", "thingCode": "id-canary",
                          "btToken": "bt-canary", "btMac": "mac-canary",
                          "location": "location-canary", "ok": 1}],
             "blob": "-----BEGIN PRIVATE KEY-----\nPEM-canary\n-----END PRIVATE KEY-----"}
    journal.append("a", value)
    value["nested"][0]["ok"] = 2
    page = journal.read("a")
    assert page["events"][0]["nested"][0]["ok"] == 1
    assert b"canary" not in encoded(page)
    page["events"][0]["nested"][0]["ok"] = 3
    assert journal.read("a")["events"][0]["nested"][0]["ok"] == 1


@pytest.mark.parametrize("data,truncated,format_name", [
    (b"plain secret-canary", False, "text"),
    (b"\xffsecret-canary", False, "binary"),
    (b'{"password":"secret-canary"}', True, "truncated"),
    (b'{"password":"secret-canary', False, "text"),
])
def test_non_json_or_cut_bodies_never_expose_raw_preview(data, truncated, format_name):
    journal = DebugJournal()
    event = TraceEvent(datetime.now(UTC), "mqtt", "rx", "in", data=data,
                       topic="private-device/topic", truncated=truncated)
    journal.append("a", sanitize_trace(event))
    result = journal.read("a")["events"][0]
    assert result["body_format"] == format_name
    assert result["data_size"] == len(data)
    assert "body" not in result
    assert b"secret-canary" not in encoded(result)
    assert b"private-device" not in encoded(result)


def test_http_route_policy_is_repeated_before_storage():
    journal = DebugJournal()
    for path in ("/v1/user/login/new", "/v1/token/refresh", "/v1/certificate/get", "/unknown"):
        journal.append("a", sanitize_trace(TraceEvent(
            datetime.now(UTC), "http", "response", "in", path=path,
            data=b'{"data":"auth-canary"}',
        )))
    page = journal.read("a")
    assert b"auth-canary" not in encoded(page)
    assert all("body" not in event for event in page["events"])


def test_oversized_json_is_redacted_before_valid_json_truncation():
    journal = DebugJournal()
    data = encoded({"accessToken": "canary", "words": ["слово" * 1000] * 4})
    event = TraceEvent(datetime.now(UTC), "http", "response", "in",
                       path="/v1/product/function/dict/get", data=data, model="MODEL001")
    safe = sanitize_trace(event)
    assert len(encoded(safe)) <= 8192
    assert safe["truncated"]
    journal.append("a", safe)
    result = journal.read("a")["events"][0]
    assert len(encoded(result)) <= 8192
    assert b"canary" not in encoded(result)
    assert result["model"] == "MODEL001"


def test_utf8_byte_budget_and_export_limit():
    journal = DebugJournal(max_bytes=1000)
    for i in range(10):
        journal.append("a", {"text": "я" * 100, "value": i})
    page = journal.read("a", limit=1000)
    assert 0 < len(page["events"]) < 10
    assert sum(len(encoded(e)) for e in page["events"]) <= 1000
    assert page["dropped"] == 10 - len(page["events"])
    assert [e["value"] for e in page["events"]] == list(range(10-len(page["events"]), 10))


def test_topic_index_is_bounded_separate_and_entry_scoped():
    journal = DebugJournal()
    for i in range(1001):
        journal.remember_topic("a", f"private/{i}")
    journal.remember_topic("a", "wild/#")
    journal.remember_topic("b", "other/private")
    assert len(journal.topics("a")) == 1000
    assert "private/1000" in journal.topics("a")
    assert "wild/#" not in journal.topics("a")
    assert b"private" not in encoded(journal.read("a"))
    journal.clear("a")
    assert journal.topics("a") == ()
    assert journal.topics("b") == ("other/private",)
    journal.forget_topics("b")
    assert journal.topics("b") == ()


def test_deep_payload_and_nonfinite_numbers_still_produce_safe_json():
    journal = DebugJournal()
    value = {"token": "deep-canary"}
    for _ in range(50):
        value = {"child": value}
    journal.append("a", {"value": value, "number": float("inf")})
    result = journal.read("a")
    assert "deep-canary" not in json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("nested", [
    '{"accessToken":"encoded-canary"}',
    '[{"password":"encoded-canary"}]',
    '{"password":"encoded-canary',
    json.dumps({"data": json.dumps({"token": "encoded-canary"})}),
])
def test_json_encoded_strings_are_redacted_before_storage(nested):
    journal = DebugJournal()
    journal.append("a", {"body": {"data": nested}})
    assert b"encoded-canary" not in encoded(journal.read("a"))


def test_json_surrogates_cannot_break_storage_or_safe_response_serialization():
    journal = DebugJournal()
    event = TraceEvent(datetime.now(UTC), "mqtt", "rx", "in",
                       data=b'{"value":"\\ud800","field\\udfff":"ok","token":"unicode-canary"}')
    journal.append("a", sanitize_trace(event))
    result = journal.read("a")
    wire = encoded(result)
    assert b"unicode-canary" not in wire
    assert result["events"][0]["body"]["value"] == "<invalid Unicode text>"
    assert result["events"][0]["body"]["<invalid Unicode text>"] == "ok"
