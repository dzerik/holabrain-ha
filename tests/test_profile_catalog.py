"""Family comparisons must not turn a related model into capability evidence."""

from copy import deepcopy
from pathlib import Path

import pytest
from scripts.device_profiles.catalog import compare, inventory, load_catalog
from scripts.device_profiles.model import Profile, device_id, write_json


def sample(model: str | None) -> dict:
    p = Profile(device_id("0xE1", model))
    p.note("power", "javascript", "source")
    p.note("temp", "codec", "source", codec=True)
    p.data["capabilities"]["features"] = ["dry"]
    p.data["artifacts"]["js1"] = "a" * 64
    return p.data


def test_family_and_version_diff_do_not_merge_scopes() -> None:
    old = sample("FAKE0001")
    new = deepcopy(old)
    new["artifacts"]["js1"] = "b" * 64
    new["properties"]["power"]["unit"] = "W"
    new["capabilities"]["features"] = ["timer"]
    new["properties"].pop("lua.temp")
    diff = compare(old, new)
    assert diff["kind"] == "revision"
    assert diff["artifacts_changed"] and diff["fields"]["removed"] == ["lua.temp"]
    assert diff["fields"]["changed"] == {"power": ["unit"]}
    assert diff["features"] == {"removed": ["dry"], "added": ["timer"]}
    related = sample("FAKE0002")
    delta = compare(new, related)
    assert delta["kind"] == "family" and delta["fields"]["added"] == ["lua.temp"]
    assert "lua.temp" not in new["properties"]
    assert inventory([new, related])[0]["device"]["model"] == "FAKE0001"
    with pytest.raises(ValueError):
        compare(new, Profile(device_id("0xDB")).data)


def test_load_catalog_and_detect_duplicate_static_templates(tmp_path: Path) -> None:
    root = tmp_path / "0xE1"
    root.mkdir()
    write_json(root / "profile.json", sample(None))
    assert load_catalog(tmp_path)[0]["device"]["type"] == "0xE1"
    other = tmp_path / "duplicate"
    other.mkdir()
    write_json(other / "profile.json", sample(None))
    with pytest.raises(ValueError, match="Duplicate"):
        load_catalog(tmp_path)


def test_never_use_observed_or_symlinked_profile_as_generic_template(tmp_path: Path) -> None:
    p = Profile(device_id("0xDB", "FAKE0001"))
    p.note("voltage", "status", "snapshot", level="observed")
    source = tmp_path / "private"
    write_json(source, p.data)
    link = tmp_path / "profile.json"
    link.symlink_to(source)
    with pytest.raises(ValueError):
        load_catalog(tmp_path)
    link.unlink()
    write_json(link, p.data)
    with pytest.raises(ValueError, match="static"):
        load_catalog(tmp_path)


def test_raw_catalog_compiles_a_named_graph(tmp_path: Path) -> None:
    folder = tmp_path / "0xE1_FAKE0001"
    folder.mkdir()
    write_json(
        folder / "graph.json",
        {
            "schema": 1,
            "sources": {},
            "states": {},
            "rules": [],
            "transitions": [],
        },
    )
    assert load_catalog(tmp_path)[0]["device"]["model"] == "FAKE0001"
