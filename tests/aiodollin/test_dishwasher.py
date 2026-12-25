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
