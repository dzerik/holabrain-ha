"""Offline observations and control trials never require a cloud connection."""

from __future__ import annotations

import pytest

from custom_components.holabrain.aiodollin.transport.replay import ReplayTransport


def _episode() -> list[dict]:
    return [
        {"at_s": 0, "state": {"ready": "1", "power": "0"}},
        {"at_s": 2.5, "state": {"power": "1"}},
        {"at_s": 6, "state": {"online": False}},
    ]


async def test_virtual_clock_uses_immutable_full_snapshots():
    data = _episode()
    twin = ReplayTransport(data)
    data[0]["state"]["power"] = "1"
    before = await twin.async_get_state("replay")
    assert before.get("power") == "0"
    assert twin.advance(2) is before
    assert twin.advance(0.5).get("power") == "1"
    assert "ready" not in twin.state.attributes
    assert not twin.advance_to(6).online
    with pytest.raises(ValueError):
        twin.advance_to(2)
    with pytest.raises(ValueError):
        await twin.async_get_state("unknown")


def _manifest() -> dict:
    return {
        "schema": 1,
        "device": {"type": "0xFA", "model": "TEST7777", "subtype": None, "protocol": 1},
        "entities": {
            "power": {
                "name": "Power",
                "platform": "switch",
                "when": {"ready": "1"},
                "verified_codes": ["0", "1"],
                "on": "1",
                "off": "0",
            },
            "speed": {
                "name": "Speed",
                "platform": "number",
                "when": {},
                "verified_codes": ["1.0", "1.5", "2.0"],
                "range": {"min": 1, "max": 2, "step": 0.5},
            },
            "mode": {
                "name": "Mode",
                "platform": "select",
                "when": {},
                "verified_codes": ["a", "b"],
                "options": {"a": "Eco", "b": "Fast"},
            },
            "ready": {"name": "Ready", "platform": "sensor", "when": {}},
        },
        "pending": [],
    }


async def test_trials_require_verified_wire_codes_and_current_guards():
    manifest = _manifest()
    twin = ReplayTransport(_episode(), manifest=manifest)
    manifest["entities"]["power"]["when"].clear()
    await twin.async_send_instruction("replay", {"power": "1"})
    assert twin.state.get("power") == "0"
    await twin.async_send_instruction("replay", {"speed": "1.5"})
    await twin.async_send_instruction("replay", {"mode": "b"})
    for trial in [
        {"speed": "1"},
        {"power": 1},
        {"ready": "1"},
        {"mode": "Eco"},
        {"power": "1", "mode": "b"},
    ]:
        with pytest.raises(ValueError):
            await twin.async_send_instruction("replay", trial)
    twin.advance_to(2.5)
    with pytest.raises(ValueError, match="guard"):
        await twin.async_send_instruction("replay", {"power": "0"})
    twin.advance_to(6)
    with pytest.raises(ValueError, match="offline"):
        await twin.async_send_instruction("replay", {"mode": "a"})


def test_report_replays_frames_before_same_time_commands_and_keeps_inputs_private():
    from custom_components.holabrain.aiodollin.transport.replay import replay_episode

    trials = [
        {"at_s": 1, "instruction": {"power": "1"}},
        {"at_s": 2.5, "instruction": {"power": "0"}},
        {"at_s": 3, "instruction": {"mode": "private"}},
    ]
    result = replay_episode(_episode(), manifest=_manifest(), commands=trials)
    assert result["frames"] == _episode()
    assert result["totals"] == {"frames": 3, "commands": 3, "accepted": 1, "rejected": 2}
    assert [r["reason"] for r in result["commands"]] == [None, "guard", "unknown_code"]
    assert "private" not in str(result)
    assert replay_episode(_episode(), commands=trials)["totals"]["accepted"] == 0
    assert replay_episode(_episode(), manifest=_manifest(), commands=trials) == result


def test_transport_adapters_share_dtos_without_crossing_device_boundaries():
    from datetime import UTC, datetime

    from custom_components.holabrain.aiodollin.api.devices import DeviceApi
    from custom_components.holabrain.aiodollin.dto.state import DeviceState
    from custom_components.holabrain.aiodollin.transport.mqtt import MqttFrame
    from custom_components.holabrain.aiodollin.transport.replay import (
        DeviceTransport,
        apply_observation,
    )
    from custom_components.holabrain.aiodollin.transport.sse import SseUpdate

    def frame(channel: str, *, retained: bool = False) -> MqttFrame:
        return MqttFrame(
            f"eu/eu_test/{channel}",
            {"change": {"stage": "rinse"}},
            retained,
            datetime(2026, 1, 1, tzinfo=UTC),
        )

    assert issubclass(DeviceApi, DeviceTransport)
    assert isinstance(ReplayTransport(_episode()), DeviceTransport)
    current = DeviceState.from_query("test", {"old": True})
    observed = apply_observation(current, DeviceState.from_query("test", {"stage": "wash"}))
    assert "old" not in observed.attributes
    updated = apply_observation(observed, SseUpdate("test", {"time": 3}, True, {}))
    assert apply_observation(updated, frame("dev", retained=True)) is updated
    merged = apply_observation(updated, frame("dev"))
    assert dict(merged.attributes) == {"stage": "rinse", "time": 3}
    assert not apply_observation(merged, frame("will")).online
    assert apply_observation(merged, frame("hbt")).online
    with pytest.raises(ValueError):
        apply_observation(merged, SseUpdate("other", {"time": 4}, True, {}))
    with pytest.raises(ValueError):
        apply_observation(merged, frame("dev"), region="other")


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [{"at_s": True, "state": {}}],
        [{"at_s": 0, "state": {}}, {"at_s": 0, "state": {}}],
        [{"at_s": 0, "state": {}}, {"at_s": float("inf"), "state": {}}],
        [{"at_s": 0, "state": {"mode": float("nan")}}],
        [{"at_s": 0, "state": {"mode": {"raw": 1}}}],
        [{"at_s": 0, "state": {"thingCode": "private"}}],
        [{"at_s": 0, "state": {"api_key": "private"}}],
        [{"at_s": 0, "state": {"online": "unknown"}}],
    ],
)
def test_invalid_or_identifying_frames_are_rejected(bad: list):
    with pytest.raises(ValueError):
        ReplayTransport(bad)


@pytest.mark.parametrize(
    "change",
    [
        {"verified_codes": ["0"]},
        {"verified_codes": ["0", "1", "unknown"]},
        {"when": {"api_key": "empty"}},
        {"when": {"ready": True}},
        {"off": ["0"]},
    ],
)
def test_incomplete_or_malformed_control_domains_fail_closed(change: dict):
    manifest = _manifest()
    manifest["entities"]["power"].update(change)
    with pytest.raises(ValueError):
        ReplayTransport(_episode(), manifest=manifest)


def test_transport_does_not_authorize_trials_after_the_last_observation():
    twin = ReplayTransport(_episode()[:1], manifest=_manifest())
    twin.advance(1)
    assert twin.rejection({"power": "1"}) == "outside_episode"
