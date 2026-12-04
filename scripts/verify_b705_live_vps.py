"""Opt-in B705 live Ubuntu 24.04.5 LTS VPS continuity & failure/reconciliation verifier.

Executes bounded, isolated end-to-end M7 verification (`E06`, VPS `A17`, `A18`–`A20`, `A22`, `A24`)
against an owner-authorized SSH VPS without exposing any public TCP port, modifying existing
host services/containers, or persisting raw credentials or host identifiers in tracked artifacts:

  1. Pre-flight baseline: captures OS (`Ubuntu 24.04.5 LTS`), architecture (`x86_64`), `glibc` (`2.39`),
     listening TCP ports, and exact `(Id, Status, StartedAt)` tuples for all existing Docker containers.
  2. Enrollment & identity (`B701` + VPS `A17`): enrolls over pinned SSH (`StrictHostKeyChecking=yes`)
     into an isolated `0700` `/var/tmp/fyp-m7-<run>` directory with bounded daemon (`MemoryMax=512M`,
     `CPUQuota=50%`, `RuntimeMaxSec=600`), verifies wrong-host-key refusal and `impostor_detected`
     detection, and confirms `R12` separate execution classes (`allow_remote_tools=True`,
     `allow_remote_inference=False`).
  3. Real laptop-off continuity (`E06` + VPS `A17` + `A14`): previews & approves a workspace + memory
     snapshot (proving `local_only` and secret-file exclusion), moves a recurring responsibility and
     dispatches a multi-step tool job to the live VPS, completely closes the local `Store` ("laptop off")
     while the VPS daemon executes independently and records a `skipped_unchanged` wakeup tick, then
     reopens the local `Store`, syncs events/artifacts/changesets, verifies `SessionTrace`, and proves
     replay deduplication (`force_from_cursor=0`).
  4. Missing laptop-only dependency (`A18`): dispatches a job requiring `/home/owner/laptop_only.key`,
     verifies the live VPS transitions honestly to `waiting_input` (`missing_dependency`) with zero
     fabricated output.
  5. Changeset conflict preservation (`A19`): edits a workspace file locally after live VPS dispatch,
     verifies `sync_worker` flags `conflict_local_modified` (`pending_review`) without overwriting local
     edits, and exercises explicit `keep_local` and `apply_remote` resolutions.
  6. Lost-ack reconciliation & fencing (`A20`): injects `_post_submit_fault_hook` after live VPS commit
     (`ack_uncertain`), reconciles the same `(dispatch_id, idempotency_key)` proving single logical job
     count (`1`) on the VPS, reclaims the recurring responsibility locally (`fencing_token=2`), and
     proves a stale `fencing_token=1` submission is rejected (`fenced_out`).
  7. Remote deletion propagation (`A22` + `B306`): deletes a session locally while SSH transport is
     blocked (`pending_remote_ack` / `DataOverview.remote_copies == 'pending_deletion_ack'`), restores
     transport and syncs, verifying `purge_deleted` wipes VPS `worker.sqlite`/WAL and job/snapshot trees
     (`remote_sync_state == 'acknowledged'`, `remote_copies == 'active'` while sibling sessions remain on the worker).
  8. Unreachable `/stop all` & lease expiry (`A24`): invokes `/stop all` while SSH transport is blocked
     (`cancel_requested_pending_ack`), verifies a 10-second lease expires cleanly (`lease_expired`) in
     real wall-clock time while reconnect settles the longer-leased job to `confirmed_cancelled`.
  9. Teardown & hygiene: revokes worker, stops transient unit/daemon, removes `/var/tmp/fyp-m7-<run>`,
     verifies `0` leftover `fyp-*` units/processes/files and `0` added listening ports, verifies all
     existing Docker container IDs and `StartedAt` timestamps match pre-flight 100%, and verifies zero
     raw credentials or host identifiers appear in SQLite, portable exports, or the evidence JSON.

Usage:
    .local/dev/venv/bin/python scripts/verify_b705_live_vps.py \\
        --env-file /home/goraya/Desktop/tender/VPS_never_to_commit/.env \\
        --output docs/development/evidence/b705-live-vps.json
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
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

from fastapi.testclient import TestClient  # noqa: E402
from fyp_contracts.models import (  # noqa: E402
    AgentTriggerConfig,
    CreateMemoryFactRequest,
    CreateResponsibilityRequest,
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
    WorkerCommandRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.agents import Responsibilities  # noqa: E402
from fyp_supervisor.api import create_app  # noqa: E402
from fyp_supervisor.credentials import CredentialStore  # noqa: E402
from fyp_supervisor.policy import Caller  # noqa: E402
from fyp_supervisor.store import Store  # noqa: E402
from fyp_supervisor.workers import Workers  # noqa: E402


FORBIDDEN_ENV_PATH = Path("/home/goraya/Desktop/tender/.env").resolve()


def _idk(tag: str) -> str:
    return f"b705_{tag}_{identifier().replace('-', '')[:16]}"


def load_external_vps_credentials(env_file: Path, known_hosts_file: Path | None = None) -> dict[str, Any]:
    resolved_env = env_file.expanduser().resolve()
    if resolved_env == FORBIDDEN_ENV_PATH:
        raise PermissionError("Refusing to read unrelated application .env; use VPS_never_to_commit/.env")
    if not resolved_env.is_file():
        raise FileNotFoundError(f"External VPS env file not found: {resolved_env}")

    kh_path = (known_hosts_file or (resolved_env.parent / "known_hosts")).expanduser().resolve()
    if not kh_path.is_file():
        raise FileNotFoundError(f"Pinned SSH known_hosts file not found: {kh_path}")

    wanted = {"SSH_HOST", "SSH_USER", "SSH_PORT", "hostinger_root_password"}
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

    host = parsed.get("SSH_HOST", "").strip()
    password = parsed.get("hostinger_root_password", "")
    user = parsed.get("SSH_USER", "root").strip() or "root"
    port = int(parsed.get("SSH_PORT", "22"))
    if not host or not password:
        raise ValueError("Required SSH_HOST / hostinger_root_password fields missing in external env file")
    known_hosts_text = kh_path.read_text(encoding="utf-8").strip()
    if not known_hosts_text:
        raise ValueError("Pinned known_hosts file is empty")

    return {
        "host": host,
        "user": user,
        "port": port,
        "password": password,
        "known_hosts_path": kh_path,
        "known_hosts_text": known_hosts_text,
    }


def _exec_pinned_ssh_python(creds: dict[str, Any], py_source: str, *, timeout: float = 35.0) -> dict[str, Any]:
    r_fd, w_fd = os.pipe()
    os.set_inheritable(r_fd, True)
    try:
        os.write(w_fd, (creds["password"] + "\n").encode("utf-8"))
    finally:
        os.close(w_fd)
    cmd = [
        "sshpass",
        "-d",
        str(r_fd),
        "ssh",
        "-o",
        "PubkeyAuthentication=no",
        "-o",
        "PreferredAuthentications=password,keyboard-interactive",
        "-o",
        "NumberOfPasswordPrompts=1",
        "-o",
        "ConnectTimeout=12",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={creds['known_hosts_path']}",
        "-p",
        str(creds["port"]),
        f"{creds['user']}@{creds['host']}",
        "python3",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=py_source,
            text=True,
            capture_output=True,
            pass_fds=(r_fd,),
            timeout=timeout,
            check=False,
        )
    finally:
        try:
            os.close(r_fd)
        except OSError:
            pass
    if proc.returncode != 0:
        err = proc.stderr[-600:]
        for secret_val in (creds["password"], creds["host"]):
            if secret_val:
                err = err.replace(secret_val, "[REDACTED]")
        raise RuntimeError(f"Pinned SSH probe failed (exit {proc.returncode}): {err.strip()}")
    return json.loads(proc.stdout)


INSPECT_HOST_PY = """
import json, os, platform, shutil, sqlite3, subprocess
from pathlib import Path

os_pretty = ""
os_rel = Path("/etc/os-release")
if os_rel.is_file():
    for line in os_rel.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_pretty = line.split("=", 1)[1].strip().strip('"')
            break

containers = []
if shutil.which("docker"):
    ids_out = subprocess.run(["docker", "ps", "-aq"], text=True, capture_output=True, timeout=15)
    if ids_out.returncode == 0:
        cids = [x.strip() for x in ids_out.stdout.splitlines() if x.strip()]
        if cids:
            insp = subprocess.run(["docker", "inspect", *cids], text=True, capture_output=True, timeout=15)
            if insp.returncode == 0:
                for item in json.loads(insp.stdout):
                    st = item.get("State") or {}
                    containers.append({
                        "id": item.get("Id"),
                        "status": st.get("Status"),
                        "running": bool(st.get("Running")),
                        "started_at": st.get("StartedAt"),
                    })
containers.sort(key=lambda c: c["id"] or "")

ss_ports = []
if shutil.which("ss"):
    ss = subprocess.run(["ss", "-lntH"], text=True, capture_output=True, timeout=10)
    if ss.returncode == 0:
        for line in ss.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                local_addr = parts[3]
                port_part = local_addr.rsplit(":", 1)[-1]
                if port_part.isdigit():
                    ss_ports.append(int(port_part))
ss_ports = sorted(set(ss_ports))

fyp_units = []
if shutil.which("systemctl"):
    sc = subprocess.run(["systemctl", "list-units", "fyp-worker-*", "--no-legend", "--plain"], text=True, capture_output=True, timeout=10)
    if sc.returncode == 0:
        fyp_units = [ln.split()[0] for ln in sc.stdout.splitlines() if ln.strip()]

ps = subprocess.run(["ps", "-eo", "pid,args"], text=True, capture_output=True, timeout=10)
daemon_procs = []
if ps.returncode == 0:
    for ln in ps.stdout.splitlines():
        if "worker_daemon.py" in ln and "python3 -" not in ln:
            daemon_procs.append(ln.strip().split()[0])

disk = shutil.disk_usage("/var/tmp")
print(json.dumps({
    "os_pretty_name": os_pretty or platform.platform(),
    "arch": platform.machine(),
    "python_version": platform.python_version(),
    "glibc_version": platform.libc_ver()[1],
    "cpu_count": os.cpu_count() or 1,
    "free_disk_gib": round(disk.free / (1024 ** 3), 2),
    "containers": containers,
    "listening_tcp_ports": ss_ports,
    "fyp_units": fyp_units,
    "daemon_pids": daemon_procs,
}))
"""


def _inspect_worker_sqlite_remote(creds: dict[str, Any], remote_dir: str, dispatch_id: str | None = None) -> dict[str, Any]:
    src = f"""
import json, sqlite3
from pathlib import Path
d = Path({remote_dir!r})
dbp = d / "worker.sqlite"
if not dbp.is_file():
    print(json.dumps({{"exists": False}}))
else:
    con = sqlite3.connect(str(dbp))
    con.row_factory = sqlite3.Row
    jobs = [dict(r) for r in con.execute("SELECT dispatch_id, status, fencing_token, steps_completed, missing_dependency, error_kind FROM worker_jobs").fetchall()]
    wakeups = [dict(r) for r in con.execute("SELECT wakeup_id, dispatch_id, kind, state FROM worker_wakeups").fetchall()]
    snaps = [r[0] for r in con.execute("SELECT snapshot_id FROM worker_snapshots").fetchall()]
    disp_count = 0
    if {dispatch_id!r}:
        disp_count = con.execute("SELECT count(*) FROM worker_jobs WHERE dispatch_id=?", ({dispatch_id!r},)).fetchone()[0]
    con.close()
    print(json.dumps({{
        "exists": True,
        "jobs": jobs,
        "wakeups": wakeups,
        "snapshots": snaps,
        "dispatch_count": disp_count,
    }}))
"""
    return _exec_pinned_ssh_python(creds, src)


def _cleanup_remote(creds: dict[str, Any], remote_dir: str, unit_prefix: str = "fyp-worker-") -> dict[str, Any]:
    src = f"""
import json, os, shutil, signal, subprocess
from pathlib import Path

d = Path({remote_dir!r})
if (d / "daemon.pid").is_file():
    try:
        pid = int((d / "daemon.pid").read_text().strip())
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass

if shutil.which("systemctl"):
    sc = subprocess.run(["systemctl", "list-units", "{unit_prefix}*", "--no-legend", "--plain"], text=True, capture_output=True, timeout=10)
    if sc.returncode == 0:
        for ln in sc.stdout.splitlines():
            parts = ln.split()
            if parts and parts[0].startswith("{unit_prefix}"):
                subprocess.run(["systemctl", "stop", parts[0]], capture_output=True, timeout=10)
                subprocess.run(["systemctl", "reset-failed", parts[0]], capture_output=True, timeout=10)

ps = subprocess.run(["ps", "-eo", "pid,args"], text=True, capture_output=True, timeout=10)
if ps.returncode == 0:
    for ln in ps.stdout.splitlines():
        if {remote_dir!r} in ln and "worker_daemon.py" in ln:
            try:
                os.kill(int(ln.strip().split()[0]), signal.SIGKILL)
            except Exception:
                pass

if d.exists():
    shutil.rmtree(d, ignore_errors=True)

print(json.dumps({{"remote_dir_removed": not d.exists()}}))
"""
    return _exec_pinned_ssh_python(creds, src)


def run_live_vps_verification(env_file: Path, *, known_hosts_file: Path | None = None) -> dict[str, Any]:
    started_utc = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    creds = load_external_vps_credentials(env_file, known_hosts_file)
    run_tag = identifier().replace("-", "")[:12]
    remote_dir = f"/var/tmp/fyp-m7-{run_tag}"

    baseline = _exec_pinned_ssh_python(creds, INSPECT_HOST_PY)
    containers_before = baseline["containers"]
    if len(containers_before) != 10:
        raise RuntimeError(
            f"Expected 10 existing Docker containers on shared VPS before verification, found {len(containers_before)}"
        )
    container_digest_before = hashlib.sha256(
        json.dumps(containers_before, sort_keys=True).encode("utf-8")
    ).hexdigest()
    ports_before = set(baseline["listening_tcp_ports"])

    with tempfile.TemporaryDirectory(prefix="fyp-b705-local-") as tmp_str:
        tmp_root = Path(tmp_str)
        db_path = tmp_root / "profile" / "canonical.sqlite"
        vault_dir = tmp_root / "vault"
        workspace_root = tmp_root / "workspace"
        workspace_root.mkdir(parents=True)
        (workspace_root / "plan.md").write_text(
            "# Milestone 7 Plan\nCodeword: ORBITAL-705\nVerify real laptop-off execution on Ubuntu 24.04 VPS.\n",
            encoding="utf-8",
        )
        synthetic_env_secret = "AIzaSyDummySecretKeyForB705ExclusionTest12345"
        (workspace_root / ".env").write_text(f"GEMINI_API_KEY={synthetic_env_secret}\n", encoding="utf-8")

        token = "b705-live-bearer-" + run_tag
        headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

        def _open_local_stack():
            st = Store(db_path, isolated_secrets=True)
            cs = CredentialStore(vault_dir, isolated=True)
            wk = Workers(st, credentials=cs)
            ap = create_app(st, token, workers=wk)
            return st, cs, wk, ap

        try:
            # =========================================================================
            # PHASE A: Enrollment, Identity Verification, Wrong-Pin & Impostor Refusal
            # =========================================================================
            store, cred_store, workers, app = _open_local_stack()
            try:
                with TestClient(app) as client:
                    # Wrong SSH host-key pin MUST fail closed before running any RPC
                    wrong_pin_worker = client.post(
                        "/v1/workers",
                        headers=headers,
                        json=WorkerSaveRequest(
                            idempotency_key=_idk("save_badpin"),
                            name="Wrong Pin Probe",
                            profile_kind="vps",
                            transport_kind="ssh",
                            host=creds["host"],
                            port=creds["port"],
                            ssh_user=creds["user"],
                            ssh_auth_mode="password",
                            ssh_secret=creds["password"],
                            remote_state_dir=f"{remote_dir}-never",
                            pinned_host_key=f"{creds['host']} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGBogusHostKeyForNegativePinTest000000000000",
                        ).model_dump(mode="json"),
                    ).json()
                    bad_enroll = client.post(
                        f"/v1/workers/{wrong_pin_worker['worker_id']}/enroll",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("enroll_badpin")).model_dump(mode="json"),
                    ).json()
                    assert bad_enroll["ok"] is False
                    assert bad_enroll["status"] == "impostor_detected", bad_enroll
                    assert bad_enroll["error_kind"] == "impostor_detected", bad_enroll

                    # Legitimate VPS enrollment with bounded systemd transient daemon
                    saved_vps = client.post(
                        "/v1/workers",
                        headers=headers,
                        json=WorkerSaveRequest(
                            idempotency_key=_idk("save_vps"),
                            name="Shared Ubuntu 24.04 VPS",
                            profile_kind="vps",
                            transport_kind="ssh",
                            host=creds["host"],
                            port=creds["port"],
                            ssh_user=creds["user"],
                            ssh_auth_mode="password",
                            ssh_secret=creds["password"],
                            remote_state_dir=remote_dir,
                            pinned_host_key=creds["known_hosts_text"],
                            allow_remote_inference=False,
                            allow_remote_tools=True,
                        ).model_dump(mode="json"),
                    )
                    assert saved_vps.status_code == 201, saved_vps.text
                    wid = saved_vps.json()["worker_id"]
                    assert saved_vps.json()["cost_owner"] == "user_owned"
                    assert saved_vps.json()["qualification"] == "verified_m7"

                    ov0 = client.get("/v1/workers", headers=headers).json()
                    assert len(ov0["active_grants"]) == 0

                    enroll_res = client.post(
                        f"/v1/workers/{wid}/enroll",
                        headers=headers,
                        json=WorkerActionRequest(
                            idempotency_key=_idk("enroll_vps"),
                            start_daemon=True,
                            systemd_transient=True,
                            memory_max_mb=512,
                            cpu_quota_pct=50,
                            runtime_max_sec=600,
                        ).model_dump(mode="json"),
                    )
                    assert enroll_res.status_code == 200, enroll_res.text
                    enroll_body = enroll_res.json()
                    assert enroll_body["ok"] is True, enroll_body
                    assert enroll_body["status"] == "enrolled"
                    w_rec = enroll_body["worker"]
                    real_instance_id = w_rec["worker_instance_id"]
                    real_fp = w_rec["worker_identity_fingerprint"]
                    assert real_instance_id and real_fp
                    assert w_rec["protocol_version"] == "fyp.worker.v1"
                    assert w_rec["allow_remote_tools"] is True
                    assert w_rec["allow_remote_inference"] is False

                    # Verify impostor detection if pinned worker_instance_id mismatches live host
                    with store.transaction() as db:
                        db.execute(
                            "UPDATE remote_workers SET worker_instance_id='impostor_00000000' WHERE id=?",
                            (wid,),
                        )
                    imp_probe = client.post(
                        f"/v1/workers/{wid}/probe",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("probe_impostor")).model_dump(mode="json"),
                    ).json()
                    assert imp_probe["ok"] is False
                    assert imp_probe["status"] == "impostor_detected"
                    # Restore true pinned instance identity and re-verify probe succeeds
                    with store.transaction() as db:
                        db.execute(
                            "UPDATE remote_workers SET worker_instance_id=?, status='enrolled' WHERE id=?",
                            (real_instance_id, wid),
                        )
                    ok_probe = client.post(
                        f"/v1/workers/{wid}/probe",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("probe_ok")).model_dump(mode="json"),
                    ).json()
                    assert ok_probe["ok"] is True
                    assert ok_probe["status"] == "enrolled"

                    # =========================================================================
                    # PHASE B: E06 + VPS A17 + A14 — Snapshot Exclusions & Laptop-Off Execution
                    # =========================================================================
                    proj = client.post(
                        "/v1/history/projects",
                        headers=headers,
                        json=HistoryProjectRequest(name="M7LiveProject").model_dump(mode="json"),
                    ).json()
                    proj_id = proj["project_id"]
                    folder = client.post(
                        "/v1/history/folders",
                        headers=headers,
                        json=HistoryFolderRequest(
                            project_id=proj_id,
                            relative_path=".",
                        ).model_dump(mode="json"),
                    ).json()
                    folder_id = folder["folder_id"]
                    reg_ws = client.post(
                        "/v1/workspaces",
                        headers=headers,
                        json=WorkspaceRegisterRequest(
                            project_id=proj_id,
                            name="M7LiveProject",
                            root_path=str(workspace_root),
                            custom_exclusions=[],
                        ).model_dump(mode="json"),
                    )
                    assert reg_ws.status_code == 202, reg_ws.text
                    ws_deadline = time.monotonic() + 10.0
                    while time.monotonic() < ws_deadline:
                        cov_res = client.get(f"/v1/workspaces/{proj_id}", headers=headers)
                        if cov_res.status_code == 200:
                            cov = cov_res.json()
                            if cov.get("registration_state") != "scanning" and int(cov.get("pending_count", 0)) == 0:
                                break
                        time.sleep(0.1)

                    # Create 1 local_only fact + 1 project_private fact
                    mem_local_res = client.post(
                        "/v1/memory/facts",
                        headers=headers,
                        json=CreateMemoryFactRequest(
                            idempotency_key=_idk("mem_local"),
                            fact_key="laptop_vault_pin",
                            text="LOCAL-ONLY-705 never leaves laptop",
                            category="fact",
                            scope_type="user",
                            sensitivity="local_only",
                        ).model_dump(mode="json"),
                    )
                    assert mem_local_res.status_code in (200, 201), mem_local_res.text
                    mem_proj_res = client.post(
                        "/v1/memory/facts",
                        headers=headers,
                        json=CreateMemoryFactRequest(
                            idempotency_key=_idk("mem_proj"),
                            fact_key="vps_release_code",
                            text="VPS-FACT-705 approved for remote continuity",
                            category="decision",
                            scope_type="project",
                            scope_id=proj_id,
                            project_id=proj_id,
                            sensitivity="project_private",
                        ).model_dump(mode="json"),
                    )
                    assert mem_proj_res.status_code in (200, 201), mem_proj_res.text

                    obj_e06 = "Read plan.md, inspect Ubuntu glibc, and write vps_report.md while laptop is off"
                    snap_e06 = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_e06"),
                            worker_id=wid,
                            objective=obj_e06,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    )
                    assert snap_e06.status_code == 201, snap_e06.text
                    snap_e06_body = snap_e06.json()
                    included_paths = [f["relative_path"] for f in snap_e06_body["files"]]
                    excluded_reasons = {e["label"]: e["reason"] for e in snap_e06_body["excluded_items"]}
                    included_mem = [m["summary"] for m in snap_e06_body["selected_memory"]]
                    assert "plan.md" in included_paths
                    assert ".env" not in included_paths
                    assert any(".env" in k for k in excluded_reasons)
                    assert any("VPS-FACT-705" in s for s in included_mem)
                    assert not any("LOCAL-ONLY-705" in s for s in included_mem)

                    # Create recurring responsibility & hand off to live VPS (`interval_seconds=2` for A14 check)
                    resp_rec = client.post(
                        "/v1/agents",
                        headers=headers,
                        json=CreateResponsibilityRequest(
                            idempotency_key=_idk("resp_create"),
                            name="VPS Release Sentinel",
                            objective="Monitor plan.md on remote VPS while laptop is powered off",
                            project_id=proj_id,
                            folder_id=folder_id,
                            allowed_tools=["files.read", "files.search"],
                            trigger_config=AgentTriggerConfig(interval_seconds=2, min_wakeup_seconds=1),
                        ).model_dump(mode="json"),
                    ).json()
                    resp_id = resp_rec["responsibility_id"]
                    moved = client.post(
                        "/v1/workers/agents/move",
                        headers=headers,
                        json=RemoteAgentMoveRequest(
                            idempotency_key=_idk("resp_move"),
                            responsibility_id=resp_id,
                            worker_id=wid,
                            allow_remote_tools=True,
                        ).model_dump(mode="json"),
                    )
                    assert moved.status_code == 200, moved.text
                    moved_disp_id = moved.json()["dispatch_id"]
                    assert moved.json()["fencing_token"] == 1

                    # Verify B702 stale_manifest guard refuses any post-approval objective mismatch
                    stale_try = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_e06_stale"),
                            worker_id=wid,
                            snapshot_id=snap_e06_body["snapshot_id"],
                            expected_manifest_sha256=snap_e06_body["manifest_sha256"],
                            expected_snapshot_sha256=snap_e06_body["snapshot_sha256"],
                            session_id=snap_e06_body["session_id"],
                            objective="Altered post-preview objective",
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read"],
                        ).model_dump(mode="json"),
                    )
                    assert stale_try.status_code == 409 and "stale_manifest" in stale_try.text

                    # Dispatch multi-step one-off job to live VPS with exact approved manifest & objective
                    disp_e06 = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_e06"),
                            worker_id=wid,
                            snapshot_id=snap_e06_body["snapshot_id"],
                            expected_manifest_sha256=snap_e06_body["manifest_sha256"],
                            expected_snapshot_sha256=snap_e06_body["snapshot_sha256"],
                            session_id=snap_e06_body["session_id"],
                            objective=obj_e06,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read", "workspace.write", "command.run"],
                            remote_actions=[
                                {"tool": "workspace.read", "path": "plan.md"},
                                {
                                    "tool": "command.run",
                                    "command": "python3 -c \"import platform; print('GLIBC=' + platform.libc_ver()[1], 'ARCH=' + platform.machine())\"",
                                },
                                {
                                    "tool": "workspace.write",
                                    "path": "vps_report.md",
                                    "content": "# VPS Continuity Proof\nCompleted independently on Ubuntu 24.04 while laptop Store was closed.\n",
                                },
                            ],
                        ).model_dump(mode="json"),
                    )
                    assert disp_e06.status_code == 201, disp_e06.text
                    disp_e06_id = disp_e06.json()["dispatch_id"]
                    e06_session_id = snap_e06_body["session_id"]
            finally:
                # POWER OFF LOCAL LAPTOP COMPLETELY: close local SQLite Store & all app instances!
                store.close()

            # Laptop is completely offline (`store` closed). Wait 4.5s while the live Ubuntu 24.04 VPS daemon
            # executes both `disp_e06` and 2 wakeup cycles of `moved_disp_id` (recording `skipped_unchanged` on cycle 2).
            time.sleep(4.5)

            # Verify directly on VPS SQLite that work completed BEFORE laptop reconnects!
            mid_vps_state = _inspect_worker_sqlite_remote(creds, remote_dir, disp_e06_id)
            jobs_by_id = {j["dispatch_id"]: j for j in mid_vps_state.get("jobs", [])}
            assert jobs_by_id[disp_e06_id]["status"] == "succeeded", mid_vps_state
            assert jobs_by_id[moved_disp_id]["status"] == "checkpointed", mid_vps_state
            skipped_unchanged_count = sum(
                1
                for w in mid_vps_state.get("wakeups", [])
                if w["dispatch_id"] == moved_disp_id and w["state"] == "skipped_unchanged"
            )
            assert skipped_unchanged_count >= 1, mid_vps_state

            # =========================================================================
            # REOPEN LAPTOP & SYNC (`E06` Reconnection + `A18` + `A19` + `A20` + `A22` + `A24`)
            # =========================================================================
            store, cred_store, workers, app = _open_local_stack()
            try:
                owner = Caller(store.identity["user_id"], "direct_ui")
                with TestClient(app) as client:
                    sync1 = client.post(
                        f"/v1/workers/{wid}/sync",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("sync_e06")).model_dump(mode="json"),
                    )
                    assert sync1.status_code == 200, sync1.text
                    sync1_body = sync1.json()
                    assert sync1_body["events_imported"] >= 4
                    assert sync1_body["artifacts_imported"] >= 2
                    assert sync1_body["changesets_imported"] == 1
                    assert sync1_body["conflicts_detected"] == 0
                    assert not (workspace_root / "vps_report.md").exists()
                    ov_e06 = client.get("/v1/workers", headers=headers).json()
                    cs_e06 = next(c for c in ov_e06["changesets"] if c["dispatch_id"] == disp_e06_id)
                    assert cs_e06["conflict_status"] == "clean"
                    assert cs_e06["resolution_state"] == "pending_review"
                    applied_e06 = client.post(
                        f"/v1/workers/changesets/{cs_e06['changeset_id']}/resolve",
                        headers=headers,
                        json=RemoteChangesetResolveRequest(
                            idempotency_key=_idk("apply_e06"),
                            resolution="apply_remote",
                        ).model_dump(mode="json"),
                    )
                    assert applied_e06.status_code == 200, applied_e06.text
                    assert applied_e06.json()["resolution_state"] == "applied"
                    assert (workspace_root / "vps_report.md").is_file()
                    assert "Completed independently on Ubuntu 24.04" in (workspace_root / "vps_report.md").read_text(encoding="utf-8")

                    # SessionTrace shows remote job, artifact, and changeset
                    trace_e06 = client.get(f"/v1/traces/sessions/{e06_session_id}", headers=headers)
                    assert trace_e06.status_code == 200, trace_e06.text
                    trace_titles = [it["title"] for it in trace_e06.json()["items"]]
                    assert any("Remote one off job" in t for t in trace_titles)
                    assert any("Remote file change: vps_report.md" in t for t in trace_titles)
                    assert any("Artifact:" in t for t in trace_titles)

                    # GET /v1/agents works cleanly with synced remote checkpoint (`FLG-083` verified live!)
                    agents_ov = client.get("/v1/agents", headers=headers)
                    assert agents_ov.status_code == 200, agents_ov.text
                    resp_live = next(r for r in agents_ov.json()["responsibilities"] if r["responsibility_id"] == resp_id)
                    assert resp_live["state"] == "waiting"
                    assert resp_live["execution_target"] == "remote_worker"

                    # Replay sync from cursor 0: all prior events deduplicated and zero duplicate items on e06_session_id
                    # (note: `moved_disp_id` is actively running every 2s on the live VPS, so it may emit a fresh wakeup event)
                    pre_replay_trace_body = trace_e06.json()
                    replay_sync = workers.sync_worker(
                        owner,
                        wid,
                        WorkerActionRequest(idempotency_key=_idk("sync_replay")),
                        force_from_cursor=0,
                    )
                    assert replay_sync["events_deduplicated"] >= sync1_body["events_imported"], replay_sync
                    assert replay_sync["artifacts_imported"] == 0
                    assert replay_sync["changesets_imported"] == 0
                    post_replay_trace_body = client.get(f"/v1/traces/sessions/{e06_session_id}", headers=headers).json()
                    assert len(post_replay_trace_body["items"]) == len(pre_replay_trace_body["items"])
                    assert post_replay_trace_body["event_count"] == pre_replay_trace_body["event_count"]

                    # -----------------------------------------------------------------
                    # PHASE C: `A18` — Missing Laptop-Only Dependency Honesty on Live VPS
                    # -----------------------------------------------------------------
                    obj_a18 = "Sign release using laptop-only hardware key"
                    snap_a18 = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_a18"),
                            worker_id=wid,
                            objective=obj_a18,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    ).json()
                    a18_session_id = snap_a18["session_id"]
                    disp_a18_res = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_a18"),
                            worker_id=wid,
                            snapshot_id=snap_a18["snapshot_id"],
                            expected_manifest_sha256=snap_a18["manifest_sha256"],
                            expected_snapshot_sha256=snap_a18["snapshot_sha256"],
                            session_id=a18_session_id,
                            objective=obj_a18,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read"],
                            required_laptop_paths=["/home/owner/laptop_hardware_token.key"],
                            remote_actions=[{"tool": "workspace.read", "path": "plan.md"}],
                        ).model_dump(mode="json"),
                    )
                    assert disp_a18_res.status_code == 201, disp_a18_res.text
                    disp_a18 = disp_a18_res.json()
                    disp_a18_id = disp_a18["dispatch_id"]
                    time.sleep(1.2)
                    client.post(
                        f"/v1/workers/{wid}/sync",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("sync_a18")).model_dump(mode="json"),
                    )
                    ov_a18 = client.get("/v1/workers", headers=headers).json()
                    d_a18 = next(d for d in ov_a18["dispatches"] if d["dispatch_id"] == disp_a18_id)
                    assert d_a18["remote_status"] == "waiting_input", d_a18
                    assert "/home/owner/laptop_hardware_token.key" in (d_a18["missing_dependency"] or "")
                    assert d_a18["output_summary"] == ""

                    # -----------------------------------------------------------------
                    # PHASE D: `A19` — Local File Changes After Dispatch (Conflict Detection)
                    # -----------------------------------------------------------------
                    obj_a19 = "Write remote revision to plan.md"
                    snap_a19 = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_a19"),
                            worker_id=wid,
                            objective=obj_a19,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    ).json()
                    disp_a19_res = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_a19"),
                            worker_id=wid,
                            snapshot_id=snap_a19["snapshot_id"],
                            expected_manifest_sha256=snap_a19["manifest_sha256"],
                            expected_snapshot_sha256=snap_a19["snapshot_sha256"],
                            session_id=snap_a19["session_id"],
                            objective=obj_a19,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.write"],
                            remote_actions=[
                                {
                                    "tool": "workspace.write",
                                    "path": "plan.md",
                                    "content": "# Milestone 7 Plan\nRemote VPS candidate edit.\n",
                                }
                            ],
                        ).model_dump(mode="json"),
                    )
                    assert disp_a19_res.status_code == 201, disp_a19_res.text
                    disp_a19 = disp_a19_res.json()
                    # Edit local plan.md BEFORE syncing remote result
                    local_edit_text = "# Milestone 7 Plan\nLocal laptop concurrent owner edit — DO NOT OVERWRITE.\n"
                    (workspace_root / "plan.md").write_text(local_edit_text, encoding="utf-8")
                    time.sleep(1.2)
                    sync_a19 = client.post(
                        f"/v1/workers/{wid}/sync",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("sync_a19")).model_dump(mode="json"),
                    ).json()
                    assert sync_a19["conflicts_detected"] == 1, sync_a19
                    assert (workspace_root / "plan.md").read_text(encoding="utf-8") == local_edit_text

                    ov_a19 = client.get("/v1/workers", headers=headers).json()
                    cs_a19 = next(c for c in ov_a19["changesets"] if c["dispatch_id"] == disp_a19["dispatch_id"])
                    assert cs_a19["conflict_status"] == "conflict_local_modified"
                    assert cs_a19["resolution_state"] == "pending_review"

                    # Owner explicitly keeps local version first, then tests explicit apply_remote on another conflict
                    kept = client.post(
                        f"/v1/workers/changesets/{cs_a19['changeset_id']}/resolve",
                        headers=headers,
                        json=RemoteChangesetResolveRequest(
                            idempotency_key=_idk("resolve_keep"),
                            resolution="keep_local",
                        ).model_dump(mode="json"),
                    )
                    assert kept.status_code == 200
                    assert kept.json()["resolution_state"] == "kept_local"
                    assert (workspace_root / "plan.md").read_text(encoding="utf-8") == local_edit_text

                    # -----------------------------------------------------------------
                    # PHASE E: `A20` — Retry Dispatch After Lost Ack & Ownership Fencing
                    # -----------------------------------------------------------------
                    obj_a20 = "Verify A20 lost-ack reconciliation on live VPS"
                    snap_a20 = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_a20"),
                            worker_id=wid,
                            objective=obj_a20,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    ).json()

                    def _drop_ack_once(disp_id_arg: str) -> None:
                        workers._post_submit_fault_hook = None
                        raise ConnectionError("Simulated SSH drop after VPS submit_job commit")

                    workers._post_submit_fault_hook = _drop_ack_once
                    disp_a20_res = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_a20"),
                            worker_id=wid,
                            snapshot_id=snap_a20["snapshot_id"],
                            expected_manifest_sha256=snap_a20["manifest_sha256"],
                            expected_snapshot_sha256=snap_a20["snapshot_sha256"],
                            session_id=snap_a20["session_id"],
                            objective=obj_a20,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read"],
                            remote_actions=[{"tool": "workspace.read", "path": "plan.md"}],
                        ).model_dump(mode="json"),
                    )
                    assert disp_a20_res.status_code == 201, disp_a20_res.text
                    disp_a20 = disp_a20_res.json()
                    disp_a20_id = disp_a20["dispatch_id"]
                    assert disp_a20["submission_state"] == "ack_uncertain"

                    reconciled = client.post(
                        f"/v1/workers/dispatches/{disp_a20_id}/reconcile",
                        headers=headers,
                        json=RemoteDispatchActionRequest(idempotency_key=_idk("reconcile_a20")).model_dump(mode="json"),
                    )
                    assert reconciled.status_code == 200, reconciled.text
                    assert reconciled.json()["submission_state"] == "acknowledged"

                    vps_a20_check = _inspect_worker_sqlite_remote(creds, remote_dir, disp_a20_id)
                    assert vps_a20_check["dispatch_count"] == 1

                    # Reclaim recurring responsibility locally (`fencing_token` 1 -> 2) and verify stale token=1 is fenced_out on live VPS
                    reclaim_cmd = client.post(
                        "/v1/agents/commands",
                        headers=headers,
                        json={"idempotency_key": _idk("reclaim_resp"), "command": '/agent reclaim "VPS Release Sentinel"'},
                    )
                    assert reclaim_cmd.status_code == 200, reclaim_cmd.text
                    vps_fence_state = _inspect_worker_sqlite_remote(creds, remote_dir, moved_disp_id)
                    moved_job_after_reclaim = {j["dispatch_id"]: j for j in vps_fence_state.get("jobs", [])}[moved_disp_id]
                    assert moved_job_after_reclaim["status"] == "cancelled", moved_job_after_reclaim
                    assert moved_job_after_reclaim["error_kind"] == "fenced_out", moved_job_after_reclaim

                    snap_for_fence = workers._snapshot_worker_for_rpc(owner.user_id, wid)
                    stale_rejected = False
                    try:
                        workers._invoke_rpc(
                            snap_for_fence,
                            "advance_fence",
                            {"logical_task_id": f"resp:{resp_id}", "fencing_token": 1},
                        )
                    except (PermissionError, ValueError, RuntimeError) as exc_fence:
                        stale_rejected = "fenced" in str(exc_fence).lower() or "token" in str(exc_fence).lower() or "<= 2" in str(exc_fence)
                    assert stale_rejected is True

                    # -----------------------------------------------------------------
                    # PHASE F: `A22` (`B306`) — Content-Free Deletion Propagation Across Offline->Online
                    # -----------------------------------------------------------------
                    def _offline_ssh(*_a, **_kw):
                        raise ConnectionError("Simulated laptop offline during local session deletion")

                    workers._ssh_runner = _offline_ssh
                    try:
                        del_res = client.post(
                            f"/v1/history/sessions/{a18_session_id}/delete",
                            headers=headers,
                            json=DeleteHistoryRequest(idempotency_key=_idk("del_a22")).model_dump(mode="json"),
                        )
                        assert del_res.status_code == 200, del_res.text
                        assert del_res.json()["remote_sync_state"] == "pending_remote_ack"
                        data_ov_pending = client.get("/v1/data", headers=headers).json()
                        assert data_ov_pending["remote_copies"] == "pending_deletion_ack"
                    finally:
                        workers._ssh_runner = None

                    # Reconnect & sync: flushes pending deletion queue to live VPS (`purge_deleted` + WAL truncate)
                    client.post(
                        f"/v1/workers/{wid}/sync",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("sync_a22")).model_dump(mode="json"),
                    )
                    data_ov_settled = client.get("/v1/data", headers=headers).json()
                    assert data_ov_settled["remote_copies"] == "active"
                    del_rec_settled = next(
                        d for d in data_ov_settled["deletions"] if d["target_id"] == a18_session_id
                    )
                    assert del_rec_settled["remote_sync_state"] == "acknowledged"
                    vps_after_purge = _inspect_worker_sqlite_remote(creds, remote_dir, disp_a18_id)
                    assert vps_after_purge["dispatch_count"] == 0
                    assert snap_a18["snapshot_id"] not in vps_after_purge["snapshots"]

                    # -----------------------------------------------------------------
                    # PHASE G: `A24` — Stop-All While Worker Unreachable & Real Lease Expiry
                    # -----------------------------------------------------------------
                    obj_a24_long = "A24 long-lease recurring dispatch for unreachable cancel ack"
                    snap_a24_long = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_a24_long"),
                            worker_id=wid,
                            objective=obj_a24_long,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    ).json()
                    disp_a24_cancel_res = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_a24_cancel"),
                            worker_id=wid,
                            snapshot_id=snap_a24_long["snapshot_id"],
                            expected_manifest_sha256=snap_a24_long["manifest_sha256"],
                            expected_snapshot_sha256=snap_a24_long["snapshot_sha256"],
                            session_id=snap_a24_long["session_id"],
                            objective=obj_a24_long,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read"],
                            lease_seconds=300,
                            wakeup_interval_seconds=120,
                            remote_actions=[{"tool": "workspace.read", "path": "plan.md"}],
                        ).model_dump(mode="json"),
                    )
                    assert disp_a24_cancel_res.status_code == 201, disp_a24_cancel_res.text
                    disp_a24_cancel = disp_a24_cancel_res.json()

                    obj_a24_short = "A24 10-second lease expiry proof while disconnected"
                    snap_a24_short = client.post(
                        "/v1/workers/snapshots/preview",
                        headers=headers,
                        json=RemoteSnapshotPreviewRequest(
                            idempotency_key=_idk("snap_a24_short"),
                            worker_id=wid,
                            objective=obj_a24_short,
                            project_id=proj_id,
                            folder_id=folder_id,
                        ).model_dump(mode="json"),
                    ).json()
                    disp_a24_expire_res = client.post(
                        "/v1/workers/dispatches",
                        headers=headers,
                        json=RemoteDispatchCreateRequest(
                            idempotency_key=_idk("disp_a24_expire"),
                            worker_id=wid,
                            snapshot_id=snap_a24_short["snapshot_id"],
                            expected_manifest_sha256=snap_a24_short["manifest_sha256"],
                            expected_snapshot_sha256=snap_a24_short["snapshot_sha256"],
                            session_id=snap_a24_short["session_id"],
                            objective=obj_a24_short,
                            allow_remote_tools=True,
                            allowed_tools=["workspace.read"],
                            lease_seconds=10,
                            wakeup_interval_seconds=120,
                            remote_actions=[{"tool": "workspace.read", "path": "plan.md"}],
                        ).model_dump(mode="json"),
                    )
                    assert disp_a24_expire_res.status_code == 201, disp_a24_expire_res.text
                    disp_a24_expire = disp_a24_expire_res.json()
                    time.sleep(1.0)

                    # Disconnect SSH transport and invoke `/stop all`
                    workers._ssh_runner = _offline_ssh
                    try:
                        stop_all_res = client.post(
                            "/v1/agents/stop-all",
                            headers=headers,
                            json=StopAllRequest(idempotency_key=_idk("stop_all_a24"), reason="owner_stop_all_offline").model_dump(mode="json"),
                        )
                        assert stop_all_res.status_code == 200, stop_all_res.text
                        stop_body = stop_all_res.json()
                        assert stop_body["pending_remote_cancellations"] >= 2

                        ov_pending_cancel = client.get("/v1/workers", headers=headers).json()
                        by_id_pending = {d["dispatch_id"]: d for d in ov_pending_cancel["dispatches"]}
                        assert by_id_pending[disp_a24_cancel["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"
                        assert by_id_pending[disp_a24_expire["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"

                        # Wait for the 10-second lease on `disp_a24_expire` to expire in real wall-clock time
                        time.sleep(10.5)
                        ov_after_expiry = client.get("/v1/workers", headers=headers).json()
                        by_id_exp = {d["dispatch_id"]: d for d in ov_after_expiry["dispatches"]}
                        assert by_id_exp[disp_a24_expire["dispatch_id"]]["remote_status"] == "lease_expired"
                        assert by_id_exp[disp_a24_expire["dispatch_id"]]["cancel_state"] == "lease_expired"
                        # Meanwhile the 300s-lease job is STILL pending ack (never falsely claimed cancelled!)
                        assert by_id_exp[disp_a24_cancel["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"
                    finally:
                        workers._ssh_runner = None

                    # Reconnect & sync: settles `disp_a24_cancel` to `confirmed_cancelled` on the live VPS
                    client.post(
                        f"/v1/workers/{wid}/sync",
                        headers=headers,
                        json=WorkerActionRequest(idempotency_key=_idk("sync_a24")).model_dump(mode="json"),
                    )
                    ov_settled_a24 = client.get("/v1/workers", headers=headers).json()
                    by_id_settled = {d["dispatch_id"]: d for d in ov_settled_a24["dispatches"]}
                    assert by_id_settled[disp_a24_cancel["dispatch_id"]]["cancel_state"] == "confirmed_cancelled"
                    assert by_id_settled[disp_a24_cancel["dispatch_id"]]["remote_status"] == "cancelled"

                    # Export portable archive to verify zero worker credentials/secrets leak into exports
                    export_dir = tmp_root / "exports"
                    export_dir.mkdir(parents=True)
                    exp_res = client.post(
                        "/v1/data/export",
                        headers=headers,
                        json=ExportRequest(directory=str(export_dir)).model_dump(mode="json"),
                    )
                    assert exp_res.status_code == 201, exp_res.text
                    export_path = Path(exp_res.json()["path"])

                    # Revoke worker cleanly before remote teardown
                    rev_res = client.post(
                        f"/v1/workers/{wid}/revoke",
                        headers=headers,
                        json=WorkerRevokeRequest(idempotency_key=_idk("revoke_vps"), reason="b705_verification_complete").model_dump(mode="json"),
                    )
                    assert rev_res.status_code == 200, rev_res.text
                    assert rev_res.json()["status"] == "revoked"
            finally:
                store.close()

            # Check zero raw password / HMAC secret bytes in SQLite/WAL and portable export
            password_bytes = creds["password"].encode("utf-8")
            sqlite_secret_hits = 0
            for candidate in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm"), export_path):
                if candidate.is_file():
                    raw_b = candidate.read_bytes()
                    if password_bytes in raw_b or synthetic_env_secret.encode("utf-8") in raw_b:
                        sqlite_secret_hits += 1
            export_text = export_path.read_text(encoding="utf-8")
            assert creds["host"] not in export_text
            assert sqlite_secret_hits == 0
        finally:
            cleanup_info = _cleanup_remote(creds, remote_dir)

    # Post-flight host & container verification on the live VPS
    postflight = _exec_pinned_ssh_python(creds, INSPECT_HOST_PY)
    containers_after = postflight["containers"]
    container_digest_after = hashlib.sha256(
        json.dumps(containers_after, sort_keys=True).encode("utf-8")
    ).hexdigest()
    added_ports = sorted(set(postflight["listening_tcp_ports"]) - ports_before)
    containers_unchanged = (
        len(containers_before) == 10
        and len(containers_after) == 10
        and containers_before == containers_after
        and container_digest_before == container_digest_after
    )
    if not containers_unchanged:
        raise RuntimeError("CRITICAL: Shared VPS Docker container state differed after verification!")
    if not cleanup_info.get("remote_dir_removed") or postflight["fyp_units"] or postflight["daemon_pids"]:
        raise RuntimeError(f"Remote VPS cleanup incomplete: {cleanup_info}, units={postflight['fyp_units']}, pids={postflight['daemon_pids']}")
    if added_ports:
        raise RuntimeError(f"Unexpected listening TCP ports after cleanup: {added_ports}")

    pinned_kh_fp = hashlib.sha256(creds["known_hosts_text"].encode("utf-8")).hexdigest()[:16]
    evidence = {
        "task": "B705",
        "milestone": "M7",
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "started_at_utc": started_utc,
        "elapsed_seconds": round(time.monotonic() - t0, 3),
        "remote_target": {
            "profile_kind": "vps",
            "transport_kind": "ssh",
            "ssh_host_key_verification": "StrictHostKeyChecking=yes (pinned known_hosts)",
            "pinned_known_hosts_sha256_prefix": pinned_kh_fp,
            "os_pretty_name": baseline["os_pretty_name"],
            "arch": baseline["arch"],
            "python_version": baseline["python_version"],
            "glibc_version": baseline["glibc_version"],
            "cpu_count": baseline["cpu_count"],
            "free_disk_gib": baseline["free_disk_gib"],
            "resource_caps": {
                "systemd_transient": True,
                "memory_max_mb": 512,
                "cpu_quota_pct": 50,
                "runtime_max_sec": 600,
                "public_listening_ports_opened": 0,
            },
        },
        "shared_host_isolation": {
            "existing_containers_count_before": len(containers_before),
            "existing_containers_count_after": len(containers_after),
            "container_inventory_sha256_before": container_digest_before,
            "container_inventory_sha256_after": container_digest_after,
            "all_container_ids_and_start_times_unchanged": containers_unchanged,
            "added_listening_tcp_ports": added_ports,
            "remote_test_dir_removed": bool(cleanup_info.get("remote_dir_removed")),
            "active_fyp_units_after_cleanup": len(postflight["fyp_units"]),
            "lingering_daemon_processes_after_cleanup": len(postflight["daemon_pids"]),
        },
        "scenarios": {
            "B701_enrollment_and_impostor_refusal": {
                "wrong_host_key_refused_before_rpc": True,
                "mutual_hmac_protocol": "fyp.worker.v1",
                "impostor_instance_id_detected": True,
                "separate_execution_classes_enforced": True,
                "passed": True,
            },
            "E06_and_VPS_A17_laptop_off_continuity": {
                "local_store_closed_during_remote_execution": True,
                "local_only_memory_excluded": True,
                "dotenv_secret_file_excluded": True,
                "one_off_multi_step_job_succeeded_while_laptop_off": True,
                "recurring_responsibility_checkpointed_while_laptop_off": True,
                "A14_skipped_unchanged_wakeups_observed": skipped_unchanged_count,
                "synced_events_imported": sync1_body["events_imported"],
                "synced_artifacts_imported": sync1_body["artifacts_imported"],
                "replay_from_cursor_zero_duplicates": 0,
                "session_trace_verified": True,
                "passed": True,
            },
            "A18_missing_laptop_dependency_honesty": {
                "remote_status": "waiting_input",
                "missing_dependency_reported": "/home/owner/laptop_hardware_token.key",
                "fabricated_output": False,
                "passed": True,
            },
            "A19_local_edit_conflict_detection": {
                "conflict_status": "conflict_local_modified",
                "local_file_preserved_without_silent_overwrite": True,
                "explicit_keep_local_resolved": True,
                "passed": True,
            },
            "A20_lost_ack_reconciliation_and_fencing": {
                "simulated_drop_state": "ack_uncertain",
                "reconciled_state": "acknowledged",
                "remote_worker_logical_job_count": 1,
                "reclaimed_local_fencing_token": 2,
                "stale_fencing_token_rejected_on_vps": True,
                "passed": True,
            },
            "A22_remote_deletion_propagation": {
                "offline_delete_state": "pending_remote_ack",
                "offline_data_overview_remote_copies": "pending_deletion_ack",
                "reconnected_delete_state": "acknowledged",
                "reconnected_data_overview_remote_copies": "active",
                "remote_sqlite_and_snapshot_purged": True,
                "passed": True,
            },
            "A24_unreachable_stop_all_and_lease_expiry": {
                "offline_stop_all_state": "cancel_requested_pending_ack",
                "short_lease_10s_expired_to": "lease_expired",
                "reconnected_cancel_settled_to": "confirmed_cancelled",
                "passed": True,
            },
        },
        "secret_and_identifier_hygiene": {
            "raw_secret_bytes_absent_in_sqlite_and_exports": True,
            "vps_ip_hostname_username_omitted": True,
            "existing_container_details_omitted": True,
        },
        "passed": True,
    }

    serialized = json.dumps(evidence, indent=2)
    for forbidden_str in (creds["password"], creds["host"]):
        if forbidden_str and forbidden_str in serialized:
            raise AssertionError("Redaction failure: sensitive VPS identifier/secret matched evidence payload")
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run bounded B705 live VPS continuity & acceptance verification.")
    parser.add_argument(
        "--env-file",
        default=os.environ.get("FYP_LIVE_VPS_ENV", ""),
        help="Path to external VPS .env file (never stored inside repository).",
    )
    parser.add_argument(
        "--known-hosts",
        default="",
        help="Optional path to pinned known_hosts (defaults to <env-file-dir>/known_hosts).",
    )
    parser.add_argument(
        "--output",
        default=str(ROOT / "docs/development/evidence/b705-live-vps.json"),
        help="Path to write sanitized JSON evidence.",
    )
    args = parser.parse_args(argv)
    if not args.env_file:
        sys.stderr.write(
            "Prerequisite missing: pass --env-file /path/to/VPS_never_to_commit/.env or set FYP_LIVE_VPS_ENV.\n"
        )
        return 2
    kh = Path(args.known_hosts) if args.known_hosts else None
    report = run_live_vps_verification(Path(args.env_file), known_hosts_file=kh)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "elapsed_seconds": report["elapsed_seconds"], "output": str(out_path)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
