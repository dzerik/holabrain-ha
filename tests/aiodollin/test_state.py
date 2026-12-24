"""DeviceState parsing and push-merge tests.

Push frames are partial and oddly shaped; these tests pin the merge semantics that the
coordinator relies on, including the identity optimization and immutability.
"""

import pytest

from custom_components.holabrain.aiodollin.dto.state import DeviceState, parse_online


def test_from_query_flat_body():
    state = DeviceState.from_query("t1", {"power": "3", "runState": "1"})
    assert state.get("power") == "3"
    assert state.online is True


def test_from_query_nested_under_query_key():
    state = DeviceState.from_query("t1", {"query": {"power": "1"}})
    assert state.get("power") == "1"


def test_apply_push_online_change():
    state = DeviceState.from_query("t1", {"power": "1"})
    offline = state.apply_push({"onlineChange": {"online": 0}})
    assert offline.online is False
    # The attribute payload is untouched by a pure online change.
    assert offline.get("power") == "1"


def test_apply_push_status_delta_is_flattened():
    state = DeviceState.from_query("t1", {"power": "1", "runState": "2"})
    updated = state.apply_push({"status": {"runState": "1"}})
    assert updated.get("runState") == "1"
    assert updated.get("power") == "1"  # untouched keys survive


@pytest.mark.parametrize("wrapper", ["query", "change", "deviceStatus"])
@pytest.mark.parametrize("encoded", [False, True])
def test_apply_vendor_state_envelopes(wrapper, encoded):
    state = DeviceState.from_query("t1", {"power": "0", "realTemp": "23", "modeEU": "4"})
    values = '{"power":"3","realTemp":"42"}' if encoded else {"power": "3", "realTemp": "42"}
    updated = state.apply_push({wrapper: values})
    assert dict(updated.attributes) == {"power": "3", "realTemp": "42", "modeEU": "4"}
    assert state.get("power") == "0"


@pytest.mark.parametrize("wrapper", ["query", "change", "deviceStatus"])
def test_push_keeps_readings_without_message_identifiers(wrapper):
    state = DeviceState.from_query("t1", {"power": "0"})
    updated = state.apply_push({
        "clientId": "sample-client",
        wrapper: '{"power":"3","timeStamp":"1000","messageNo":"sample-message"}',
    })
    assert dict(updated.attributes) == {"power": "3"}


@pytest.mark.parametrize("wrapper", ["query", "change", "deviceStatus"])
@pytest.mark.parametrize("value", ['{"broken":', "[]", "false", None])
def test_invalid_vendor_envelope_does_not_become_a_status_field(wrapper, value):
    state = DeviceState.from_query("t1", {"power": "3", "realTemp": "23"})
    updated = state.apply_push({wrapper: value, "realTemp": "42"})
    assert dict(updated.attributes) == {"power": "3", "realTemp": "42"}


def test_deeply_nested_vendor_json_does_not_break_push_processing():
    state = DeviceState.from_query("t1", {"power": "3"})
    deeply_nested = "[" * 10000 + "]" * 10000
    updated = state.apply_push({"query": deeply_nested, "realTemp": "42"})
    assert dict(updated.attributes) == {"power": "3", "realTemp": "42"}


def test_arbitrary_status_text_is_not_decoded_as_an_envelope():
    state = DeviceState.from_query("t1", {})
    updated = state.apply_push({"customText": '{"power":"0"}'})
    assert dict(updated.attributes) == {"customText": '{"power":"0"}'}


def test_apply_push_scalar_frame():
    state = DeviceState.from_query("t1", {"power": "1"})
    updated = state.apply_push({"remainTimeL": "42"})
    assert updated.get("remainTimeL") == "42"


def test_apply_push_empty_frame_returns_same_instance():
    # No-op frames are common (heartbeats); avoid churning coordinator state.
    state = DeviceState.from_query("t1", {"power": "1"})
    assert state.apply_push({}) is state


def test_apply_push_does_not_mutate_original():
    state = DeviceState.from_query("t1", {"power": "1"})
    state.apply_push({"power": "0"})
    assert state.get("power") == "1"  # original unchanged (immutability)


def test_online_string_zero_is_offline():
    state = DeviceState.from_query("t1", {"power": "1", "online": "0"})
    assert state.online is False


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        (" FALSE ", False), ("TrUe", True), (" 0", False), ("1 ", True),
        ("unknown", None), ("", None), (0, False), (1, True), (False, False),
    ],
)
def test_parse_recognized_online_flags(flag, expected):
    assert parse_online(flag) is expected
