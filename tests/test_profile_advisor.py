"""A profile suggestion must never become evidence or an action."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest
import respx
from scripts.device_profiles import advisor
from scripts.device_profiles.model import Profile


@pytest.fixture
def profile() -> dict:
    p = Profile({"type": "0xAA", "model": "DEMO1234", "subtype": "private"})
    mode = p.note("mode", "graph", "private AST path")
    p.note("mode", "http", "private journal", level="observed")
    mode["type"] = "integer"
    mode["conflicts"] = ["private conflict"]
    mode["inference"] = {
        "definition": {"ambiguous": ["options"], "options": {"1": "private label"}},
        "status": {"type": "integer", "values": [235781]},
    }
    p.note("mode", "lua_probe", "private Lua code", codec=True, level="reproduced")
    p.note("private_temp", "js", "private file")
    p.data.update(
        interface=[
            {"kind": "field", "key": "mode", "labels": {"ru": label}}
            for label in ["Режим", "Программа private"]
        ],
        links=[
            {"left": "mode", "right": "lua.mode", "confidence": "ambiguous"},
            {"left": "mode", "right": "cloud.mode", "confidence": "conflict"},
        ],
        learning={"fields": {"mode": {"http": 3, "changes": 0, "distinct": 1}}},
        formulas=[{"name": "private", "inputs": ["private_temp", "mode"]}],
        warnings=["private note"],
    )
    return p.data


def _signals(profile: dict) -> dict:
    return json.loads(advisor.export_request(profile)["messages"][1]["content"])


def _answer(profile: dict) -> dict:
    return {
        "request_id": _signals(profile)["request_id"],
        "hypotheses": [{"kind": "field", "fields": ["f2"], "text": "Возможно, режим цикла."}],
    }


def test_offline_rules_preserve_profile_and_point_to_evidence(profile: dict) -> None:
    original = deepcopy(profile)
    with respx.mock(assert_all_mocked=True):
        result = advisor.advise(profile)
    assert profile == original
    assert result == advisor.advise(profile)
    assert result["mode"] == "offline"
    rows = result["hypotheses"]
    assert {r["kind"] for r in rows} == {"field", "relation", "experiment"}
    assert all(r["origin"] == "rules" and r["text"] and r["fields"] and r["sources"] for r in rows)
    assert any(r["fields"] == ["mode", "lua.mode"] and "/links/0" in r["sources"] for r in rows)
    assert any(r["fields"] == ["mode", "cloud.mode"] and "/links/1" in r["sources"] for r in rows)
    assert any("/formulas/0" in r["sources"] for r in rows)
    assert any("/properties/mode/conflicts" in r["sources"] for r in rows)
    assert any("/interface/1" in r["sources"] for r in rows)
    assert any("/learning/fields/mode" in r["sources"] for r in rows)


def test_export_has_only_safe_aggregates(profile: dict) -> None:
    profile["properties"]["mode"]["sources"][0]["kind"] = "private_kind"
    profile["properties"]["mode"]["inference"]["status"]["type"] = "private_type"
    profile["commands"] = [{"fields": ["mode"], "action": "private_action"}]
    profile["learning"]["fields"]["mode"]["http"] = 235781
    request = advisor.export_request(profile)
    for private in ("DEMO1234", "private", "235781", "lua.mode", "Режим"):
        assert private not in json.dumps(request, ensure_ascii=False)
    signals = _signals(profile)
    assert signals["fields"]["f1"]["sources"] == ["lua_probe"]
    assert signals["fields"]["f2"]["conflicts"]
    assert signals["fields"]["f2"]["ambiguous_labels"]
    assert signals["fields"]["f2"]["observations"]["distinct"] == 1
    assert "temperature" in signals["fields"]["f3"]["tags"]
    assert {r["kind"] for r in signals["relations"]} >= {"ambiguous", "conflict", "formula"}


def test_distinguish_measured_and_phase_temperature_signals():
    assert set(advisor._tags("rinseTemp")) == {"rinse", "temperature"}
    assert set(advisor._tags("realTemp")) == {"measured", "temperature"}
    assert set(advisor._tags("washTemp")) == {"wash", "temperature"}


def test_import_is_separate_and_sources_are_local(profile: dict) -> None:
    original = deepcopy(profile)
    report = advisor.advise(profile, response=_answer(profile))
    assert report["mode"] == "import"
    item = report["hypotheses"][-1]
    assert item["fields"] == ["mode"]
    assert "/properties/mode/sources" in item["sources"]
    assert item["origin"] == "model"
    assert profile == original
    answer = _answer(profile)
    profile["links"].clear()
    with pytest.raises(ValueError):
        advisor.advise(profile, response=answer)


@pytest.mark.parametrize(
    "change",
    [
        {"fields": ["f99"]},
        {"kind": "command"},
        {"kind": "relation"},
        {"fields": []},
        {"fields": [{}]},
        {"write": True},
        {"origin": "rules"},
        {"text": "<script>alert(1)</script>"},
        {"text": "\x1b[33m"},
        {"text": "x" * 2000},
    ],
)
def test_invalid_hypotheses_rejected(profile: dict, change: dict) -> None:
    response = _answer(profile)
    response["hypotheses"][0].update(change)
    with pytest.raises(ValueError):
        advisor.advise(profile, response=response)


@pytest.mark.parametrize(
    ("endpoint", "remote"),
    [
        ("https://example.invalid/chat", False),
        ("http://example.invalid/chat", True),
        ("http://localhost.example.invalid/chat", False),
        ("https://127.0.0.1@example.invalid/chat", True),
        ("https://example.invalid/chat?key=private", True),
        ("file:///tmp/chat", True),
    ],
)
def test_transport_restrictions(profile: dict, endpoint: str, remote: bool) -> None:
    with respx.mock(assert_all_mocked=True), pytest.raises(ValueError):
        advisor.advise(profile, endpoint=endpoint, allow_remote=remote, model="demo")


@pytest.mark.parametrize(
    ("endpoint", "remote"),
    [("http://127.0.0.1:8080/v1/chat/completions", False), ("https://example.invalid/v1", True)],
)
def test_post_only_export_with_opt_in(
    profile: dict, endpoint: str, remote: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADVISOR_TEST_KEY", "synthetic")
    payload = {"choices": [{"message": {"content": json.dumps(_answer(profile))}}]}
    with respx.mock() as routes:
        post = routes.post(endpoint).respond(200, json=payload)
        report = advisor.advise(
            profile,
            endpoint=endpoint,
            model="demo",
            allow_remote=remote,
            key_env="ADVISOR_TEST_KEY",
        )
    assert report["mode"] == "model"
    assert report["hypotheses"][-1]["fields"] == ["mode"]
    request = post.calls.last.request
    assert json.loads(request.content) == {"model": "demo", **advisor.export_request(profile)}
    assert request.headers["Authorization"] == "Bearer synthetic"
    assert "synthetic" not in json.dumps(report)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(307, headers={"Location": "https://example.invalid/"}),
        httpx.Response(401, text="synthetic"),
        httpx.Response(200, json={"choices": [{"message": {"tool_calls": []}}]}),
        httpx.Response(200, text="synthetic" * 100000),
    ],
)
def test_model_failures_are_closed(profile: dict, response: httpx.Response) -> None:
    url = "http://127.0.0.1:8000/api"
    with respx.mock() as routes:
        routes.post(url).mock(return_value=response)
        with pytest.raises(ValueError) as error:
            advisor.advise(profile, endpoint=url, model="demo")
    assert "synthetic" not in str(error.value)


def test_cli_manual_exchange(profile: dict, tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile))
    exported = tmp_path / "prompt.json"
    answer = tmp_path / "answer.json"
    report = tmp_path / "report.json"
    assert advisor.main([str(path), "--export", str(exported)]) == 0
    assert json.loads(exported.read_text()) == advisor.export_request(profile)
    answer.write_text(json.dumps(_answer(profile)))
    assert advisor.main([str(path), "--import", str(answer), "-o", str(report)]) == 0
    assert json.loads(report.read_text())["mode"] == "import"
    with pytest.raises(SystemExit):
        advisor.main([str(path), "--out", str(path)])
    assert json.loads(path.read_text()) == profile


def test_status_and_command_with_same_name_do_not_share_domain() -> None:
    p = Profile({"type": "0xAA"})
    p.note("power", "status", "snapshot", level="observed")
    prop = p.note("power", "graph", "control", access="write")
    prop["inference"] = {"status": {"type": "boolean"}, "command": {"type": "integer"}}
    p.note("door", "graph", "condition")
    p.command("change", ["power"], "graph", "static", ["door"])
    rows = advisor.advise(p.data)["hypotheses"]
    assert any(r["kind"] == "field" and r["fields"] == ["power"] for r in rows)
    assert any(r["fields"] == ["power", "door"] and "/commands/0" in r["sources"] for r in rows)
    prop["inference"]["command"]["type"] = "boolean"
    assert not any(r["fields"] == ["power"] for r in advisor.advise(p.data)["hypotheses"])


def test_model_relation_links_to_its_static_evidence(profile: dict) -> None:
    answer = _answer(profile)
    answer["hypotheses"][0].update(kind="relation", fields=["f1", "f2"])
    row = advisor.advise(profile, response=answer)["hypotheses"][-1]
    assert "/links/0" in row["sources"]
    assert "/links/1" not in row["sources"]


def test_invalid_profile_and_missing_key_fail_locally(profile: dict) -> None:
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ValueError):
            advisor.advise({}, endpoint="http://localhost:9000", model="demo")
        with pytest.raises(ValueError):
            advisor.advise(
                profile, endpoint="http://localhost:9000", model="demo", key_env="ABSENT_TEST_KEY"
            )
        with pytest.raises(ValueError):
            advisor.advise(profile, endpoint="http://localhost:9000")
        with pytest.raises(ValueError):
            advisor.advise(profile, allow_remote=True)
        with pytest.raises(ValueError):
            advisor.export_request(dict(profile, properties={"bad": {}}))
