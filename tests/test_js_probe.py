"""Offline JS probes. Real execution tests require the optional Linux sandbox."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.device_profiles import js_probe

bundle = """
__d(function(g, req) {
  const ui = g.state, phase = ui.machineStatus;
  const click = function() {
    if (phase === "wash") {
      (0, req(1).sendDeviceCommands)(null, {runState: "redacted"});
    }
    if (false) req(2).sendDeviceCommands({neverReached: 1});
  }
}, 17, []);
__d(function(g) {
  const handler = state => sendDeviceCommands({power: state.power});
}, 18, []);
"""


@pytest.fixture
def isolated(tmp_path: Path) -> Path:
    if (
        sys.platform != "linux"
        or not js_probe._BABEL.is_file()
        or not all(shutil.which(name) for name in ("bwrap", "node", "ldd", "prlimit"))
    ):
        pytest.skip("Optional Linux JS probe dependencies are unavailable")
    return tmp_path / "input.js"


def test_rejects_missing_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "input.js"
    path.write_text(bundle)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unsandboxed fallback"))
    with pytest.raises(js_probe.ProbeError, match=r"bwrap|Linux"):
        js_probe.probe(path)


def test_failed_isolation_is_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "input.js"
    path.write_text(bundle)
    monkeypatch.setattr(js_probe, "_sandbox", lambda: ["bwrap", "--unshare-all"])
    calls = []

    def fail(args: list[str], **kwargs: object) -> None:
        calls.append(args[0])
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(js_probe.ProbeError, match="Isolated probe failed"):
        js_probe.probe(path)
    assert calls == ["bwrap"]


def test_metro_replays_single_field_and_byte_offset(isolated: Path) -> None:
    source = "// стирка\n" + bundle
    isolated.write_text(source)
    result = js_probe.probe(isolated, module=17)
    assert result["sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert result["format"] == "metro"
    assert result["selected"] == 1
    assert result["runs"] > 1
    assert result["failed_runs"] == 0
    reads, write = result["findings"]
    assert reads["key"] == "machineStatus"
    assert reads["access"] == "read"
    assert write["key"] == "runState"
    assert write["access"] == "write"
    assert write["requires"] == ["machineStatus"]
    assert write["effect"] is True
    assert "redacted" not in json.dumps(result)
    offset = source.encode().index(b"function()")
    assert result["findings"] == js_probe.probe(isolated, offset=offset)["findings"]
    assert {row["key"] for row in js_probe.probe(isolated, module=18)["findings"]} == {"power"}


def test_weex_async_mocks_and_schema_keys(isolated: Path) -> None:
    isolated.write_text("""
        !function(modules) { throw new Error("never boot the app") }([
          function() {
            const schema = {mode: {key:"mode"}};
            const methods = {
              async tap() {
                const store = weex.requireModule("storage");
                await store.setItem("key", "synthetic");
                if ((await fetch("mock")).ok) return;
                if ((await store.getItem("key")) !== "synthetic") return;
                if (this.deviceDetail[schema.mode.key] === "boost") {
                  this.luaControl({params: {power: 1}, useResponse: false});
                }
              }
            }
          }
        ]);
    """)
    report = js_probe.probe(isolated)
    assert report["format"] == "webpack"
    assert report["failed_runs"] == 0
    assert [(row["key"], row["requires"]) for row in report["findings"]] == [
        ("mode", []),
        ("power", ["mode"]),
    ]


def test_timeout_redaction_and_context_isolation(isolated: Path) -> None:
    isolated.write_text("""
        function hangs() { while (true) {} sendDeviceCommands({neverReached: 1}); }
        function first() {
          globalThis.leftover = 1;
          sendDeviceCommands({token: "do-not-export", secret: 1, safeField: 2});
          throw new Error("private message")
        }
        function second() {
          if (globalThis.leftover || globalThis.process || globalThis.require)
            sendDeviceCommands({unsafe: 1});
        }
    """)
    report = js_probe.probe(isolated)
    assert report["failed_runs"] == 2
    assert [row["key"] for row in report["findings"]] == ["safeField"]
    assert "private message" not in json.dumps(report)
    assert "do-not-export" not in json.dumps(report)


def test_parse_failure_does_not_echo_input(isolated: Path) -> None:
    isolated.write_text("function privateText(")
    with pytest.raises(js_probe.ProbeError) as exc:
        js_probe.probe(isolated)
    assert "privateText" not in str(exc.value)
