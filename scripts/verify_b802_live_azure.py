#!/usr/bin/env python3
"""Opt-in B802 live Microsoft Azure Linux Virtual Machine continuity & boundary verifier.

Executes bounded, non-destructive end-to-end M8 Azure VM profile verification (`A17`–`A20`, `A22`, `A24`)
against an owner-supplied Microsoft Azure Linux VM (including Azure free-credit subscriptions per
`IDEA-006`) without exposing public worker ports, enabling Azure OpenAI / Azure AI Foundry hosted
inference adapters, modifying existing VM workloads/containers, or persisting raw secrets or host
identifiers in tracked artifacts.

When `--env-file` / `FYP_LIVE_AZURE_ENV` is not provided, exits cleanly with status code `2` so
automated checks can distinguish "profile & deterministic suite ready; awaiting owner Azure VM target"
from a verification failure.

Expected external env file keys (never committed):
    AZURE_SSH_HOST=<ip-or-dns>
    AZURE_SSH_USER=<non-root-ssh-user>
    AZURE_SSH_PORT=22
    AZURE_REGION=eastus
    AZURE_VM_NAME=<azure-vm-name>
    AZURE_RESOURCE_GROUP_REF=<optional-non-secret-rg-name>
    AZURE_SSH_KEY_PATH=/path/to/id_ed25519          # or AZURE_SSH_PASSWORD=...
    AZURE_KNOWN_HOSTS_PATH=/path/to/known_hosts     # defaults to <env_dir>/known_hosts

Usage:
    .local/dev/venv/bin/python scripts/verify_b802_live_azure.py \\
        --env-file /path/to/external/azure_vm.env \\
        --output docs/development/evidence/b802-live-azure.json
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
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
    HistoryFolderRequest,
    HistoryProjectRequest,
    RemoteDispatchCreateRequest,
    RemoteSnapshotPreviewRequest,
    WorkerActionRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app  # noqa: E402
from fyp_supervisor.credentials import CredentialStore  # noqa: E402
from fyp_supervisor.store import Store  # noqa: E402
from fyp_supervisor.workers import Workers  # noqa: E402

FORBIDDEN_ENV_PATH = Path("/home/goraya/Desktop/tender/.env").resolve()


def _idk(tag: str) -> str:
    return f"b802_{tag}_{identifier().replace('-', '')[:16]}"


def load_external_azure_credentials(env_file: Path, known_hosts_file: Path | None = None) -> dict[str, Any]:
    resolved_env = env_file.expanduser().resolve()
    if resolved_env == FORBIDDEN_ENV_PATH:
        raise PermissionError("Refusing to read unrelated application .env")
    if not resolved_env.is_file():
        raise FileNotFoundError(f"External Azure VM env file not found: {resolved_env}")

    wanted = {
        "AZURE_SSH_HOST",
        "AZURE_SSH_USER",
        "AZURE_SSH_PORT",
        "AZURE_REGION",
        "AZURE_VM_NAME",
        "AZURE_RESOURCE_GROUP_REF",
        "AZURE_SSH_KEY_PATH",
        "AZURE_SSH_PASSWORD",
        "AZURE_KNOWN_HOSTS_PATH",
        "AZURE_INGRESS_MODE",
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
        Path(parsed["AZURE_KNOWN_HOSTS_PATH"])
        if parsed.get("AZURE_KNOWN_HOSTS_PATH")
        else (resolved_env.parent / "known_hosts")
    )
    kh_path = kh_candidate.expanduser().resolve()
    if not kh_path.is_file():
        raise FileNotFoundError(f"Pinned SSH known_hosts file not found: {kh_path}")
    known_hosts_text = kh_path.read_text(encoding="utf-8").strip()
    if not known_hosts_text:
        raise ValueError("Pinned known_hosts file is empty")

    host = parsed.get("AZURE_SSH_HOST", "").strip()
    user = parsed.get("AZURE_SSH_USER", "").strip()
    port = int(parsed.get("AZURE_SSH_PORT", "22"))
    region = parsed.get("AZURE_REGION", "").strip().lower()
    vm_name = parsed.get("AZURE_VM_NAME", "").strip()
    rg_ref = parsed.get("AZURE_RESOURCE_GROUP_REF", "").strip() or None
    key_path_str = parsed.get("AZURE_SSH_KEY_PATH", "").strip()
    password = parsed.get("AZURE_SSH_PASSWORD", "")
    ingress_mode = parsed.get("AZURE_INGRESS_MODE", "azure_nsg_ssh").strip() or "azure_nsg_ssh"

    if not host or not user or not region or not vm_name:
        raise ValueError("Required AZURE_SSH_HOST, AZURE_SSH_USER, AZURE_REGION, and AZURE_VM_NAME must be set")
    if not key_path_str and not password:
        raise ValueError("Either AZURE_SSH_KEY_PATH or AZURE_SSH_PASSWORD must be provided in external env file")

    key_pem: str | None = None
    if key_path_str:
        kp = Path(key_path_str).expanduser().resolve()
        if kp == FORBIDDEN_ENV_PATH or not kp.is_file():
            raise FileNotFoundError(f"AZURE_SSH_KEY_PATH not found: {kp}")
        key_pem = kp.read_text(encoding="utf-8")

    return {
        "host": host,
        "user": user,
        "port": port,
        "region": region,
        "vm_name": vm_name,
        "resource_group_ref": rg_ref,
        "ingress_mode": ingress_mode,
        "ssh_auth_mode": "private_key" if key_pem else "password",
        "ssh_secret": key_pem if key_pem else password,
        "key_path": Path(key_path_str).expanduser().resolve() if key_path_str else None,
        "known_hosts_path": kh_path,
        "known_hosts_text": known_hosts_text,
    }


def _exec_pinned_ssh_python(creds: dict[str, Any], py_source: str, *, timeout: float = 35.0) -> dict[str, Any]:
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
                fd_ap, ap_name = tempfile.mkstemp(prefix="fyp_az_ap_", suffix=".sh")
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
        for secret_val in (creds["ssh_secret"], creds["host"], creds["vm_name"]):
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
    "chassis_asset_tag": _dmi("chassis_asset_tag"),
    "ports": sorted(set(ports)),
    "containers": containers,
}))
"""


def run_live_azure_verification(creds: dict[str, Any], output_path: Path | None) -> dict[str, Any]:
    run_tag = identifier().replace("-", "")[:12]
    remote_state_dir = f"/var/tmp/fyp-b802-{run_tag}"
    pre = _exec_pinned_ssh_python(creds, INSPECT_HOST_PY)

    with tempfile.TemporaryDirectory(prefix="fyp-b802-local-") as td:
        tmp_root = Path(td)
        db_path = tmp_root / "laptop" / "store.sqlite"
        vault_dir = tmp_root / "vault"
        ws_root = tmp_root / "workspace"
        ws_root.mkdir(parents=True)
        (ws_root / "notes.md").write_text("# Azure Continuity Check\nVerify Azure VM worker profile.\n", encoding="utf-8")
        (ws_root / ".env").write_text("LOCAL_ONLY_SECRET=NEVER_SEND_B802\n", encoding="utf-8")

        token = f"b802-tok-{run_tag}"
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
                        name="Live Azure Worker",
                        profile_kind="azure_vm",
                        cloud_profile=CloudVmProfileConfig(
                            azure_resource_group_ref=creds["resource_group_ref"],
                            azure_region=creds["region"],
                            azure_vm_name=creds["vm_name"],
                            ingress_mode=creds["ingress_mode"],
                            service_unit_name="fyp-worker-azure.service",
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
                    raise RuntimeError(f"Azure VM worker enrollment failed: {enr}")
                w_rec = enr["worker"]
                if w_rec["capabilities"]["detected_platform"] != "azure_vm":
                    raise RuntimeError(
                        f"Host DMI did not attest to Microsoft Azure VM: {w_rec['capabilities']}"
                    )
                assert w_rec["live_verification_status"] == "verified_live_cloud_vm"

                with store.lock:
                    w_row = store.db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
                w_snap = workers._load_worker_auth_snapshot(w_row)
                workers._bootstrap_ssh_worker(
                    w_snap, start_daemon=True, systemd_transient=True, memory_max_mb=512, cpu_quota_pct=50, runtime_max_sec=300
                )

                proj = client.post(
                    "/v1/history/projects",
                    headers=headers,
                    json=HistoryProjectRequest(name="Azure Continuity").model_dump(mode="json"),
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
                        project_id=proj["project_id"], name="Azure Continuity", root_path=str(ws_root), custom_exclusions=[]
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
                        objective="Summarize notes.md and write azure_result.md",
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
                        objective="Summarize notes.md and write azure_result.md",
                        allow_remote_tools=True,
                        allowed_tools=["workspace.read", "workspace.write"],
                        lease_seconds=120,
                        remote_actions=[
                            {"tool": "workspace.read", "path": "notes.md"},
                            {"tool": "workspace.write", "path": "azure_result.md", "content": "Verified on Azure VM.\n"},
                        ],
                    ).model_dump(mode="json"),
                ).json()
                dispatch_id = disp["dispatch_id"]

            # Close local Store completely ("laptop off") while Azure VM finishes the job.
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
                    json=WorkerRevokeRequest(idempotency_key=_idk("rev"), reason="b802_verifier_complete").model_dump(mode="json"),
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
    assert post["containers"] == pre["containers"], "Existing containers changed on Azure VM"

    evidence = {
        "schema": "fyp.b802_live_azure_verification.v1",
        "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "profile_kind": "azure_vm",
        "detected_platform": "azure_vm",
        "azure_region": creds["region"],
        "vm_lifecycle_policy": "preserve_existing_vm",
        "hosted_inference_coupled": False,
        "laptop_off_continuity_succeeded": True,
        "ports_unchanged": True,
        "containers_unchanged": True,
    }
    raw_ev = json.dumps(evidence, indent=2)
    for secret_val in (creds["ssh_secret"], creds["host"], creds["vm_name"]):
        if secret_val and secret_val in raw_ev:
            raise AssertionError("Redaction check failed: host/credential value leaked into evidence payload")
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(raw_ev + "\n", encoding="utf-8")
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Opt-in B802 live Microsoft Azure Linux VM verifier")
    parser.add_argument(
        "--env-file",
        default=os.environ.get("FYP_LIVE_AZURE_ENV", ""),
        help="Path to external non-committed Azure VM env file (or set FYP_LIVE_AZURE_ENV).",
    )
    parser.add_argument("--known-hosts", default="", help="Optional path to pinned SSH known_hosts file.")
    parser.add_argument("--output", default="", help="Optional output path for sanitized JSON evidence.")
    args = parser.parse_args(argv)

    env_raw = (args.env_file or "").strip()
    if not env_raw:
        sys.stderr.write(
            "SKIPPED (exit 2): No live Azure VM target configured (--env-file / FYP_LIVE_AZURE_ENV not set).\n"
            "B802 Azure VM profile, DMI chassis attestation, host scripts, and deterministic tests are active; "
            "supply an external Azure VM env file (e.g. from free Azure credits per IDEA-006) to record live Azure VM verification.\n"
        )
        return 2

    creds = load_external_azure_credentials(
        Path(env_raw),
        Path(args.known_hosts) if args.known_hosts.strip() else None,
    )
    out = Path(args.output).resolve() if args.output.strip() else None
    result = run_live_azure_verification(creds, out)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
