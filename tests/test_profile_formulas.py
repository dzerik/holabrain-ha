"""Offline examples of numeric status transforms in minified plugins."""

from __future__ import annotations

import pytest
from scripts.device_profiles.formulas import evaluate, extract_formulas

_KEYS = {"hi", "lo"}


def test_metro_status_aliases() -> None:
    source = b"""__d(function(g,r,i,a,m,e,d){
    e.unpack=function(o){var s=o.deviceStatus,h=s.hi,l=s['lo'];
    return {duration:256*+h+ +l}}},10,[]);"""
    assert extract_formulas(source, _KEYS) == [
        {
            "name": "duration",
            "inputs": ["hi", "lo"],
            "expression": ["+", ["*", ["constant", 256], ["field", "hi"]], ["field", "lo"]],
            "at": {"line": 3, "column": 22},
        }
    ]


def test_delta_uses_same_key_in_cache() -> None:
    source = b"""function unpack(o) {
    var c=o.mqtt,t=o.state,h=c.hi,l=c.lo,x=t.duration;
    (l||h)&&(x=""+(256*Number(h||t.hi)+Number(l||t.lo)));
    return {duration:x}}"""
    (formula,) = extract_formulas(source, _KEYS)
    assert formula["name"] == "duration"
    assert formula["at"]["line"] == 3
    assert evaluate(formula["expression"], {"hi": "2", "lo": "0"}) == 512
    assert evaluate(formula["expression"], {"hi": "2"}) is None
    assert not extract_formulas(source.replace(b"h||t.hi", b"h||t.lo"), _KEYS)


def test_weex_destructuring_and_duplicate_sites() -> None:
    source = b"""(function(e,t,i){
    var {hi:h,lo}=i.deviceDetail;
    e.duration = (h<<8)|lo;
    return {duration:(h<<8)|lo};
    })"""
    (formula,) = extract_formulas(source, _KEYS)
    assert formula["at"]["line"] == 3
    assert evaluate(formula["expression"], {"hi": "1", "lo": 7}) == 263


def test_weex_computed_getters() -> None:
    data = b"""var computed = {half: s => s.hi/2, mask(){return this.lo & 0x0f}};
    register(computed,"sum",(function(e,t){return +t.hi + Number(t.lo)}));"""
    formulas = extract_formulas(data, _KEYS)
    assert {f["name"]: evaluate(f["expression"], {"hi": 8, "lo": 17}) for f in formulas} == {
        "half": 4,
        "mask": 1,
        "sum": 25,
    }


def test_ignore_ambiguous_names_and_untracked_values() -> None:
    data = b"""function f(o){var h=o.hi; return {first:h+1, own:h*4}}
    function g(o){var l=o.lo; return {first:l+2, leaked:h+l, unknown:l+o.other,
        outside:l*fn(o), text:l+":"+o.hi, lo:l+2, opaque:l+o[getKey()]}}"""
    assert [item["name"] for item in extract_formulas(data, _KEYS)] == ["own"]
    with pytest.raises(ValueError):
        extract_formulas(b"var x=;", _KEYS)


@pytest.mark.parametrize(
    ("op", "a", "b", "result"),
    [
        ("+", " 2.5 ", ".5e1", 7.5),
        ("-", 2, 5, -3),
        ("*", 1.5, 2, 3),
        ("/", 3, 2, 1.5),
        ("%", -3, 2, -1),
        ("<<", 1, -1, -(2**31)),
        (">>", 2**32 - 1, 33, -1),
        ("&", 0xFE, 0x0F, 14),
        ("|", 2**31, 1, 1 - 2**31),
        ("**", 1, 1, None),
        ("/", 1, 0, None),
        ("%", 1, -0.0, None),
        ("*", 2**52, 2, None),
    ],
)
def test_bounded_js_numbers(op: str, a: object, b: object, result: float | None) -> None:
    assert evaluate([op, ["field", "a"], ["field", "b"]], {"a": a, "b": b}) == result


@pytest.mark.parametrize(
    "value",
    [False, {}, [], None, "", "1_2", "NaN", "1e999", "6" * 65, float("inf"), 10**400],
)
def test_invalid_status(value: object) -> None:
    assert evaluate(["field", "key"], {"key": value}) is None


def test_reject_malformed_or_oversized_expressions() -> None:
    for expr in ([], ["constant", "1"], ["field", []], ["+"], ["+", {}, 5], [[], [], []]):
        assert evaluate(expr, {}) is None
    wide = deep = ["constant", 1]
    for _ in range(6):
        wide = ["+", wide, wide]
    for _ in range(16):
        deep = ["+", deep, ["constant", 1]]
    assert evaluate(wide, {}) is None
    assert evaluate(deep, {}) is None
    aliases = b"var h=o.hi;" + b"h=h+h;" * 60 + b"return {duration:h};"
    assert extract_formulas(aliases, _KEYS) == []
