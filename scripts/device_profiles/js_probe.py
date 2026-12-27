"""Probe selected JS handlers offline. Never run JS outside the Linux sandbox."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_BABEL = _HERE.parent / "plugin_fsm/weex/node_modules/@babel/parser/lib/index.js"
_MAX_INPUT = 16 * 1024 * 1024
_MAX_OUTPUT = 1024 * 1024
_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
# Debian externalizes some Node builtins. Do not mount the whole /usr/share/nodejs.
_BUILTINS = (
    "cjs-module-lexer/lexer.js",
    "cjs-module-lexer/dist/lexer.js",
    "undici/undici-fetch.js",
    "acorn/dist/acorn.js",
    "acorn-walk/dist/walk.js",
    "minimatch/dist/cjs/index.bundle.js",
)


class ProbeError(RuntimeError):
    """The probe could not be run or the isolated result is invalid."""


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise ProbeError(f"Required executable unavailable: {name}")
    return str(Path(path).resolve())


def _sandbox() -> list[str]:
    if not sys.platform.startswith("linux"):
        raise ProbeError("Linux with bubblewrap is required")
    bwrap = _tool("bwrap")
    node = _tool("node")
    if not _BABEL.is_file():
        raise ProbeError("Run npm ci in scripts/plugin_fsm/weex first")
    # ldd is only used on the installed Node executable, never on a supplied file.
    deps = subprocess.run(
        [_tool("ldd"), node],
        capture_output=True,
        env=_ENV,
        text=True,
        timeout=5,
        check=True,
    )
    libs = re.findall(r"(/\S+) \(0x[\da-fA-F]+\)", deps.stdout)
    mounts = {
        "/node": node,
        "/probe.mjs": str(_HERE / "js_runner.mjs"),
        "/babel.cjs": str(_BABEL),
        **{lib: lib for lib in libs},
    }
    for builtin in _BUILTINS:
        path = Path("/usr/share/nodejs") / builtin
        if path.is_file():
            mounts[str(path)] = str(path)
    args = [
        _tool("prlimit"),
        "--as=1610612736",
        "--cpu=18",
        "--core=0",
        "--nofile=64",
        f"--fsize={_MAX_OUTPUT}",
        "--",
        bwrap,
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--cap-drop",
        "ALL",
    ]
    for dest, source in mounts.items():
        args.extend(("--ro-bind", source, dest))
    return [
        *args,
        "--remount-ro",
        "/",
        "--",
        "/node",
        "--jitless",
        "--no-expose-wasm",
        "--max-old-space-size=512",
        "--permission",
        "--allow-fs-read=/probe.mjs",
        "--allow-fs-read=/babel.cjs",
        "--unhandled-rejections=none",
        "/probe.mjs",
    ]


def _field(key: str) -> bool:
    return (
        isinstance(key, str)
        and bool(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,63}", key))
        and not re.search(
            r"password|secret|token|serial|credential|account|userId|deviceId|applianceId|"
            r"thingCode|phone|email|address|deviceSn|^sn\d*|^mac$|^uuid$|^constructor$|"
            r"^prototype$|\d{7}",
            key,
            re.I,
        )
    )


def _count(value: int) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_INPUT:
        raise ProbeError("Invalid probe result")
    return value


def _report(data: dict, digest: str) -> dict[str, Any]:
    """Accept only a fixed schema. Never forward JS logs, exceptions or field values."""
    fmt = data["format"]
    if fmt not in ("metro", "webpack", "script"):
        raise ProbeError("Invalid bundle format")
    findings = []
    for module, offset, reads, writes in data["handlers"]:
        origin = fmt if module is None else f"{fmt} module {_count(module)}"
        evidence = f"{origin} @byte {_count(offset)} (synthetic)"
        for access, entries in (("read", dict.fromkeys(reads, ())), ("write", writes)):
            for key, requires in entries.items():
                if _field(key) and all(_field(name) for name in requires):
                    findings.append(
                        {
                            "key": key,
                            "access": access,
                            "effect": True,
                            "requires": sorted(set(requires)),
                            "evidence": evidence,
                        }
                    )
    return {
        "engine": "javascript",
        "sha256": digest,
        "format": fmt,
        "partial": True,
        "candidates": _count(data["candidates"]),
        "selected": len(data["handlers"]),
        "runs": _count(data["runs"]),
        "failed_runs": _count(data["failed"]),
        "findings": findings,
    }


def probe(
    source: Path, *, module: int | None = None, offset: int | None = None, limit: int = 64
) -> dict[str, Any]:
    """Inspect one bundle snapshot. Optional offset is a UTF-8 byte position."""
    if not 1 <= limit <= 256:
        raise ProbeError("limit must be in 1..256")
    for value in (module, offset):
        if value is not None:
            _count(value)
    with source.open("rb") as stream:
        blob = stream.read(_MAX_INPUT + 1)
    if not blob or len(blob) > _MAX_INPUT:
        raise ProbeError("Bundle must be nonempty and at most 16 MiB")
    options = json.dumps({"module": module, "offset": offset, "limit": limit})
    try:
        # A regular file allows RLIMIT_FSIZE to bound even a compromised worker's output.
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                [*_sandbox(), options],
                input=blob,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env=_ENV,
                timeout=25,
                check=True,
            )
            output.seek(0)
            return _report(json.load(output), hashlib.sha256(blob).hexdigest())
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeError(
            "Isolated probe failed. Check user namespaces, bubblewrap, Node 22 and input syntax"
        ) from exc
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ProbeError("Invalid isolated probe result") from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--module", type=int)
    parser.add_argument("--offset", type=int, help="Handler start, in UTF-8 bytes")
    parser.add_argument("--limit", type=int, default=64)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        report = probe(args.source, module=args.module, offset=args.offset, limit=args.limit)
        result = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        if args.out:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(result)
        else:
            sys.stdout.write(result)
    except (ProbeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
