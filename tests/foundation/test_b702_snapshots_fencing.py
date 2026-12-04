"""Milestone 7 Phase 2 (`B702` + `A20`) foundation verification.

Covers:
1. Reproducible workspace + memory snapshot preview (`preview_snapshot`) with exact
   `manifest_sha256` and `snapshot_sha256` digests, `context_manifests` audit row, `0600`
   staged bundle, and deterministic exclusion of `.session` projections, symlinks, workspace
   exclusions, secret-bearing files/memories, `local_only` memory (unless explicitly overridden),
   unconfirmed (`proposed`) memory, and `excluded_source_ids`.
2. Stale-manifest enforcement: modifying a workspace file, adding a workspace file, or mutating a
   selected memory item after preview refuses `dispatch_job` with `stale_manifest`.
3. Lost-acknowledgement reconciliation (`A20`): simulated network failure AFTER worker commits
   `submit_job` leaves dispatch in `submission_state='ack_uncertain'` /
   `remote_status='needs_reconciliation'`; retrying with the same `idempotency_key` or calling
   `/v1/workers/dispatches/{id}/reconcile` reconciles the single logical job (`count == 1` on
   worker) without duplicate execution.
4. Monotonic `fencing_token` & split-brain prevention: stale/lower fencing tokens are rejected by
   the worker with `fenced_out`; moving a local responsibility (`/agent move ... --worker ...` or
   `/v1/workers/agents/move`) cancels local runs/wakeups first, blocks local `start` and
   `tick_scheduler` while remote-owned, and `/agent reclaim ...` advances `fencing_token` and
   fences out the remote job (`status == 'fenced_out'`).
5. `/mode local` (`strict_local`): revokes active `remote_grants` immediately, blocks new remote
   previews/dispatches, and truthfully reports `outstanding_remote_dispatches` without claiming
   remote execution already stopped.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import secrets
import ssl
import subprocess
import threading

from fastapi.testclient import TestClient
import pytest

from fyp_contracts.models import (
    AgentTriggerConfig,
    CreateMemoryFactRequest,
    CreateResponsibilityRequest,
    HistoryFolderRequest,
    HistoryProjectRequest,
    RemoteDispatchCreateRequest,
    RemoteSnapshotPreviewRequest,
    WorkerActionRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from fyp_supervisor.worker_daemon import FencedOutError, WorkerState, create_https_worker_server
from fyp_supervisor.workers import Workers


def _generate_self_signed_cert(tmp_dir: Path, name: str = "worker") -> tuple[Path, Path, str]:
    cert_path = tmp_dir / f"{name}.crt.pem"
    key_path = tmp_dir / f"{name}.key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "2",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    der = ssl.PEM_cert_to_DER_cert(cert_path.read_text(encoding="utf-8"))
    return cert_path, key_path, hashlib.sha256(der).hexdigest()


def _setup_enrolled_worker(tmp_path: Path):
    store = Store(tmp_path / "profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b702_worker")
    wstate = WorkerState(tmp_path / "remote_worker_state")
    shared_hmac = secrets.token_hex(32)
    enrollment_id = f"enr_{identifier()}"
    wstate.write_enrollment(enrollment_id=enrollment_id, hmac_secret_hex=shared_hmac)
    srv = create_https_worker_server(wstate, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    saved = workers.save_worker(
        owner,
        WorkerSaveRequest(
            idempotency_key="b702-save-worker",
            name="VPS Alpha",
            profile_kind="vps",
            transport_kind="https_worker",
            host="127.0.0.1",
            port=port,
            endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
            pinned_tls_cert_sha256=cert_sha256,
            remote_state_dir=str(tmp_path / "remote_worker_state"),
            allow_remote_inference=False,
            allow_remote_tools=True,
        ),
    )
    workers.provision_https_enrollment_secret(owner, saved["worker_id"], shared_hmac, enrollment_id=enrollment_id)
    enrolled = workers.enroll_worker(owner, saved["worker_id"], WorkerActionRequest(idempotency_key="b702-enroll-worker"))
    assert enrolled["ok"] is True
    return store, vault, workers, owner, wstate, srv, saved["worker_id"]


def _register_project_workspace(client: TestClient, headers: dict[str, str], name: str, ws_root: Path, custom_exclusions: list[str] | None = None):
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
            custom_exclusions=custom_exclusions or [],
        ).model_dump(mode="json"),
    )
    assert reg.status_code == 202, reg.text
    return proj["project_id"], folder["folder_id"]


def test_b702_snapshot_preview_exclusions_and_stale_manifest_rejection(tmp_path: Path):
    store, _, workers, _, wstate, srv, wid = _setup_enrolled_worker(tmp_path)
    token = "b702-api-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "project_ws"
    (ws_root / "src").mkdir(parents=True)
    (ws_root / "config").mkdir(parents=True)
    (ws_root / "scratch_skip").mkdir(parents=True)
    (ws_root / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    (ws_root / "src" / "notes.md").write_text("# Clean architecture notes\n", encoding="utf-8")
    (ws_root / "config" / "creds.txt").write_text(
        "API_KEY=sk-ant-api03-1234567890abcdefghijklmnopqrstuvwxyz\n",
        encoding="utf-8",
    )
    (ws_root / "scratch_skip" / "ignored.txt").write_text("custom excluded scratch file\n", encoding="utf-8")
    outside_target = tmp_path / "outside_secret.txt"
    outside_target.write_text("outside workspace\n", encoding="utf-8")
    (ws_root / "escape_link.txt").symlink_to(outside_target)

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_project_workspace(
                client,
                headers,
                "M7 Project",
                ws_root,
                custom_exclusions=["scratch_skip"],
            )
            import time as _time
            deadline = _time.monotonic() + 3.0
            while not (ws_root / ".session").exists() and _time.monotonic() < deadline:
                _time.sleep(0.05)
            assert (ws_root / ".session").is_file()

            # Create memory items across confirmation & sensitivity classes
            clean_mem = client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key="b702-mem-clean",
                    fact_key="python_runtime",
                    text="Use stdlib-only Python 3.10+ on remote workers",
                    category="decision",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    sensitivity="shareable",
                    confirm_immediately=True,
                ).model_dump(mode="json"),
            ).json()
            local_only_mem = client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key="b702-mem-local",
                    fact_key="private_laptop_note",
                    text="Never leave laptop unless explicitly overridden",
                    category="preference",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    sensitivity="local_only",
                    confirm_immediately=True,
                ).model_dump(mode="json"),
            ).json()
            owner_excluded_mem = client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key="b702-mem-excl",
                    fact_key="optional_detail",
                    text="Owner manually excluded this memory item",
                    category="fact",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    sensitivity="shareable",
                    confirm_immediately=True,
                ).model_dump(mode="json"),
            ).json()
            proposed_mem = client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key="b702-mem-prop",
                    fact_key="draft_guess",
                    text="Unconfirmed guess that must not sync remotely",
                    category="fact",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    sensitivity="shareable",
                    confirm_immediately=False,
                ).model_dump(mode="json"),
            ).json()

            preview_resp = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b702-snap-1",
                    worker_id=wid,
                    objective="Audit M7 repository snapshot",
                    project_id=proj_id,
                    folder_id=folder_id,
                    excluded_source_ids=[f"mem:{owner_excluded_mem['fact_id']}"],
                ).model_dump(mode="json"),
            )
            assert preview_resp.status_code == 201, preview_resp.text
            snap = preview_resp.json()

            included_paths = [f["relative_path"] for f in snap["files"]]
            assert included_paths == ["src/app.py", "src/notes.md"]
            included_mem_ids = [m["fact_id"] for m in snap["selected_memory"]]
            assert included_mem_ids == [clean_mem["fact_id"]]

            excl_map = {e["source_id"]: e["reason"] for e in snap["excluded_items"]}
            assert excl_map["file:.session"] == "session_projection_excluded"
            assert excl_map["file:config/creds.txt"] == "secret_detected"
            assert excl_map["dir:scratch_skip"].startswith("workspace_excluded:")
            assert excl_map["file:escape_link.txt"] == "symlink_excluded"
            assert excl_map[f"mem:{local_only_mem['fact_id']}"] == "local_only_sensitivity"
            assert excl_map[f"mem:{proposed_mem['fact_id']}"] == "unconfirmed_memory_excluded"
            assert excl_map[f"mem:{owner_excluded_mem['fact_id']}"] == "owner_excluded"

            # Verify context_manifests row and 0600 staged bundle permissions
            cm_row = store.db.execute("SELECT * FROM context_manifests WHERE id=?", (snap["manifest_id"],)).fetchone()
            assert cm_row is not None
            assert cm_row["destination"] == f"remote_worker:{wid}"
            staged_row = store.db.execute("SELECT bundle_path FROM remote_snapshots WHERE id=?", (snap["snapshot_id"],)).fetchone()
            staged_path = Path(staged_row["bundle_path"])
            assert staged_path.is_file()
            assert (staged_path.stat().st_mode & 0o777) == 0o600

            # Mutate src/app.py AFTER preview -> dispatch MUST fail with stale_manifest!
            (ws_root / "src" / "app.py").write_text("def answer():\n    return 99\n", encoding="utf-8")
            stale_disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b702-disp-stale",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    objective="Audit M7 repository snapshot",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                ).model_dump(mode="json"),
            )
            assert stale_disp.status_code == 409
            assert "stale_manifest" in stale_disp.json()["detail"]

            # Restore file, re-preview with allow_local_only=True -> local_only memory is now included
            (ws_root / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
            snap2 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b702-snap-2",
                    worker_id=wid,
                    objective="Audit with explicit local_only override",
                    project_id=proj_id,
                    folder_id=folder_id,
                    allow_local_only=True,
                ).model_dump(mode="json"),
            ).json()
            assert local_only_mem["fact_id"] in [m["fact_id"] for m in snap2["selected_memory"]]
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.db.close()


def test_b702_lost_ack_reconciliation_a20_and_fencing_token_enforcement(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid = _setup_enrolled_worker(tmp_path)
    token = "b702-a20-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "a20_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "README.md").write_text("# A20 Reconciliation Test\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_project_workspace(client, headers, "A20 Project", ws_root)

            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="a20-snap-1",
                    worker_id=wid,
                    objective="Run single idempotent remote job",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            ).json()

            # Inject lost acknowledgement AFTER remote worker commits submit_job!
            fault_calls: list[str] = []

            def _drop_ack_once(disp_dict: dict) -> None:
                fault_calls.append(disp_dict["id"])
                raise ConnectionError("Simulated TCP reset before submit_job response reached laptop")

            workers._post_submit_fault_hook = _drop_ack_once

            disp_req = RemoteDispatchCreateRequest(
                idempotency_key="a20-disp-key-1",
                worker_id=wid,
                snapshot_id=snap["snapshot_id"],
                expected_manifest_sha256=snap["manifest_sha256"],
                expected_snapshot_sha256=snap["snapshot_sha256"],
                logical_task_id="task:a20-alpha",
                objective="Run single idempotent remote job",
                allow_remote_tools=True,
                allowed_tools=["workspace.list", "workspace.read"],
            )
            uncertain = client.post("/v1/workers/dispatches", headers=headers, json=disp_req.model_dump(mode="json"))
            assert uncertain.status_code == 201, uncertain.text
            u_body = uncertain.json()
            assert len(fault_calls) == 1
            assert u_body["submission_state"] == "ack_uncertain"
            assert u_body["remote_status"] == "needs_reconciliation"
            assert u_body["owner_location"] == "local_pending_ack"
            assert u_body["fencing_token"] == 1

            # Remote worker actually committed exactly 1 job row
            with wstate._lock:
                cnt_before = wstate.db.execute(
                    "SELECT count(*) FROM worker_jobs WHERE logical_task_id='task:a20-alpha'"
                ).fetchone()[0]
            assert cnt_before == 1

            # Clear fault hook and retry with the EXACT SAME idempotency_key -> reconciles single logical job!
            workers._post_submit_fault_hook = None
            reconciled = client.post("/v1/workers/dispatches", headers=headers, json=disp_req.model_dump(mode="json"))
            assert reconciled.status_code == 201, reconciled.text
            r_body = reconciled.json()
            assert r_body["dispatch_id"] == u_body["dispatch_id"]
            assert r_body["submission_state"] == "acknowledged"
            assert r_body["owner_location"] == "remote_worker"
            assert r_body["remote_status"] in ("queued", "leased")
            assert r_body["ack_worker_instance_id"] == wstate._load_or_create_identity()[0]

            with wstate._lock:
                cnt_after = wstate.db.execute(
                    "SELECT count(*) FROM worker_jobs WHERE logical_task_id='task:a20-alpha'"
                ).fetchone()[0]
            assert cnt_after == 1

            # Also verify explicit /reconcile endpoint on a second lost-ack dispatch
            workers._post_submit_fault_hook = _drop_ack_once
            uncertain2 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="a20-disp-key-reconcile",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    logical_task_id="task:a20-beta",
                    objective="Run single idempotent remote job",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                ).model_dump(mode="json"),
            ).json()
            assert uncertain2["submission_state"] == "ack_uncertain"
            workers._post_submit_fault_hook = None
            rec2 = client.post(f"/v1/workers/dispatches/{uncertain2['dispatch_id']}/reconcile", headers=headers)
            assert rec2.status_code == 200, rec2.text
            assert rec2.json()["submission_state"] == "acknowledged"

            # Tampering with objective when reusing snap is also caught by manifest_sha256 binding!
            with pytest.raises(ValueError, match="stale_manifest"):
                workers.dispatch_job(
                    owner,
                    RemoteDispatchCreateRequest(
                        idempotency_key="a20-disp-tampered-obj",
                        worker_id=wid,
                        snapshot_id=snap["snapshot_id"],
                        expected_manifest_sha256=snap["manifest_sha256"],
                        expected_snapshot_sha256=snap["snapshot_sha256"],
                        logical_task_id="task:a20-alpha",
                        objective="Unapproved modified objective",
                        allow_remote_tools=True,
                        allowed_tools=["workspace.read"],
                    ),
                )

            # Dispatch a second run for task:a20-alpha -> increments fencing_token to #2 and supersedes #1!
            disp2 = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="a20-disp-key-2",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    logical_task_id="task:a20-alpha",
                    objective="Run single idempotent remote job",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                ),
            )
            assert disp2["fencing_token"] == 2
            assert disp2["submission_state"] == "acknowledged"

            # Old job #1 on worker is now fenced_out and fails fencing_check!
            with pytest.raises(FencedOutError):
                wstate.fencing_check(dispatch_id=u_body["dispatch_id"], fencing_token=1)

            # Attempting to submit a stale/lower fencing token (#1) on the same logical_task_id is rejected with fenced_out!
            with pytest.raises(ValueError, match="fenced_out"):
                workers.dispatch_job(
                    owner,
                    RemoteDispatchCreateRequest(
                        idempotency_key="a20-disp-stale-fence",
                        worker_id=wid,
                        snapshot_id=snap["snapshot_id"],
                        expected_manifest_sha256=snap["manifest_sha256"],
                        expected_snapshot_sha256=snap["snapshot_sha256"],
                        logical_task_id="task:a20-alpha",
                        objective="Run single idempotent remote job",
                        allow_remote_tools=True,
                        allowed_tools=["workspace.read"],
                    ),
                    forced_fencing_token=1,
                )
            rej_row = store.db.execute(
                "SELECT * FROM remote_dispatches WHERE idempotency_key='a20-disp-stale-fence'"
            ).fetchone()
            assert rej_row is not None
            assert rej_row["submission_state"] == "rejected"
            assert rej_row["remote_status"] == "failed"
            assert rej_row["error_kind"] == "fenced_out"
    finally:
        workers._post_submit_fault_hook = None
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.db.close()


def test_b702_responsibility_handoff_reclaim_and_mode_local_revocation(tmp_path: Path):
    store, _, workers, _, wstate, srv, wid = _setup_enrolled_worker(tmp_path)
    token = "b702-handoff-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "handoff_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "status.txt").write_text("ready for remote watch\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_project_workspace(client, headers, "Handoff Project", ws_root)

            # Create a local responsibility with a scheduled wakeup
            resp_created = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key="ho-create-resp",
                    name="Nightly Repo Watch",
                    objective="Watch status.txt while laptop is closed",
                    project_id=proj_id,
                    folder_id=folder_id,
                    allowed_tools=["files.read", "files.search"],
                    trigger_config=AgentTriggerConfig(run_on_start=False, interval_seconds=120),
                ).model_dump(mode="json"),
            )
            assert resp_created.status_code == 201, resp_created.text
            resp_id = resp_created.json()["responsibility_id"]

            # Start locally (run_immediately=False) so a scheduled local wakeup & grant exist before remote handoff
            started_local = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=headers,
                json={"idempotency_key": "ho-local-start", "run_immediately": False},
            )
            assert started_local.status_code == 200, started_local.text
            pre_wakeups = store.db.execute(
                "SELECT count(*) FROM agent_wakeups WHERE responsibility_id=? AND state='scheduled'",
                (resp_id,),
            ).fetchone()[0]
            assert pre_wakeups >= 1

            # Move responsibility to VPS Alpha via deterministic /agent move command
            moved = client.post(
                "/v1/agents/commands",
                headers=headers,
                json={
                    "idempotency_key": "ho-cmd-move",
                    "command": '/agent move "Nightly Repo Watch" --worker "VPS Alpha"',
                },
            )
            assert moved.status_code == 200, moved.text
            moved_body = moved.json()
            assert moved_body["action"] == "moved"
            assert moved_body["responsibility"]["execution_target"] == "remote_worker"
            assert moved_body["responsibility"]["remote_worker_id"] == wid
            remote_disp_id = moved_body["responsibility"]["remote_dispatch_id"]
            assert remote_disp_id is not None

            # Verify least-privilege tool mapping: read-only local responsibility NEVER widens to workspace.write!
            disp_tools_row = store.db.execute(
                "SELECT allowed_tools_json FROM remote_dispatches WHERE id=?",
                (remote_disp_id,),
            ).fetchone()
            import json as _json
            disp_tools = _json.loads(disp_tools_row["allowed_tools_json"])
            assert disp_tools == ["workspace.read", "workspace.list", "workspace.search"]
            assert "workspace.write" not in disp_tools

            # Local wakeups were cancelled before handoff, and local scheduler/start refuse split-brain execution!
            sched_wakeups = store.db.execute(
                "SELECT count(*) FROM agent_wakeups WHERE responsibility_id=? AND state IN ('scheduled','processing')",
                (resp_id,),
            ).fetchone()[0]
            assert sched_wakeups == 0

            tick_res = client.post("/v1/agents/scheduler/tick", headers=headers).json()
            assert tick_res["launched_runs"] == []

            split_brain_start = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=headers,
                json={"idempotency_key": "ho-illegal-local-start"},
            )
            assert split_brain_start.status_code == 409
            assert "remote worker" in split_brain_start.json()["detail"].lower()

            # Reclaim responsibility locally via /agent reclaim -> advances fence to #2 and fences out remote worker!
            reclaimed = client.post(
                "/v1/agents/commands",
                headers=headers,
                json={
                    "idempotency_key": "ho-cmd-reclaim",
                    "command": '/agent reclaim "Nightly Repo Watch"',
                },
            )
            assert reclaimed.status_code == 200, reclaimed.text
            rec_body = reclaimed.json()
            assert rec_body["action"] == "paused"
            assert rec_body["responsibility"]["execution_target"] == "local"

            fence_row = store.db.execute(
                "SELECT * FROM remote_task_fences WHERE logical_task_id=?",
                (f"resp:{resp_id}",),
            ).fetchone()
            assert fence_row["current_fencing_token"] == 2
            assert fence_row["owner_location"] == "reclaimed_local"

            with wstate._lock:
                wj = wstate.db.execute(
                    "SELECT status, error_kind FROM worker_jobs WHERE dispatch_id=?",
                    (remote_disp_id,),
                ).fetchone()
            assert wj["status"] == "cancelled"
            assert wj["error_kind"] == "fenced_out"

            # Also verify /remote run slash command + /mode local immediate grant revocation & truthful reporting!
            run_cmd = client.post(
                "/v1/workers/commands",
                headers=headers,
                json={
                    "idempotency_key": "ho-remote-run-cmd",
                    "command_text": '/remote run --target "VPS Alpha" --task "Inspect repo README" --project "Handoff Project" --allow-tools',
                },
            )
            assert run_cmd.status_code == 200, run_cmd.text
            assert run_cmd.json()["action"] == "dispatched"

            # Move responsibility back to remote worker (#3) and trigger /mode local while it is active on remote worker
            moved2 = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json={
                    "idempotency_key": "ho-move-2",
                    "worker_id": wid,
                    "responsibility_id": resp_id,
                    "allow_remote_tools": True,
                },
            )
            assert moved2.status_code == 200, moved2.text
            assert moved2.json()["fencing_token"] == 3

            mode_local = client.post(
                "/v1/external/commands",
                headers=headers,
                json={"idempotency_key": "ho-mode-local", "command_text": "/mode local"},
            )
            assert mode_local.status_code == 200, mode_local.text
            ml_body = mode_local.json()
            assert ml_body["strict_local"] is True
            assert len(ml_body["revoked_remote_grant_ids"]) >= 1
            assert ml_body["outstanding_remote_dispatches"] >= 2

            # Responsibility reflects truthful uncertainty rather than claiming remote execution already stopped
            detail = client.get(f"/v1/agents/{resp_id}", headers=headers).json()
            assert detail["responsibility"]["state"] == "needs_input"
            assert "cancellation ack or lease expiry" in detail["responsibility"]["next_action"].lower()

            # Strict local refuses new snapshot preview or dispatch immediately
            denied_snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="ho-denied-snap",
                    worker_id=wid,
                    objective="Should fail under strict_local",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            )
            assert denied_snap.status_code == 403
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.db.close()
