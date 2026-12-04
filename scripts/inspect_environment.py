#!/usr/bin/env python3
"""Collect a local development baseline without reading credentials or account data.

Uses only the Python standard library. Version checks and the optional Ollama
probe never install tools or models. The probe connects to numeric loopback.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import urllib.request


VERSION_COMMANDS = {
    "python": ["python", "--version"],
    "python3.11": ["python3.11", "--version"],
    "uv": ["uv", "--version"],
    "node": ["node", "--version"],
    "npm": ["npm", "--version"],
    "pnpm": ["pnpm", "--version"],
    "git": ["git", "--version"],
    "rustc": ["rustc", "--version"],
    "cargo": ["cargo", "--version"],
    "gcc": ["gcc", "-dumpfullversion"],
    "cmake": ["cmake", "--version"],
    "ollama": ["ollama", "--version"],
    "docker": ["docker", "--version"],
    "podman": ["podman", "--version"],
    "gh": ["gh", "--version"],
    "gcloud": ["gcloud", "--version"],
    "az": ["az", "version"],
    "bwrap": ["bwrap", "--version"],
    "flock": ["flock", "--version"],
    "strace": ["strace", "--version"],
}


def command(argv: list[str], timeout: int = 5, output_limit: int | None = 4000) -> dict:
    executable = shutil.which(argv[0])
    if executable is None:
        return {"available": False}
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return {
            "available": True,
            "executable": executable,
            "exit_code": result.returncode,
            "output": (result.stdout + result.stderr).strip()[:output_limit],
        }
    except subprocess.TimeoutExpired:
        return {"available": True, "executable": executable, "error": "timeout"}
    except OSError as exc:
        return {"available": True, "executable": executable, "error": type(exc).__name__}


def linux_memory() -> dict:
    values = {}
    path = Path("/proc/meminfo")
    if path.exists():
        wanted = {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}
        for line in path.read_text().splitlines():
            name, value = line.split(":", 1)
            if name in wanted:
                values[name + "_bytes"] = int(value.split()[0]) * 1024
    return values


def ollama_probe() -> dict:
    # Ignore inherited proxies: only probe this explicit numeric loopback URL.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = "http://127.0.0.1:11434/api/version"
    try:
        with opener.open(url, timeout=2) as response:
            return {"url": url, "reachable": True, "response": json.load(response)}
    except (OSError, ValueError) as exc:
        return {"url": url, "reachable": False, "error": type(exc).__name__}


def collect(workspace: Path, probe: bool) -> dict:
    with ThreadPoolExecutor(max_workers=8) as pool:
        versions = dict(zip(VERSION_COMMANDS, pool.map(command, VERSION_COMMANDS.values())))
    disk = shutil.disk_usage(workspace)
    cpu = command(["lscpu", "--json"], output_limit=None)
    if cpu.get("exit_code") == 0:
        cpu["fields"] = json.loads(cpu.pop("output"))
    pci = command(["lspci", "-nn"], output_limit=None)
    if pci.get("output"):
        pci["output"] = "\n".join(
            line for line in pci["output"].splitlines()
            if any(word in line.lower() for word in ("vga", "3d controller", "display controller"))
        )
    packages = {
        name: command(["pkg-config", "--modversion", name])
        for name in ("gtk+-3.0", "webkit2gtk-4.1", "javascriptcoregtk-4.1", "dbus-1")
    }
    return {
        "schema_version": 1,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "workspace": str(workspace),
        "system": {"os_release": platform.freedesktop_os_release(), "kernel": platform.release(), "architecture": platform.machine()},
        "cpu": cpu,
        "memory": linux_memory(),
        "workspace_disk": {"total_bytes": disk.total, "used_bytes": disk.used, "free_bytes": disk.free},
        "display_adapters": pci,
        "device_access": {name: {"exists": Path(name).exists(), "read_write": os.access(name, os.R_OK | os.W_OK)} for name in ("/dev/kfd", "/dev/dri/renderD128")},
        "tools": versions,
        "desktop_pkg_config": packages,
        "local_ollama": ollama_probe() if probe else {"probed": False},
        "account_access": "Not inspected. CLI presence is not proof of login, account identity, credits, or permissions.",
        "gpu_acceleration": "Not validated. Device presence does not establish inference compatibility.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--probe-ollama", action="store_true")
    args = parser.parse_args()
    report = collect(args.workspace.resolve(strict=True), args.probe_ollama)
    serialized = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized)
        print(f"Saved baseline to {args.output}")
    else:
        print(serialized, end="")


if __name__ == "__main__":
    main()
