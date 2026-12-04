"""B004: run controlled routing and real isolated process-delegation probes."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys

from adapter_boundary import run_worker


ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/m0"
CODE = ROOT / "experiments/m0"
PYTHON = STATE / "venv/bin/python"
UV = Path("/home/goraya/.local/share/uv/python")


def sandbox(job):
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--clearenv",
               "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
               "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
               "--dir", "/etc", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in [UV, STATE / "venv", STATE / "OpenJarvis", STATE / "runtime", CODE, job / "snapshot"]:
        command += ["--ro-bind", str(path), str(path)]
    command += ["--bind", str(job / "state"), str(job / "state"),
                "--ro-bind", str(STATE / "models/blobs"), str(job / "state/models/blobs"),
                "--chdir", str(job / "snapshot")]
    for key, value in {"PATH": "/usr/bin:/bin", "HOME": str(job / "state/home"), "LANG": "C.UTF-8",
                       "OPENJARVIS_HOME": str(job / "state/config"), "DO_NOT_TRACK": "1",
                       "HF_HUB_DISABLE_TELEMETRY": "1", "DEEPSEEK_API_KEY": "synthetic-not-a-credential"}.items():
        command += ["--setenv", key, value]
    return command + ["--", str(PYTHON)]


def main():
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(),
              "openjarvis_revision": "d77e0f92776a01f51655eb95ca87751def34efee",
              "adapter": "product-native replacement experiment; not ACP/OpenClaw compatibility",
              "source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                [Path(__file__), CODE / "adapter_boundary.py", CODE / "delegated_worker.py", CODE / "routing_probe.py"]},
              "jobs": []}
    # No inherited credentials, proxy settings, or user configuration.
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    run = STATE / "adapter-probe" / secrets.token_hex(8)
    run.mkdir(parents=True, mode=0o700)
    for name in ["routing", "task", "cancel", "recovery"]:
        job = run / name
        (job / "snapshot").mkdir(parents=True)
        (job / "state/home").mkdir(parents=True)
        (job / "state/config").mkdir()
        (job / "state/models/blobs").mkdir(parents=True)
        for source in (STATE / "models").iterdir():
            if source.is_dir() and source.name != "blobs":
                shutil.copytree(source, job / "state/models" / source.name)
        marker = "DELEGATED_" + secrets.token_hex(8)
        (job / "snapshot/sample.txt").write_text("marker=" + marker + "\n")
        (job / "state/private.txt").write_text("NOT_IN_AUTHORIZED_SNAPSHOT\n")
        with (job / "state/stderr.log").open("w") as stderr:
            if name == "routing":
                result = subprocess.run(sandbox(job) + [str(CODE / "routing_probe.py")],
                                        env=env, stdout=subprocess.PIPE, stderr=stderr, text=True, timeout=30)
                (job / "state/routing.json").write_text(result.stdout)
                report["routing"] = json.loads(result.stdout)
                continue
            args = [str(CODE / "delegated_worker.py"), "--job-id", name,
                    "--state", str(job / "state"), "--snapshot", str(job / "snapshot"),
                    "--runtime", str(STATE / "runtime/bin/ollama"), "--models", str(job / "state/models"),
                    "--mode", "cancel" if name == "cancel" else "task"]
            result = run_worker(sandbox(job) + args, job_id=name, env=env, stderr=stderr,
                                timeout=180, cancel_after="model_chunk" if name == "cancel" else None)
        # A worker cannot count as a successful task merely by reporting success.
        if name != "cancel":
            completion = next((e["data"] for e in result["events"] if e["kind"] == "completed"), {})
            calls = completion.get("trace_calls", [])
            result["task_verified"] = (
                result["status"] == "completed" and marker in completion.get("content", "")
                and any(t["success"] and marker in t["content"] for t in completion.get("tools", []))
                and completion.get("outside_snapshot_denied") and completion.get("shell_call_denied")
                and bool(calls) and marker not in json.dumps(calls[0]["messages"])
                and any(marker in json.dumps(c["messages"]) for c in calls[1:]))
        report["jobs"].append(result)
    with socket.socket() as check:
        check.settimeout(0.2)
        report["host_runtime_port_closed"] = check.connect_ex(("127.0.0.1", 11539)) != 0
    report["passed"] = (report["routing"]["passed"] and len(report["jobs"]) == 3
                         and report["jobs"][0]["task_verified"] and report["jobs"][2]["task_verified"]
                         and report["jobs"][1]["status"] == "cancelled"
                         and report["jobs"][1]["cancellation_seconds"] < 5
                         and report["host_runtime_port_closed"])
    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    target = ROOT / "docs/development/evidence/adapter-poc.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "evidence": str(target), "private_logs": str(run),
                      "jobs": [{"name": j["job_id"], "status": j["status"], "verified": j.get("task_verified"),
                                "seconds": j["seconds"]} for j in report["jobs"]]}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
