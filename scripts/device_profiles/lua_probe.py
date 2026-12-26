"""Probe a local jsonToData codec in Bubblewrap. No Lua is loaded by the caller."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_BWRAP = Path("/usr/bin/bwrap")
_MAX_CODEC = 1024 * 1024
_MAX_REPORT = 2 * 1024 * 1024


class ProbeError(Exception):
    """The experiment could not be completed safely."""


def _command(engine_dir: Path) -> list[str]:
    # Bind only the trusted interpreter, stdlib, native extension and their system libraries.
    if sys.platform != "linux" or not _BWRAP.is_file():
        raise ProbeError("Linux and /usr/bin/bwrap are required")
    python = Path("/usr/bin/python3").resolve()
    if not re.fullmatch(r"python3\.\d+", python.name):
        raise ProbeError("Expected a versioned system Python in /usr/bin")
    machine = platform.machine()
    loaders = {
        "x86_64": "/lib64/ld-linux-x86-64.so.2",
        "aarch64": "/lib/ld-linux-aarch64.so.1",
    }
    if machine not in loaders:
        raise ProbeError("Unsupported system library layout")
    abi = python.name.removeprefix("python").replace(".", "")
    arch = f"{machine}-linux-gnu"
    engine = engine_dir / "lupa" / f"lua51.cpython-{abi}-{arch}.so"
    if not engine.is_file():
        raise ProbeError(f"Install Lupa for {python.name} into --engine-dir")
    command = [
        str(_BWRAP),
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--ro-bind",
        str(engine.resolve()),
        "/engine/lua51.so",
        "--ro-bind",
        str(Path(__file__).with_name("lua_worker.py").resolve()),
        "/lua_worker.py",
    ]
    paths = [python, Path("/usr/lib") / python.name, Path(loaders[machine])]
    for lib in ("libc.so.6", "libm.so.6", "libz.so.1", "libexpat.so.1", "libpthread.so.0"):
        paths.append(Path("/lib") / arch / lib)
    for path in paths:
        command.extend(["--ro-bind", str(path.resolve(strict=True)), str(path)])
    return [*command, "--remount-ro", "/", "--", str(python), "-I", "-S", "-B", "/lua_worker.py"]


def probe(codec: Path, engine_dir: Path, keys: tuple[str, ...] = ()) -> dict[str, Any]:
    """Run a bounded experiment on one source file and return a frame-free report."""
    if not codec.is_file() or codec.suffix.lower() != ".lua":
        raise ProbeError("Expected a local .lua source file")
    with codec.open("rb") as stream:
        source = stream.read(_MAX_CODEC + 1)
    if not source or len(source) > _MAX_CODEC or b"\x1b" in source or b"\x00" in source:
        raise ProbeError("Expected Lua text up to 1 MiB, bytecode is forbidden")
    if len(keys) > 32 or any(not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,47}", k) for k in keys):
        raise ProbeError("Expected at most 32 field names")
    request = json.dumps({"source": source.decode("utf-8-sig"), "keys": keys}).encode()
    with tempfile.TemporaryFile() as output:
        try:
            run = subprocess.run(
                _command(engine_dir),
                input=request,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env={},
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProbeError("Sandbox timed out") from exc
        if run.returncode:
            raise ProbeError(f"Sandbox failed (exit {run.returncode}), check namespaces and Lupa")
        output.seek(0)
        data = output.read(_MAX_REPORT + 1)
    if len(data) > _MAX_REPORT:
        raise ProbeError("Report exceeded the size limit")
    report = json.loads(data)
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        raise ProbeError("Invalid sandbox result")
    return {**report, "engine": "lua", "sha256": hashlib.sha256(source).hexdigest()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codec", type=Path)
    parser.add_argument("--engine-dir", type=Path, required=True, help="Trusted Lupa install root")
    parser.add_argument("--key", action="append", default=[], help="Additional synthetic field")
    parser.add_argument("--output", type=Path, help="Write JSON to a new file instead of stdout")
    args = parser.parse_args()
    try:
        result = probe(args.codec, args.engine_dir, tuple(args.key))
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(text)
        else:
            sys.stdout.write(text)
    except (OSError, ValueError, ProbeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
