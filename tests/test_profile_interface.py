"""UI evidence is isolated from capability and command authorization."""

import hashlib
from pathlib import Path

import pytest
from scripts.device_profiles.__main__ import main
from scripts.device_profiles.interface import _weex_files, captions, clean_rows, interface_summary
from scripts.device_profiles.model import Profile, device_id, read_json, write_json
from scripts.device_profiles.semantics import resolve

_AT = {"line": 1, "column": 42, "file": "nested/page.js"}
_ROW = {
    "kind": "field",
    "screen": "Home",
    "group": "Main",
    "key": "temperature",
    "labels": {"ru": "Температура"},
    "at": _AT,
}


def test_only_traced_field_titles_can_name_a_tile(tmp_path: Path):
    p = Profile(device_id("0xF9", "FAKE0001"))
    resolve(p, [{"temperature": 37}])
    p.data["interface"] = [
        _ROW,
        {**_ROW, "kind": "program", "labels": {"ru": "Обдув"}, "code": "3"},
    ]
    src = tmp_path / "profile.json"
    bind = tmp_path / "map.json"
    write_json(src, p.data)
    write_json(bind, {"temperature": "sensor.test"})
    for locale, expected in [("ru", "Температура"), ("en", "Temperature")]:
        out = tmp_path / locale
        main(
            ["dashboard", str(src), "--entities", str(bind), "--locale", locale, "--out", str(out)]
        )
        assert read_json(out / "card.json")["cards"][0]["name"] == expected
        assert "Обдув" in (out / "index.html").read_text()
    assert p.data["properties"]["temperature"]["name"] == "Temperature"
    assert not captions([_ROW, {**_ROW, "labels": {"ru": "Другое"}}], "ru")


def test_labels_filtered_and_duplicate_program_bindings_count_once():
    bad = {
        **_ROW,
        "key": "apiToken",
        "labels": {"ru": "<div>", "en": "https://example.test", "zh": "a" * 100},
    }
    program = {**_ROW, "code": 0, "kind": "program"}
    props = {"temperature", "alternative"}
    rows = clean_rows([bad, program, program, {**program, "key": "alternative"}], props)
    assert len(rows) == 2
    assert rows[0]["code"] == "0"
    assert interface_summary(rows)["programs"] == 1
    assert captions(rows, "ru") == {}


def test_nested_screen_must_match_its_own_digest(tmp_path: Path):
    file = tmp_path / "nested/page.js"
    file.parent.mkdir()
    file.write_bytes(b"const module = 1")
    data = {
        "screen_paths": {"screen0": "nested/page.js"},
        "artifacts": {"screen0": hashlib.sha256(file.read_bytes()).hexdigest()},
    }
    assert _weex_files(tmp_path, b"main", data)["nested/page.js"] == file.read_bytes()
    file.write_bytes(b"const module = 2")
    with pytest.raises(ValueError, match="differ"):
        _weex_files(tmp_path, b"main", data)
    for name in ("../other.js", "/etc/test.js", "secrets/a.js", ".env.js"):
        data["screen_paths"]["screen0"] = name
        with pytest.raises(ValueError, match="Unsafe"):
            _weex_files(tmp_path, b"main", data)
