"""Offline checks for the optional codec experiment. No vendor files are needed."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from scripts.device_profiles import lua_probe, lua_worker


def _source(tmp_path: Path, text: str = "return 1") -> Path:
    path = tmp_path / "synthetic.lua"
    path.write_text(text, encoding="utf-8")
    return path


def test_no_fallback_without_bubblewrap(tmp_path, monkeypatch):
    monkeypatch.setattr(lua_probe, "_BWRAP", tmp_path / "missing")
    with pytest.raises(lua_probe.ProbeError, match="bwrap"):
        lua_probe.probe(_source(tmp_path), tmp_path)
    with pytest.raises(RuntimeError, match="lua_probe"):
        lua_worker._encode("return 1", {})


@pytest.mark.parametrize("text", ["", "\x1bLua", "a\0b", "x" * (1024**2 + 1)])
def test_reject_binary_or_oversized_input(tmp_path, text):
    with pytest.raises(lua_probe.ProbeError, match="Lua text"):
        lua_probe.probe(_source(tmp_path, text), tmp_path)


@pytest.mark.parametrize("timeout", [True, False])
def test_failed_sandbox_is_terminal(tmp_path, monkeypatch, timeout):
    monkeypatch.setattr(lua_probe, "_command", lambda _: ["bwrap"])
    run = Mock(return_value=subprocess.CompletedProcess(["bwrap"], -9))
    if timeout:
        run.side_effect = subprocess.TimeoutExpired("bwrap", 15)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(lua_probe.ProbeError, match="Sandbox"):
        lua_probe.probe(_source(tmp_path), tmp_path)
    run.assert_called_once()
    assert run.call_args.kwargs["env"] == {}
    assert run.call_args.kwargs["timeout"] == 15


def test_variants_unknown_and_errors(monkeypatch):
    def synthetic(source, control, trace=None):
        if trace:
            for field in ("gain", "noise", "applianceId", "serial_number"):
                trace(field)
        if control is None:
            return b"query"
        if control.get("noise") == "__unknown__":
            return b"??"
        if "noise" in control:
            return "codec_error"
        return b"if" if control.get("gain") == "low" else b"in"

    monkeypatch.setattr(lua_worker, "_encode", synthetic)
    report = lua_worker._experiment('c.gain == "low" noise applianceId serial_number', [])
    assert report["query"] == {"length": 5}
    assert report["baseline"] == {"length": 2}
    gain, noise = report["findings"]
    assert gain["effect"] and gain["variants"][0]["changed"] == [1]
    assert not noise["effect"]
    assert noise["unknown"]["changed"] == [0, 1]
    assert noise["variants"][0]["error"] == "codec_error"


def test_vary_and_omit_companions(monkeypatch):
    def synthetic(source, control, trace=None):
        if trace:
            trace("duration")
            if "duration" in control:
                trace("level")
        if not control or "duration" not in control:
            return b"00"
        if "level" not in control or not all(isinstance(v, int) for v in control.values()):
            return "codec_error"
        return bytes([control["duration"], control["level"]])

    monkeypatch.setattr(lua_worker, "_encode", synthetic)
    duration, level = lua_worker._experiment("duration level", [])["findings"]
    assert duration["effect"] and duration["requires"] == ["level"]
    assert level["effect"] and level["requires"] == ["duration"]
    assert duration["group"]["variation"]["changed"] == [0]
    assert level["group"]["variation"]["changed"] == [1]
    assert level["group"]["omitted"]["level"] == {"error": "codec_error"}


def test_nondeterminism_is_not_an_effect(monkeypatch):
    outputs = iter(range(50))
    monkeypatch.setattr(lua_worker, "_encode", lambda *_: bytes([next(outputs)]))
    report = lua_worker._experiment("", ["gain"])
    assert report["baseline"] == {"error": "unstable"}
    assert report["findings"][0]["effect"] is False


def test_only_checksum_changed():
    frame = bytes([0xAA, 11]) + bytes(9)
    assert not lua_worker._effect([frame + b"a", frame + b"b"])


@pytest.mark.skipif(not os.getenv("HB_LUA_ENGINE_DIR"), reason="requires Bubblewrap and Lupa")
def test_synthetic_codec_in_bubblewrap(tmp_path):
    path = _source(
        tmp_path,
        """
        local json = require "cjson"
        assert(not python and not io and not os.execute and not loadstring and not package)
        assert(not debug and not getfenv and not setfenv and not os.getenv)
        assert(not pcall(require, "socket"))
        local counter = 0
        function jsonToData(input)
            counter = counter + 1
            assert(counter == 1)
            local c = json.decode(input).control
            if not c then return "abcd" end
            if c.test_key == "__unknown__" then error("private message") end
            if c.test_key == "fast" then return "1234" end
            if c.serial_number then return "abcd" end
            return "1200"
        end
        """,
    )
    report = lua_probe.probe(path, Path(os.environ["HB_LUA_ENGINE_DIR"]))
    assert report["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert report["engine"] == "lua"
    assert report["query"] == {"length": 2}
    (item,) = report["findings"]
    assert item["key"] == "test_key" and item["effect"]
    assert item["unknown"] == {"error": "codec_error"}
    assert item["variants"][0]["changed"] == [1]
    for private in ("serial_number", "private message", "fast", "abcd", "1234", "1200"):
        assert private not in json.dumps(report["findings"])


def test_failed_empty_control_uses_successful_variant():
    def encode(control):
        return {1: b"aa", 2: b"ab"}.get(control["duration"], "codec_error")

    result = lua_worker._finding(encode, "duration", [1, 2], "codec_error")
    assert result["effect"] is True
    assert result["variants"][1]["changed"] == [1]
    assert "reference 1" in result["evidence"]
    assert not lua_worker._finding(encode, "duration", [1], "codec_error")["effect"]
