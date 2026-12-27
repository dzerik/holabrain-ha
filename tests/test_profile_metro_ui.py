"""Synthetic Metro factories exercise only offline parsing."""

import pytest
from scripts.device_profiles.metro_ui import extract_metro_ui

_WORDS = r"""
__d(function(){merge({}, translations.language.ru_RU, {
  wash:'\u041c\u043e\u0439\u043a\u0430', speed:'Быстро', water:{title:'Вода'}
})},1);
__d(function(){merge({}, translations.language.en_US, {
  wash:'Washing', speed:'Rapid', water:{title:'Water'}, other:'Other'
})},2);
""".encode()


def test_programs_use_their_own_table_and_only_explicit_metro_links() -> None:
    data = (
        _WORDS
        + rb"""
__d(function(g,r,i,a,m,e,d){
  var x, f={WASH:'wash','2fast':'speed', EXTRA:'other'};
  e.MODE_LIST=f;
  var codes=(x={},(0,y.default)(x,f.WASH,'0'),(0,y.default)(x,f['2fast'],'7'),
             (0,y.default)(x,f.EXTRA,computed()),x);
  e.MODE_VALUE_LIST=codes;
},8,[]);
__d(function(g,r,i,a,m,e,d){
  send({cycle: r(d[0]).MODE_VALUE_LIST[id], unrelated: r(d[1]).MODE_VALUE_LIST[id]});
},9,[8,40]);
"""
    )
    rows = extract_metro_ui(data, {"cycle", "unrelated", "lua.mode"})
    assert [row["kind"] for row in rows] == ["group", "program", "program", "program"]
    assert [row["key"] for row in rows[1:]] == ["cycle"] * 3
    assert [row.get("code") for row in rows[1:]] == ["0", "7", None]
    assert rows[1]["labels"] == {"ru": "Мойка", "en": "Washing"}
    assert rows[1]["at"] == {"module": 8, "line": 10, "column": 18}
    assert all("key" not in row for row in extract_metro_ui(data, {"lua.cycle"}))


def test_screen_and_control_labels_follow_dependencies_and_nested_locales() -> None:
    data = (
        _WORDS
        + rb"""
__d(function(g,r,i,a,m,e,d){
  const component = r(d[0])(r(d[1]));
  React.createElement(stack.Screen,{name:"Settings",component:component.default});
},4,[99,12]);
__d(function(g,r,i,a,m,e,d){
  React.createElement(ui.Header,{navigation:n,canGoBack:true,title:i18n.t("water.title")});
  React.createElement(ui.Item,{title:i18n.t('speed'),reducerKey:r(d[0]).SETTING});
  React.createElement(ui.Item,{title:i18n.t(dynamic),reducerKey:'speed'});
  const layout = {speed:r(d[0]).commonSpeedOption};
},12,[11]);
__d(function(g,r,i,a,m,e,d){
  e.SETTING='speed';
  e.commonSpeedOption=[{label:'speed',value:1,i18n:!0},{label:'20\u2103',value:2}];
},11,[]);
"""
    )
    screen, field, group, fast, normal = extract_metro_ui(data, {"speed"})
    assert screen["kind"] == "screen"
    assert screen["labels"] == {"ru": "Вода", "en": "Water"}
    assert field["screen"] == screen["screen"] == "Settings"
    assert field["labels"] == fast["labels"] == {"ru": "Быстро", "en": "Rapid"}
    assert field["key"] == group["key"] == fast["key"] == normal["key"] == "speed"
    assert group["group"] == fast["group"] == normal["group"] == "commonSpeedOption"
    assert normal["labels"] == {"und": "20℃"}
    assert normal["code"] == "2"


def test_conflicting_private_and_executable_strings_never_become_labels() -> None:
    data = (
        _WORDS
        + rb"""
__d(function(g,r,i,a,m,e,d){
  merge({}, language.en_US, {
    wash:'Conflicting', url:'https://example.invalid/', mail:'user@example.invalid',
    host:'192.0.2.1', html:'<script>', phone:'1234567890', code:'go()', serial:'abc'
  });
  e.OPTIONAL_MODULE={
    good:'wash', a:'url', b:'mail', c:'host', d:'html', e:'phone', f:'code', g:'serial'
  };
  throw new Error('plugin must never run');
},10,[]);
"""
    )
    group, row = extract_metro_ui(data, {"wash"})
    assert group["group"] == "OPTIONAL_MODULE"
    assert row["kind"] == "option" and row["key"] == "wash"
    assert row["labels"] == {"ru": "Мойка"}


def test_only_parseable_metro_factories_are_accepted() -> None:
    assert extract_metro_ui(b"const x = {title:t('wash'),mode:'3'};", {"mode"}) == []
    with pytest.raises(ValueError):
        extract_metro_ui(b"__d(function(", {"mode"})


def test_program_section_uses_the_export_and_ignores_other_dependency() -> None:
    data = (
        _WORDS
        + rb"""
__d(function(g,r,i,a,m,e,d){
  e.PATTERN_LIST = {FAST:'speed', SLOW:'other'};
},7,[]);
__d(function(g,r,i,a,m,e,d){
  const sections=[{title:i18n.t('wash'),data:[[{name:r(d[0]).PATTERN_LIST.FAST},
     {name:r(d[1]).PATTERN_LIST.SLOW}]]}];
},8,[7,9]);
"""
    )
    group, fast, slow, section = extract_metro_ui(data, {"mode"})
    assert group["group"] == slow["group"] == "PATTERN_LIST"
    assert fast["group"] == section["group"] == "wash"
    assert section["labels"]["en"] == "Washing"
    assert "key" not in fast and "code" not in fast


def test_direct_options_modes_and_instructions_preserve_evidence_boundaries() -> None:
    data = (
        _WORDS
        + rb"""
__d(function(g,r,i,a,m,e,d) {
   e.INSTRUCTION_LIST=[{name:'speed', key:'other', instructName:'spin'}];
   return [{title:i18n.t('wash'),mode:'3'},
           {name:i18n.t('water.title'),key:'5'}];
},5,[]);
"""
    )
    field, program, option = extract_metro_ui(data, {"mode", "other", "spin"})
    assert field["key"] == "spin" and field["group"] == "INSTRUCTION_LIST"
    assert program["key"] == "mode" and program["code"] == "3"
    assert option["group"] == "water" and "key" not in option and "code" not in option
