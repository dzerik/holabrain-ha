"""Trace callbacks on invented state names without executing JavaScript."""

from pathlib import Path

from scripts.plugin_fsm import analyze

COMPONENT = """
__d(function(g,r,i,a,m,e,d) {
  e.MACHINE_STATUS_LIST = {SLEEP:"quiet", WAIT:"ready", WORK:"busy", HOLD:"hold"};
  const component = function(props) {
    var s = props.machineStatus, quiet = s === api.MACHINE_STATUS_LIST.SLEEP;
    var active = s === api.MACHINE_STATUS_LIST.WORK;
    var one = hooks.useState(false), p = helper(one, 2), visible = p[0], setVisible = p[1];
    var two = hooks.useState(false), q = helper(two, 2), cancel = q[0], setCancel = q[1];
    var stop = function(){
      lib.sendDeviceCommands({power:'0'}),
      fire({type:api.SET_MACHINE_STATUS,payload:{status:api.MACHINE_STATUS_LIST.SLEEP}});
    };
    var wake = function(){
      lib.sendDeviceCommands({power:'1'}),
      fire({type:api.SET_MACHINE_STATUS,payload:{status:api.MACHINE_STATUS_LIST.WAIT}});
    };
    var pressed = function(){
      active || s === api.MACHINE_STATUS_LIST.HOLD ? setVisible(!0) : stop()
    };
    var reset = function(){
      switch(s) {
        case api.MACHINE_STATUS_LIST.WORK:
        case api.MACHINE_STATUS_LIST.HOLD: setCancel(true); break;
        case api.MACHINE_STATUS_LIST.WAIT: other(); break;
      }
    };
    return panel(quiet ? button({onPress:wake}) :
      [button({onPress:pressed}), button({onPress:reset})],
      dialog({modalVisible:visible, closeFunction:function(){setVisible(false)}, onConfirm:stop}),
      dialog({modalVisible:cancel, onConfirm:function(){
        fire({type:api.SET_MACHINE_STATUS,payload:{status:api.MACHINE_STATUS_LIST.WAIT}}),
        lib.sendDeviceCommands({power:'1'});
      }}));
  };
}, 73, []);
"""


def graph_for(tmp_path: Path, source: str) -> dict:
    file = tmp_path / "index.android.bundle"
    file.write_text(source)
    return analyze([file])


def test_callbacks_link_render_guards_and_modal_setters(tmp_path: Path) -> None:
    g = graph_for(tmp_path, COMPONENT)
    traces = {(t["source"].split(".")[-1], t["target"].split(".")[-1]): t for t in g["transitions"]}
    assert len(traces) == len(g["transitions"]) == 6
    assert traces["SLEEP", "WAIT"]["event"] == "onPress"
    assert traces["WAIT", "SLEEP"]["event"] == "onPress"
    for source in ("WORK", "HOLD"):
        for target in ("WAIT", "SLEEP"):
            t = traces[source, target]
            assert t["event"] == "onConfirm"
            assert t["command"] == {"power": "1" if target == "WAIT" else "0"}
            assert all(site["at"]["module"] == 73 for site in t["path"])
            assert [site["kind"] for site in t["path"]] == ["onPress", "open", "onConfirm"]
            assert t["order"] == (["write", "send"] if target == "WAIT" else ["send", "write"])


def test_callbacks_never_connect_by_name_in_another_scope(tmp_path: Path) -> None:
    source = (
        COMPONENT.replace("onPress:wake", "onPress:unused")
        + """
      function elsewhere(){ return button({onPress:wake}); }
    """
    )
    g = graph_for(tmp_path, source)
    assert any(t["source"] is None and t["command"] == {"power": "1"} for t in g["transitions"])


def test_unknown_conditions_preserve_uncertainty(tmp_path: Path) -> None:
    g = graph_for(tmp_path, COMPONENT.replace("quiet ? button", "unknown() ? button"))
    assert any(t["source"] is None and t["target"].endswith("WAIT") for t in g["transitions"])


def test_recursion_and_unbound_modal_are_not_runnable(tmp_path: Path) -> None:
    source = COMPONENT.replace("setVisible(!0) : stop()", "pressed() : pressed()")
    g = graph_for(tmp_path, source)
    assert any(t["source"] is None and t["command"] == {"power": "0"} for t in g["transitions"])


WRAPPER = """
__d(function(g,r,i,a,m,e,d){
 var Btn=function(props){
   var h=props.onPress, flag=props.nonCheckDoor, bypass=void 0!==flag&&flag,
       l=props.nonCheckChildLock, skip=void 0!==l&&l,
       current=useCtx().state, locked=current.childLock;
   return ui({onPress:function(){
      '0'!==current.deviceStatus.doorstatus || bypass ?
          !locked || skip ? h(): toast("lock") : toast("door");
   }});
 };
 e.default=Btn;
},17,[]);
"""


def test_metro_component_guards_follow_dependency_map(tmp_path: Path) -> None:
    page = """
    __d(function(g,r,i,a,m,e,d) {
      var Button=r(d[0])(r(d[1]));
      var page=function(props) {
        var s=props.machineStatus;
        var click=function(){
          switch(s){
            case lib.MACHINE_STATUS_LIST.BUSY:
              sendDeviceCommands({run:'0'}); break;
          }
        };
        return ui.createElement(Button.default,{nonCheckDoor:!0,onPress:click});
      };
    },77,[5,17]);
    """
    (t,) = graph_for(tmp_path, page + WRAPPER)["transitions"]
    assert t["path"][0]["kind"] == "onPress"
    assert t["checks"][0]["field"] == "doorstatus"
    assert t["checks"][0]["bypass"] is True
    assert t["checks"][0]["at"]["module"] == 17
    assert t["checks"][1]["field"] == "childLock"
    assert t["checks"][1]["bypass"] is False
    assert not graph_for(tmp_path, page.replace("[5,17]", "[5,99]") + WRAPPER)["transitions"][
        0
    ].get("checks")


def test_predicate_tree_contains_only_supported_expressions(tmp_path: Path) -> None:
    g = graph_for(
        tmp_path,
        """
      function resolve(data){
        var input=data.deviceStatus, p=input.power, target=x.MACHINE_STATUS_LIST.OFF;
        return 1==+p ? target=x.MACHINE_STATUS_LIST.ON :
          0==+p && (target=x.MACHINE_STATUS_LIST.OFF), {machineStatus:target};
      }
    """,
    )
    assert g["rules"][0]["predicate"] == ["==", ["constant", 1], ["num", ["field", "power"]]]
    assert g["rules"][-1]["predicate"] == ["default"]
