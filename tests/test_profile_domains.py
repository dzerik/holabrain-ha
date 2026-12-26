"""Static observations are partial and never authority to send commands."""

from scripts.device_profiles.domains import infer_domains
from scripts.device_profiles.model import Profile, device_id
from scripts.device_profiles.project import project
from scripts.device_profiles.semantics import resolve

AT = {"source": "js1", "line": 2, "column": 3}


def test_distinct_status_and_command_with_guards():
    p = Profile(device_id("0xF9", "TEST0001"))
    p.note("power", "js", "1")
    p.note("power", "js", "1", access="write")
    p.note("other", "js", "1", access="write")
    resolve(p, [])
    graph = p.data["behavior"]
    graph["rules"] = [
        {
            "kind": "priority",
            "at": AT,
            "predicate": [
                "||",
                ["==", ["constant", 0], ["num", ["field", "power"]]],
                ["in", ["field", "power"], ["1", "2"]],
            ],
        }
    ]
    graph["transitions"] = [{"at": AT, "command": {"power": "3", "other": "?"}}]
    before = project(p.data)
    infer_domains(p.data, [])
    power = p.data["properties"]["power"]
    assert power["type"] == "integer"
    assert set(power["inference"]["status"]["values"]) == {0, "1", "2"}
    assert power["inference"]["command"]["values"] == ["3"]
    assert p.data["properties"]["other"]["type"] == "unknown"
    assert before == project(p.data)


def test_lua_enum_mapping_is_directional():
    p = Profile(device_id("0xF9"))
    p.note("door", "lua", "1", codec=True)
    p.note("door", "lua", "1", codec=True, access="write")
    resolve(p, [])
    graph = p.data["behavior"]
    for i, name in enumerate(("open", "shut")):
        graph["states"][name] = {"axis": "streams.door", "name": name}
        graph["states"][str(i)] = {"axis": "door", "name": str(i)}
        for kind, guard, target in [
            ("mapping", f"door == {i}", name),
            ("binding", f"luaTable.door == {name}", str(1 - i)),
        ]:
            graph["rules"].append(
                {"at": {**AT, "source": "lua1"}, "kind": kind, "guard": guard, "target": target}
            )
    infer_domains(p.data, [])
    door = p.data["properties"]["lua.door"]
    assert door["type"] == "enum"
    assert door["inference"]["command"]["codes"]["open"] == ["1"]
    assert door["inference"]["status"]["codes"]["open"] == ["0"]


def test_partial_declared_domain_and_prior_observations():
    p = Profile(device_id("0xF9", "TEST0001"))
    for key in ("test", "bad", "live"):
        p.note(key, "js", "1")
    resolve(p, [{"live": "power"}])
    before = project(p.data)
    definition = {"channel": "definition", "unit": "°C", "range": {"min": 10, "max": 20}, "at": AT}
    hints = [dict(definition, key=k) for k in ("test", "bad", "live")]
    infer_domains(p.data, [*hints, dict(definition, key="bad", unit="W")])
    props = p.data["properties"]
    assert props["test"]["unit"] == "°C" and props["test"]["type"] == "number"
    assert "step" not in props["test"]["range"]
    assert props["bad"]["type"] == "unknown" and props["bad"]["unit"] is None
    assert props["live"]["type"] == "string"
    assert project(p.data) == before
