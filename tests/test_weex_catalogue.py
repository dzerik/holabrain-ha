"""Public CLI and viewer contract for the optional offline Weex toolchain."""

import json
from pathlib import Path

import pytest
from scripts.plugin_fsm.__main__ import main

TOOLS = Path(__file__).parents[1] / "scripts/plugin_fsm/weex/node_modules"


@pytest.mark.skipif(not (TOOLS / "@wakaru/cli").exists(), reason="optional npm tools")
def test_weex_screens(tmp_path: Path) -> None:
    """Only JS inside the selected Weex project participates in the catalogue."""
    folder = tmp_path / "plugin" / "T0x01"
    folder.mkdir(parents=True)
    (folder / "weex.js").write_text("const app = {};")
    screen = folder / "pages" / "timer.js"
    screen.parent.mkdir()
    screen.write_text("this.luaQuery({params:{level:2}})")
    (folder / "broken.js").write_text("app.luaControl({params:")
    (folder / "other.js").symlink_to(screen)
    (tmp_path / "unrelated.js").write_text("a.luaControl({params:{test:1}})")
    out = tmp_path / "report"
    assert main([str(folder.parent), "--weex-commands", "--out", str(out)]) == 0
    graph = json.loads((out / "graph.json").read_text())
    assert graph["transitions"] == []
    data = graph["weex"]
    assert len(data["files"]) == 3
    assert {f["file"] for f in data["files"] if f["format"] == "parse-error"} == {"broken.js"}
    assert data["commands"][0]["sites"][0]["file"] == "pages/timer.js"
    assert data["commands"][0]["fields"][0]["value"] == 2
    assert str(tmp_path) not in json.dumps(data)
    assert "1 call sites" in (out / "report.md").read_text()


def test_command_only_viewer(tmp_path: Path) -> None:
    """A screen without graph axes still shows the command catalogue safely."""
    from scripts.plugin_fsm.viewer import main as view

    data = {"files": [], "commands": [{"action": "</script><script>unexpected()"}]}
    graph = {"states": {}, "transitions": [], "sources": {}, "rules": [], "weex": data}
    (tmp_path / "graph.json").write_text(json.dumps(graph))
    out = tmp_path / "index.html"
    assert view([str(tmp_path), "--out", str(out)]) == 0
    html = out.read_text()
    assert "Команды Weex" in html
    assert "/*WEEX*/" not in html
    assert "</script><script>unexpected()" not in html
