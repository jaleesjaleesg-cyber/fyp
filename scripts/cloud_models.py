"""Host reviewed models on a bounded Colab G4 session behind a private API.

Examples (run from any directory):
  python3.11 scripts/cloud_models.py profiles
  python3.11 scripts/cloud_models.py verify --profile coder-next-q4
  python3.11 scripts/cloud_models.py serve --profile coder-30b-fp16 --ttl 3600
  python3.11 scripts/cloud_models.py stop --connection .local/cloud-models/connection.json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from model_store import atomic_json


def cli(config, *args):
    return ["colab", "--config", str(config), *args]


def ssh_command(config, session, key, known_hosts):
    proxy = shlex.join(cli(config, "ssh", "--proxy-mode", "-s", session, "-i", str(key)))
    return ["ssh", "-T", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "ControlMaster=auto", "-o", "ControlPath=" + str(config.parent / ("ssh-" + session[-6:])),
            "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "UserKnownHostsFile=" + str(known_hosts), "-o", "HostKeyAlias=" + session,
            "-o", "ProxyCommand=" + proxy]


def request(connection, path, payload=None, *, token=True, timeout=300, local_only=False):
    if local_only:
        raise PermissionError("Colab inference is remote even through a loopback tunnel")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + connection["api_key"]
    req = urllib.request.Request(connection["base_url"].removesuffix("/v1") + path,
        data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)


def evaluate(connection):
    """Synthetic API/model evaluation; does not claim whole-application acceptance."""
    from evaluate_models import evaluate
    return evaluate(connection, request)


def serve(args):
    for tool in ["colab", "ssh", "ssh-keygen"]:
        if not shutil.which(tool):
            raise RuntimeError("Missing prerequisite: " + tool)
    definitions = json.loads(args.profiles.read_text())
    profile = definitions["profiles"][args.profile]
    if not 120 <= args.ttl <= 14400:
        raise ValueError("TTL must be 120..14400 seconds")
    context = args.context or profile["context_tokens"]
    if not 1024 <= context <= profile["context_tokens"]:
        raise ValueError("Context is outside this reviewed profile")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", args.port))
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    state.chmod(0o700)
    if args.connection.exists():
        raise RuntimeError("Connection descriptor already exists; stop that owned run or choose another --connection")
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    session = "fyp-api-" + run.lower()
    run_dir = state / "runs" / run
    run_dir.mkdir(parents=True)
    key = run_dir / "ssh-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    config_path = state / "colab-sessions.json"
    remote_root = "/content/" + session
    remote_config = {"profile_id": args.profile, "profile": profile, "runtime": definitions["runtime"],
                     "context": context, "placement": args.placement, "ttl": args.ttl,
                     "remote_root": remote_root}
    payload = {name: (ROOT / "scripts" / name).read_text() for name in ["cloud_runtime.py", "model_store.py"]}
    boot = run_dir / "bootstrap.py"
    # Only reviewed code/config are sent. API secrets are generated on the VM.
    boot.write_text("import base64,json,os,pathlib,subprocess,sys\n"
        + "root=pathlib.Path(" + repr(remote_root) + ");root.mkdir(mode=0o700)\n"
        + "files=json.loads(base64.b64decode(" + repr(base64.b64encode(json.dumps(payload).encode()).decode()) + "))\n"
        + "for name,content in files.items():(root/name).write_text(content)\n"
        + "(root/'config.json').write_text(" + repr(json.dumps(remote_config)) + ")\n"
        + "log=(root/'bootstrap.log').open('w')\n"
        + "p=subprocess.Popen(['timeout','--kill-after=15'," + repr(str(args.ttl))
        + ",sys.executable,str(root/'cloud_runtime.py'),str(root/'config.json')],stdout=log,stderr=subprocess.STDOUT,start_new_session=True)\n"
        + "(root/'worker.pid').write_text(str(p.pid));print('Worker launched',p.pid)\n")
    owned = False
    tunnel = None
    connection = None
    deadline = time.monotonic() + args.ttl
    report = {"schema_version": 1, "run": run, "profile": args.profile, "session": session,
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "passed": False}
    report["worker_source_sha256"] = {name: hashlib.sha256(source.encode()).hexdigest() for name, source in payload.items()}
    report["launcher_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report_path = args.report or ROOT / "docs/development/evidence" / ("cloud-api-" + run + ".json")
    try:
        print("Allocating owned Colab G4 session:", session, flush=True)
        with (run_dir / "control.log").open("w") as log:
            # Unique generated name; never attaches or stops another tool's session.
            owned = True  # An ambiguous allocation timeout also needs cleanup.
            result = subprocess.run(cli(config_path, "new", "--gpu", "G4", "-s", session),
                                    stdout=log, stderr=log, timeout=180)
            result.check_returncode()
            subprocess.run(cli(config_path, "exec", "-s", session, "-f", str(boot), "--timeout", "60"),
                           stdout=log, stderr=log, timeout=90, check=True)
        ssh = ssh_command(config_path, session, key, run_dir / "known_hosts")
        with (run_dir / "ssh.log").open("w") as ssh_log:
            tunnel = subprocess.Popen(ssh + ["-N", "-L", f"127.0.0.1:{args.port}:127.0.0.1:18080", "root@colab-runtime"],
                                      stdout=ssh_log, stderr=ssh_log)
            # Colab allows one SSH bridge per VM. Reuse its channels for
            # metadata and port forwarding rather than opening another bridge.
            control_socket = config_path.parent / ("ssh-" + session[-6:])
            for _ in range(90):
                if control_socket.exists():
                    break
                if tunnel.poll() is not None:
                    raise RuntimeError("SSH master failed; inspect private ssh.log")
                time.sleep(0.5)
            else:
                raise TimeoutError("SSH control socket was not established")
            wait_code = (
                "import pathlib,time,json,os; r=pathlib.Path(" + repr(remote_root) + "); "
                "\nwhile not (r/'ready.json').exists():"
                "\n p=int((r/'worker.pid').read_text()); os.kill(p,0); "
                "state=pathlib.Path('/proc/'+str(p)+'/stat').read_text().rsplit(')',1)[1].split()[0]; "
                "assert state != 'Z', 'Worker exited before readiness'; time.sleep(2)"
                "\nprint(json.dumps({'api_key':(r/'api-key').read_text(),'ready':json.loads((r/'ready.json').read_text())}))"
            )
            remote = subprocess.Popen(ssh + ["root@colab-runtime", "python3 -u -c " + shlex.quote(wait_code)],
                                      stdout=subprocess.PIPE, stderr=ssh_log, text=True)
            print("Preparing pinned runtime/model; large first downloads can take several minutes.", flush=True)
            try:
                while remote.poll() is None:
                    if time.monotonic() > deadline - 30:
                        raise TimeoutError("Worker did not become ready within its lease")
                    if tunnel.poll() is not None:
                        raise RuntimeError("SSH tunnel failed; inspect private ssh.log")
                    time.sleep(1)
                output = remote.communicate(timeout=5)[0]
                if remote.returncode:
                    raise RuntimeError("Worker readiness connection failed; inspect private logs")
                metadata = json.loads(output)
            finally:
                if remote.poll() is None:
                    remote.terminate()
                    remote.wait(timeout=10)
            connection = {"schema_version": 1, "base_url": f"http://127.0.0.1:{args.port}/v1",
                          "api_key": metadata["api_key"], "model": profile["model"],
                          "profile": args.profile, "location": "remote_colab", "local_only": False,
                          "capabilities": {"tools": profile["tools_advertised"]},
                          "session": session, "colab_config": str(config_path), "run": run,
                          "expires_at_unix": metadata["ready"]["expires_at_unix"]}
            with request(connection, "/health", timeout=20) as response:
                report["health"] = json.load(response)
            atomic_json(args.connection, connection)
            report["ready"] = metadata["ready"]
            report["passed"] = True
            print("Private API ready:", connection["base_url"], flush=True)
            print("Credential/client descriptor:", str(args.connection), "(private; do not upload)", flush=True)
            if args.command == "verify":
                report["evaluator_sha256"] = hashlib.sha256((ROOT / "scripts/evaluate_models.py").read_bytes()).hexdigest()
                report["evaluation"] = evaluate(connection)
                report["passed"] = report["evaluation"]["application_contract_passed"]
            else:
                while time.monotonic() < deadline - 20:
                    if (run_dir / "stop-requested.json").exists():
                        report["stop_reason"] = "explicit_stop_command"
                        break
                    if tunnel.poll() is not None:
                        raise RuntimeError("Private tunnel disconnected; no fallback attempted")
                    time.sleep(1)
    except KeyboardInterrupt:
        report["stop_reason"] = "owner_interrupt"
        if args.command == "verify":
            report["passed"] = False
    except BaseException as exc:
        report["passed"] = False
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        if tunnel is not None and tunnel.poll() is None:
            tunnel.terminate()
            try:
                tunnel.wait(timeout=10)
            except subprocess.TimeoutExpired:
                tunnel.kill()
                tunnel.wait()
        if args.connection.exists():
            current = json.loads(args.connection.read_text())
            if current.get("run") == run:
                args.connection.unlink()
        # Collect diagnostic results without downloading secrets/prompts/whole VM.
        if owned:
            with (run_dir / "cleanup.log").open("w") as log:
                fetch = run_dir / "diagnostics.py"
                fetch.write_text("from pathlib import Path\nr=Path(" + repr(remote_root)
                    + ")\nprint((r/'bootstrap.log').read_text()[-8000:] if (r/'bootstrap.log').exists() else 'No bootstrap log')\n"
                    + "print((r/'ollama.log').read_text()[-5000:] if (r/'ollama.log').exists() else 'No engine log')\n")
                try:
                    subprocess.run(cli(config_path, "exec", "-s", session, "-f", str(fetch), "--timeout", "15"),
                                   stdout=log, stderr=log, timeout=30)
                except (subprocess.TimeoutExpired, OSError):
                    report["diagnostic_collection_failed"] = True
                try:
                    stopped = subprocess.run(cli(config_path, "stop", "-s", session), stdout=log, stderr=log, timeout=60)
                    report["session_stop_exit_code"] = stopped.returncode
                except (subprocess.TimeoutExpired, OSError):
                    report["session_stop_exit_code"] = -1
                if report["session_stop_exit_code"]:
                    marker = run_dir / "stop-requested.json"
                    prior_stop = json.loads(marker.read_text()) if marker.exists() else {}
                    if prior_stop.get("confirmed"):
                        report["session_stop_exit_code"] = 0
                        report["session_stopped_by_explicit_command"] = True
                    else:
                        report["passed"] = False
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        atomic_json(report_path, report)
        print("Evidence:", str(report_path), flush=True)
        print("Owned session cleanup attempted; inspect session_stop_exit_code in evidence.", flush=True)
    return report["passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("profiles")
    for command in ["serve", "verify"]:
        p = commands.add_parser(command)
        p.add_argument("--profile", default="coder-next-q4")
        p.add_argument("--profiles", type=Path, default=ROOT / "experiments/cloud/profiles.json")
        p.add_argument("--state", type=Path, default=ROOT / ".local/cloud-models")
        p.add_argument("--connection", type=Path, default=ROOT / ".local/cloud-models/connection.json")
        p.add_argument("--port", type=int, default=18143)
        p.add_argument("--ttl", type=int, default=1800)
        p.add_argument("--context", type=int)
        p.add_argument("--placement", choices=["gpu", "hybrid"], default="gpu")
        p.add_argument("--report", type=Path)
    p = commands.add_parser("stop")
    p.add_argument("--connection", type=Path, default=ROOT / ".local/cloud-models/connection.json")
    args = parser.parse_args()
    if args.command == "profiles":
        data = json.loads((ROOT / "experiments/cloud/profiles.json").read_text())
        for name, p in data["profiles"].items():
            print(f"{name:24} {p['download_bytes']/1e9:6.1f} GB  context={p['context_tokens']:6}  {p['model']}  [{p['qualification']}]")
    elif args.command == "stop":
        data = json.loads(args.connection.read_text())
        if not data["session"].startswith("fyp-api-") or data.get("location") != "remote_colab":
            raise ValueError("Not an owned FYP model-server descriptor")
        if Path(data["run"]).name != data["run"]:
            raise ValueError("Invalid run identity")
        marker = Path(data["colab_config"]).parent / "runs" / data["run"] / "stop-requested.json"
        atomic_json(marker, {"confirmed": False})
        result = subprocess.run(cli(data["colab_config"], "stop", "-s", data["session"]))
        atomic_json(marker, {"confirmed": result.returncode == 0})
        result.check_returncode()
    else:
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        if not serve(args):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
