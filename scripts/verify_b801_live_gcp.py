#!/usr/bin/env python3
"""Opt-in B801 live Google Cloud Compute Engine (GCE) VM continuity & boundary verifier.

Executes bounded, non-destructive end-to-end M8 GCE profile verification (`A17`–`A20`, `A22`, `A24`)
against an owner-supplied Google Cloud Compute Engine Linux VM without exposing public worker ports,
enabling hosted Gemini/Vertex inference adapters, modifying existing VM workloads/containers, or
persisting raw secrets or host identifiers in tracked artifacts.

When `--env-file` / `FYP_LIVE_GCP_ENV` is not provided, exits cleanly with status code `2` so
automated checks can distinguish "profile & deterministic suite ready; awaiting owner GCE VM target"
from a verification failure.

Expected external env file keys (never committed):
    GCP_SSH_HOST=<ip-or-dns>
    GCP_SSH_USER=<non-root-ssh-user>
    GCP_SSH_PORT=22
    GCP_ZONE=us-central1-a
    GCP_INSTANCE_NAME=<gce-vm-name>
    GCP_PROJECT_REF=<optional-non-secret-project-slug>
    GCP_SSH_KEY_PATH=/path/to/id_ed25519        # or GCP_SSH_PASSWORD=...
    GCP_KNOWN_HOSTS_PATH=/path/to/known_hosts   # defaults to <env_dir>/known_hosts

Usage:
    .local/dev/venv/bin/python scripts/verify_b801_live_gcp.py \\
        --env-file /path/to/external/gcp_vm.env \\
        --output docs/development/evidence/b801-live-gcp.json
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _pkg in (ROOT, ROOT / "packages/contracts/src", ROOT / "services/supervisor/src"):
    if str(_pkg) not in sys.path:
        sys.path.insert(0, str(_pkg))

import warnings

warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient` is deprecated", category=UserWarning)

from fastapi.testclient import TestClient  # noqa: E402
from fyp_contracts.models import (  # noqa: E402
    CloudVmProfileConfig,
    DeleteHistoryRequest,
    ExportRequest,
    HistoryFolderRequest,
    HistoryProjectRequest,
    RemoteAgentMoveRequest,
    RemoteChangesetResolveRequest,
    RemoteDispatchActionRequest,
    RemoteDispatchCreateRequest,
    RemoteSnapshotPreviewRequest,
    StopAllRequest,
    WorkerActionRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    CreateResponsibilityRequest,
    AgentTriggerConfig,
    identifier,
)
from fyp_supervisor.api import create_app  # noqa: E402
from fyp_supervisor.credentials import CredentialStore  # noqa: E402
from fyp_supervisor.store import Store  # noqa: E402
from fyp_supervisor.workers import Workers  # noqa: E402

FORBIDDEN_ENV_PATH = Path("/home/goraya/Desktop/tender/.env").resolve()


def _idk(tag: str) -> str:
    return f"b801_{tag}_{identifier().replace('-', '')[:16]}"


def load_external_gcp_credentials(env_file: Path, known_hosts_file: Path | None = None) -> dict[str, Any]:
    resolved_env = env_file.expanduser().resolve()
    if resolved_env == FORBIDDEN_ENV_PATH:
        raise PermissionError("Refusing to read unrelated application .env")
    if not resolved_env.is_file():
        raise FileNotFoundError(f"External GCP VM env file not found: {resolved_env}")

    wanted = {
        "GCP_SSH_HOST",
        "GCP_SSH_USER",
        "GCP_SSH_PORT",
        "GCP_ZONE",
        "GCP_INSTANCE_NAME",
        "GCP_PROJECT_REF",
        "GCP_SSH_KEY_PATH",
        "GCP_SSH_PASSWORD",
        "GCP_KNOWN_HOSTS_PATH",
        "GCP_INGRESS_MODE",
    }
    parsed: dict[str, str] = {}
    for line in resolved_env.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m or m.group(1) not in wanted:
            continue
        val = m.group(2).strip()
        if val.startswith(('"', "'")):
            val = ast.literal_eval(val)
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].rstrip()
        if not isinstance(val, str) or "\n" in val:
            raise ValueError(f"Invalid credential syntax for {m.group(1)}")
        parsed[m.group(1)] = val

    kh_candidate = known_hosts_file or (
        Path(parsed["GCP_KNOWN_HOSTS_PATH"]) if parsed.get("GCP_KNOWN_HOSTS_PATH") else (resolved_env.parent / "known_hosts")
    )
    kh_path = kh_candidate.expanduser().resolve()
    if not kh_path.is_file():
        raise FileNotFoundError(f"Pinned SSH known_hosts file not found: {kh_path}")
    known_hosts_text = kh_path.read_text(encoding="utf-8").strip()
    if not known_hosts_text:
        raise ValueError("Pinned known_hosts file is empty")

    host = parsed.get("GCP_SSH_HOST", "").strip()
    user = parsed.get("GCP_SSH_USER", "").strip()
    port = int(parsed.get("GCP_SSH_PORT", "22"))
    zone = parsed.get("GCP_ZONE", "").strip()
    instance_name = parsed.get("GCP_INSTANCE_NAME", "").strip()
    project_ref = parsed.get("GCP_PROJECT_REF", "").strip() or None
    key_path_str = parsed.get("GCP_SSH_KEY_PATH", "").strip()
    password = parsed.get("GCP_SSH_PASSWORD", "")
    ingress_mode = parsed.get("GCP_INGRESS_MODE", "ssh_direct").strip() or "ssh_direct"

    if not host or not user or not zone or not instance_name:
        raise ValueError("Required GCP_SSH_HOST, GCP_SSH_USER, GCP_ZONE, and GCP_INSTANCE_NAME must be set")
    if not key_path_str and not password:
        raise ValueError("Either GCP_SSH_KEY_PATH or GCP_SSH_PASSWORD must be provided in external env file")

    key_pem: str | None = None
    if key_path_str:
        kp = Path(key_path_str).expanduser().resolve()
        if kp == FORBIDDEN_ENV_PATH or not kp.is_file():
            raise FileNotFoundError(f"GCP_SSH_KEY_PATH not found: {kp}")
        key_pem = kp.read_text(encoding="utf-8")

    return {
        "host": host,
        "user": user,
        "port": port,
        "zone": zone,
        "instance_name": instance_name,
        "project_ref": project_ref,
        "ingress_mode": ingress_mode,
        "ssh_auth_mode": "private_key" if key_pem else "password",
        "ssh_secret": key_pem if key_pem else password,
        "key_path": Path(key_path_str).expanduser().resolve() if key_path_str else None,
        "known_hosts_path": kh_path,
        "known_hosts_text": known_hosts_text,
    }


def _exec_pinned_ssh_python(creds: dict[str, Any], py_source: str, *, timeout: float = 35.0) -> dict[str, Any]:
    import shutil

    ssh_cmd = [
        "ssh",
        "-o",
        "ConnectTimeout=12",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={creds['known_hosts_path']}",
        "-p",
        str(creds["port"]),
    ]
    pass_fds: tuple[int, ...] = ()
    r_fd: int | None = None
    askpass_path: Path | None = None
    env = dict(os.environ)
    try:
        if creds["ssh_auth_mode"] == "private_key" and creds["key_path"] is not None:
            ssh_cmd = [*ssh_cmd, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-i", str(creds["key_path"])]
        else:
            r_fd, w_fd = os.pipe()
            os.set_inheritable(r_fd, True)
            try:
                os.write(w_fd, (creds["ssh_secret"] + "\n").encode("utf-8"))
            finally:
                os.close(w_fd)
            pass_fds = (r_fd,)
            pwd_opts = [
                "-o",
                "BatchMode=no",
                "-o",
                "PubkeyAuthentication=no",
                "-o",
                "PreferredAuthentications=password,keyboard-interactive",
                "-o",
                "NumberOfPasswordPrompts=1",
            ]
            if shutil.which("sshpass"):
                ssh_cmd = ["sshpass", "-d", str(r_fd), *ssh_cmd, *pwd_opts]
            else:
                fd_ap, ap_name = tempfile.mkstemp(prefix="fyp_gcp_ap_", suffix=".sh")
                askpass_path = Path(ap_name)
                os.chmod(askpass_path, 0o700)
                try:
                    os.write(fd_ap, f"#!/bin/sh\nexec cat <&{r_fd}\n".encode("ascii"))
                finally:
                    os.close(fd_ap)
                ssh_cmd = [*ssh_cmd, *pwd_opts]
                env["SSH_ASKPASS"] = str(askpass_path)
                env["SSH_ASKPASS_REQUIRE"] = "force"
                env["DISPLAY"] = "fyp:0"
        ssh_cmd.extend([f"{creds['user']}@{creds['host']}", "python3", "-"])
        proc = subprocess.run(
            ssh_cmd,
            input=py_source,
            text=True,
            capture_output=True,
            pass_fds=pass_fds,
            env=env,
            timeout=timeout,
            check=False,
        )
    finally:
        if r_fd is not None:
            try:
                os.close(r_fd)
            except OSError:
                pass
        if askpass_path is not None:
            askpass_path.unlink(missing_ok=True)
    if proc.returncode != 0:
        err = proc.stderr[-500:]
        for secret_val in (creds["ssh_secret"], creds["host"], creds["instance_name"]):
            if secret_val:
                err = err.replace(secret_val, "[REDACTED]")
        raise RuntimeError(f"Pinned SSH probe failed (exit {proc.returncode}): {err.strip()}")
    return json.loads(proc.stdout)


INSPECT_HOST_PY = """
import json, platform, shutil, subprocess
from pathlib import Path

def _dmi(name):
    p = Path("/sys/class/dmi/id") / name
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip() if p.is_file() else ""
    except OSError:
        return ""

ports = []
if shutil.which("ss"):
    ss = subprocess.run(["ss", "-lntH"], text=True, capture_output=True, timeout=10)
    if ss.returncode == 0:
        for line in ss.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                port_s = parts[3].rsplit(":", 1)[-1]
                if port_s.isdigit():
                    ports.append(int(port_s))

containers = []
if shutil.which("docker"):
    ps = subprocess.run(["docker", "ps", "-aq"], text=True, capture_output=True, timeout=10)
    if ps.returncode == 0:
        containers = sorted(x.strip() for x in ps.stdout.splitlines() if x.strip())

print(json.dumps({
    "arch": platform.machine(),
    "python": platform.python_version(),
    "sys_vendor": _dmi("sys_vendor"),
    "product_name": _dmi("product_name"),
    "ports": sorted(set(ports)),
    "containers": containers,
}))
"""


def run_live_gcp_verification(creds: dict[str, Any], output_path: Path | None) -> dict[str, Any]:
    run_tag = identifier().replace("-", "")[:12]
    remote_state_dir = f"/var/tmp/fyp-b801-{run_tag}"
    pre = _exec_pinned_ssh_python(creds, INSPECT_HOST_PY)

    with tempfile.TemporaryDirectory(prefix="fyp-b801-local-") as td:
        tmp_root = Path(td)
        db_path = tmp_root / "laptop" / "store.sqlite"
        vault_dir = tmp_root / "vault"
        ws_root = tmp_root / "workspace"
        ws_root.mkdir(parents=True)
        (ws_root / "notes.md").write_text("# GCP Continuity Check\nVerify GCE worker profile.\n", encoding="utf-8")
        (ws_root / ".env").write_text("LOCAL_ONLY_SECRET=NEVER_SEND_B801\n", encoding="utf-8")

        token = f"b801-tok-{run_tag}"
        headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

        def _open_laptop():
            st = Store(db_path, isolated_secrets=True)
            cred_store = CredentialStore(vault_dir, isolated=True)
            wk = Workers(st, credentials=cred_store)
            ap = create_app(st, token, workers=wk)
            return st, wk, ap

        store, workers, app = _open_laptop()
        worker_id = ""
        try:
            with TestClient(app) as client:
                saved = client.post(
                    "/v1/workers",
                    headers=headers,
                    json=WorkerSaveRequest(
                        idempotency_key=_idk("save"),
                        name="Live GCE Worker",
                        profile_kind="gcp_vm",
                        cloud_profile=CloudVmProfileConfig(
                            gcp_project_ref=creds["project_ref"],
                            gcp_zone=creds["zone"],
                            gcp_instance_name=creds["instance_name"],
                            ingress_mode=creds["ingress_mode"],
                            service_unit_name="fyp-worker-gcp.service",
                            vm_lifecycle_policy="preserve_existing_vm",
                            hosted_inference_coupled=False,
                            budget_alert_acknowledged=True,
                        ),
                        transport_kind="ssh",
                        host=creds["host"],
                        port=creds["port"],
                        ssh_user=creds["user"],
                        ssh_auth_mode=creds["ssh_auth_mode"],
                        ssh_secret=creds["ssh_secret"],
                        pinned_host_key=creds["known_hosts_text"],
                        remote_state_dir=remote_state_dir,
                        allow_remote_tools=True,
                        allow_remote_inference=False,
                    ).model_dump(mode="json"),
                )
                assert saved.status_code == 201, saved.text
                worker_id = saved.json()["worker_id"]

                enr = client.post(
                    f"/v1/workers/{worker_id}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enroll")).model_dump(mode="json"),
                ).json()
                if not enr.get("ok"):
                    raise RuntimeError(f"GCE worker enrollment failed: {enr}")
                w_rec = enr["worker"]
                if w_rec["capabilities"]["detected_platform"] != "gcp_compute_engine":
                    raise RuntimeError(
                        f"Host DMI did not attest to Google Compute Engine: {w_rec['capabilities']}"
                    )
                assert w_rec["live_verification_status"] == "verified_live_cloud_vm"

                # Start bounded transient daemon on GCE VM for laptop-off continuity (`E06` / `A17`).
                with store.lock:
                    w_row = store.db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
                w_snap = workers._load_worker_auth_snapshot(w_row)
                workers._bootstrap_ssh_worker(
                    w_snap, start_daemon=True, systemd_transient=True, memory_max_mb=512, cpu_quota_pct=50, runtime_max_sec=300
                )

                proj = client.post(
                    "/v1/history/projects",
                    headers=headers,
                    json=HistoryProjectRequest(name="GCE Continuity").model_dump(mode="json"),
                ).json()
                folder = client.post(
                    "/v1/history/folders",
                    headers=headers,
                    json=HistoryFolderRequest(project_id=proj["project_id"], relative_path=".").model_dump(mode="json"),
                ).json()
                reg = client.post(
                    "/v1/workspaces",
                    headers=headers,
                    json=WorkspaceRegisterRequest(
                        project_id=proj["project_id"], name="GCE Continuity", root_path=str(ws_root), custom_exclusions=[]
                    ).model_dump(mode="json"),
                )
                assert reg.status_code == 202
                for _ in range(40):
                    cov = client.get(f"/v1/workspaces/{proj['project_id']}", headers=headers).json()
                    if cov.get("registration_state") != "scanning" and int(cov.get("pending_count", 0)) == 0:
                        break

                prev = client.post(
                    "/v1/workers/snapshots/preview",
                    headers=headers,
                    json=RemoteSnapshotPreviewRequest(
                        idempotency_key=_idk("snap"),
                        worker_id=worker_id,
                        project_id=proj["project_id"],
                        folder_id=folder["folder_id"],
                        objective="Summarize notes.md and write gce_result.md",
                    ).model_dump(mode="json"),
                ).json()
                disp = client.post(
                    "/v1/workers/dispatches",
                    headers=headers,
                    json=RemoteDispatchCreateRequest(
                        idempotency_key=_idk("disp"),
                        worker_id=worker_id,
                        snapshot_id=prev["snapshot_id"],
                        expected_manifest_sha256=prev["manifest_sha256"],
                        expected_snapshot_sha256=prev["snapshot_sha256"],
                        session_id=prev["session_id"],
                        objective="Summarize notes.md and write gce_result.md",
                        allow_remote_tools=True,
                        allowed_tools=["workspace.read", "workspace.write"],
                        lease_seconds=120,
                        remote_actions=[
                            {"tool": "workspace.read", "path": "notes.md"},
                            {"tool": "workspace.write", "path": "gce_result.md", "content": "Verified on GCE VM.\n"},
                        ],
                    ).model_dump(mode="json"),
                ).json()
                dispatch_id = disp["dispatch_id"]


            # Close local Store completely ("laptop off") while GCE VM finishes the job.
            store.close()
            time.sleep(2.5)

            store, workers, app = _open_laptop()
            with TestClient(app) as client:
                synced = client.post(
                    f"/v1/workers/{worker_id}/sync",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("sync")).model_dump(mode="json"),
                ).json()
                assert synced["events_imported"] >= 1
                ov = client.get("/v1/workers", headers=headers).json()
                d_map = {d["dispatch_id"]: d for d in ov["dispatches"]}
                assert d_map[dispatch_id]["remote_status"] == "succeeded"

                # Non-destructive revoke (`preserve_existing_vm`)
                rev = client.post(
                    f"/v1/workers/{worker_id}/revoke",
                    headers=headers,
                    json=WorkerRevokeRequest(idempotency_key=_idk("rev"), reason="b801_verifier_complete").model_dump(mode="json"),
                ).json()
                assert rev["status"] == "revoked"
                assert int(store.db.execute("SELECT count(*) FROM external_providers").fetchone()[0]) == 0
        finally:
            try:
                store.close()
            except Exception:
                pass
            cleanup_py = f"""
import json, os, signal, shutil
from pathlib import Path
d = Path({remote_state_dir!r})
pid_f = d / "daemon.pid"
if pid_f.is_file():
    try:
        os.kill(int(pid_f.read_text().strip()), signal.SIGTERM)
    except Exception:
        pass
shutil.rmtree(d, ignore_errors=True)
print(json.dumps({{"cleaned": not d.exists()}}))
"""
            try:
                _exec_pinned_ssh_python(creds, cleanup_py)
            except Exception:
                pass

    post = _exec_pinned_ssh_python(creds, INSPECT_HOST_PY)
    assert post["ports"] == pre["ports"], f"Listening ports changed: {pre['ports']} -> {post['ports']}"
    assert post["containers"] == pre["containers"], "Existing containers changed on GCE VM"

    evidence = {
        "schema": "fyp.b801_live_gcp_verification.v1",
        "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "profile_kind": "gcp_vm",
        "detected_platform": "gcp_compute_engine",
        "gcp_zone": creds["zone"],
        "vm_lifecycle_policy": "preserve_existing_vm",
        "hosted_inference_coupled": False,
        "laptop_off_continuity_succeeded": True,
        "ports_unchanged": True,
        "containers_unchanged": True,
    }
    raw_ev = json.dumps(evidence, indent=2)
    for secret_val in (creds["ssh_secret"], creds["host"], creds["instance_name"]):
        if secret_val and secret_val in raw_ev:
            raise AssertionError("Redaction check failed: host/credential value leaked into evidence payload")
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(raw_ev + "\n", encoding="utf-8")
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Opt-in B801 live Google Cloud Compute Engine VM verifier")
    parser.add_argument(
        "--env-file",
        default=os.environ.get("FYP_LIVE_GCP_ENV", ""),
        help="Path to external non-committed GCE VM env file (or set FYP_LIVE_GCP_ENV).",
    )
    parser.add_argument("--known-hosts", default="", help="Optional path to pinned SSH known_hosts file.")
    parser.add_argument("--output", default="", help="Optional output path for sanitized JSON evidence.")
    args = parser.parse_args(argv)

    env_raw = (args.env_file or "").strip()
    if not env_raw:
        sys.stderr.write(
            "SKIPPED (exit 2): No live GCE VM target configured (--env-file / FYP_LIVE_GCP_ENV not set).\n"
            "B801 GCE profile, DMI attestation, host scripts, and deterministic tests are active; "
            "supply an external GCP VM env file to record live GCE VM verification.\n"
        )
        return 2

    creds = load_external_gcp_credentials(
        Path(env_raw),
        Path(args.known_hosts) if args.known_hosts.strip() else None,
    )
    out = Path(args.output).resolve() if args.output.strip() else None
    result = run_live_gcp_verification(creds, out)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
