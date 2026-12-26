"""Pure static Weex extraction from synthetic bundles."""

import json

from scripts.device_profiles.weex_ui import extract_weex_ui


def test_computed_dictionary_and_named_list() -> None:
    source = """
        const defs = {mode: {key:"mode", value:{quiet:"eco", other:"no_label"}}};
        lang.en = (put(x={home:{timing:"Schedule"}},d.mode.key,
                   (put(m={title:"Mode"}, d.mode.value.quiet, "Quiet"),m)),x);
        lang.ru = (put(x={home:{timing:"План"}},d.mode.key,
                   (put(m={title:"Режим"}, d.mode.value.quiet, "Тихий"),m)),x);
        const page = {items:[
          {key:d.mode.key,title:this.i18nFormat(d.mode.key,"title")},
          {path:"pages/Plan.js", title:this.i18nFormat("home","timing")}
        ]};
    """.encode()
    files = {"weex.js": source, "pages/Plan.js": b"const x = 1"}
    rows = extract_weex_ui(files, {"mode", "lua.mode"})
    assert rows == extract_weex_ui(dict(reversed(files.items())), {"mode", "lua.mode"})
    [field] = [row for row in rows if row["kind"] == "field"]
    assert field["labels"] == {"ru": "Режим", "en": "Mode"}
    assert field["key"] == "mode"
    assert field["group"] == "items"
    assert field["at"] == {"file": "weex.js", "line": 8, "column": 33}
    [program] = [row for row in rows if row["kind"] == "program"]
    assert program["code"] == "eco"
    assert program["labels"]["ru"] == "Тихий"
    [linked] = [row for row in rows if row["screen"] == "pages/Plan"]
    assert linked["labels"]["en"] == "Schedule"


def test_config_label_mapper_and_lua_keys() -> None:
    source = """
        const locales = {en:{panel:{name:"Program",Night:"Night mode"}},
                         ru:{panel:{name:"Программа",Night:"Ночной"}}};
        const config = {mode: {config:[{label:"Night", value:0}]}};
        config.mode.config.map(function(v){v.title=this.$t("panel."+v.label)});
        const card = {ctrlKey:"mode",title:this.$t("panel.name")||"Unknown"};
        const other = {ctrlKey:"other", title:"Unknown"};
    """.encode()
    rows = extract_weex_ui({"weex.js": source}, {"lua.mode"})
    assert {row["key"] for row in rows if "key" in row} == {"lua.mode"}
    assert any(row.get("code") == "0" and row["labels"]["ru"] == "Ночной" for row in rows)
    assert any(row["labels"].get("ru") == "Программа" for row in rows)


def test_caption_from_switch_and_format_text() -> None:
    data = b"""
        t.en = {timer:{start:"Start time"}};
        const settings = {timers:[{key:x.timer_hour.key,title:""}],
           formatText:function(){return{start:this.i18nFormat("timer","start")}}};
        switch(item.key){case x.timer_hour.key:item.title=this.formatText.start;break;}
    """
    rows = extract_weex_ui({"weex.js": data}, {"timer_hour"})
    [row] = [row for row in rows if row["kind"] == "field"]
    assert row["labels"] == {"en": "Start time"}
    assert row["group"] == "timers"


def test_dictionary_items_and_untrusted_data_never_create_bindings() -> None:
    data = b"""
        const langs = {en:{unused:[{key:"power",title:"Unrelated"}],
                           home:{title:"user@example.test",label:"https://example.test/a"}}};
        const junk = '{key:"power",title:"Fake"}';
        const unknown = {key: getKey(), title: f.$t("home.title")};
        const item = {ctrlKey:"lock",title:f.$t("home.label")};
        const more = {ctrlKey:"serial",title:"Private"};
        const ip = {key:"heat",title:"192.168.10.1"};
        const expr = {key:"timer",title:"doSomething();"};
        throw Error("not executed");
    """
    rows = extract_weex_ui(
        {"weex.js": data, "bad.js": b"function(", "binary.js": b"'\xff'", "../untrusted.js": data},
        {"power", "lock", "serial", "heat", "timer"},
    )
    assert rows and all(row["at"]["file"] == "weex.js" for row in rows)
    assert all(not row["labels"] for row in rows)
    assert {row.get("key") for row in rows} == {None, "heat", "lock", "timer"}
    assert "example.test" not in json.dumps(rows)


def test_compiled_screen_ignores_shared_components_and_unknown_program_codes() -> None:
    data = b"""
        t.en = {settings:{title:"Settings"},mode:{quiet:"Quiet"}};
        const shared = {key:"lamp",title:"Unrelated component"};
        component.__file = "src/pages/Settings.vue";
        const ui = {formatText:function(){
            return {title:this.i18nFormat("settings","title")};
        }};
        const controls = {key:"mode",options:[{label:"Quiet",value:getCode()}]};
        this.i18nFormat("mode",this.mode);
    """
    rows = extract_weex_ui({"pages/Settings.js": data}, {"lamp", "mode"})
    assert not any(row.get("key") or "code" in row for row in rows)
    [page] = [row for row in rows if row["kind"] == "screen"]
    assert page["at"]["file"] == "pages/Settings.js"
    assert page["labels"] == {"en": "Settings"}
