"""Optional Weex catalogue. Keep paths and raw code out of the report."""

import json
import subprocess
from pathlib import Path


def catalogue(root: Path) -> dict:
    """Scan only local JS screens under the selected Weex project."""
    worker = Path(__file__).with_name("weex") / "index.mjs"
    if not (worker.parent / "node_modules/@wakaru/cli/bin/wakaru").is_file():
        raise ValueError("Run npm ci --ignore-scripts --prefix scripts/plugin_fsm/weex first")
    files = []
    for path in sorted(root.rglob("*.js")):
        relative = path.relative_to(root)
        if path.is_symlink() or not path.is_file() or "credentials" in path.name.lower():
            continue
        if any(p.startswith(".") or p in {"node_modules", "secrets"} for p in relative.parts):
            continue
        files.append({"file": relative.as_posix(), "path": str(path.resolve())})
    try:
        result = subprocess.run(
            ["node", str(worker)],
            input=json.dumps(files),
            text=True,
            check=True,
            capture_output=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Weex analysis timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("Weex analysis failed. Check Node and the local npm install") from exc
    return json.loads(result.stdout)
