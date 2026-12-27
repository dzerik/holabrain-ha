"""Build a partial state machine from local plugin sources only."""

import hashlib
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_lua
from tree_sitter import Language, Parser

from .model import Machine


def analyze(paths: list[Path], *, weex_commands: bool = False) -> dict:
    """Keep distinct source namespaces even when two plugins use the same labels."""
    from .javascript import inspect_js
    from .lua import inspect_lua
    from .paths import expand_handlers

    if not paths:
        raise ValueError("Supply at least one source")
    machine = Machine()
    screens = None
    for path in paths:
        if path.is_dir():
            bundles = [path / "index.android.bundle", *path.glob("T*/weex.js")]
            files = [p for p in bundles if p.is_file()]
            if len(files) != 1:
                raise ValueError("Expected one plugin in the folder")
            path = files[0]
        if path.suffix not in {".js", ".bundle", ".lua"}:
            raise ValueError("Expected a JavaScript bundle, weex.js or Lua source")
        lua = path.suffix == ".lua"
        dialect = "lua" if lua else "weex" if path.name == "weex.js" else "js"
        if weex_commands and dialect == "weex":
            if screens is not None:
                raise ValueError("Analyze one Weex package at a time")
            screens = path.parent
        data = path.read_bytes()
        data.decode("utf-8")
        grammar = tree_sitter_lua if lua else tree_sitter_javascript
        root = Parser(Language(grammar.language())).parse(data).root_node
        if not data.strip() or root.has_error:
            raise ValueError(f"{path.name}: incomplete syntax tree")
        machine.namespace = f"{dialect}{len(machine.sources) + 1}"
        machine.module = None
        machine.sources[machine.namespace] = {
            "file": path.name,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        if lua:
            inspect_lua(machine, root)
        else:
            inspect_js(machine, root)
            expand_handlers(machine, root)
    graph = {
        "schema": 1,
        "partial": True,
        "sources": machine.sources,
        "states": machine.states,
        "rules": machine.rules,
        "transitions": machine.transitions,
    }
    if weex_commands:
        if screens is None:
            raise ValueError("--weex-commands requires a Weex package or weex.js")
        from .screens import catalogue

        graph["weex"] = catalogue(screens)
    return graph
