"""Disposable VPS compatibility test. Called only by the operator experiment."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time


def service_fingerprint():
    result = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True, check=True, timeout=10)
    ids = sorted(result.stdout.split())
    records = []
    if ids:
        result = subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True, check=True, timeout=10)
        records = sorted((v["Id"], v["State"]["StartedAt"]) for v in json.loads(result.stdout))
    return {"count": len(records), "sha256": hashlib.sha256(json.dumps(records).encode()).hexdigest()}


def main(payload, expected_sha256):
    before = service_fingerprint()
    host_network = os.readlink("/proc/self/ns/net")
    parent = Path("/srv/fyp-experiments")
    parent_existed = parent.exists()
    parent.mkdir(mode=0o755, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="m0-", dir=parent))
    root.chmod(0o755)
    units = []
    report = {"started_at_unix": time.time(), "existing_services_before": before,
              "resource_limits": {"memory_bytes": 536870912, "cpu_quota_percent": 25,
                                  "tasks": 32, "runtime_max_seconds": 45},
              "private_network": True, "run_user": "nobody", "phases": []}
    try:
        data = base64.b64decode(payload, validate=True)
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            raise ValueError("Uploaded artifact digest mismatch")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            archive.extractall(root, filter="data")
        state = root / "state"
        state.mkdir(mode=0o700)
        os.chown(state, 65534, 65534)
        for phase in ["first", "restart"]:
            unit = "fyp-m0-" + root.name + "-" + phase
            units.append(unit)
            command = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit", unit,
                       "--uid=nobody", "--property=PrivateNetwork=yes", "--property=ProtectSystem=strict",
                       "--property=ProtectHome=yes", "--property=NoNewPrivileges=yes",
                       "--property=MemoryMax=512M", "--property=CPUQuota=25%",
                       "--property=TasksMax=32", "--property=RuntimeMaxSec=45",
                       "--property=LimitFSIZE=16777216", "--property=ReadWritePaths=" + str(state),
                       str(root / "service/fyp-supervisor"), "--state", str(state), "--isolation-report"]
            result = subprocess.run(command, capture_output=True, text=True, timeout=55)
            record = {"phase": phase, "exit_code": result.returncode,
                      "stderr": result.stderr[-2000:]}
            try:
                record["result"] = json.loads(result.stdout)
                isolation = record["result"]["isolation"]
                quota, period = isolation["cpu_max"].split()
                record["isolation_verified"] = (isolation["uid"] == 65534
                                                and isolation["network_namespace"] != host_network
                                                and not isolation["ipv4_default_route_present"]
                                                and isolation["memory_max"] == "536870912"
                                                and int(quota) / int(period) == 0.25)
            except json.JSONDecodeError:
                record["stdout"] = result.stdout[-2000:]
            report["phases"].append(record)
            if result.returncode:
                break
        report["passed"] = (len(report["phases"]) == 2
                            and all(p["exit_code"] == 0 and p["result"]["native_retrieval"] and p["result"]["frozen"] and p["isolation_verified"] for p in report["phases"])
                            and report["phases"][0]["result"]["persistent_runs"] == 1
                            and report["phases"][1]["result"]["persistent_runs"] == 2)
    finally:
        for unit in units:
            # Stop only this run's unique transient units if still present.
            active = subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=5)
            if active.returncode == 0:
                subprocess.run(["systemctl", "stop", unit], check=True, timeout=10)
        shutil.rmtree(root)
        if not parent_existed and not any(parent.iterdir()):
            parent.rmdir()
        report["owned_files_removed"] = not root.exists()
        report["existing_services_after"] = service_fingerprint()
        report["existing_services_unchanged"] = report["existing_services_after"] == before
        report["finished_at_unix"] = time.time()
    print(json.dumps(report, indent=2), flush=True)
