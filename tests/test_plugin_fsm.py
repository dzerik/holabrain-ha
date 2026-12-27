"""Synthetic fixtures with no HA registry, network, or vendor code."""

import json
from pathlib import Path

import pytest
from scripts.plugin_fsm import analyze
from scripts.plugin_fsm.__main__ import main

METRO = b"""
__d(function() {
 const S = {IDLE:"ready", BUSY:"busy", STOP:"paused"};
 exports.MACHINE_STATUS_LIST = S;
 function resolve(report) {
   var p = report.deviceStatus, value = p.live, n = p.running;
   var result = lib.MACHINE_STATUS_LIST.IDLE;
   return 0 == +value ? result = lib.MACHINE_STATUS_LIST.IDLE
     : 1 == +n ? result = lib.MACHINE_STATUS_LIST.BUSY
     : 2 == +n && (result = lib.MACHINE_STATUS_LIST.STOP),
     {machineStatus:result};
 }
 const m = data.machineStatus, active = m === lib.MACHINE_STATUS_LIST.BUSY;
 const press = function() {
   switch (m) {
    case lib.MACHINE_STATUS_LIST.BUSY:
      api.sendDeviceCommands({running:'2'}); break;
    case lib.MACHINE_STATUS_LIST.STOP:
      api.sendDeviceCommands({running:'1'}); break;
   }
   active ? emit({type:lib.SET_MACHINE_STATUS,payload:{status:lib.MACHINE_STATUS_LIST.STOP}})
          : emit({type:lib.SET_MACHINE_STATUS,payload:{status:lib.MACHINE_STATUS_LIST.BUSY}});
 };
 draw({onPress: press});
 throw new Error('plugin must never execute');
}, 423, []);
"""


def test_metro_rules_and_predicted_transitions(tmp_path: Path) -> None:
    bundle = tmp_path / "index.android.bundle"
    bundle.write_bytes(METRO)
    graph = analyze([bundle])
    assert len(graph["states"]) == 3
    assert [r["target"].split(".")[-1] for r in graph["rules"]] == ["IDLE", "BUSY", "STOP", "IDLE"]
    assert "live" in graph["rules"][0]["guard"] and "running" in graph["rules"][1]["guard"]
    assert graph["rules"][-1]["guard"] == "otherwise"
    assert {
        (t["source"].split(".")[-1], t["target"].split(".")[-1]) for t in graph["transitions"]
    } == {("BUSY", "STOP"), ("STOP", "BUSY")}
    edge = graph["transitions"][0]
    assert edge["command"] == {"running": "2"}
    assert edge["event"] == "onPress" and edge["kind"] == "local"
    assert edge["at"]["module"] == 423
    assert graph == analyze([bundle])


def test_command_is_not_a_confirmed_transition(tmp_path: Path) -> None:
    path = tmp_path / "index.android.bundle"
    path.write_text("""switch (m) {
       case api.MACHINE_STATUE_LIST.RUNNING:
         if (current.phase === phases.RUNNING_STATUE_LIST.DRY) return stop();
         sendDeviceCommands(id, {startPause:"0"}); break;
       case api.MACHINE_STATUE_LIST.OVER: showHelp(); break;
    }""")
    graph = analyze([path])
    (action,) = graph["transitions"]
    assert action["target"] is None and action["kind"] == "request"
    assert "DRY" in action["guard"]
    assert action["command"] == {"startPause": "0"}


def test_weex_and_lua_have_separate_state_spaces(tmp_path: Path) -> None:
    weex = tmp_path / "weex.js"
    weex.write_text("""
      app.heatStatus={ready:0,active:1};
      if (this.deviceStatus.power === 'off') this.deviceStatus.power = 'on';
    """)
    lua = tmp_path / "codec.lua"
    lua.write_text("""
      local code = body[1]
      if code == 0x00 then streams["power"] = "off"
      elseif code == 0x01 then streams["power"] = "on" end
      if self.state == "paused" then self.state = "playing" end
    """)
    graph = analyze([weex, lua])
    assert len(graph["transitions"]) == 2
    assert len([r for r in graph["rules"] if "code" in r["guard"]]) == 2
    assert sum(key.endswith(".off") for key in graph["states"]) == 2
    assert all(
        t["source"] in graph["states"] and t["target"] in graph["states"]
        for t in graph["transitions"]
    )
    assert "heatStatus" in json.dumps(graph["states"])


def test_reports_use_mermaid_and_reject_bad_inputs(tmp_path: Path) -> None:
    bundle = tmp_path / "index.android.bundle"
    bundle.write_bytes(METRO)
    out = tmp_path / "out"
    assert main([str(bundle), "--out", str(out)]) == 0
    assert "flowchart" in (out / "graph.mmd").read_text()
    assert "mermaid" in (out / "report.md").read_text()
    assert json.loads((out / "graph.json").read_text()) == analyze([bundle])
    with pytest.raises(SystemExit):
        main([str(bundle), "--out", str(out)])
    bundle.write_bytes(b"function (")
    with pytest.raises(ValueError):
        analyze([bundle])


def test_semantic_tables_and_unknown_source_do_not_invent_transitions(tmp_path: Path) -> None:
    path = tmp_path / "device.js"
    path.write_text("""
      var A={ACTIVE:'run',IDLE:'idle'};
      e.MACHINE_STATUE_LIST=A;
      var codes=(v={}, (0,r.default)(v,A.ACTIVE,'7'), (0,r.default)(v,A.IDLE,'4'),v);
      e.MACHINE_STATUE_VALUE_LIST=codes;
      var start=function(){api.sendDeviceCommands({power:'1'}),
        emit({type:k.SET_MACHINE_STATUS,payload:{status:k.MACHINE_STATUE_LIST.ACTIVE}})};
    """)
    report = analyze([path])
    assert report["states"]["js1.MACHINE_STATUE_LIST.ACTIVE"]["code"] == "7"
    (action,) = report["transitions"]
    assert action["source"] is None
    assert action["target"].endswith(".ACTIVE") and action["command"] == {"power": "1"}


def test_lua_indexed_keys_and_constant_values(tmp_path: Path) -> None:
    path = tmp_path / "device.lua"
    path.write_text("""
      tags["KEY_POWER"] = "power"
      constants["ON"] = "on"
      constants["OFF"] = "off"
      if (code == 0x01) then
         output[tags["KEY_POWER"]] = constants["ON"]
      else
         output[tags["KEY_POWER"]] = constants["OFF"]
      end
    """)
    graph = analyze([path])
    assert set(graph["states"]) == {"lua1.output.power.on", "lua1.output.power.off"}
    assert [r["guard"] for r in graph["rules"]] == ["code == 0x01", "code ~= 0x01"]
    assert not graph["transitions"]


def test_weex_named_tables_and_data_aliases(tmp_path: Path) -> None:
    path = tmp_path / "weex.js"
    path.write_text("""
      const spec={run_mode_set:{key:"run_mode_set",value:{heat:"heat",cool:"cool"}}};
      x.initState={thingProtocol:1};
      const d = packet.deviceStatus;
      if(d.power === "on") render();
      if(other.deviceStatus.power === "off") cancel();
      if(this.appData.heat === "on") show();
    """)
    report = analyze([path])
    assert set(report["states"]) == {
        "weex1.run_mode_set.heat",
        "weex1.run_mode_set.cool",
        "weex1.deviceStatus.power.off",
        "weex1.deviceStatus.power.on",
        "weex1.appData.heat.on",
    }
    assert not report["transitions"]


def test_conditional_command_with_unknown_predicate_is_not_an_edge(tmp_path: Path) -> None:
    path = tmp_path / "sample.js"
    path.write_text("""
      switch(s) {
        case a.MACHINE_STATUS_LIST.IDLE:
          if (maybe()) api.sendDeviceCommands({power:'1'});
          break;
      }
    """)
    assert not analyze([path])["transitions"]


def test_offline_viewer_embeds_only_report_and_rendered_diagrams(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.plugin_fsm import viewer

    bundle = tmp_path / "device.js"
    bundle.write_bytes(METRO)
    path = tmp_path / "demo"
    assert main([str(bundle), "--out", str(path)]) == 0
    dest = tmp_path / "viewer.html"

    def render(charts, config):
        assert len(charts) == 1 and "onPress" in charts[0]
        return ["PHN2Zy8+"]

    monkeypatch.setattr(viewer, "_render", render)
    assert viewer.main([str(path), "--out", str(dest)]) == 0
    page = dest.read_text()
    assert '<template id="diagrams"><img src="data:image/svg+xml;base64,PHN2Zy8+"' in page
    assert "MACHINE_STATUS_LIST" in page
    payload = page.split('id="data">', 1)[1].split("</script>", 1)[0]
    assert "PHN2Zy8+" not in payload
    assert json.loads(payload)[0]["groups"][0]["diagram"] == 0
    assert "plugin must never execute" not in page
    monkeypatch.setattr(viewer, "_render", lambda charts, config: ['not a base64 string'])
    bad = tmp_path / "invalid.html"
    with pytest.raises(ValueError):
        viewer.main([str(path), "--out", str(bad)])
    assert not bad.exists()
    with pytest.raises(SystemExit):
        viewer.main([str(path), "--out", str(dest)])
