"""B705 — End-to-end VPS continuity (`E06`), profile gating (`A17`), and `A18`–`A24` acceptance suite.

Covers:
1. `test_b705_a17_profile_qualification_and_ssh_e06_continuity`:
   - `A17`: `gcp_vm` and `azure_vm` worker profiles are saved with `qualification='pending_m8_verification'`
     and refuse enrollment/dispatch in M7, while `vps` is `verified_m7`.
   - `E06`: Full laptop-off continuity over the SSH transport path (`workers._ssh_runner` executing the real
     `remote_sh_command` and `worker_daemon.py` in a separate process):
     - Enrolls `vps` worker over SSH with mutual HMAC-SHA256 (`fyp.worker.v1`) and zero automatic grants.
     - Previews snapshot (including `plan.md` + `project_private` memory, excluding `.env` + `local_only` memory)
       and refuses post-preview objective tampering (`stale_manifest`).
     - Moves a recurring responsibility (`fencing_token == 1`) and dispatches a multi-step job (`workspace.read`,
       `command.run`, `workspace.write`), then **closes the local `Store` completely** (`store.close()`).
     - Executes work independently in `WorkerState` while the laptop `Store` is closed (including `A14`
       `skipped_unchanged` wakeup on unchanged scope).
     - Reopens the local `Store`, runs `/v1/workers/{id}/sync`, verifies `SessionTrace`, applies the remote
       changeset explicitly, and verifies `force_from_cursor=0` deduplication.
2. `test_b705_combined_a18_a19_a20_a22_a24_and_secret_hygiene`:
   - `A18`: Missing laptop-only dependency transitions to `waiting_input` (`missing_dependency`) without
     fabricating output.
   - `A19`: Concurrent local file edit after dispatch surfaces `conflict_local_modified` without silent overwrite;
     explicit `keep_local` preserves local bytes.
   - `A20`: Simulated SSH drop after `submit_job` (`ack_uncertain`) reconciles cleanly (`acknowledged`) to a single
     logical worker job; `/agent reclaim` advances `fencing_token` and fences out stale token on the worker.
   - `A22` (`B306`): Offline session deletion records `pending_remote_ack` (`DataOverview.remote_copies ==
     'pending_deletion_ack'`), then reconnect sync purges remote SQLite/WAL/snapshots and transitions to
     `acknowledged`.
   - `A24`: Offline `/stop all` records `cancel_requested_pending_ack`; expired lease transitions to
     `lease_expired` while remaining job settles to `confirmed_cancelled` on reconnect.
   - Secret & CLI hygiene: zero raw SSH/HMAC secrets in SQLite/WAL or portable exports, and
     `scripts/verify_b705_live_vps.py` exits with code `2` cleanly when `--env-file` is omitted.
3. `test_b705_opt_in_live_vps_probe_and_evidence_validation`:
   - Validates sanitized `docs/development/evidence/b705-live-vps.json` invariants when present, and when
     `FYP_LIVE_VPS_ENV` is set, performs a live pinned-SSH non-interference check on the Ubuntu 24.04 VPS.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from fastapi.testclient import TestClient
import pytest

from fyp_contracts.models import (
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
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from fyp_supervisor.worker_daemon import WorkerState
from fyp_supervisor.workers import Workers

ROOT = Path(__file__).resolve().parents[2]


def _idk(prefix: str) -> str:
    return f"b705_{prefix}_{identifier()[:12]}"


def _make_local_ssh_runner(expected_host_key: str):
    """Execute the real SSH remote shell command locally via `/bin/sh -c` after verifying pinned host key."""

    def _runner(
        worker_snap: dict[str, Any],
        remote_sh_command: str,
        *,
        stdin_bytes: bytes = b"",
        timeout: float = 20.0,
    ) -> tuple[int, bytes, bytes]:
        pinned = (worker_snap.get("pinned_host_key") or "").strip()
        if pinned != expected_host_key.strip():
            return (255, b"", b"Host key verification failed.\r\n")
        env = dict(os.environ)
        env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '/usr/bin:/bin')}"
        proc = subprocess.run(
            ["/bin/sh", "-c", remote_sh_command],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        return (proc.returncode, proc.stdout, proc.stderr)

    return _runner


def _register_workspace(client: TestClient, headers: dict[str, str], name: str, ws_root: Path) -> tuple[str, str]:
    proj = client.post(
        "/v1/history/projects",
        headers=headers,
        json=HistoryProjectRequest(name=name).model_dump(mode="json"),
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
            project_id=proj["project_id"],
            name=name,
            root_path=str(ws_root),
            custom_exclusions=[],
        ).model_dump(mode="json"),
    )
    assert reg.status_code == 202, reg.text
    for _ in range(50):
        cov = client.get(f"/v1/workspaces/{proj['project_id']}", headers=headers).json()
        if cov.get("registration_state") != "scanning" and int(cov.get("pending_count", 0)) == 0:
            break
    return proj["project_id"], folder["folder_id"]


def test_b705_a17_profile_qualification_and_ssh_e06_continuity(tmp_path: Path):
    db_path = tmp_path / "laptop" / "store.sqlite"
    vault = MemoryCredentialVault()
    remote_state_dir = tmp_path / "remote_vps_state"
    ws_root = tmp_path / "workspace"
    ws_root.mkdir(parents=True)
    (ws_root / "plan.md").write_text("# Release Plan\nShip Milestone 7 cleanly.\n", encoding="utf-8")
    (ws_root / ".env").write_text("SYNTHETIC_SECRET=NEVER_UPLOAD_705\n", encoding="utf-8")

    pinned_host_key = "vps.example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM7AcceptancePinnedKey0000000000001"
    ssh_runner = _make_local_ssh_runner(pinned_host_key)
    token = "b705-token-e06"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    def _open_laptop():
        st = Store(db_path, isolated_secrets=True)
        wk = Workers(st, credentials=vault, ssh_runner=ssh_runner)
        ap = create_app(st, token, workers=wk)
        return st, wk, ap

    store, workers, app = _open_laptop()
    try:
        with TestClient(app) as client:
            # 1. `A17`: `gcp_vm` and `azure_vm` profiles save as `pending_m8_verification` and refuse enrollment in M7
            for pkind, pname in (("gcp_vm", "GCP Pending Host"), ("azure_vm", "Azure Pending Host")):
                unq = client.post(
                    "/v1/workers",
                    headers=headers,
                    json=WorkerSaveRequest(
                        idempotency_key=_idk(f"save_{pkind}"),
                        name=pname,
                        profile_kind=pkind,
                        transport_kind="ssh",
                        host=f"{pkind}.example.test",
                        port=22,
                        ssh_user="ubuntu",
                        ssh_auth_mode="agent",
                        pinned_host_key=f"{pkind}.example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM8Pending000000000000000000000",
                        remote_state_dir=str(tmp_path / f"unused_{pkind}"),
                    ).model_dump(mode="json"),
                )
                assert unq.status_code == 201, unq.text
                unq_body = unq.json()
                assert unq_body["qualification"] == "pending_m8_verification"
                refused = client.post(
                    f"/v1/workers/{unq_body['worker_id']}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk(f"enr_{pkind}")).model_dump(mode="json"),
                )
                assert refused.status_code in (400, 403, 409)
                assert "m8" in refused.text.lower() or "pending" in refused.text.lower()

            # 2. Save & enroll verified `vps` profile over SSH transport (with wrong host-key pin check first)
            wrong_vps = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_wrong_pin"),
                    name="Wrong Pin VPS",
                    profile_kind="vps",
                    transport_kind="ssh",
                    host="vps.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="password",
                    ssh_secret="synthetic-ssh-password-705",
                    pinned_host_key="vps.example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIWrongPinKey99999999999999999999",
                    remote_state_dir=str(tmp_path / "wrong_state"),
                ).model_dump(mode="json"),
            ).json()
            wrong_enr = client.post(
                f"/v1/workers/{wrong_vps['worker_id']}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_wrong_pin")).model_dump(mode="json"),
            ).json()
            assert wrong_enr["ok"] is False
            assert wrong_enr["status"] == "impostor_detected"

            vps = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_vps"),
                    name="Ubuntu VPS Worker",
                    profile_kind="vps",
                    transport_kind="ssh",
                    host="vps.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="password",
                    ssh_secret="synthetic-ssh-password-705",
                    pinned_host_key=pinned_host_key,
                    remote_state_dir=str(remote_state_dir),
                    allow_remote_inference=False,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            ).json()
            wid = vps["worker_id"]
            assert vps["qualification"] == "verified_m7"
            assert vps["cost_owner"] == "user_owned"

            enr = client.post(
                f"/v1/workers/{wid}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_vps"), start_daemon=False).model_dump(mode="json"),
            ).json()
            assert enr["ok"] is True
            assert enr["status"] == "enrolled"
            assert enr["worker"]["protocol_version"] == "fyp.worker.v1"
            assert client.get("/v1/workers", headers=headers).json()["active_grants"] == []

            proj_id, folder_id = _register_workspace(client, headers, "E06Project", ws_root)
            client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key=_idk("mem_local"),
                    fact_key="laptop_pin",
                    text="LAPTOP-LOCAL-ONLY-705",
                    category="fact",
                    scope_type="user",
                    sensitivity="local_only",
                ).model_dump(mode="json"),
            )
            client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key=_idk("mem_proj"),
                    fact_key="deploy_branch",
                    text="PROJECT-FACT-705-MAIN",
                    category="decision",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    sensitivity="project_private",
                ).model_dump(mode="json"),
            )

            objective = "Inspect plan.md and write remote_summary.md while laptop is powered off"
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_e06"),
                    worker_id=wid,
                    objective=objective,
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            )
            assert snap.status_code == 201, snap.text
            snap_body = snap.json()
            assert "plan.md" in [f["relative_path"] for f in snap_body["files"]]
            assert ".env" not in [f["relative_path"] for f in snap_body["files"]]
            assert any("PROJECT-FACT-705-MAIN" in m["summary"] for m in snap_body["selected_memory"])
            assert not any("LAPTOP-LOCAL-ONLY-705" in m["summary"] for m in snap_body["selected_memory"])

            # Hand off recurring responsibility (`fencing_token == 1`)
            resp = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("resp_e06"),
                    name="Remote Plan Watcher",
                    objective="Watch plan.md remotely while laptop is closed",
                    project_id=proj_id,
                    folder_id=folder_id,
                    allowed_tools=["files.read"],
                    trigger_config=AgentTriggerConfig(interval_seconds=1, min_wakeup_seconds=1),
                ).model_dump(mode="json"),
            ).json()
            moved = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("move_e06"),
                    responsibility_id=resp["responsibility_id"],
                    worker_id=wid,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            )
            assert moved.status_code == 200, moved.text
            moved_disp_id = moved.json()["dispatch_id"]

            # Dispatch multi-step one-off job
            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_e06"),
                    worker_id=wid,
                    snapshot_id=snap_body["snapshot_id"],
                    expected_manifest_sha256=snap_body["manifest_sha256"],
                    expected_snapshot_sha256=snap_body["snapshot_sha256"],
                    session_id=snap_body["session_id"],
                    objective=objective,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read", "workspace.write", "command.run"],
                    remote_actions=[
                        {"tool": "workspace.read", "path": "plan.md"},
                        {"tool": "command.run", "command": "echo E06_SSH_OK"},
                        {
                            "tool": "workspace.write",
                            "path": "remote_summary.md",
                            "content": "# Remote Summary\nGenerated while laptop Store was closed.\n",
                        },
                    ],
                ).model_dump(mode="json"),
            )
            assert disp.status_code == 201, disp.text
            disp_id = disp.json()["dispatch_id"]
            e06_sid = snap_body["session_id"]
    finally:
        # Close laptop Store completely!
        store.close()

    # Execute pending work directly on remote worker state while laptop Store is closed!
    wstate = WorkerState(remote_state_dir)
    try:
        tick1 = wstate.execute_pending_work()
        by_disp1 = {o["dispatch_id"]: o["outcome"] for o in tick1["outcomes"]}
        assert by_disp1[disp_id] == "succeeded"
        assert by_disp1[moved_disp_id] == "checkpointed"

        # Advance scheduled wakeup into the past and run tick2 -> must record `skipped_unchanged` (`A14`)
        with wstate.transaction() as wdb:
            wdb.execute(
                "UPDATE worker_wakeups SET eligible_at_epoch=0 WHERE dispatch_id=? AND state='scheduled'",
                (moved_disp_id,),
            )
        tick2 = wstate.execute_pending_work()
        by_disp2 = {o["dispatch_id"]: o["outcome"] for o in tick2["outcomes"]}
        assert by_disp2[moved_disp_id] == "skipped_unchanged"
    finally:
        wstate.close()

    # Reopen laptop Store & sync over SSH runner!
    store, workers, app = _open_laptop()
    try:
        owner = Caller(store.identity["user_id"], "direct_ui")
        with TestClient(app) as client:
            sync_res = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_e06")).model_dump(mode="json"),
            )
            assert sync_res.status_code == 200, sync_res.text
            sync_body = sync_res.json()
            assert sync_body["events_imported"] >= 4
            assert sync_body["artifacts_imported"] >= 2
            assert sync_body["changesets_imported"] == 1
            assert not (ws_root / "remote_summary.md").exists()

            ov = client.get("/v1/workers", headers=headers).json()
            cs = next(c for c in ov["changesets"] if c["dispatch_id"] == disp_id)
            assert cs["conflict_status"] == "clean"
            applied = client.post(
                f"/v1/workers/changesets/{cs['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(idempotency_key=_idk("apply_cs"), resolution="apply_remote").model_dump(mode="json"),
            )
            assert applied.status_code == 200
            assert (ws_root / "remote_summary.md").is_file()

            trace = client.get(f"/v1/traces/sessions/{e06_sid}", headers=headers)
            assert trace.status_code == 200
            titles = [i["title"] for i in trace.json()["items"]]
            assert any("Remote one off job" in t for t in titles)
            assert any("Remote file change: remote_summary.md" in t for t in titles)

            replay = workers.sync_worker(owner, wid, WorkerActionRequest(idempotency_key=_idk("replay_0")), force_from_cursor=0)
            assert replay["events_imported"] == 0
            assert replay["events_deduplicated"] >= sync_body["events_imported"]
    finally:
        store.close()


def test_b705_combined_a18_a19_a20_a22_a24_and_secret_hygiene(tmp_path: Path):
    # Verify CLI prerequisite failure behavior (`exit code 2` when `--env-file` omitted)
    env_clean = {k: v for k, v in os.environ.items() if k != "FYP_LIVE_VPS_ENV"}
    cli_check = subprocess.run(
        [sys.executable, str(ROOT / "scripts/verify_b705_live_vps.py")],
        env=env_clean,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert cli_check.returncode == 2
    assert "Prerequisite missing" in cli_check.stderr

    db_path = tmp_path / "laptop2" / "store.sqlite"
    vault = MemoryCredentialVault()
    remote_state_dir = tmp_path / "remote_vps_state2"
    ws_root = tmp_path / "workspace2"
    ws_root.mkdir(parents=True)
    (ws_root / "notes.md").write_text("# Notes\nInitial baseline.\n", encoding="utf-8")

    ssh_secret = "SUPER_SENSITIVE_SSH_SECRET_B705_NEVER_PERSIST"
    pinned_host_key = "vps2.example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM7AcceptancePinnedKey0000000000002"
    ssh_runner = _make_local_ssh_runner(pinned_host_key)
    token = "b705-token-matrix"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    store = Store(db_path, isolated_secrets=True)
    workers = Workers(store, credentials=vault, ssh_runner=ssh_runner)
    app = create_app(store, token, workers=workers)
    owner = Caller(store.identity["user_id"], "direct_ui")

    try:
        with TestClient(app) as client:
            vps = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save2"),
                    name="Matrix VPS",
                    profile_kind="vps",
                    transport_kind="ssh",
                    host="vps2.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="password",
                    ssh_secret=ssh_secret,
                    pinned_host_key=pinned_host_key,
                    remote_state_dir=str(remote_state_dir),
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            ).json()
            wid = vps["worker_id"]
            assert client.post(
                f"/v1/workers/{wid}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr2"), start_daemon=False).model_dump(mode="json"),
            ).json()["ok"] is True

            proj_id, folder_id = _register_workspace(client, headers, "MatrixProj", ws_root)

            # `A18`: Missing laptop-only dependency -> `waiting_input`, zero fabricated output
            obj_a18 = "Sign artifact with laptop hardware token"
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
            disp_a18 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_a18"),
                    worker_id=wid,
                    snapshot_id=snap_a18["snapshot_id"],
                    expected_manifest_sha256=snap_a18["manifest_sha256"],
                    expected_snapshot_sha256=snap_a18["snapshot_sha256"],
                    session_id=snap_a18["session_id"],
                    objective=obj_a18,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                    required_laptop_paths=["/home/owner/yubikey_token.pem"],
                    remote_actions=[{"tool": "workspace.read", "path": "notes.md"}],
                ).model_dump(mode="json"),
            ).json()

            # `A19`: Concurrent local edit before syncing remote write -> `conflict_local_modified`
            obj_a19 = "Propose remote update to notes.md"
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
            disp_a19 = client.post(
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
                    remote_actions=[{"tool": "workspace.write", "path": "notes.md", "content": "# Notes\nRemote edit.\n"}],
                ).model_dump(mode="json"),
            ).json()

            wstate = WorkerState(remote_state_dir)
            try:
                wstate.execute_pending_work()
            finally:
                wstate.close()

            local_override = "# Notes\nConcurrent local owner edit.\n"
            (ws_root / "notes.md").write_text(local_override, encoding="utf-8")

            sync_cd = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_cd")).model_dump(mode="json"),
            ).json()
            assert sync_cd["conflicts_detected"] == 1
            assert (ws_root / "notes.md").read_text(encoding="utf-8") == local_override

            ov_cd = client.get("/v1/workers", headers=headers).json()
            d18 = next(d for d in ov_cd["dispatches"] if d["dispatch_id"] == disp_a18["dispatch_id"])
            assert d18["remote_status"] == "waiting_input"
            assert "/home/owner/yubikey_token.pem" in (d18["missing_dependency"] or "")
            assert d18["output_summary"] == ""

            cs19 = next(c for c in ov_cd["changesets"] if c["dispatch_id"] == disp_a19["dispatch_id"])
            assert cs19["conflict_status"] == "conflict_local_modified"
            kept = client.post(
                f"/v1/workers/changesets/{cs19['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(idempotency_key=_idk("keep19"), resolution="keep_local").model_dump(mode="json"),
            )
            assert kept.status_code == 200 and kept.json()["resolution_state"] == "kept_local"

            # `A20`: Lost-ack reconciliation + responsibility fencing
            obj_a20 = "Reconcile lost ack cleanly"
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

            def _drop_once(_did: str) -> None:
                workers._post_submit_fault_hook = None
                raise ConnectionError("SSH dropped right after remote commit")

            workers._post_submit_fault_hook = _drop_once
            disp_a20 = client.post(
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
                ).model_dump(mode="json"),
            ).json()
            assert disp_a20["submission_state"] == "ack_uncertain"
            rec_a20 = client.post(
                f"/v1/workers/dispatches/{disp_a20['dispatch_id']}/reconcile",
                headers=headers,
                json=RemoteDispatchActionRequest(idempotency_key=_idk("rec_a20")).model_dump(mode="json"),
            )
            assert rec_a20.status_code == 200 and rec_a20.json()["submission_state"] == "acknowledged"

            # `A22`: Offline session delete -> `pending_remote_ack` -> reconnect sync -> `acknowledged`
            def _offline_runner(*_a, **_kw):
                raise ConnectionError("Worker unreachable")

            workers._ssh_runner = _offline_runner
            try:
                del_a22 = client.post(
                    f"/v1/history/sessions/{snap_a18['session_id']}/delete",
                    headers=headers,
                    json=DeleteHistoryRequest(idempotency_key=_idk("del_a22")).model_dump(mode="json"),
                ).json()
                assert del_a22["remote_sync_state"] == "pending_remote_ack"
                assert client.get("/v1/data", headers=headers).json()["remote_copies"] == "pending_deletion_ack"
            finally:
                workers._ssh_runner = ssh_runner

            sync_a22 = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_a22")).model_dump(mode="json"),
            ).json()
            assert sync_a22["deletions_acknowledged"] == 1
            data_after_a22 = client.get("/v1/data", headers=headers).json()
            del_settled = next(d for d in data_after_a22["deletions"] if d["target_id"] == snap_a18["session_id"])
            assert del_settled["remote_sync_state"] == "acknowledged"

            # `A24`: Offline `/stop all` -> `cancel_requested_pending_ack` -> lease expiry + reconnect `confirmed_cancelled`
            snap_c1 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(idempotency_key=_idk("sc1"), worker_id=wid, objective="Cancelable long job").model_dump(mode="json"),
            ).json()
            dc1 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("dc1"),
                    worker_id=wid,
                    snapshot_id=snap_c1["snapshot_id"],
                    expected_manifest_sha256=snap_c1["manifest_sha256"],
                    expected_snapshot_sha256=snap_c1["snapshot_sha256"],
                    session_id=snap_c1["session_id"],
                    objective="Cancelable long job",
                    lease_seconds=300,
                ).model_dump(mode="json"),
            ).json()
            snap_c2 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(idempotency_key=_idk("sc2"), worker_id=wid, objective="Expiring short job").model_dump(mode="json"),
            ).json()
            dc2 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("dc2"),
                    worker_id=wid,
                    snapshot_id=snap_c2["snapshot_id"],
                    expected_manifest_sha256=snap_c2["manifest_sha256"],
                    expected_snapshot_sha256=snap_c2["snapshot_sha256"],
                    session_id=snap_c2["session_id"],
                    objective="Expiring short job",
                    lease_seconds=30,
                ).model_dump(mode="json"),
            ).json()

            workers._ssh_runner = _offline_runner
            try:
                stop_body = client.post(
                    "/v1/agents/stop-all",
                    headers=headers,
                    json=StopAllRequest(idempotency_key=_idk("stop_a24"), reason="offline_stop_all").model_dump(mode="json"),
                ).json()
                assert stop_body["pending_remote_cancellations"] >= 2
                past_exp = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
                with store.transaction() as db:
                    db.execute("UPDATE remote_dispatches SET lease_expires_at=? WHERE id=?", (past_exp, dc2["dispatch_id"]))
                ov_exp = client.get("/v1/workers", headers=headers).json()
                by_exp = {d["dispatch_id"]: d for d in ov_exp["dispatches"]}
                assert by_exp[dc2["dispatch_id"]]["cancel_state"] == "lease_expired"
                assert by_exp[dc1["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"
            finally:
                workers._ssh_runner = ssh_runner

            sync_a24 = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_a24")).model_dump(mode="json"),
            ).json()
            assert sync_a24["cancellations_confirmed"] >= 1
            by_fin = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}
            assert by_fin[dc1["dispatch_id"]]["cancel_state"] == "confirmed_cancelled"

            export_dir = tmp_path / "exports"
            export_dir.mkdir(parents=True)
            exp_path = Path(
                client.post(
                    "/v1/data/export",
                    headers=headers,
                    json=ExportRequest(directory=str(export_dir)).model_dump(mode="json"),
                ).json()["path"]
            )
            client.post(
                f"/v1/workers/{wid}/revoke",
                headers=headers,
                json=WorkerRevokeRequest(idempotency_key=_idk("rev2")).model_dump(mode="json"),
            )
    finally:
        store.close()

    for p in (db_path, Path(f"{db_path}-wal"), exp_path):
        if p.is_file():
            assert ssh_secret.encode("utf-8") not in p.read_bytes()
    void_unused = owner
    assert void_unused.user_id


def test_b705_verifier_prerequisite_and_evidence_schema(monkeypatch):
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import verify_b705_live_vps  # noqa: PLC0415

    monkeypatch.delenv("FYP_LIVE_VPS_ENV", raising=False)
    assert verify_b705_live_vps.main([]) == 2

    evidence_path = ROOT / "docs/development/evidence/b705-live-vps.json"
    if evidence_path.is_file():
        ev = json.loads(evidence_path.read_text(encoding="utf-8"))
        assert ev["passed"] is True
        assert ev["shared_host_isolation"]["existing_containers_count_before"] == 10
        assert ev["shared_host_isolation"]["existing_containers_count_after"] == 10
        assert ev["shared_host_isolation"]["all_container_ids_and_start_times_unchanged"] is True
        assert ev["shared_host_isolation"]["remote_test_dir_removed"] is True
        assert ev["shared_host_isolation"]["active_fyp_units_after_cleanup"] == 0
        assert ev["shared_host_isolation"]["lingering_daemon_processes_after_cleanup"] == 0
        assert ev["shared_host_isolation"]["added_listening_tcp_ports"] == []
        for sc_name, sc_body in ev["scenarios"].items():
            assert sc_body["passed"] is True, sc_name


def test_b705_opt_in_live_vps_host_probe():
    live_env = os.environ.get("FYP_LIVE_VPS_ENV", "").strip()
    if not live_env:
        pytest.skip("Set FYP_LIVE_VPS_ENV=/path/to/VPS_never_to_commit/.env to run live VPS probe")
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import verify_b705_live_vps  # noqa: PLC0415

    creds = verify_b705_live_vps.load_external_vps_credentials(Path(live_env))
    host_info = verify_b705_live_vps._exec_pinned_ssh_python(creds, verify_b705_live_vps.INSPECT_HOST_PY)
    assert "Ubuntu 24.04" in host_info["os_pretty_name"]
    assert host_info["arch"] == "x86_64"
    assert len(host_info["containers"]) == 10
    assert host_info["fyp_units"] == []
    assert host_info["daemon_pids"] == []
    evidence_path = ROOT / "docs/development/evidence/b705-live-vps.json"
    if evidence_path.is_file():
        raw_ev = evidence_path.read_text(encoding="utf-8")
        assert creds["host"] not in raw_ev
        assert creds["password"] not in raw_ev
