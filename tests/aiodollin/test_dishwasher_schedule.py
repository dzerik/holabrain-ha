"""E1 appointments use a different endpoint and payload from an immediate start."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from custom_components.holabrain.aiodollin.api.devices import DeviceApi
from custom_components.holabrain.aiodollin.dishwasher import appointment_time

APPOINTMENT = {
    "modeEU": "4",
    "addFuncEU": "0",
    "power": "2",
    "orderTime": "180",
    "time": "01:40",
    "tomorrow": 1,
}


@pytest.mark.asyncio
async def test_appointment_is_a_flat_request_for_one_appliance() -> None:
    auth = AsyncMock()
    await DeviceApi(auth).async_schedule_dishwasher("synthetic", APPOINTMENT)
    auth.tob.assert_awaited_once_with(
        "/midea/open/business/v1/e1/appointment", {"applianceCode": "synthetic", **APPOINTMENT}
    )


@pytest.mark.parametrize(
    "change",
    [
        {"power": "3"},
        {"orderTime": "0"},
        {"orderTime": "61"},
        {"orderTime": "1500"},
        {"tomorrow": True},
        {"tomorrow": 2},
        {"time": "25:61"},
        {"modeEU": "0"},
        {"addFuncEU": "unknown"},
        {"washArea": "0"},
        {"autoDoorOpen": 3},
        {"applianceCode": "some-other-device"},
        {"admin": 1},
    ],
)
@pytest.mark.asyncio
async def test_invalid_appointment_never_reaches_the_cloud(change) -> None:
    auth = AsyncMock()
    with pytest.raises(ValueError):
        await DeviceApi(auth).async_schedule_dishwasher("synthetic", APPOINTMENT | change)
    auth.tob.assert_not_awaited()


@pytest.mark.parametrize(
    ("arguments", "clock", "tomorrow", "minutes"),
    [
        ({"delay_hours": 1}, "23:40", 0, "60"),
        ({"delay_hours": 24}, "22:40", 1, "1440"),
        # Finish by 05:00 minus a 150 min cycle means start no later than 02:30.
        ({"finish_by": datetime(2026, 12, 27, 5), "cycle_minutes": 150}, "01:40", 1, "180"),
    ],
)
def test_delay_in_whole_hours_uses_the_local_calendar(arguments, clock, tomorrow, minutes):
    now = datetime(2026, 12, 26, 22, 40, 35, tzinfo=ZoneInfo("Europe/Moscow"))
    assert appointment_time(now, **arguments) == {
        "power": "2",
        "time": clock,
        "tomorrow": tomorrow,
        "orderTime": minutes,
    }


@pytest.mark.parametrize(
    "arguments",
    [
        {"delay_hours": False},
        {"delay_hours": 0},
        {"delay_hours": 25},
        {"delay_hours": 1.5},
        {"delay_hours": 1, "finish_by": datetime(2026, 12, 27, 5), "cycle_minutes": 150},
        {"finish_by": datetime(2026, 12, 27, 5)},
        {"finish_by": datetime(2026, 12, 27, 5), "cycle_minutes": 0},
        {"finish_by": datetime(2026, 12, 26, 19), "cycle_minutes": 40},
        {"finish_by": datetime(2026, 12, 27, 1), "cycle_minutes": 90},
        {"finish_by": datetime(2026, 12, 28, 12), "cycle_minutes": 90},
    ],
)
def test_missing_past_too_soon_or_overlong_delays_are_refused(arguments):
    now = datetime(2026, 12, 26, 22, 40, tzinfo=ZoneInfo("Europe/Moscow"))
    with pytest.raises(ValueError):
        appointment_time(now, **arguments)


def test_dst_elapsed_hours_and_ambiguous_wall_clocks():
    zone = ZoneInfo("Europe/Berlin")
    spring = datetime(2026, 3, 29, 0, 15, tzinfo=zone)
    autumn = datetime(2026, 10, 25, 0, 15, tzinfo=zone)
    assert appointment_time(spring, delay_hours=2)["time"] == "03:15"
    assert appointment_time(autumn, delay_hours=4)["time"] == "03:15"
    for now in (spring, autumn):
        with pytest.raises(ValueError):
            appointment_time(now, finish_by=now.replace(hour=2, tzinfo=None), cycle_minutes=30)
    # The cloud calendar flag has no way to specify a repeated hour or the day after tomorrow.
    with pytest.raises(ValueError):
        appointment_time(autumn, delay_hours=2)
    with pytest.raises(ValueError):
        appointment_time(spring.replace(day=28, hour=23), delay_hours=24)
