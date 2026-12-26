"""Administrator model inspection must not impersonate a bound appliance."""

from __future__ import annotations

import json

import pytest
import voluptuous as vol
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.holabrain.const import DOMAIN


async def _inspect(hass, config_entry, **overrides):
    assert hass.services.has_service(DOMAIN, "inspect_model")
    data = {
        "config_entry_id": config_entry.entry_id,
        "model": "MODEL001",
        "device_type": "0xE1",
        **overrides,
    }
    return await hass.services.async_call(
        DOMAIN, "inspect_model", data, blocking=True, return_response=True
    )


async def test_unbound_model_lookup_does_not_replace_current_profile(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    before = {k: v.to_cache() for k, v in coordinator.capabilities.items()}
    devices = dict(coordinator.devices)
    states = {k: (v.online, dict(v.attributes)) for k, v in coordinator.data.items()}
    freshness = {k: coordinator.freshness.export(k) for k in coordinator.devices}
    cloud.capabilities["MODEL001"] = [
        "power_wash",
        {"modelValue": [{"soak": "8"}]},
    ]
    calls = cloud.calls(cloud.CAPABILITY)

    result = await _inspect(hass, config_entry)

    assert result["model"] == "MODEL001"
    assert result["queried_at"].endswith("+00:00")
    assert "power_wash" in result["profile"]["features"]
    assert result["profile"]["params"]["mode_codes"]["soak"] == "8"
    assert result["profile"]["device_type"] == "0xE1"
    assert cloud.calls(cloud.CAPABILITY) == calls + 1
    assert cloud.requests[-1][2] == {"model": "MODEL001"}
    assert {k: v.to_cache() for k, v in coordinator.capabilities.items()} == before
    assert coordinator.devices == devices
    assert {k: (v.online, dict(v.attributes)) for k, v in coordinator.data.items()} == states
    assert {k: coordinator.freshness.export(k) for k in coordinator.devices} == freshness


async def test_each_requested_model_gets_its_own_profile(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    cloud.capabilities["MODEL001"] = ["power_wash"]
    cloud.capabilities["MODEL002"] = ["extra_drying"]

    first = await _inspect(hass, config_entry)
    second = await _inspect(hass, config_entry, model=" model002 ", device_type="0xe1")

    assert first["profile"]["features"] == ["power_wash"]
    assert second["profile"]["features"] == ["extra_drying"]
    assert second["model"] == "MODEL002"
    assert second["profile"]["device_type"] == "0xE1"


async def test_explicit_model_lookup_works_in_cooperative_mode(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    await coordinator.async_set_mode("cooperative")
    cloud.capabilities["MODEL001"] = ["power_wash"]
    before = len(cloud.requests)

    result = await _inspect(hass, config_entry)

    assert result["profile"]["features"] == ["power_wash"]
    assert len(cloud.requests) == before + 1
    assert coordinator.mode == "cooperative"


async def test_nonadministrator_cannot_inspect_a_model(
    hass, setup_integration, config_entry, cloud, hass_admin_user
):
    assert await setup_integration()
    assert hass.services.has_service(DOMAIN, "inspect_model")
    # Otherwise HA makes the first created test user the owner regardless of its group.
    user = await hass.auth.async_create_user("Console viewer", group_ids=[GROUP_ID_USER])
    assert not user.is_admin
    before = len(cloud.requests)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "inspect_model",
            {
                "config_entry_id": config_entry.entry_id,
                "model": "MODEL001",
                "device_type": "0xE1",
            },
            blocking=True,
            return_response=True,
            context=Context(user_id=user.id),
        )

    assert len(cloud.requests) == before


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": ""},
        {"model": "SHORT01"},
        {"model": "TOOLONG01"},
        {"model": "MODEL/01"},
        {"device_type": "E1"},
        {"device_type": "0xGG"},
    ],
)
async def test_invalid_model_input_never_reaches_the_cloud(
    hass, setup_integration, config_entry, cloud, overrides
):
    assert await setup_integration()
    before = len(cloud.requests)

    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await _inspect(hass, config_entry, **overrides)

    assert len(cloud.requests) == before


async def test_unknown_model_returns_a_cloud_failure(hass, setup_integration, config_entry):
    assert await setup_integration()

    with pytest.raises(ServiceValidationError) as error:
        await _inspect(hass, config_entry)

    assert error.value.translation_key == "debug_model_query_failed"
    assert error.value.translation_placeholders["code"] == "3110"


@pytest.mark.parametrize("foreign", [False, True])
async def test_only_a_loaded_holabrain_account_can_be_selected(
    hass, setup_integration, config_entry, cloud, foreign
):
    assert await setup_integration()
    entry_id = "missing-entry"
    if foreign:
        other = MockConfigEntry(domain="other", data={})
        other.add_to_hass(hass)
        entry_id = other.entry_id
    before = len(cloud.requests)

    with pytest.raises(ServiceValidationError):
        await _inspect(hass, config_entry, config_entry_id=entry_id)

    assert len(cloud.requests) == before


async def test_unloaded_account_cannot_query_a_model(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    before = len(cloud.requests)

    with pytest.raises(ServiceValidationError):
        await _inspect(hass, config_entry)

    assert len(cloud.requests) == before


async def test_model_response_redacts_nested_secret_variants(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    cloud.capabilities["MODEL001"] = [
        {"Password": "password-canary"},
        {"security": {"Access_Token": "token-canary", "nested": [{"privateKey": "key-canary"}]}},
        {"opaque_pem": "-----BEGIN PRIVATE KEY-----\nPEM-CANARY\n-----END PRIVATE KEY-----"},
        {"threshold": 3},
    ]

    result = await _inspect(hass, config_entry)

    serialized = json.dumps(result)
    assert all(
        canary not in serialized
        for canary in ("password-canary", "token-canary", "key-canary", "PEM-CANARY")
    )
    assert result["profile"]["params"]["threshold"] == 3


async def _debug_info(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "debug_info", data, blocking=True, return_response=True
    )


async def test_catalog_is_opt_in_cached_and_includes_unmapped_types(
    hass, cloud, setup_integration, config_entry
):
    """The ecosystem catalogue includes unbound models, not their capabilities."""
    cloud.add_dishwasher("synthetic-second", name="Second")
    assert await setup_integration()
    params = {"config_entry_id": config_entry.entry_id}
    before = len(cloud.requests)
    assert "catalog" not in await _debug_info(hass, **params)
    result = await _debug_info(hass, **params, include_catalog=True)
    assert result["catalog"] == [
        {
            "device_type": "0xCA", "name": "Refrigerator", "category": None,
            "supported": False, "bound_count": 0, "models": ["310A056C"],
        },
        {
            "device_type": "0xE1", "name": "Dishwasher", "category": "dishwasher",
            "supported": True, "bound_count": 2, "models": ["760EY179"],
        },
    ]
    assert "catalog" not in await _debug_info(hass, **params, include_catalog=True, export=True)
    assert len(cloud.requests) == before


async def test_catalog_is_account_scoped_and_only_offers_valid_inspector_codes(
    hass, cloud, setup_integration, config_entry
):
    assert await setup_integration()
    cloud.catalog_tree = {"categorys": [{"subCategorys": [
        {
            "deviceTypes": ["0xfa", "bad-code"],
            "name": '{"token":"private-value"}',
            "models": [{"model": code} for code in ("model002", "MODEL002", "bad-value")],
        },
        {"deviceTypes": ["0xEE"], "models": []},
    ]}]}
    other = MockConfigEntry(
        domain=DOMAIN, title="Other", unique_id="other", data=dict(config_entry.data)
    )
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    before = len(cloud.requests)
    second = await _debug_info(hass, config_entry_id=other.entry_id, include_catalog=True)
    first = await _debug_info(hass, config_entry_id=config_entry.entry_id, include_catalog=True)
    assert [row["device_type"] for row in first["catalog"]] == ["0xCA", "0xE1"]
    assert [row["device_type"] for row in second["catalog"]] == ["0xEE", "0xFA"]
    assert not second["catalog"][0]["models"]
    assert second["catalog"][1]["models"] == ["MODEL002"]
    assert "private-value" not in json.dumps(second["catalog"])
    assert len(cloud.requests) == before


async def test_catalog_requires_an_administrator_and_an_explicit_loaded_entry(
    hass, setup_integration, config_entry, hass_read_only_user
):
    assert await setup_integration()
    with pytest.raises(ServiceValidationError):
        await _debug_info(hass, include_catalog=True)
    with pytest.raises(ServiceValidationError):
        await _debug_info(hass, config_entry_id="missing", include_catalog=True)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "debug_info",
            {"config_entry_id": config_entry.entry_id, "include_catalog": True},
            blocking=True, return_response=True, context=Context(user_id=hass_read_only_user.id),
        )
