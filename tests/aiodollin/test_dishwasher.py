"""E1 capability and programme restrictions from published appliance manuals."""

import pytest

from custom_components.holabrain.aiodollin.dishwasher import compatible_extra, programmes
from custom_components.holabrain.aiodollin.dto.capability import parse_capability


@pytest.mark.parametrize("model", ["760EY171", "760EY172"])
def test_half_load_is_supported_on_rapid_but_extra_drying_is_not(model):
    assert compatible_extra(model, "rapid", "half_load")
    assert not compatible_extra(model, "rapid", "extra_drying")
    assert not compatible_extra(model, "auto", "half_load")
    assert compatible_extra(model, "universal", "extra_drying")
    assert compatible_extra("OTHER001", "rapid", "extra_drying")


def test_programme_subset_and_model_specific_codes_win():
    profile = parse_capability(
        [{"mode": ["auto", "glass", "normal"]}, {"modelValue": [{"glass": "17"}, {"auto": "1"}]}],
        extra_params={"mode_subset": ["delicate", "normal"]},
    )
    assert programmes(profile, {"auto": "1", "delicate": "5", "universal": "3"}) == {
        "delicate": "17"
    }


def test_cycle_previews_match_door_and_extra_without_inventing_values():
    from custom_components.holabrain.aiodollin.dishwasher import cycle_previews

    config = {
        "openType": 1,
        "autoOpenDoor": {
            "90mins": {"default": {"time": "90", "temp": "60"}, "power_wash": {"time": 105}},
            "normal": {"default": {"time": 175, "temp": 55}},
            "soak": {"default": {"time": 15, "temp": 0}},
            "rapid": {"default": {"time": 30, "temp": 45}},
        },
        "autoOpenDoorStage": {
            "90mins": ["main_wash", "run_drying"],
            "90mins-power_wash": ["pre_wash", "main_wash", "run_drying"],
        },
        "openNotSupportAddFunc": {"rapid": ["auto_open"]},
        "autoOpenDoorClose": {"normal": {"default": {"time": 190, "temp": 50}}},
    }
    preview = cycle_previews(config, "1")
    assert preview["90mins"]["none"] == {
        "minutes": 90, "temperature": 60, "stages": ["main_wash", "drying"]
    }
    assert preview["90mins"]["power_wash"] == {
        "minutes": 105, "stages": ["pre_wash", "main_wash", "drying"]
    }
    assert preview["rapid"]["none"]["auto_open"] is False
    assert preview["soak"]["none"] == {"minutes": 15}
    assert preview["universal"]["none"]["minutes"] == 175
    assert cycle_previews(config, "2")["universal"]["none"]["minutes"] == 190
    assert cycle_previews(config, None) == preview
    del config["autoOpenDoorClose"]
    assert cycle_previews(config, "2") == {}


def test_malformed_preview_rows_and_unrelated_cloud_fields_do_not_reach_ha():
    from custom_components.holabrain.aiodollin.dishwasher import cycle_previews

    table = {
        "eco": {
            "default": {"time": 208, "temp": True, "serial": "private"},
            "turbo_speed": {"time": -5},
            "other": {"time": 90},
        },
        "rapid": None, "auto": {"default": {"time": [2]}},
    }
    assert cycle_previews({"autoOpenDoor": table, "autoOpenDoorStage": []}, "1") == {
        "eco": {"none": {"minutes": 208}}
    }
    assert cycle_previews({"autoOpenDoor": ["bad"]}, "1") == {}
