"""Offline evidence extraction from small, synthetic JS plugins."""

import pytest
from scripts.device_profiles.literals import extract_literals


def test_status_is_tied_to_a_status_object_and_scoped_alias() -> None:
    data = b"""
    __d(function() {
        const state = bridge.deviceStatus, value = state.power;
        if ("on" === value) show();
        if (state["power"] != "on") hide();
        if (other.power === "unrelated") return;
        function unrelated(value) { return value === "hidden"; }
        switch (value) { case "off": break; default: break; }
        if (state.temp > 70) warn();
    }, 3);"""
    found = extract_literals(data, {"power", "temp"})
    assert found[0] == {
        "at": {"line": 4, "column": 13},
        "key": "power",
        "value": "on",
        "channel": "status",
    }
    assert [item["value"] for item in found] == ["on", "off"]


def test_command_envelopes_keep_literal_wire_types() -> None:
    data = b"""
    const request = {commands:{power: b ? "0" : "1", other: true}};
    x.sendDeviceCommands(id, request, cb);
    x.luaControl({params: {power: 1, mode: "eco", dynamic: lookup()}});
    const action = {instruction: {power: !1, mode: "eco"}};
    setState({mode:"ignored"});"""
    found = extract_literals(data, {"power", "mode", "dynamic"})
    assert all(item["channel"] == "command" for item in found)
    assert [(item["key"], item["value"]) for item in found] == [
        ("power", "0"),
        ("power", "1"),
        ("power", 1),
        ("mode", "eco"),
        ("power", False),
    ]


def test_destructured_status_and_shadowed_root() -> None:
    data = b"""
    const {mode: m, power} = bridge.deviceStatus;
    if (m === "heat" && power == 1) show();
    const status = mock, another = "status";
    if (status.mode == "fake" || another.mode == "fake") hide();
    """
    assert [i["value"] for i in extract_literals(data, {"power", "mode"})] == ["heat", 1]


def test_weex_tables_are_bound_by_explicit_keys() -> None:
    data = """
    const fields = {
        a:{key:'zone2_set',type:'stringNumber'},
        b:{key:'zone2_set',value:0,interval:{1:[-25,35]}},
        c:{key:'mode',value:{AUTO:'0', MANUAL:'1'}},
        zone2_set:{unit:'℃'},
        speed:{type:'float',range:{min:-2,max:6,step:0.5}},
        fan:{options:[{value:'lo',label:'Low'},{value:'hi',label:'High'}]},
        state:{enum:{0:'Off',1:'On'}},
        other:{type:'boolean'}
    };"""
    found = extract_literals(data.encode(), {"mode", "zone2_set", "fan", "state", "speed"})
    assert all(item["channel"] == "definition" for item in found)
    assert len(found) == 7
    assert found[0]["type"] == "string" and found[0]["format"] == "stringNumber"
    assert found[1]["range"] == {"min": -25, "max": 35}
    assert found[2]["options"] == {"0": "AUTO", "1": "MANUAL"}
    assert found[3]["unit"] == "°C"
    assert found[4]["type"] == "number"
    assert found[4]["range"] == {"min": -2, "max": 6, "step": 0.5}
    assert found[5]["options"] == {"lo": "Low", "hi": "High"}
    assert found[6]["options"] == {"0": "Off", "1": "On"}


def test_untrusted_or_ambiguous_values_stay_out_of_evidence() -> None:
    data = b"""
    sendDeviceCommands({password:"abc", token:2, apiKey:"abc", mode:"free form text"});
    sendDeviceCommands({mode:"https://invalid.invalid"});
    sendDeviceCommands({mode:"012345678901234567", device_id:2});
    sendDeviceCommands({mode:"secret", [mode]:false});
    if (deviceStatus.mode === 1e99) call();
    const definitions = [
        {key:"mode",options:[{value:1,label:unknown}]},
        {key:"mode",min:10,max:5,step:0},
        {key:"mode",interval:{1:[0,1],2:[0,9]}},
        {key:"mode",unit:"random",type:"object"},
        {key:mode,type:"int"}
    ];"""
    assert extract_literals(data, {"mode", "apiKey", "password", "token", "device_id"}) == []
    with pytest.raises(ValueError, match="Invalid JavaScript"):
        extract_literals(b"if (state.", {"mode"})


def test_limit_is_per_key_and_channel() -> None:
    data = "".join(f"sendDeviceCommands({{mode:{i}}});" for i in range(90))
    data += "if (deviceStatus.mode === 100) return; sendDeviceCommands({power:1});"
    found = extract_literals(data.encode(), {"mode", "power"})
    assert len(found) == 66
    assert found[-2]["channel"] == "status"
    assert found[-1]["key"] == "power"
