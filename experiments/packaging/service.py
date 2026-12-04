"""Disposable packaged Python/native-extension proof, not the product server."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys


def self_test(state, isolation_report=False):
    import openjarvis_rust
    state.mkdir(parents=True, exist_ok=True)
    # Both Python's stdlib SQLite and the separately compiled Rust extension
    # must work from the frozen bundle without a development interpreter.
    with sqlite3.connect(state / "canonical-probe.sqlite") as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO runs VALUES (?)", (secrets.token_hex(8),))
        runs = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    store = openjarvis_rust.SQLiteMemory(str(state / "retrieval-probe.sqlite"))
    marker = "packaging" + secrets.token_hex(8)
    document = store.store(marker, "synthetic.txt", json.dumps({"scope": "probe"}))
    found = store.retrieve(marker, 3)
    assert found and marker in json.dumps(found), "Frozen native retrieval failed"
    assert store.delete(document), "Frozen native deletion failed"
    report = {"protocol_version": 1, "component": "packaging-probe", "frozen": bool(getattr(sys, "frozen", False)),
            "python_version": sys.version.split()[0], "sqlite_version": sqlite3.sqlite_version,
            "native_retrieval": True, "native_delete": True, "persistent_runs": runs,
            "model_loaded": False, "product_server": False}
    if isolation_report:
        cgroup_path = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        cgroup = Path("/sys/fs/cgroup") / cgroup_path.lstrip("/")
        report["isolation"] = {"uid": os.geteuid(), "network_namespace": os.readlink("/proc/self/ns/net"),
                               "ipv4_default_route_present": any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:]),
                               "memory_max": (cgroup / "memory.max").read_text().strip(),
                               "cpu_max": (cgroup / "cpu.max").read_text().strip()}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--isolation-report", action="store_true")
    args = parser.parse_args()
    print(json.dumps(self_test(args.state, args.isolation_report)), flush=True)
