"""Static plugin analysis uses synthetic JavaScript and never needs an appliance."""

import json
from pathlib import Path

import pytest
from scripts.analyze_plugins import analyze, changes, main
from scripts.plugin_fields import inspect_bundle


def plugin(root: Path, source: str, folder: str = "0xE1", declared: str = "0xE1") -> Path:
    path = root / folder
    path.mkdir()
    (path / "app.json").write_text(json.dumps({"type": declared, "version": "1.2.3"}))
    (path / "index.android.bundle").write_text(source)
    return path


def test_status_scope_and_module_evidence() -> None:
    report = inspect_bundle(b"""
    __d(function(){
      var s = input.deviceStatus, t = void 0 === s ? {} : s;
      t.power; t["washArea"]; t[dynamic]; t.modeEU = other;
      function shadow(t){ t.wrong; }
      const {realTemp: local, doorstatus} = s;
      const cfg = view.sn8Config; cfg?.autoOpenDoorStage;
      const packet = msg.mqtt, body = JSON.parse(packet);
      body.remainTime1;
      t = fallback; t.unrelated;
    },45,[]);
    __d(function(){ t.unrelated; },46,[]);
    """)
    fields = report["fields"]
    assert set(fields["status"]) == {"power", "washArea", "realTemp", "doorstatus", "remainTime1"}
    assert fields["status"]["power"] == {"line": 4, "column": 9, "module": 45}
    assert set(fields["config"]) == {"autoOpenDoorStage"}


def test_only_command_payload_keys_are_reported() -> None:
    report = inspect_bundle(b"""
    __d(function(){
      const payload = {modeEU: "private-value", power: "3"};
      (0,lib.sendDeviceCommands)(lib.filterCommandOption(state,payload), callback);
      lib.sendDeviceCommands(target, {orderTime1: a, [dynamic]: b}, onSuccess);
      lib.sendDeviceCommands({thingCode: code, commands: {childLock: true}, success: fn});
      JSON.stringify({instruction: {runState: "1"}});
      lib.sendDeviceCommands(unresolved);
      const note = 'a.deviceStatus.fake';
      // lib.sendDeviceCommands({fake:1})
      throw new Error("never execute me");
    },8,[]);
    """)
    assert set(report["fields"]["command"]) == {
        "modeEU",
        "power",
        "orderTime1",
        "childLock",
        "runState",
    }
    assert report["unresolved_calls"] == 1
    assert "private-value" not in json.dumps(report)


def test_animation_metadata_excludes_source_and_assets() -> None:
    report = inspect_bundle(b"""
    __d(function(){m.exports={v:"5",fr:24,ip:0,op:100,w:382,h:382,
      assets:[{p:"private.png"}],layers:[{},{}]};},87,[]);
    """)
    (animation,) = report["animations"]
    assert animation["module"] == 87
    assert animation["width"] == animation["height"] == 382
    assert animation["fps"] == 24 and animation["layers"] == 2
    assert "private.png" not in json.dumps(report)


def test_report_and_semantic_diff(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    path = plugin(tmp_path, "let s=evt.deviceStatus; s.power; s.oldField;")
    old = analyze(path)
    row = old["plugins"]["0xE1"]
    assert row["version"] == "1.2.3"
    assert row["unmapped"]["status"] == ["oldField"]
    (path / "index.android.bundle").write_text(
        "\nmsg.deviceStatus.power; msg.deviceStatus.newField; api.sendDeviceCommands({power:1});"
    )
    new = analyze(tmp_path)
    assert changes(old, new) == [
        "0xE1 + command.power",
        "0xE1 + status.newField",
        "0xE1 - status.oldField",
    ]
    baseline = tmp_path / "old.json"
    baseline.write_text(json.dumps(old))
    out = tmp_path / "new.json"
    assert main([str(path), "--compare", str(baseline), "--json", str(out)]) == 0
    assert json.loads(out.read_text()) == new
    assert "0xE1 - status.oldField" in capsys.readouterr().out


def test_mismatched_metadata_needs_explicit_category(tmp_path: Path) -> None:
    path = plugin(tmp_path, "a.deviceStatus.cookMode", "0xB1", "0xAC")
    row = analyze(path)["plugins"]["0xB1"]
    assert row["warning"] and row["unmapped"] is None
    checked = analyze(path, category="0xB1")["plugins"]["0xB1"]
    assert checked["unmapped"]["status"] == []


def test_unknown_category_and_weex_are_distinct(tmp_path: Path) -> None:
    plugin(tmp_path, "input.deviceStatus.level", "0xFA", "0xFA")
    weex = tmp_path / "0x33" / "T0x33"
    weex.mkdir(parents=True)
    (weex / "weex.js").write_text("throw 1;")
    rows = analyze(tmp_path)["plugins"]
    assert rows["0xFA"]["unmapped"] is None
    assert "level" in rows["0xFA"]["fields"]["status"]
    assert rows["0x33"]["runtime"] == "weex" and "fields" not in rows["0x33"]


def test_invalid_input_never_produces_a_clean_diff(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        analyze(tmp_path)
    with pytest.raises(ValueError):
        inspect_bundle(b"__d(function(){ a.deviceStatus.b;")
    with pytest.raises(ValueError):
        changes({}, {"plugins": {}})


def test_comments_bracket_access_and_local_shadowing() -> None:
    report = inspect_bundle(b"""
    // leading license
    ;__d(function(){
        const s = message["mqtt"];
        function nested({s}) { s.unrelated; }
        { const s = other; s.unrelated; }
        s["orderTime1"];
    }, 7, []);
    """)
    assert set(report["fields"]["status"]) == {"orderTime1"}


def test_python_references_are_hints_not_registry_matches(tmp_path: Path) -> None:
    path = plugin(tmp_path, "let d=a.deviceStatus; d.orderCountDown; d.power;")
    report = analyze(path)["plugins"]["0xE1"]
    assert report["unmapped"]["status"] == ["orderCountDown"]
    assert any(line.startswith("dishwasher.py:") for line in report["references"]["orderCountDown"])


def test_no_overwrite_or_empty_bundle(tmp_path: Path) -> None:
    path = plugin(tmp_path, "input.deviceStatus.power")
    source = path / "index.android.bundle"
    with pytest.raises(SystemExit):
        main([str(path), "--json", str(source)])
    assert source.read_text() == "input.deviceStatus.power"
    with pytest.raises(ValueError):
        inspect_bundle(b"")


def test_diagnostics_only_match_plugin_names_and_one_device(tmp_path: Path) -> None:
    path = plugin(tmp_path, "let d=a.deviceStatus; d.power; d.temp; sendDeviceCommands({extra:1})")
    device = {
        "device_type": "0xE1",
        "raw": {"private": "do not publish"},
        "status": {"power": "private", "extra": False, "privateKey": 3},
    }
    devices = {"one": device, "two": {"device_type": "0xDB", "status": {"temp": 0}}}
    for data in [device, {"data": device}, {"data": {"devices": devices}}]:
        report = analyze(path, diagnostics=data)
        assert report["plugins"]["0xE1"]["observed"] == ["extra", "power"]
        assert "private" not in json.dumps(report)
    for invalid in [devices["two"], {"devices": {"a": device, "b": device}}, {"status": None}]:
        with pytest.raises(ValueError):
            analyze(path, diagnostics=invalid)
