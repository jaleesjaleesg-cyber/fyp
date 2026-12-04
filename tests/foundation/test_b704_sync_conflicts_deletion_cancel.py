"""Milestone 7 Phase 4 (`B704` + `A19` + `A22` + `A24` + `B306` tombstone parity) foundation verification.

Covers:
1. Resumable event/artifact/changeset sync (`POST /v1/workers/{id}/sync` and `/remote sync`),
   replay deduplication (`force_from_cursor=0`), artifact SHA-256 verification & tamper refusal,
   `SessionTrace` visibility, and portable `export` -> `inspect` -> `import` round-trip with
   quarantined remote responsibilities and zero exported worker secrets/grants.
2. Changeset conflict detection (`A19`): local edits made after remote dispatch are NEVER silently
   overwritten during sync (`conflict_status='conflict_local_modified'`, `resolution_state='pending_review'`),
   and explicit owner resolutions (`keep_local`, `apply_remote`, symlink-escape refusal) behave deterministically.
3. Content-free deletion propagation (`A22` + `B306` addendum): deleting a session while the remote
   worker is offline wipes local SQLite/WAL/staged bundles/artifacts immediately, records
   `remote_sync_state='pending_remote_ack'` and `DataOverview.remote_copies='pending_deletion_ack'`,
   purges worker SQLite/WAL and job/snapshot directories upon reconnect (`remote_sync_state='acknowledged'`,
   `remote_copies='none'`), and never revives deleted history on replay.
4. Honest remote cancellation & lease expiry (`A24`): `/stop all` and `/remote cancel` while a worker
   is unreachable stop local activity immediately and record `cancel_requested_pending_ack`
   (`pending_remote_cancellations >= 1`), transitioning to `lease_expired` when a lease expires or
   `confirmed_cancelled` once the worker acknowledges cancellation on reconnect.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import threading

from fastapi.testclient import TestClient
import pytest

from fyp_contracts.models import (
    AgentTriggerConfig,
    CreateResponsibilityRequest,
    DeleteHistoryRequest,
    ExportRequest,
    HistoryFolderRequest,
    HistoryProjectRequest,
    ImportInspectRequest,
    ImportRequest,
    RemoteAgentMoveRequest,
    RemoteChangesetResolveRequest,
    RemoteDispatchActionRequest,
    RemoteDispatchCreateRequest,
    RemoteSnapshotPreviewRequest,
    StopAllRequest,
    WorkerActionRequest,
    WorkerCommandRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from fyp_supervisor.worker_daemon import WorkerState, create_https_worker_server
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


def _setup_worker_env(tmp_path: Path):
    store = Store(tmp_path / "profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b704_worker")
    worker_dir = tmp_path / "remote_worker_state"
    wstate = WorkerState(worker_dir)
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
            idempotency_key=f"b704-save-{identifier()[:8]}",
            name="VPS Sync Host",
            profile_kind="vps",
            transport_kind="https_worker",
            host="127.0.0.1",
            port=port,
            endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
            pinned_tls_cert_sha256=cert_sha256,
            remote_state_dir=str(worker_dir),
            allow_remote_inference=False,
            allow_remote_tools=True,
        ),
    )
    workers.provision_https_enrollment_secret(owner, saved["worker_id"], shared_hmac, enrollment_id=enrollment_id)
    enrolled = workers.enroll_worker(
        owner,
        saved["worker_id"],
        WorkerActionRequest(idempotency_key=f"b704-enroll-{identifier()[:8]}"),
    )
    assert enrolled["ok"] is True
    return store, vault, workers, owner, wstate, srv, saved["worker_id"], worker_dir, shared_hmac


def _register_workspace(client: TestClient, headers: dict[str, str], name: str, ws_root: Path):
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
    return proj["project_id"], folder["folder_id"]


def test_b704_resumable_sync_deduplication_traces_and_portable_restore(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid, worker_dir, shared_hmac = _setup_worker_env(tmp_path)
    token = "b704-token-sync"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "sync_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "roadmap.md").write_text("# Roadmap\nMilestone 7 sync verification\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "SyncProj", ws_root)

            # Create & hand off a responsibility so portable restore also proves remote quarantine
            resp_rec = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key="b704-resp-create-01",
                    name="Remote Release Monitor",
                    objective="Track roadmap updates remotely",
                    project_id=proj_id,
                    folder_id=folder_id,
                    allowed_tools=["files.read"],
                    trigger_config=AgentTriggerConfig(interval_seconds=120),
                ).model_dump(mode="json"),
            ).json()
            moved = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key="b704-resp-move-01",
                    responsibility_id=resp_rec["responsibility_id"],
                    worker_id=wid,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            )
            assert moved.status_code == 200, moved.text
            moved_disp_id = moved.json()["dispatch_id"]

            # Dispatch a multi-step job producing events, an artifact, and a clean changeset
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-snap-sync-01",
                    worker_id=wid,
                    objective="Inspect roadmap and write remote summary",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            ).json()
            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-disp-sync-01",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective="Inspect roadmap and write remote summary",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read", "workspace.write"],
                    remote_actions=[
                        {"tool": "workspace.read", "path": "roadmap.md"},
                        {"tool": "workspace.write", "path": "remote_notes.md", "content": "Generated on remote worker.\n"},
                    ],
                ).model_dump(mode="json"),
            ).json()

            # Execute both dispatches on the remote worker
            tick = wstate.execute_pending_work()
            by_disp = {o["dispatch_id"]: o["outcome"] for o in tick["outcomes"]}
            assert by_disp[moved_disp_id] in ("succeeded", "checkpointed")
            assert by_disp[disp["dispatch_id"]] == "succeeded"

            # Sync via `/remote sync` command
            cmd_sync = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key="b704-cmd-sync-01",
                    command_text=f"/remote sync {wid}",
                ).model_dump(mode="json"),
            )
            assert cmd_sync.status_code == 200, cmd_sync.text
            sync_body = cmd_sync.json()["sync"]
            assert sync_body["events_imported"] >= 4
            assert sync_body["artifacts_imported"] >= 2
            assert sync_body["changesets_imported"] == 1
            assert sync_body["conflicts_detected"] == 0

            # Verify SessionTrace includes the remote job, synced artifact, and remote changeset
            trace = client.get(f"/v1/traces/sessions/{snap['session_id']}", headers=headers)
            assert trace.status_code == 200, trace.text
            trace_body = trace.json()
            item_titles = [it["title"] for it in trace_body["items"]]
            assert any("Remote one off job" in t for t in item_titles)
            assert any("Remote file change: remote_notes.md" in t for t in item_titles)
            assert any("Artifact:" in t for t in item_titles)

            # Replay sync from cursor 0: must deduplicate every event & artifact without creating duplicates!
            with store.lock:
                ev_count_before = store.db.execute(
                    "SELECT count(*) FROM events WHERE session_id=?",
                    (snap["session_id"],),
                ).fetchone()[0]
                art_count_before = store.db.execute(
                    "SELECT count(*) FROM session_artifacts WHERE session_id=?",
                    (snap["session_id"],),
                ).fetchone()[0]

            replay = workers.sync_worker(
                owner,
                wid,
                WorkerActionRequest(idempotency_key="b704-replay-sync-02"),
                force_from_cursor=0,
            )
            assert replay["events_imported"] == 0
            assert replay["events_deduplicated"] >= 4
            assert replay["artifacts_imported"] == 0
            assert replay["changesets_imported"] == 0

            with store.lock:
                ev_count_after = store.db.execute(
                    "SELECT count(*) FROM events WHERE session_id=?",
                    (snap["session_id"],),
                ).fetchone()[0]
                art_count_after = store.db.execute(
                    "SELECT count(*) FROM session_artifacts WHERE session_id=?",
                    (snap["session_id"],),
                ).fetchone()[0]
            assert ev_count_after == ev_count_before
            assert art_count_after == art_count_before

            # Verify tamper detection if a new worker artifact's bytes do not match its recorded SHA-256
            bad_art_file = worker_dir / "tampered.txt"
            bad_art_file.write_text("tampered content", encoding="utf-8")
            with wstate.transaction() as wdb:
                wdb.execute(
                    """INSERT INTO worker_artifacts(artifact_id, dispatch_id, relative_name, sha256, byte_size, media_type, file_path, created_at)
                       VALUES (?, ?, 'tampered.txt', ?, 16, 'text/plain', ?, ?)""",
                    (
                        f"art_bad_{identifier()[:8]}",
                        disp["dispatch_id"],
                        "0" * 64,
                        str(bad_art_file),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            tamper_resp = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-tamper-sync-03").model_dump(mode="json"),
            )
            assert tamper_resp.status_code == 409
            assert "SHA-256" in tamper_resp.json()["detail"]
            with wstate.transaction() as wdb:
                wdb.execute("DELETE FROM worker_artifacts WHERE relative_name='tampered.txt'")

            # Portable export -> inspect -> import into a brand-new profile
            pre_export_agents = client.get("/v1/agents", headers=headers).json()["responsibilities"]
            assert pre_export_agents[0]["state"] == "waiting"
            assert pre_export_agents[0]["execution_target"] == "remote_worker"
            export_dir = tmp_path / "exports"
            export_dir.mkdir(parents=True)
            exp = client.post(
                "/v1/data/export",
                headers=headers,
                json=ExportRequest(directory=str(export_dir)).model_dump(mode="json"),
            )
            assert exp.status_code == 201, exp.text
            exp_path = Path(exp.json()["path"])
            raw_export = exp_path.read_text(encoding="utf-8")
            assert shared_hmac not in raw_export
            assert "remote_workers" not in json.loads(raw_export)["data"]

        # Restore into a fresh Store
        store2 = Store(tmp_path / "restored_profile" / "store.sqlite", isolated_secrets=True)
        token2 = "b704-token-restore"
        app2 = create_app(store2, token2)
        headers2 = {"Authorization": f"Bearer {token2}", "Host": "127.0.0.1"}
        try:
            with TestClient(app2) as client2:
                insp = client2.post(
                    "/v1/data/import/inspect",
                    headers=headers2,
                    json=ImportInspectRequest(path=str(exp_path)).model_dump(mode="json"),
                )
                assert insp.status_code == 200, insp.text
                imp = client2.post(
                    "/v1/data/import",
                    headers=headers2,
                    json=ImportRequest(
                        idempotency_key="b704-import-01",
                        path=str(exp_path),
                        expected_sha256=insp.json()["file_sha256"],
                    ).model_dump(mode="json"),
                )
                assert imp.status_code == 201, imp.text

                # Synced remote artifacts survive restore and imported remote responsibility is quarantined local draft!
                restored_trace = client2.get(f"/v1/traces/sessions/{snap['session_id']}", headers=headers2)
                assert restored_trace.status_code == 200
                assert any("Artifact:" in i["title"] for i in restored_trace.json()["items"])

                restored_agents = client2.get("/v1/agents", headers=headers2).json()["responsibilities"]
                assert len(restored_agents) == 1
                assert restored_agents[0]["state"] == "draft"
                assert restored_agents[0]["execution_target"] == "local"
        finally:
            store2.close()
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.close()


def test_b704_a19_changeset_conflict_detection_no_silent_overwrite_and_resolution(tmp_path: Path):
    store, _, workers, _, wstate, srv, wid, _, _ = _setup_worker_env(tmp_path)
    token = "b704-token-conflict"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "conflict_ws"
    (ws_root / "docs").mkdir(parents=True)
    plan_file = ws_root / "docs" / "plan.md"
    notes_file = ws_root / "docs" / "notes.md"
    plan_file.write_text("Original plan v1\n", encoding="utf-8")
    notes_file.write_text("Original notes v1\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "ConflictProj", ws_root)
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-snap-conf-01",
                    worker_id=wid,
                    objective="Update plan.md and notes.md on remote worker",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            ).json()

            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-disp-conf-01",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective="Update plan.md and notes.md on remote worker",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.write"],
                    remote_actions=[
                        {"tool": "workspace.write", "path": "docs/plan.md", "content": "Remote worker plan v2\n"},
                        {"tool": "workspace.write", "path": "docs/notes.md", "content": "Remote worker notes v2\n"},
                    ],
                ).model_dump(mode="json"),
            ).json()

            # Remote worker executes while laptop edits `docs/plan.md` locally!
            tick_conf = wstate.execute_pending_work()
            assert {o["dispatch_id"]: o["outcome"] for o in tick_conf["outcomes"]}[disp["dispatch_id"]] == "succeeded"

            local_edit_text = "LOCAL LAPTOP EDIT v2 — DO NOT OVERWRITE\n"
            plan_file.write_text(local_edit_text, encoding="utf-8")

            sync_resp = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-sync-conf-01").model_dump(mode="json"),
            )
            assert sync_resp.status_code == 200, sync_resp.text
            sync_data = sync_resp.json()
            assert sync_data["changesets_imported"] == 2
            assert sync_data["conflicts_detected"] == 1

            # Neither file is silently overwritten on sync!
            assert plan_file.read_text(encoding="utf-8") == local_edit_text
            assert notes_file.read_text(encoding="utf-8") == "Original notes v1\n"

            ov = client.get("/v1/workers", headers=headers).json()
            cs_by_path = {c["relative_path"]: c for c in ov["changesets"]}
            assert cs_by_path["docs/plan.md"]["conflict_status"] == "conflict_local_modified"
            assert cs_by_path["docs/plan.md"]["resolution_state"] == "pending_review"
            assert cs_by_path["docs/notes.md"]["conflict_status"] == "clean"
            assert cs_by_path["docs/notes.md"]["resolution_state"] == "pending_review"

            # Owner chooses `keep_local` on conflicted `docs/plan.md`
            res_keep = client.post(
                f"/v1/workers/changesets/{cs_by_path['docs/plan.md']['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key="b704-resolve-keep-01",
                    resolution="keep_local",
                ).model_dump(mode="json"),
            )
            assert res_keep.status_code == 200, res_keep.text
            assert res_keep.json()["resolution_state"] == "kept_local"
            assert plan_file.read_text(encoding="utf-8") == local_edit_text

            # Owner chooses `apply_remote` on clean `docs/notes.md`
            res_apply = client.post(
                f"/v1/workers/changesets/{cs_by_path['docs/notes.md']['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key="b704-resolve-apply-01",
                    resolution="apply_remote",
                ).model_dump(mode="json"),
            )
            assert res_apply.status_code == 200, res_apply.text
            assert res_apply.json()["resolution_state"] == "applied"
            assert notes_file.read_text(encoding="utf-8") == "Remote worker notes v2\n"

            # Edge case: if local file was replaced by a symlink pointing outside workspace, `apply_remote` refuses!
            outside_target = tmp_path / "outside_victim.txt"
            outside_target.write_text("UNTOUCHED OUTSIDE\n", encoding="utf-8")
            notes_file.unlink()
            notes_file.symlink_to(outside_target)
            with store.transaction() as db:
                db.execute(
                    "UPDATE remote_changesets SET resolution_state='pending_review' WHERE id=?",
                    (cs_by_path["docs/notes.md"]["changeset_id"],),
                )
            sym_refused = client.post(
                f"/v1/workers/changesets/{cs_by_path['docs/notes.md']['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key="b704-resolve-symlink-02",
                    resolution="apply_remote",
                ).model_dump(mode="json"),
            )
            assert sym_refused.status_code == 403
            assert outside_target.read_text(encoding="utf-8") == "UNTOUCHED OUTSIDE\n"
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.close()


def test_b704_a22_offline_deletion_tombstone_propagation_and_no_revival(tmp_path: Path):
    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b704_del_worker")
    store = Store(tmp_path / "del_profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    worker_dir = tmp_path / "del_worker_state"
    wstate = WorkerState(worker_dir)
    shared_hmac = secrets.token_hex(32)
    enrollment_id = f"enr_{identifier()}"
    wstate.write_enrollment(enrollment_id=enrollment_id, hmac_secret_hex=shared_hmac)
    srv = create_https_worker_server(wstate, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    saved = workers.save_worker(
        owner,
        WorkerSaveRequest(
            idempotency_key="b704-del-save-01",
            name="VPS Erasure Host",
            profile_kind="vps",
            transport_kind="https_worker",
            host="127.0.0.1",
            port=port,
            endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
            pinned_tls_cert_sha256=cert_sha256,
            remote_state_dir=str(worker_dir),
            allow_remote_tools=True,
        ),
    )
    wid = saved["worker_id"]
    workers.provision_https_enrollment_secret(owner, wid, shared_hmac, enrollment_id=enrollment_id)
    assert workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="b704-del-enr-01"))["ok"] is True

    token = "b704-token-del"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    marker = "ERASE-ME-MARKER-B704-9912"
    ws_root = tmp_path / "del_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "secret_notes.md").write_text(f"Confidential note: {marker}\n", encoding="utf-8")

    srv2 = None
    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "EraseProj", ws_root)
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-del-snap-01",
                    worker_id=wid,
                    objective=f"Summarize {marker}",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            ).json()
            sid = snap["session_id"]

            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-del-disp-01",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=sid,
                    objective=f"Summarize {marker}",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read", "workspace.write"],
                    remote_actions=[
                        {"tool": "workspace.read", "path": "secret_notes.md"},
                        {"tool": "workspace.write", "path": "derived.md", "content": f"Derived {marker}\n"},
                    ],
                ).model_dump(mode="json"),
            ).json()
            disp_id = disp["dispatch_id"]

            tick_del = wstate.execute_pending_work()
            assert {o["dispatch_id"]: o["outcome"] for o in tick_del["outcomes"]}[disp_id] == "succeeded"
            client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-del-sync-pre").model_dump(mode="json"),
            )

            # Verify `DataOverview.remote_copies == 'active'` before deletion
            data_before = client.get("/v1/data", headers=headers).json()
            assert data_before["remote_copies"] == "active"

            with store.lock:
                bundle_path = Path(
                    store.db.execute("SELECT bundle_path FROM remote_snapshots WHERE id=?", (snap["snapshot_id"],)).fetchone()[0]
                )
                art_paths = [
                    Path(r[0])
                    for r in store.db.execute("SELECT storage_path FROM remote_artifacts WHERE session_id=?", (sid,)).fetchall()
                ]
            assert bundle_path.exists()
            assert art_paths and all(p.exists() for p in art_paths)

            # Take the remote worker OFFLINE before deleting locally!
            srv.shutdown()
            srv.server_close()

            del_resp = client.post(
                f"/v1/history/sessions/{sid}/delete",
                headers=headers,
                json=DeleteHistoryRequest(
                    idempotency_key="b704-del-session-01",
                    keep_confirmed_facts=False,
                ).model_dump(mode="json"),
            )
            assert del_resp.status_code == 200, del_resp.text
            del_rec = del_resp.json()
            assert del_rec["remote_sync_state"] == "pending_remote_ack"

            data_pending = client.get("/v1/data", headers=headers).json()
            assert data_pending["remote_copies"] == "pending_deletion_ack"

            # Local files & SQLite/WAL pages must ALREADY be wiped even while remote worker is offline!
            assert not bundle_path.exists()
            assert all(not p.exists() for p in art_paths)
            for db_part in (store.path, Path(f"{store.path}-wal")):
                if db_part.exists():
                    assert marker.encode("utf-8") not in db_part.read_bytes()

            # Bring worker back online on the same port and sync!
            srv2 = create_https_worker_server(wstate, host="127.0.0.1", port=port, certfile=cert_path, keyfile=key_path)
            threading.Thread(target=srv2.serve_forever, daemon=True).start()

            sync_after = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-del-sync-post").model_dump(mode="json"),
            )
            assert sync_after.status_code == 200, sync_after.text
            assert sync_after.json()["deletions_acknowledged"] == 1
            assert sync_after.json()["events_imported"] == 0

            data_acked = client.get("/v1/data", headers=headers).json()
            assert data_acked["remote_copies"] == "none"
            matching_del = [d for d in data_acked["deletions"] if d["deletion_id"] == del_rec["deletion_id"]]
            assert matching_del and matching_del[0]["remote_sync_state"] == "acknowledged"

            # Verify worker SQLite rows, WAL, and job/snapshot directories were wiped (`A22`)
            with wstate._lock:
                assert wstate.db.execute("SELECT count(*) FROM worker_jobs WHERE dispatch_id=?", (disp_id,)).fetchone()[0] == 0
                assert wstate.db.execute("SELECT count(*) FROM worker_events WHERE dispatch_id=?", (disp_id,)).fetchone()[0] == 0
                assert wstate.db.execute("SELECT count(*) FROM worker_artifacts WHERE dispatch_id=?", (disp_id,)).fetchone()[0] == 0
                assert wstate.db.execute("SELECT count(*) FROM worker_changesets WHERE dispatch_id=?", (disp_id,)).fetchone()[0] == 0
                assert wstate.db.execute("SELECT count(*) FROM worker_snapshots WHERE snapshot_id=?", (snap["snapshot_id"],)).fetchone()[0] == 0
                assert wstate.db.execute("SELECT count(*) FROM worker_deleted_tombstones WHERE dispatch_id=?", (disp_id,)).fetchone()[0] == 1

            for w_part in (worker_dir / "worker.sqlite", worker_dir / "worker.sqlite-wal"):
                if w_part.exists():
                    assert marker.encode("utf-8") not in w_part.read_bytes()
            assert not list((worker_dir / "jobs").glob("*"))
            assert not list((worker_dir / "snapshots").glob("*"))

            # Re-sync from cursor 0: deleted session must NEVER be revived (`B306` addendum)!
            workers.sync_worker(
                owner,
                wid,
                WorkerActionRequest(idempotency_key="b704-del-no-revive"),
                force_from_cursor=0,
            )
            with store.lock:
                assert store.db.execute("SELECT count(*) FROM sessions WHERE id=?", (sid,)).fetchone()[0] == 0
    finally:
        if srv2 is not None:
            srv2.shutdown()
            srv2.server_close()
        wstate.close()
        store.close()


def test_b704_a24_unreachable_cancel_stop_all_reconciliation_and_lease_expiry(tmp_path: Path):
    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b704_cancel_worker")
    store = Store(tmp_path / "cancel_profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    worker_dir = tmp_path / "cancel_worker_state"
    wstate = WorkerState(worker_dir)
    shared_hmac = secrets.token_hex(32)
    enrollment_id = f"enr_{identifier()}"
    wstate.write_enrollment(enrollment_id=enrollment_id, hmac_secret_hex=shared_hmac)
    srv = create_https_worker_server(wstate, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    saved = workers.save_worker(
        owner,
        WorkerSaveRequest(
            idempotency_key="b704-can-save-01",
            name="VPS Cancel Host",
            profile_kind="vps",
            transport_kind="https_worker",
            host="127.0.0.1",
            port=port,
            endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
            pinned_tls_cert_sha256=cert_sha256,
            remote_state_dir=str(worker_dir),
            allow_remote_tools=True,
        ),
    )
    wid = saved["worker_id"]
    workers.provision_https_enrollment_secret(owner, wid, shared_hmac, enrollment_id=enrollment_id)
    assert workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="b704-can-enr-01"))["ok"] is True

    token = "b704-token-cancel"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    srv2 = None
    try:
        with TestClient(app) as client:
            snap1 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-can-snap-01",
                    worker_id=wid,
                    objective="Long job to cancel",
                ).model_dump(mode="json"),
            ).json()
            disp_cancel = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-can-disp-01",
                    worker_id=wid,
                    snapshot_id=snap1["snapshot_id"],
                    expected_manifest_sha256=snap1["manifest_sha256"],
                    expected_snapshot_sha256=snap1["snapshot_sha256"],
                    session_id=snap1["session_id"],
                    objective="Long job to cancel",
                    lease_seconds=300,
                ).model_dump(mode="json"),
            ).json()

            snap2 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-can-snap-02",
                    worker_id=wid,
                    objective="Short-lease job that expires while unreachable",
                ).model_dump(mode="json"),
            ).json()
            disp_expire = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-can-disp-02",
                    worker_id=wid,
                    snapshot_id=snap2["snapshot_id"],
                    expected_manifest_sha256=snap2["manifest_sha256"],
                    expected_snapshot_sha256=snap2["snapshot_sha256"],
                    session_id=snap2["session_id"],
                    objective="Short-lease job that expires while unreachable",
                    lease_seconds=30,
                ).model_dump(mode="json"),
            ).json()

            # Take remote worker offline BEFORE issuing `/stop all`
            srv.shutdown()
            srv.server_close()

            stop_res = client.post(
                "/v1/agents/stop-all",
                headers=headers,
                json=StopAllRequest(
                    idempotency_key="b704-stop-all-01",
                    reason="Emergency stop while worker offline",
                ).model_dump(mode="json"),
            )
            assert stop_res.status_code == 200, stop_res.text
            stop_body = stop_res.json()
            assert stop_body["cancelled_remote_dispatches"] == 0
            assert stop_body["pending_remote_cancellations"] == 2

            ov_pending = client.get("/v1/workers", headers=headers).json()
            by_id = {d["dispatch_id"]: d for d in ov_pending["dispatches"]}
            assert by_id[disp_cancel["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"
            assert by_id[disp_expire["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"
            assert ov_pending["active_grants"] == []

            # Simulate lease expiry on `disp_expire` while worker remains unreachable
            past_iso = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
            with store.transaction() as db:
                db.execute(
                    "UPDATE remote_dispatches SET lease_expires_at=? WHERE id=?",
                    (past_iso, disp_expire["dispatch_id"]),
                )

            ov_expired = client.get("/v1/workers", headers=headers).json()
            by_id_exp = {d["dispatch_id"]: d for d in ov_expired["dispatches"]}
            assert by_id_exp[disp_expire["dispatch_id"]]["remote_status"] == "lease_expired"
            assert by_id_exp[disp_expire["dispatch_id"]]["cancel_state"] == "lease_expired"
            assert by_id_exp[disp_cancel["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"

            # Reconnect worker and sync: `disp_cancel` must settle to `confirmed_cancelled`!
            srv2 = create_https_worker_server(wstate, host="127.0.0.1", port=port, certfile=cert_path, keyfile=key_path)
            threading.Thread(target=srv2.serve_forever, daemon=True).start()

            sync_res = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-can-sync-01").model_dump(mode="json"),
            )
            assert sync_res.status_code == 200, sync_res.text
            assert sync_res.json()["cancellations_confirmed"] == 1

            ov_final = client.get("/v1/workers", headers=headers).json()
            by_id_fin = {d["dispatch_id"]: d for d in ov_final["dispatches"]}
            assert by_id_fin[disp_cancel["dispatch_id"]]["remote_status"] == "cancelled"
            assert by_id_fin[disp_cancel["dispatch_id"]]["cancel_state"] == "confirmed_cancelled"

            # Worker job is cancelled on worker too; executing pending work does not run disp_cancel
            w_tick = wstate.execute_pending_work()
            assert disp_cancel["dispatch_id"] not in {o["dispatch_id"] for o in w_tick["outcomes"]}
            with wstate._lock:
                w_job_st = wstate.db.execute(
                    "SELECT status FROM worker_jobs WHERE dispatch_id=?",
                    (disp_cancel["dispatch_id"],),
                ).fetchone()[0]
            assert w_job_st == "cancelled"

            # Also verify direct `/remote cancel <dispatch_id>` when worker IS online confirms immediately
            snap3 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-can-snap-03",
                    worker_id=wid,
                    objective="Online cancel test",
                ).model_dump(mode="json"),
            ).json()
            disp_online = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-can-disp-03",
                    worker_id=wid,
                    snapshot_id=snap3["snapshot_id"],
                    expected_manifest_sha256=snap3["manifest_sha256"],
                    expected_snapshot_sha256=snap3["snapshot_sha256"],
                    session_id=snap3["session_id"],
                    objective="Online cancel test",
                ).model_dump(mode="json"),
            ).json()
            cmd_can = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key="b704-cmd-can-03",
                    command_text=f"/remote cancel {disp_online['dispatch_id']}",
                ).model_dump(mode="json"),
            )
            assert cmd_can.status_code == 200, cmd_can.text
            assert cmd_can.json()["dispatch"]["cancel_state"] == "confirmed_cancelled"
            assert cmd_can.json()["dispatch"]["remote_status"] == "cancelled"
    finally:
        if srv2 is not None:
            srv2.shutdown()
            srv2.server_close()
        wstate.close()
        store.close()


def test_b704_worker_daemon_lease_expiry_commit_and_in_flight_fence_race(tmp_path: Path):
    from fyp_supervisor.worker_daemon import compute_snapshot_sha256

    wdir = tmp_path / "worker_race_state"
    wstate = WorkerState(wdir)
    try:
        wstate.write_enrollment(
            enrollment_id="enr_race",
            hmac_secret_hex=secrets.token_hex(32),
        )
        enr = wstate._dispatch_method(
            "enroll",
            {"allow_remote_inference": True, "allow_remote_tools": True},
            wstate.read_enrollment() or {},
        )
        assert enr["enrolled"] is True
        enroll_doc = wstate.read_enrollment() or {}

        # 1. Expired lease must commit `lease_expired` durably to worker_jobs (not roll back!).
        empty_snap_sha = compute_snapshot_sha256([], [])
        snap_exp = "snap_exp_01"
        wstate._dispatch_method(
            "upload_snapshot",
            {
                "snapshot_id": snap_exp,
                "snapshot_sha256": empty_snap_sha,
                "manifest_sha256": "a" * 64,
                "files": [],
                "selected_memory": [],
            },
            enroll_doc,
        )
        wstate._dispatch_method(
            "submit_job",
            {
                "dispatch_id": "disp_exp_01",
                "logical_task_id": "scope_exp_01",
                "idempotency_key": "idem_exp_01",
                "fencing_token": 1,
                "snapshot_id": snap_exp,
                "snapshot_sha256": empty_snap_sha,
                "manifest_sha256": "a" * 64,
                "objective": "Should expire before execution",
                "lease_seconds": 10,
                "allow_remote_tools": True,
                "allowed_tools": ["workspace.list"],
                "remote_actions": [{"tool": "workspace.list", "path": "."}],
            },
            enroll_doc,
        )
        past_iso = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        with wstate.transaction() as wdb:
            wdb.execute(
                "UPDATE worker_jobs SET lease_expires_at=? WHERE dispatch_id='disp_exp_01'",
                (past_iso,),
            )
        wstate.execute_pending_work()
        with wstate._lock:
            exp_row = wstate.db.execute(
                "SELECT status, error_kind FROM worker_jobs WHERE dispatch_id='disp_exp_01'"
            ).fetchone()
        assert exp_row is not None
        assert exp_row["status"] == "lease_expired"
        assert exp_row["error_kind"] == "lease_expired"

        # 2. In-flight `command.run` raced by `advance_fence` must settle to `cancelled`/`fenced_out`
        # with zero lingering `in_flight_step` (never `uncertain_step_crash`) and zero changesets!
        snap_race = "snap_race_01"
        wstate._dispatch_method(
            "upload_snapshot",
            {
                "snapshot_id": snap_race,
                "snapshot_sha256": empty_snap_sha,
                "manifest_sha256": "b" * 64,
                "files": [],
                "selected_memory": [],
            },
            enroll_doc,
        )
        wstate._dispatch_method(
            "submit_job",
            {
                "dispatch_id": "disp_race_01",
                "logical_task_id": "scope_race_01",
                "idempotency_key": "idem_race_01",
                "fencing_token": 1,
                "snapshot_id": snap_race,
                "snapshot_sha256": empty_snap_sha,
                "manifest_sha256": "b" * 64,
                "objective": "Slow command raced by reclaim fence",
                "lease_seconds": 120,
                "allow_remote_tools": True,
                "allowed_tools": ["command.run"],
                "remote_actions": [
                    {
                        "tool": "command.run",
                        "command": "sleep 0.35 && printf 'raced\\n' > raced.txt",
                    }
                ],
            },
            enroll_doc,
        )
        runner_exc: list[BaseException] = []

        def _run_worker():
            try:
                wstate.execute_pending_work()
            except BaseException as exc:  # pragma: no cover
                runner_exc.append(exc)

        t = threading.Thread(target=_run_worker)
        t.start()
        # Wait until in_flight_step is persisted, then advance fence while command is mid-sleep!
        deadline = datetime.now(timezone.utc) + timedelta(seconds=5)
        while datetime.now(timezone.utc) < deadline:
            with wstate._lock:
                cp_raw = wstate.db.execute(
                    "SELECT checkpoint_json FROM worker_jobs WHERE dispatch_id='disp_race_01'"
                ).fetchone()["checkpoint_json"]
            if "in_flight_step" in (cp_raw or ""):
                break
        fenced_resp = wstate._dispatch_method(
            "advance_fence",
            {"logical_task_id": "scope_race_01", "fencing_token": 2},
            enroll_doc,
        )
        assert fenced_resp["advanced"] is True
        # Idempotent retry of same reclaimed token must also return advanced=True
        fenced_retry = wstate._dispatch_method(
            "advance_fence",
            {"logical_task_id": "scope_race_01", "fencing_token": 2},
            enroll_doc,
        )
        assert fenced_retry["advanced"] is True
        t.join(timeout=10)
        assert not runner_exc

        with wstate._lock:
            race_row = wstate.db.execute(
                "SELECT status, error_kind, checkpoint_json FROM worker_jobs WHERE dispatch_id='disp_race_01'"
            ).fetchone()
            cs_count = wstate.db.execute(
                "SELECT count(*) FROM worker_changesets WHERE dispatch_id='disp_race_01'"
            ).fetchone()[0]
        assert race_row["status"] == "cancelled"
        assert race_row["error_kind"] == "fenced_out"
        cp_obj = json.loads(race_row["checkpoint_json"] or "{}")
        assert "in_flight_step" not in cp_obj
        assert "runner_pid" not in cp_obj
        assert cs_count == 0
        assert wstate.recover_interrupted_jobs() == 0
    finally:
        wstate.close()


def test_b704_command_run_workspace_changesets_and_parent_symlink_escape_refusal(tmp_path: Path):
    store, _, workers, _, wstate, srv, wid, _, _ = _setup_worker_env(tmp_path)
    token = "b704-token-cmd-cs"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "cmd_ws"
    (ws_root / "docs").mkdir(parents=True)
    (ws_root / "docs" / "seed.md").write_text("Seed v1\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "CmdCsProj", ws_root)
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-cmdcs-snap-01",
                    worker_id=wid,
                    objective="Generate report via silent shell command",
                    project_id=proj_id,
                    folder_id=folder_id,
                ).model_dump(mode="json"),
            ).json()

            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-cmdcs-disp-01",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective="Generate report via silent shell command",
                    allow_remote_tools=True,
                    allowed_tools=["command.run"],
                    remote_actions=[
                        {
                            "tool": "command.run",
                            "command": "mkdir -p docs && printf 'Generated via command.run\\n' > docs/gen.md && printf 'Seed v2\\n' > docs/seed.md",
                        }
                    ],
                ).model_dump(mode="json"),
            ).json()
            assert disp["submission_state"] == "acknowledged"

            wstate.execute_pending_work()
            sync_res = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-cmdcs-sync-01").model_dump(mode="json"),
            )
            assert sync_res.status_code == 200, sync_res.text
            assert sync_res.json()["changesets_imported"] == 2

            ov = client.get("/v1/workers", headers=headers).json()
            by_path = {cs["relative_path"]: cs for cs in ov["changesets"]}
            assert "docs/gen.md" in by_path
            assert "docs/seed.md" in by_path

            # Apply `docs/gen.md` cleanly to local folder (`ws_root / "docs"`)
            res_apply = client.post(
                f"/v1/workers/changesets/{by_path['docs/gen.md']['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key="b704-cmdcs-apply-01",
                    resolution="apply_remote",
                ).model_dump(mode="json"),
            )
            assert res_apply.status_code == 200, res_apply.text
            assert (ws_root / "docs" / "gen.md").read_text(encoding="utf-8") == "Generated via command.run\n"

            # Replace `ws_root / "docs"` with a symlink to an outside directory and verify `apply_remote` refuses (`403`)!
            outside_dir = tmp_path / "outside_escape"
            outside_dir.mkdir(parents=True)
            (outside_dir / "seed.md").write_text("Outside target\n", encoding="utf-8")
            import shutil as _shutil

            _shutil.rmtree(ws_root / "docs")
            (ws_root / "docs").symlink_to(outside_dir)

            res_escape = client.post(
                f"/v1/workers/changesets/{by_path['docs/seed.md']['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key="b704-cmdcs-escape-01",
                    resolution="apply_remote",
                ).model_dump(mode="json"),
            )
            assert res_escape.status_code == 403
            assert (outside_dir / "seed.md").read_text(encoding="utf-8") == "Outside target\n"
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.close()


def test_b704_execution_class_worker_sync_re_save_quarantine_and_askpass_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    store = Store(tmp_path / "profile_ec" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b704_ec")
    wstate = WorkerState(tmp_path / "ec_worker_state")
    shared_hmac = secrets.token_hex(32)
    enrollment_id = f"enr_{identifier()}"
    # Enroll initially with BOTH execution classes disabled!
    wstate.write_enrollment(
        enrollment_id=enrollment_id,
        hmac_secret_hex=shared_hmac,
    )
    srv = create_https_worker_server(wstate, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        saved = workers.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key="ec-save-01",
                name="EC Worker",
                profile_kind="vps",
                transport_kind="https_worker",
                host="127.0.0.1",
                port=port,
                endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
                remote_state_dir=str(tmp_path / "ec_worker_state"),
                allow_remote_inference=False,
                allow_remote_tools=False,
            ),
        )
        wid = saved["worker_id"]
        workers.provision_https_enrollment_secret(owner, wid, shared_hmac, enrollment_id=enrollment_id)
        probe = workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="ec-enroll-01"))
        assert probe["ok"] is True

        # Enable remote tools via `/worker set`: must push `set_execution_classes` to worker so dispatch succeeds!
        workers.execute_command(
            owner,
            WorkerCommandRequest(
                idempotency_key="ec-set-tools-01",
                command_text=f"/worker set {wid} --allow-tools true",
            ),
        )
        snap = workers.preview_snapshot(
            owner,
            RemoteSnapshotPreviewRequest(
                idempotency_key="ec-snap-01",
                worker_id=wid,
                objective="Verify post-enroll tool class enablement",
            ),
        )
        disp = workers.dispatch_job(
            owner,
            RemoteDispatchCreateRequest(
                idempotency_key="ec-disp-01",
                worker_id=wid,
                snapshot_id=snap["snapshot_id"],
                expected_manifest_sha256=snap["manifest_sha256"],
                expected_snapshot_sha256=snap["snapshot_sha256"],
                session_id=snap["session_id"],
                objective="Verify post-enroll tool class enablement",
                allow_remote_tools=True,
                allowed_tools=["workspace.list"],
                remote_actions=[{"tool": "workspace.list", "path": "."}],
            ),
        )
        assert disp["submission_state"] == "acknowledged"

        # Disabling `allow_remote_tools` must revoke active tool grants; re-saving with a new host must reset to `draft`!
        from fyp_contracts.models import RemoteGrantCreateRequest

        grant = workers.create_grant(
            owner,
            RemoteGrantCreateRequest(
                idempotency_key="ec-grant-01",
                worker_id=wid,
                scope_type="job",
                scope_id=snap["session_id"],
                allow_remote_tools=True,
                allowed_tools=["workspace.list"],
            ),
        )
        assert len(workers.overview(owner)["active_grants"]) >= 1
        workers.set_execution_classes(
            owner,
            wid,
            idempotency_key="ec-disable-tools-01",
            allow_remote_tools=False,
        )
        active_ids = {g["grant_id"] for g in workers.overview(owner)["active_grants"]}
        assert grant["grant_id"] not in active_ids

        resaved = workers.save_worker(
            owner,
            WorkerSaveRequest(
                worker_id=wid,
                idempotency_key="ec-resave-02",
                name="EC Worker Retargeted",
                profile_kind="vps",
                transport_kind="https_worker",
                host="127.0.0.2",
                port=port,
                endpoint_url=f"https://127.0.0.2:{port}/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
                remote_state_dir=str(tmp_path / "ec_worker_state"),
                allow_remote_inference=False,
                allow_remote_tools=False,
            ),
        )
        assert resaved["status"] == "draft"
        assert resaved["worker_instance_id"] is None

        # Verify native OpenSSH pipe-fd `SSH_ASKPASS` fallback when `sshpass` is absent (`which("sshpass") -> None`)
        import fyp_supervisor.workers as workers_mod

        real_which = workers_mod.shutil.which
        monkeypatch.setattr(
            workers_mod.shutil,
            "which",
            lambda name: None if name == "sshpass" else real_which(name),
        )
        captured: dict[str, object] = {}
        real_subproc_run = subprocess.run

        def _fake_run(cmd, **kwargs):
            env = kwargs.get("env") or {}
            askpass_script = Path(env["SSH_ASKPASS"])
            assert env.get("SSH_ASKPASS_REQUIRE") == "force"
            # Verify askpass script contains NO raw secret on disk, and running it reads the pipe fd!
            script_text = askpass_script.read_text(encoding="utf-8")
            assert "SuperSecretSshPass99!" not in script_text
            out = real_subproc_run(
                [str(askpass_script)],
                env=env,
                pass_fds=kwargs.get("pass_fds", ()),
                capture_output=True,
                text=True,
                check=True,
            )
            captured["secret_from_pipe"] = out.stdout.strip()
            captured["cmd0"] = cmd[0]
            return subprocess.CompletedProcess(cmd, 0, stdout=b"ok", stderr=b"")

        monkeypatch.setattr(workers_mod.subprocess, "run", _fake_run)
        ssh_row = {
            "id": "w_ssh_askpass",
            "host": "example.invalid",
            "port": 22,
            "ssh_user": "ubuntu",
            "ssh_auth_mode": "password",
            "_auth_secret": "SuperSecretSshPass99!",
            "pinned_host_key": "example.invalid ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM7AskpassTestPin00000000000000000000000",
        }
        rc, out, _ = workers._run_ssh_command(ssh_row, "true")
        assert rc == 0 and out == b"ok"
        assert Path(str(captured["cmd0"])).name == "ssh"
        assert captured["secret_from_pipe"] == "SuperSecretSshPass99!"
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()
        store.close()


def test_b704_partial_artifact_sync_recovery_offline_reclaim_fence_and_remote_agent_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    store, _, workers, _, wstate, srv, wid, _, _ = _setup_worker_env(tmp_path)
    cert_path = tmp_path / "b704_worker.crt.pem"
    key_path = tmp_path / "b704_worker.key.pem"
    port = srv.server_address[1]
    token = "b704-token-partial"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    srv2 = None

    try:
        with TestClient(app) as client:
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key="b704-part-snap-01",
                    worker_id=wid,
                    objective="Produce remote artifact for partial sync recovery",
                ).model_dump(mode="json"),
            ).json()
            disp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key="b704-part-disp-01",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective="Produce remote artifact for partial sync recovery",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.write"],
                    remote_actions=[{"tool": "workspace.write", "path": "part.txt", "content": "partial sync ok\n"}],
                ).model_dump(mode="json"),
            ).json()
            wstate.execute_pending_work()

            # Drop connection specifically on `fetch_artifact` during first sync: must return 409 (not 500)
            # and must NOT advance past the unfetched artifact so next sync recovers it!
            real_rpc = workers._invoke_rpc
            fail_fetch = {"active": True}

            def _flaky_rpc(row, method, payload, **kwargs):
                if fail_fetch["active"] and method == "fetch_artifact":
                    raise ConnectionError("Simulated mid-sync artifact drop")
                return real_rpc(row, method, payload, **kwargs)

            monkeypatch.setattr(workers, "_invoke_rpc", _flaky_rpc)
            res_fail = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-part-sync-01").model_dump(mode="json"),
            )
            assert res_fail.status_code == 409
            fail_fetch["active"] = False

            res_recover = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-part-sync-02").model_dump(mode="json"),
            )
            assert res_recover.status_code == 200, res_recover.text
            assert res_recover.json()["artifacts_imported"] >= 1

            # Create & move a responsibility to the remote worker; verify pause refuses split-brain (`409`)
            # and stop (`POST /v1/agents/{id}/stop`) cancels the remote dispatch (`confirmed_cancelled`)!
            resp = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key="b704-part-agent-01",
                    name="Remote Stop Guard",
                    objective="Test remote pause/stop and offline reclaim fence",
                    trigger_config=AgentTriggerConfig(
                        run_on_start=False,
                        interval_seconds=120,
                        min_wakeup_seconds=30,
                    ),
                ).model_dump(mode="json"),
            ).json()
            rid = resp["responsibility_id"]
            set_inf = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key="b704-part-setinf-01",
                    command_text=f"/worker set {wid} --allow-inference true",
                ).model_dump(mode="json"),
            )
            assert set_inf.status_code == 200, set_inf.text
            moved = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key="b704-part-move-01",
                    responsibility_id=rid,
                    worker_id=wid,
                    allow_remote_inference=True,
                    allow_remote_tools=False,
                ).model_dump(mode="json"),
            ).json()
            assert moved["fencing_token"] == 1

            pause_refused = client.post(
                f"/v1/agents/{rid}/pause",
                headers=headers,
                json={"idempotency_key": "b704-part-pause-01", "reason": "Try local pause"},
            )
            assert pause_refused.status_code == 409

            stopped = client.post(
                f"/v1/agents/{rid}/stop",
                headers=headers,
                json={"idempotency_key": "b704-part-stop-01", "reason": "Stop from Responsibilities UI"},
            )
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["state"] == "stopped"
            assert stopped.json()["execution_target"] == "local"
            ov_after_stop = client.get("/v1/workers", headers=headers).json()
            stopped_disp = next(d for d in ov_after_stop["dispatches"] if d["dispatch_id"] == moved["dispatch_id"])
            assert stopped_disp["cancel_state"] == "confirmed_cancelled"

            # Restart locally, move again (token #3), take worker offline, `/agent reclaim` locally (token #4),
            # then reconnect and verify `sync_worker` pushes `advance_fence` (#4) to the worker!
            restarted = client.post(
                f"/v1/agents/{rid}/start",
                headers=headers,
                json={"idempotency_key": "b704-part-restart-01", "run_immediately": False},
            )
            assert restarted.status_code == 200, restarted.text
            moved2 = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key="b704-part-move-02",
                    responsibility_id=rid,
                    worker_id=wid,
                    allow_remote_inference=True,
                    allow_remote_tools=False,
                ).model_dump(mode="json"),
            ).json()
            assert "dispatch_id" in moved2, moved2
            srv.shutdown()
            srv.server_close()

            reclaim_offline = client.post(
                "/v1/agents/commands",
                headers=headers,
                json={"idempotency_key": "b704-part-reclaim-off-01", "command": f"/agent reclaim {rid}"},
            )
            assert reclaim_offline.status_code == 200, reclaim_offline.text

            srv2 = create_https_worker_server(wstate, host="127.0.0.1", port=port, certfile=cert_path, keyfile=key_path)
            threading.Thread(target=srv2.serve_forever, daemon=True).start()

            sync_after_reclaim = client.post(
                f"/v1/workers/{wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key="b704-part-sync-03").model_dump(mode="json"),
            )
            assert sync_after_reclaim.status_code == 200, sync_after_reclaim.text
            with wstate._lock:
                w_st = wstate.db.execute(
                    "SELECT status, error_kind FROM worker_jobs WHERE dispatch_id=?",
                    (moved2["dispatch_id"],),
                ).fetchone()
            assert w_st["status"] == "cancelled"
            assert w_st["error_kind"] == "fenced_out"
    finally:
        if srv2 is not None:
            srv2.shutdown()
            srv2.server_close()
        else:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        wstate.close()
        store.close()

