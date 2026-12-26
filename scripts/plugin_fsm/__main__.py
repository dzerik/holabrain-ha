"""Export one local plugin family as a partial state machine and Mermaid views."""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from . import analyze


def _safe(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_ .,:/()?!=+\-\[\]]", lambda m: f"#{ord(m[0])};", text)


def _location(site: dict) -> str:
    module = f" M{site['module']}" if site["module"] is not None else ""
    return f"{site['source']}:{site['line']}:{site['column']}{module}"


def _action(t: dict) -> str:
    fields = [f"{k}={v}" for k, v in t["command"].items() if v != "?"]
    if len(fields) != len(t["command"]):
        fields.append("…")
    guard = t["guard"].removesuffix("!loading").removesuffix(" && ")
    return " ".join([t["event"], *fields, guard]).strip()


def _chart(graph: dict, keys: list[str]) -> str:
    dense = sum(t["source"] in keys for t in graph["transitions"]) >= 7
    lines = [
        "flowchart TB" if dense else "flowchart LR",
        "  classDef state fill:#0d534d,stroke:#0d534d,color:#ffffff,font-weight:600",
        "  classDef rule fill:#f4f7f6,stroke:#b3c5bf,color:#243f40",
        "  classDef gap fill:#fff3d4,stroke:#c58d37,color:#7f4b00",
    ]
    index = {k: f"s{i}" for i, k in enumerate(keys)}
    for k in keys:
        state = graph["states"][k]
        label = state["name"]
        if "code" in state:
            label = f"{state['code']} · {label}"
        if state.get("label") and state["label"].lower() != state["name"].lower():
            label += " / " + state["label"]
        lines.append(f'  {index[k]}("{_safe(label)}")')
    for count, rule in enumerate(graph["rules"], 1):
        if rule["target"] in index:
            text = _safe(rule["guard"])
            lines.append(f'  r{count}["{count}. {text}"]:::rule -.-> {index[rule["target"]]}')
    for i, t in enumerate(graph["transitions"]):
        start = index.get(t["source"])
        if start is None:
            if t["source"] is not None or t["target"] not in index:
                continue
            start = f"start{i}"
            lines.append(f'  {start}["?"]:::gap')
        target = index.get(t["target"])
        if not target:
            target = f"unknown{i}"
            lines.append(f'  {target}["?"]:::gap')
        label = _action(t)
        if dense:
            label = label.removeprefix("onPress ").replace("onConfirm ", "confirm · ")
        lines.append(f'  {start} -->|"{_safe(label)}"| {target}')
    if not keys:
        lines.append('  unknown["No recognized states"]')
    if keys:
        lines.append("  class " + ",".join(index.values()) + " state")
    return "\n".join(lines) + "\n"


def views(graph: dict) -> list:
    groups = defaultdict(list)
    for k, state in graph["states"].items():
        groups[(state["at"]["source"], state["axis"])].append(k)
    # Lead with the axis that has the most evidence of actual event handling.
    starts = [t["source"] for t in graph["transitions"]]
    return sorted(groups.items(), key=lambda item: -sum(s in item[1] for s in starts))


def export(graph: dict, out: Path) -> None:
    groups = views(graph)
    out.mkdir(parents=True, exist_ok=False)
    (out / "graph.json").write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Partial state machine",
        "",
        "Solid edges show local writes or requests. A question mark means the next state is "
        "unresolved. Dotted arrows show conditions. Sources stay separate.",
        "",
        "Priority rules are evaluated in source order. Overrides are nested writes. "
        "An assignment in a UI handler gives no guarantee of a hardware transition.",
        "",
    ]
    for key, src in graph["sources"].items():
        name = re.sub(r"[^a-zA-Z0-9._-]", "_", src["file"])
        lines.append(f"- {key} · {name} · SHA-256 `{src['sha256']}`")
    if "weex" in graph:
        screens = graph["weex"]
        calls = sum(len(c["sites"]) for c in screens["commands"])
        errors = sum(f["format"] == "parse-error" for f in screens["files"])
        lines.extend([
            "", "## Weex bridge", "",
            f"JS files: {len(screens['files'])}. Parse errors: {errors}. "
            f"Found {calls} call sites in {len(screens['commands'])} groups.",
            "See graph.json for candidate parameters, conditions and original byte locations. "
            "These are not confirmed transitions.",
        ])
    if not groups:
        lines.append("\nNo recognized state rules or declarations in these sources.")
        (out / "graph.mmd").write_text(_chart(graph, []), encoding="utf-8")
    for number, ((src, axis), keys) in enumerate(groups, 1):
        name = "graph.mmd" if number == 1 else f"graph-{number:02d}.mmd"
        chart = _chart(graph, keys)
        (out / name).write_text(chart, encoding="utf-8")
        lines.extend(["", f"## {src} · {axis}", "", "```mermaid", chart.rstrip(), "```", ""])
        for k in keys:
            node = graph["states"][k]
            lines.append(f"- {node['name']} · {_location(node['at'])}")
        for i, rule in enumerate(graph["rules"], 1):
            if rule["target"] in keys:
                lines.append(f"- #{i} {rule['kind']} · {_location(rule['at'])}")
        for t in graph["transitions"]:
            if t["source"] in keys or (t["source"] is None and t["target"] in keys):
                writes = ", ".join(
                    f"{graph['states'][w['state']]['name']} ({_location(w['at'])})"
                    for w in t["writes"]
                )
                lines.append(f"- {t['kind']} · {_location(t['at'])} · {writes or '—'}")
                for step in t.get("path", []):
                    lines.append(f"  - {step['kind']} · {_location(step['at'])}")
                if t["guard"]:
                    lines.append(f"  - Guard `{t['guard']}`")
                for c in t.get("checks", []):
                    check = f"{c['field']} {c['op']} {c['value']}"
                    status = "bypass" if c["bypass"] else "check"
                    lines.append(f"  - {status} `{check}` · {_location(c['at'])}")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path, help="Plugin folder, JS or Lua file")
    parser.add_argument("--out", type=Path, required=True, help="New report directory")
    parser.add_argument(
        "--weex-commands", action="store_true", help="Trace JS screens with local Wakaru and Babel"
    )
    args = parser.parse_args(argv)
    try:
        graph = analyze(args.sources, weex_commands=args.weex_commands)
        export(graph, args.out)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    for section in ("sources", "states", "rules", "transitions"):
        print(f"{section}={len(graph[section])}", end=" ")
    print(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
