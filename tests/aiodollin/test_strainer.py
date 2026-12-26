"""Only read the filter details of a bound E1 appliance."""

from unittest.mock import AsyncMock

import pytest

from custom_components.holabrain.aiodollin.api.devices import DeviceApi
from custom_components.holabrain.aiodollin.exceptions import ApiError


@pytest.mark.asyncio
async def test_filter_status_reports_only_valid_fields():
    auth = AsyncMock()
    auth.tob.return_value = {"data": {"washTime": "360", "unused": 0, "level": "2", "id": "x"}}
    assert await DeviceApi(auth).async_get_strainer("unit") == {
        "wash_minutes": 360, "filter_unused": 0, "filter_level": 2,
    }
    auth.tob.assert_awaited_once_with(
        "/midea/open/business/v1/e1/strainerDetail", {"applianceCode": "unit"}
    )
    auth.tob.return_value = {"data": {"washTime": None, "level": 1}}
    assert await DeviceApi(auth).async_get_strainer("unit") == {"filter_level": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [[], None, {}, {"washTime": False, "level": "3", "unused": 125},
                                  {"washTime": -4, "level": 0.3}, {"unused": "0" * 5000}])
async def test_filter_status_is_not_fabricated(data):
    auth = AsyncMock()
    auth.tob.return_value = {"data": data}
    with pytest.raises(ApiError):
        await DeviceApi(auth).async_get_strainer("unit")
