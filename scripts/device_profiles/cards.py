"""Produce scoped Lovelace configs and offline examples using the installed UI sources."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from .model import write_json

_WWW = Path(__file__).resolve().parents[2] / "custom_components" / "holabrain" / "www"


def _module(path: str) -> str:
    """Embed fixed local dependencies for file:// without fetching any external assets."""
    source = (_WWW / path).read_bytes().split(b"//# sourceMappingURL=")[0]
    return "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")


def export_card(directory: Path, stem: str, report: dict, entities: dict) -> None:
    """Keep simulated values and presentation hints out of the installation file."""
    directory.mkdir(exist_ok=True)
    profile = {
        "schema": 1,
        "device": report["device"],
        "fields": {key: spec["platform"] for key, spec in entities.items()},
    }
    config = {"type": "custom:holabrain-card", "profile": profile}
    report["card"] = stem + ".json"
    report["preview"] = stem + ".html"
    write_json(directory / report["card"], config)

    # No instructions, guard values, IDs, captured responses or vendor code in the example.
    sample = {
        "config": config,
        "fields": {
            k: {a: v for a, v in spec.items() if a in {"name", "unit", "range", "options"}}
            for k, spec in entities.items()
        },
        "programs": [
            item["titles"][0] if len(item["titles"]) == 1 else item["cloud"][0]
            for item in report["programs"].get("mode", {}).values()
            if len(item["cloud"]) == 1
        ],
    }
    view = (_WWW / "components/holabrain-profile-view.js").read_text(encoding="utf-8")
    view = view.replace("../vendor/lit.js", _module("vendor/lit.js"))
    for module in ("profile-layout.js", "dishwasher-cycle.js"):
        view = view.replace("./" + module, _module("components/" + module))
    template = Path(__file__).with_name("card-preview.html").read_text(encoding="utf-8")
    data = json.dumps(sample, ensure_ascii=False, sort_keys=True, allow_nan=False).replace(
        "<", "\\u003c"
    )
    html = template.replace("@@VIEW@@", view).replace("@@SAMPLE@@", data)
    (directory / report["preview"]).write_text(html, encoding="utf-8")
