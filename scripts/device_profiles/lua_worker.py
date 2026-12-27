"""Private Bubblewrap worker. Only aggregate observations leave the namespace."""

from __future__ import annotations

import functools
import itertools
import json
import operator
import os
import re
import sys
from collections.abc import Callable
from typing import Any

type Control = dict[str, int | str]
type Sample = bytes | str
type Encoder = Callable[[Control | None], Sample]

_DIY = {"diy_times": 1, "diy_main_wash": 45, "diy_piao_wash": 50}
_UNKNOWN = "__unknown__"
_LIMIT = 96

# Keep setfenv, loadstring, and the tracing metatable outside the plugin environment.
_BOOTSTRAP = """
local source, bit, payload, input, trace = ...
local json = {decode=function(text) assert(text == input); return payload end}
if trace then
    setmetatable(payload.control, {__index=function(_, k) trace(k); return nil end})
end
math.randomseed(1)
local env = {
    assert=assert, error=error, pairs=pairs, ipairs=ipairs, next=next,
    math=math, string=string, table=table, type=type, select=select, tonumber=tonumber,
    tostring=tostring, unpack=unpack, pcall=pcall, print=function() end,
    os={time=function() return 1700000000 end},
    require=function(name)
        if name == 'cjson' then return json end
        if name == 'bit' then return bit end
        error('unsupported module')
    end,
}
env._G = env
assert(source:byte(1) ~= 27)
local chunk = assert(loadstring(source, 'codec'))
setfenv(chunk, env)
chunk()
return env.jsonToData(input)
"""


def _deny(*_: Any) -> None:
    raise AttributeError("access denied")


def _signed(value: int) -> int:
    return ((value + 2**31) % 2**32) - 2**31


def _fold(op: Callable[[int, int], int]) -> Callable[..., int]:
    return lambda *args: _signed(functools.reduce(op, map(int, args)))


def _encode(source: str, control: Control | None, trace: Callable | None = None) -> Sample:
    if __file__ != "/lua_worker.py" or os.getpid() != 2 or not sys.flags.isolated:
        raise RuntimeError("Run via lua_probe")
    from lua51 import LuaError, LuaRuntime

    data = {"deviceinfo": {"deviceSubType": "3"}}
    if control is None:
        data["query"] = {}
    else:
        data.update(control=control, status={})
    lua = LuaRuntime(
        max_memory=16 << 20, register_eval=False, register_builtins=False, attribute_filter=_deny
    )
    bit = lua.table(
        band=_fold(operator.and_),
        bor=_fold(operator.or_),
        bxor=_fold(operator.xor),
        bnot=lambda n: _signed(~int(n)),
        lshift=lambda n, v: _signed(int(n) << (int(v) % 32)),
        rshift=lambda n, v: _signed((int(n) & 0xFFFFFFFF) >> (int(v) % 32)),
    )
    try:
        output = lua.execute(
            _BOOTSTRAP, source, bit, lua.table_from(data, recursive=True), json.dumps(data), trace
        )
    except (LuaError, TypeError, ValueError, AttributeError, OverflowError):
        return "codec_error"
    if not isinstance(output, str) or not re.fullmatch(r"(?:[a-fA-F0-9]{2}){1,4096}", output):
        return "invalid_output"
    return bytes.fromhex(output)


def _safe_key(key: object) -> bool:
    return (
        isinstance(key, str)
        and bool(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,47}", key))
        and not re.search(
            r"\d{5}|[0-9a-f]{12}|serial|token|password|secret|account|mac|uuid|(?:^|_)sn|id$",
            key,
            re.I,
        )
    )


def _describe(value: Sample, base: Sample | None = None) -> dict[str, Any]:
    if isinstance(value, str):
        return {"error": value}
    result: dict[str, Any] = {"length": len(value)}
    if isinstance(base, bytes):
        # Exclude the trailing checksum only for recognised Midea envelopes.
        if all(len(x) > 10 and x[0] == 0xAA and x[1] == len(x) - 1 for x in (value, base)):
            base, value = base[:-1], value[:-1]
        pairs = itertools.zip_longest(base, value)
        result["changed"] = [i for i, (a, b) in enumerate(pairs) if a != b]
    return result


def _values(source: str, key: str) -> list[int | str]:
    # Only use a small bounded set of literal alternatives, never echo them into the report.
    pattern = rf"""(?:\[\s*["']{key}["']\s*\]|\.{key})\s*==\s*["']([\w-]{{1,24}})["']"""
    literals = list(dict.fromkeys(re.findall(pattern, source, re.ASCII)))
    return [x for x in literals if x != _UNKNOWN][:2] or [1, 2, "on", "off", "1", "0"]


def _effect(samples: list[Sample]) -> bool:
    valid = [s for s in samples if isinstance(s, bytes)]
    return any(_describe(s, valid[0])["changed"] for s in valid[1:])


def _finding(encode: Encoder, key: str, values: list[int | str], base: Sample) -> dict[str, Any]:
    samples = [encode({key: value}) for value in values]
    labels = [
        f"literal_{i + 1}" if isinstance(values[0], str) else json.dumps(value)
        for i, value in enumerate(values)
    ]
    reference = "empty_control"
    if not isinstance(base, bytes):
        # Some codecs refuse an empty control. Compare only successful single-field trials.
        reference = "none"
        for label, sample in zip(labels, samples, strict=True):
            if isinstance(sample, bytes):
                reference, base = label, sample
                break
    return {
        "key": key,
        "access": "write",
        "effect": _effect([base, *samples]),
        "requires": [],
        "evidence": f"jsonToData: single field, reference {reference}",
        "variants": [
            {"case": label, **_describe(sample, base)}
            for label, sample in zip(labels, samples, strict=True)
        ],
        "unknown": _describe(encode({key: _UNKNOWN}), base),
    }


def _group(encode: Encoder, item: dict[str, Any], group: Control, base: Sample) -> None:
    key = item["key"]
    changed = {**group, key: int(group[key]) + 1}
    pair = [encode(group), encode(changed)]
    result = {
        "control": group,
        "base": _describe(pair[0], base),
        "variation": _describe(pair[1], pair[0]),
        "unknown": _describe(encode({**group, key: _UNKNOWN}), pair[0]),
    }
    missing = {}
    requires = []
    for field in sorted(group):
        partial = [encode({k: v for k, v in c.items() if k != field}) for c in (group, changed)]
        missing[field] = _describe(partial[0], base)
        if field != key and not _effect(partial):
            requires.append(field)
    item["group"] = {**result, "omitted": missing}
    if _effect(pair) and not item["effect"]:
        item.update(effect=True, requires=requires, evidence="jsonToData: grouped field variation")


def _trace(source: str, control: Control) -> set[str]:
    """Record missing control keys without trusting trace output as evidence of encoding."""
    discovered: set[str] = set()

    def trace(key: object) -> None:
        if isinstance(key, str) and _safe_key(key) and key in source:
            discovered.add(key)

    _encode(source, control, trace)
    return discovered


def _discover(source: str, keys: list[str]) -> tuple[list[str], dict[str, Control]]:
    empty = _trace(source, {})
    requested = {key for key in keys if _safe_key(key)}
    fields = sorted(requested) + sorted(empty - requested)
    groups: dict[str, Control] = {}
    # Probe one level of conditional reads. Verify every inferred dependency by omission.
    for key in fields[:_LIMIT]:
        companions = _trace(source, {key: 1}) - empty - {key}
        if 1 <= len(companions) <= 3:
            names = sorted({key, *companions})
            group = {name: _DIY.get(name, 1) for name in names}
            for name in names:
                groups.setdefault(name, group)
    return fields + sorted(groups.keys() - set(fields)), groups


def _experiment(source: str, keys: list[str]) -> dict[str, Any]:
    fields, groups = _discover(source, keys)

    @functools.lru_cache(maxsize=32)
    def repeat(payload: str) -> Sample:
        control = json.loads(payload)
        first = _encode(source, control)
        return first if first == _encode(source, control) else "unstable"

    def encode(control: Control | None) -> Sample:
        return repeat(json.dumps(control, sort_keys=True))

    query, base = encode(None), encode({})
    findings = []
    for key in fields[:_LIMIT]:
        item = _finding(encode, key, _values(source, key), base)
        if key in groups:
            _group(encode, item, groups[key], base)
        findings.append(item)
    return {
        "query": _describe(query),
        "baseline": _describe(base),
        "findings": findings,
        "truncated": len(fields) > _LIMIT,
    }


def _main() -> None:
    import resource

    for name, limit in (
        (resource.RLIMIT_AS, 192 << 20),
        (resource.RLIMIT_CPU, 8),
        (resource.RLIMIT_FSIZE, 2 << 20),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_NPROC, 0),
        (resource.RLIMIT_CORE, 0),
    ):
        resource.setrlimit(name, (limit, limit))
    sys.path.insert(0, "/engine")
    request = json.load(sys.stdin)
    json.dump(_experiment(request["source"], request["keys"]), sys.stdout)


if __name__ == "__main__":
    _main()
