"""Build a self-contained HTML index using a local Mermaid CLI."""

import argparse
import base64
import json
import subprocess
import tempfile
from itertools import batched
from pathlib import Path

from .__main__ import _chart, views

_STYLE = {
    "theme": "base",
    "themeCSS": ".edgeLabel rect.background {opacity:1!important;fill:#f5f8f6!important;}",
    "themeVariables": {
        "fontFamily": "Arial",
        "fontSize": "15px",
        "lineColor": "#587471",
        "edgeLabelBackground": "#f5f8f6",
    },
    "flowchart": {"htmlLabels": False, "nodeSpacing": 19, "rankSpacing": 50, "padding": 12},
}


def _render(charts: list[str], config: Path | None) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        style = folder / "style.json"
        style.write_text(json.dumps(_STYLE))
        source = folder / "charts.md"
        source.write_text("\n\n".join(f"```mermaid\n{s}```" for s in charts))
        cmd = ["mmdc", "-q", "-b", "transparent", "-w", "1800", "-c", str(style)]
        if config:
            cmd.extend(["-p", str(config)])
        subprocess.run(
            [*cmd, "-i", str(source), "-o", str(folder / "output.md")],
            check=True,
            timeout=180,
        )
        return [
            base64.b64encode((folder / f"output-{i}.svg").read_bytes()).decode()
            for i in range(1, len(charts) + 1)
        ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "reports", type=Path, nargs="+", help="Folders created by scripts.plugin_fsm"
    )
    parser.add_argument("--out", type=Path, required=True, help="New HTML file")
    parser.add_argument("--puppeteer", type=Path, help="Local Mermaid CLI browser config")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("Choose a new output file")
    reports = []
    pending = []
    for path in args.reports:
        graph = json.loads((path / "graph.json").read_text(encoding="utf-8"))
        groups = []
        for (source, axis), keys in views(graph):
            group = {"source": source, "axis": axis, "keys": keys}
            groups.append(group)
            pending.append((group, _chart(graph, keys)))
        reports.append({"name": path.name, "graph": graph, "groups": groups})
    diagrams = []
    for batch in batched(pending, 12):
        images = _render([chart for _, chart in batch], args.puppeteer)
        for (group, _), image in zip(batch, images, strict=True):
            # Only renderer output goes into inert image templates. The graph selects
            # a node by index and never supplies markup or a URL to the browser.
            base64.b64decode(image, validate=True)
            group["diagram"] = len(diagrams)
            diagrams.append(f'<img src="data:image/svg+xml;base64,{image}" alt="Граф состояний">')
    template = Path(__file__).with_name("viewer.html").read_text(encoding="utf-8")
    simulator = Path(__file__).with_name("simulator.mjs").read_text(encoding="utf-8")
    template = template.replace("<!--DIAGRAMS-->", "".join(diagrams))
    template = template.replace("/*SIMULATOR*/", simulator)
    commands = Path(__file__).with_name("commands.mjs").read_text(encoding="utf-8")
    template = template.replace("/*WEEX*/", commands)
    payload = json.dumps(reports, separators=(",", ":")).replace("<", r"\u003c")
    with args.out.open("x", encoding="utf-8") as handle:
        handle.write(template.replace("/*REPORTS*/", payload))
    print(f"{len(reports)} packages, {len(pending)} diagrams, {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
