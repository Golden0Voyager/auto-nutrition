#!/usr/bin/env python3
"""Smoke-test a built wheel the way a user installs it.

Creates a throwaway virtualenv, installs the newest ``*.whl`` from ``dist/``
resolving dependencies from package metadata (no lockfile), then starts the
MCP server over stdio and performs ``initialize`` + ``tools/list`` with a
hard timeout. Exits non-zero on the first failure.

Usage:
    python3 scripts/smoke_wheel_install.py [--dist dist] [--timeout 30]
"""

from __future__ import annotations

import argparse
import json
import queue
import subprocess
import sys
import tempfile
import threading
import venv
from pathlib import Path
from typing import Any

SERVER_COMMAND = "auto-nutrition-mcp"
EXPECTED_TOOLS = {"record_nutrition", "get_daily_summary", "lookup_food_nutrition"}

PROTOCOL_VERSION = "2025-06-18"
INITIALIZE_REQUEST: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "wheel-smoke", "version": "0"},
    },
}
INITIALIZED_NOTIFICATION: dict[str, Any] = {"jsonrpc": "2.0", "method": "notifications/initialized"}
TOOLS_LIST_REQUEST: dict[str, Any] = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}


def _newest_wheel(dist: Path) -> Path:
    wheels = sorted(dist.glob("*.whl"), key=lambda p: p.stat().st_mtime)
    if not wheels:
        raise SystemExit(f"no wheel found in {dist}/")
    return wheels[-1]


def _bin_dir(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts" if sys.platform == "win32" else "bin")


def _start_line_reader(proc: subprocess.Popen[str]) -> queue.Queue[str]:
    """Read stdout lines on a daemon thread so callers can wait with a timeout."""
    lines: queue.Queue[str] = queue.Queue()

    def _pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)

    threading.Thread(target=_pump, daemon=True).start()
    return lines


def _read_json_line(lines: queue.Queue[str], timeout: float) -> dict[str, Any]:
    while True:
        line = lines.get(timeout=timeout).strip()
        if line:
            return json.loads(line)


def _send(proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def _handshake(server: Path, timeout: float) -> str:
    proc = subprocess.Popen(
        [str(server)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        lines = _start_line_reader(proc)
        _send(proc, INITIALIZE_REQUEST)
        init = _read_json_line(lines, timeout)
        server_info = (init.get("result") or {}).get("serverInfo")
        if not server_info:
            raise RuntimeError(f"initialize returned no serverInfo: {init}")

        _send(proc, INITIALIZED_NOTIFICATION)
        _send(proc, TOOLS_LIST_REQUEST)
        tools_response = _read_json_line(lines, timeout)
        names = {tool["name"] for tool in (tools_response.get("result") or {}).get("tools", [])}
        missing = EXPECTED_TOOLS - names
        if missing:
            raise RuntimeError(f"tools/list is missing {sorted(missing)} (got {sorted(names)})")
        return f"{server_info.get('name')} {server_info.get('version')} exposed {len(names)} tools"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Install a built wheel like a user and handshake the MCP server.")
    parser.add_argument("--dist", default="dist", help="directory containing the wheel (default: dist)")
    parser.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for each MCP reply")
    args = parser.parse_args()

    wheel = _newest_wheel(Path(args.dist))
    with tempfile.TemporaryDirectory(prefix="auto-nutrition-smoke-") as tmp:
        venv_dir = Path(tmp) / "venv"
        venv.EnvBuilder(with_pip=True).create(venv_dir)
        python = _bin_dir(venv_dir) / ("python.exe" if sys.platform == "win32" else "python")

        print(f"installing {wheel.name} into a clean venv (no lockfile) ...")
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", str(wheel)],
            check=True,
        )

        print("handshaking the MCP server over stdio ...")
        summary = _handshake(_bin_dir(venv_dir) / SERVER_COMMAND, args.timeout)
        print(f"OK: {wheel.name} -> {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
