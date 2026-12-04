"""Milestone 7 Phase 3 (`B703` + `A18` + `A14` parity) foundation verification.

Covers:
1. Independent remote worker execution while laptop is completely unavailable (`Store` closed and
   local workspace removed): multi-step `workspace.search` / `workspace.read` / `workspace.write`
   execution, autonomous snapshot inspection artifacts, changeset unified diffs relative to the
   dispatched snapshot base, and recurring `interval` wakeup `skipped_unchanged` loop silence.
2. Crash/restart checkpoint recovery: abrupt worker failure after committing step 0 (`mode='append'`)
   resumes on a fresh `WorkerState` from step 1 without repeating step 0 side effects, preserves the
   original snapshot `base_sha256` across multi-step edits to the same file, and halts mid-flight
   non-idempotent `command.run` crashes in `waiting_input` (`uncertain_step_crash`).
3. Missing-dependency honesty (`A18`) & workspace confinement: laptop-only paths
   (`/home/owner/...`), unsynced/excluded snapshot files, and unavailable remote inference runtimes
   transition truthfully to `status='waiting_input'` (`error_kind='missing_dependency'`) with zero
   fabricated output; path traversal (`../`) and ungranted tools fail closed (`permission_denied`).
4. Step-boundary fencing/lease checks and real standalone OS daemon subprocess (`worker_daemon.py
   daemon --max-runtime-sec ...`) executing queued remote jobs with the supervisor offline.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest

from fyp_contracts.models import (
    CreateMemoryFactRequest,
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
from fyp_supervisor.worker_daemon import WorkerState, canonical_json, create_https_worker_server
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


def _setup_worker_env(tmp_path: Path, *, allow_inference: bool = False):
    store = Store(tmp_path / "profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "b703_worker")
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
            idempotency_key=f"b703-save-{identifier()[:8]}",
            name="VPS Autonomous",
            profile_kind="vps",
            transport_kind="https_worker",
            host="127.0.0.1",
            port=port,
            endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
            pinned_tls_cert_sha256=cert_sha256,
            remote_state_dir=str(worker_dir),
            allow_remote_inference=allow_inference,
            allow_remote_tools=True,
        ),
    )
    workers.provision_https_enrollment_secret(owner, saved["worker_id"], shared_hmac, enrollment_id=enrollment_id)
    enrolled = workers.enroll_worker(
        owner,
        saved["worker_id"],
        WorkerActionRequest(idempotency_key=f"b703-enroll-{identifier()[:8]}"),
    )
    assert enrolled["ok"] is True
    return store, vault, workers, owner, wstate, srv, saved["worker_id"], worker_dir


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


def test_b703_laptop_off_independent_execution_and_unchanged_wakeup_silence(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid, _ = _setup_worker_env(tmp_path)
    token = "b703-token-1"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "laptop_ws"
    (ws_root / "src").mkdir(parents=True)
    (ws_root / "src" / "spec.md").write_text("# Spec\nTarget marker: ALPHA_703\n", encoding="utf-8")
    (ws_root / "src" / "todo.txt").write_text("ship independent worker\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "Alpha703", ws_root)
            mem_res = client.post(
                "/v1/memory/facts",
                headers=headers,
                json=CreateMemoryFactRequest(
                    idempotency_key="b703-mem-1",
                    scope_type="project",
                    scope_id=proj_id,
                    project_id=proj_id,
                    category="decision",
                    fact_key="deploy_note",
                    text="Always emit concise markdown reports.",
                    sensitivity="shareable",
                    confirm_immediately=True,
                ).model_dump(mode="json"),
            )
            assert mem_res.status_code == 201

            # 1. Dispatch recurring multi-step job + one-off autonomous inspection job.
            obj_recurring = "Search ALPHA_703 and write remote report"
            snap1 = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-recurring",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_recurring,
                ),
            )
            disp_rec = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-disp-recurring",
                    worker_id=wid,
                    snapshot_id=snap1["snapshot_id"],
                    expected_manifest_sha256=snap1["manifest_sha256"],
                    expected_snapshot_sha256=snap1["snapshot_sha256"],
                    kind="agent_handoff",
                    objective=obj_recurring,
                    allowed_tools=["workspace.list", "workspace.read", "workspace.search", "workspace.write"],
                    allow_remote_tools=True,
                    wakeup_interval_seconds=60,
                    remote_actions=[
                        {"tool": "workspace.search", "query": "ALPHA_703", "path": "."},
                        {"tool": "workspace.read", "path": "src/spec.md"},
                        {
                            "tool": "workspace.write",
                            "path": "src/remote_report.md",
                            "content": "# Remote Report\nConfirmed ALPHA_703 offline.\n",
                        },
                    ],
                ),
            )
            assert disp_rec["submission_state"] == "acknowledged"

            obj_oneoff = "Inspect snapshot autonomously"
            snap2 = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-oneoff",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_oneoff,
                ),
            )
            disp_one = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-disp-oneoff",
                    worker_id=wid,
                    snapshot_id=snap2["snapshot_id"],
                    expected_manifest_sha256=snap2["manifest_sha256"],
                    expected_snapshot_sha256=snap2["snapshot_sha256"],
                    kind="one_off_job",
                    objective=obj_oneoff,
                ),
            )
            assert disp_one["submission_state"] == "acknowledged"

        # Shut down HTTPS transport, close laptop SQLite Store, and delete laptop workspace
        # to prove 100% laptop-off remote independence!
        srv.shutdown()
        srv.server_close()
        store.close()
        shutil.rmtree(ws_root)
        shutil.rmtree(tmp_path / "profile")

        # Worker executes both due jobs purely from its own durable state!
        tick1 = wstate.execute_pending_work()
        assert tick1["processed_wakeups"] == 2
        by_disp = {o["dispatch_id"]: o["outcome"] for o in tick1["outcomes"]}
        assert by_disp[disp_rec["dispatch_id"]] == "checkpointed"
        assert by_disp[disp_one["dispatch_id"]] == "succeeded"

        with wstate.transaction() as wdb:
            j_rec = wdb.execute(
                "SELECT * FROM worker_jobs WHERE dispatch_id=?", (disp_rec["dispatch_id"],)
            ).fetchone()
            assert j_rec["status"] == "checkpointed"
            assert int(j_rec["steps_completed"]) == 3
            assert "Found 1 match" in j_rec["output_summary"]

            cs = wdb.execute(
                "SELECT * FROM worker_changesets WHERE dispatch_id=?", (disp_rec["dispatch_id"],)
            ).fetchone()
            assert cs is not None
            assert cs["relative_path"] == "src/remote_report.md"
            assert cs["base_sha256"] is None
            assert "+# Remote Report" in cs["diff"]

            j_one = wdb.execute(
                "SELECT * FROM worker_jobs WHERE dispatch_id=?", (disp_one["dispatch_id"],)
            ).fetchone()
            assert j_one["status"] == "succeeded"
            assert j_one["ended_at"] is not None
            art_one = wdb.execute(
                "SELECT * FROM worker_artifacts WHERE dispatch_id=?", (disp_one["dispatch_id"],)
            ).fetchone()
            assert art_one is not None
            assert Path(art_one["file_path"]).is_file()
            assert "Always emit concise markdown reports." in Path(art_one["file_path"]).read_text(encoding="utf-8")

            # Advance next scheduled interval wakeup to now WITHOUT changing any file:
            # worker MUST skip unchanged (`A14` parity) without re-running steps!
            wdb.execute(
                "UPDATE worker_wakeups SET eligible_at_epoch=? WHERE dispatch_id=? AND state='scheduled'",
                (time.time() - 1.0, disp_rec["dispatch_id"]),
            )

        tick2 = wstate.execute_pending_work()
        assert tick2["processed_wakeups"] == 1
        assert tick2["outcomes"][0]["outcome"] == "skipped_unchanged"

        with wstate.transaction() as wdb:
            j_rec_after = wdb.execute(
                "SELECT steps_completed FROM worker_jobs WHERE dispatch_id=?", (disp_rec["dispatch_id"],)
            ).fetchone()
            assert int(j_rec_after["steps_completed"]) == 3
            skip_ev = wdb.execute(
                "SELECT * FROM worker_events WHERE dispatch_id=? AND kind='worker.wakeup_skipped_unchanged'",
                (disp_rec["dispatch_id"],),
            ).fetchone()
            assert skip_ev is not None
    finally:
        wstate.close()


def test_b703_crash_restart_checkpoint_recovery_without_repeating_committed_steps(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid, worker_dir = _setup_worker_env(tmp_path)
    token = "b703-token-2"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "crash_ws"
    ws_root.mkdir(parents=True)
    base_bytes = b"BASE\n"
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    (ws_root / "log.txt").write_bytes(base_bytes)

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "CrashRecovery703", ws_root)
            objective = "Append two checkpointed log entries with a shell check between them"
            snap = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-crash",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=objective,
                ),
            )
            disp = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-crash-disp",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    objective=objective,
                    allowed_tools=["workspace.read", "workspace.write", "command.run"],
                    allow_remote_tools=True,
                    remote_actions=[
                        {"tool": "workspace.write", "path": "log.txt", "mode": "append", "content": "STEP_ZERO\n"},
                        {"tool": "command.run", "command": "grep -q STEP_ZERO log.txt && echo STEP_ONE_VERIFIED"},
                        {"tool": "workspace.write", "path": "log.txt", "mode": "append", "content": "STEP_TWO\n"},
                    ],
                ),
            )

            # Also stage a second job to verify mid-command.run uncertain crash protection.
            obj_cmd = "Interrupted non-idempotent command"
            snap_cmd = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-uncertain-cmd",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_cmd,
                ),
            )
            disp_cmd = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-uncertain-cmd",
                    worker_id=wid,
                    snapshot_id=snap_cmd["snapshot_id"],
                    expected_manifest_sha256=snap_cmd["manifest_sha256"],
                    expected_snapshot_sha256=snap_cmd["snapshot_sha256"],
                    objective=obj_cmd,
                    allowed_tools=["command.run"],
                    allow_remote_tools=True,
                    remote_actions=[{"tool": "command.run", "command": "echo once"}],
                ),
            )

        srv.shutdown()
        srv.server_close()
        store.close()

        # Delay disp_cmd wakeup slightly so disp runs first and crashes right after step 0 commits.
        with wstate.transaction() as wdb:
            wdb.execute(
                "UPDATE worker_wakeups SET eligible_at_epoch=? WHERE dispatch_id=?",
                (time.time() + 3600, disp_cmd["dispatch_id"]),
            )

        def _crash_after_step_0(d_id: str, step_idx: int) -> None:
            if d_id == disp["dispatch_id"] and step_idx == 0:
                raise RuntimeError("Simulated abrupt worker crash after step 0 commit")

        wstate.on_step_committed = _crash_after_step_0
        with pytest.raises(RuntimeError, match="Simulated abrupt worker crash"):
            wstate.execute_pending_work()

        # Simulate a second job that crashed while `command.run` was in-flight (dead runner_pid).
        with wstate.transaction() as wdb:
            wdb.execute(
                """UPDATE worker_jobs SET status='running', checkpoint_json=?
                   WHERE dispatch_id=?""",
                (
                    canonical_json(
                        {
                            "runner_pid": 99999999,
                            "in_flight_step": {"step_index": 0, "tool": "command.run"},
                        }
                    ),
                    disp_cmd["dispatch_id"],
                ),
            )
        wstate.close()

        # Restart a brand-new WorkerState on the same directory and execute pending work!
        wstate2 = WorkerState(worker_dir)
        try:
            res = wstate2.execute_pending_work()
            assert res["recovered_jobs"] == 2
            assert res["processed_wakeups"] == 1
            assert res["outcomes"][0] == {
                "wakeup_id": res["outcomes"][0]["wakeup_id"],
                "dispatch_id": disp["dispatch_id"],
                "outcome": "succeeded",
            }

            with wstate2.transaction() as wdb2:
                job_row = wdb2.execute(
                    "SELECT * FROM worker_jobs WHERE dispatch_id=?", (disp["dispatch_id"],)
                ).fetchone()
                assert job_row["status"] == "succeeded"
                assert int(job_row["steps_completed"]) == 3
                worker_log = (Path(job_row["workspace_dir"]) / "log.txt").read_text(encoding="utf-8")
                # Step 0 MUST NOT have executed twice!
                assert worker_log == "BASE\nSTEP_ZERO\nSTEP_TWO\n"

                # Changeset base_sha256 MUST still reference original snapshot `BASE\n`, not intermediate STEP_ZERO!
                cs_row = wdb2.execute(
                    "SELECT * FROM worker_changesets WHERE dispatch_id=? AND relative_path='log.txt'",
                    (disp["dispatch_id"],),
                ).fetchone()
                assert cs_row["base_sha256"] == base_sha
                assert cs_row["remote_after_sha256"] == hashlib.sha256(b"BASE\nSTEP_ZERO\nSTEP_TWO\n").hexdigest()

                stdout_art = wdb2.execute(
                    "SELECT * FROM worker_artifacts WHERE dispatch_id=? AND relative_name='step-1-stdout.txt'",
                    (disp["dispatch_id"],),
                ).fetchone()
                assert stdout_art is not None
                assert "STEP_ONE_VERIFIED" in Path(stdout_art["file_path"]).read_text(encoding="utf-8")

                # Mid-flight command.run crash MUST halt in waiting_input (`uncertain_step_crash`), never re-run!
                cmd_row = wdb2.execute(
                    "SELECT * FROM worker_jobs WHERE dispatch_id=?", (disp_cmd["dispatch_id"],)
                ).fetchone()
                assert cmd_row["status"] == "waiting_input"
                assert cmd_row["error_kind"] == "uncertain_step_crash"
        finally:
            wstate2.close()
    finally:
        pass


def test_b703_missing_dependency_honesty_and_confinement_denials_a18(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid, _ = _setup_worker_env(tmp_path, allow_inference=True)
    token = "b703-token-3"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "a18_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "included.md").write_text("included snapshot text\n", encoding="utf-8")
    outside_secret = tmp_path / "outside_host_file.txt"
    outside_secret.write_text("DO_NOT_TOUCH\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "A18Honesty", ws_root)

            def _mk_dispatch(key: str, obj: str, **kwargs):
                sn = workers.preview_snapshot(
                    owner,
                    RemoteSnapshotPreviewRequest(
                        idempotency_key=f"{key}-snap",
                        worker_id=wid,
                        project_id=proj_id,
                        folder_id=folder_id,
                        objective=obj,
                    ),
                )
                return workers.dispatch_job(
                    owner,
                    RemoteDispatchCreateRequest(
                        idempotency_key=key,
                        worker_id=wid,
                        snapshot_id=sn["snapshot_id"],
                        expected_manifest_sha256=sn["manifest_sha256"],
                        expected_snapshot_sha256=sn["snapshot_sha256"],
                        objective=obj,
                        **kwargs,
                    ),
                )

            # A. Explicit laptop-only absolute path -> waiting_input (`missing_dependency`).
            d_laptop = _mk_dispatch(
                "b703-a18-laptop-path",
                "Read laptop-only notes",
                required_laptop_paths=["/home/owner/laptop_only_notes.md"],
            )
            # B. Step reads a relative file absent from approved snapshot -> waiting_input (`missing_dependency`).
            d_unsynced = _mk_dispatch(
                "b703-a18-unsynced-rel",
                "Read unsynced file",
                allowed_tools=["workspace.read"],
                allow_remote_tools=True,
                remote_actions=[{"tool": "workspace.read", "path": "not_in_snapshot.md"}],
            )
            # C. Inference-only dispatch when remote worker has no model runtime -> waiting_input (`missing_dependency`).
            d_no_rt = _mk_dispatch(
                "b703-a18-no-runtime",
                "Generate model summary on worker without runtime",
                allow_remote_inference=True,
                allow_remote_tools=False,
            )
            # D. Path traversal attempt (`../outside_host_file.txt`) -> failed (`permission_denied`).
            d_escape = _mk_dispatch(
                "b703-confinement-escape",
                "Attempt workspace path escape",
                allowed_tools=["workspace.write"],
                allow_remote_tools=True,
                remote_actions=[
                    {"tool": "workspace.write", "path": "../outside_host_file.txt", "content": "OVERWRITTEN"}
                ],
            )
            # E. Ungranted tool (`workspace.write` on read-only grant) -> failed (`permission_denied`).
            d_ungranted = _mk_dispatch(
                "b703-ungranted-tool",
                "Attempt ungranted write",
                allowed_tools=["workspace.read"],
                allow_remote_tools=True,
                remote_actions=[{"tool": "workspace.write", "path": "included.md", "content": "HACKED"}],
            )

        srv.shutdown()
        srv.server_close()
        store.close()

        tick = wstate.execute_pending_work(max_jobs=10)
        assert tick["processed_wakeups"] == 5

        with wstate.transaction() as wdb:
            for d_wait, expected_substr in [
                (d_laptop, "/home/owner/laptop_only_notes.md"),
                (d_unsynced, "not_in_snapshot.md"),
                (d_no_rt, "inference runtime"),
            ]:
                row = wdb.execute(
                    "SELECT * FROM worker_jobs WHERE dispatch_id=?", (d_wait["dispatch_id"],)
                ).fetchone()
                assert row["status"] == "waiting_input"
                assert row["error_kind"] == "missing_dependency"
                assert expected_substr in (row["missing_dependency"] or "")
                # Zero fabricated artifacts or changesets!
                assert (
                    wdb.execute(
                        "SELECT COUNT(*) AS c FROM worker_artifacts WHERE dispatch_id=?",
                        (d_wait["dispatch_id"],),
                    ).fetchone()["c"]
                    == 0
                )
                assert (
                    wdb.execute(
                        "SELECT COUNT(*) AS c FROM worker_changesets WHERE dispatch_id=?",
                        (d_wait["dispatch_id"],),
                    ).fetchone()["c"]
                    == 0
                )

            for d_deny in (d_escape, d_ungranted):
                row = wdb.execute(
                    "SELECT * FROM worker_jobs WHERE dispatch_id=?", (d_deny["dispatch_id"],)
                ).fetchone()
                assert row["status"] == "failed"
                assert row["error_kind"] == "permission_denied"

        assert outside_secret.read_text(encoding="utf-8") == "DO_NOT_TOUCH\n"
    finally:
        wstate.close()


def test_b703_step_boundary_fencing_and_standalone_daemon_subprocess(tmp_path: Path):
    store, _, workers, owner, wstate, srv, wid, worker_dir = _setup_worker_env(tmp_path)
    token = "b703-token-4"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    ws_root = tmp_path / "daemon_ws"
    ws_root.mkdir(parents=True)
    (ws_root / "input.txt").write_text("DAEMON_SUBPROCESS_OK\n", encoding="utf-8")

    try:
        with TestClient(app) as client:
            proj_id, folder_id = _register_workspace(client, headers, "Daemon703", ws_root)

            # 1. Dispatch 2-step job that gets fenced out mid-run right after step 0.
            obj1 = "Two-step job fenced after step 0"
            s1 = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-mid-fence",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj1,
                ),
            )
            d_fence = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-mid-fence",
                    worker_id=wid,
                    snapshot_id=s1["snapshot_id"],
                    expected_manifest_sha256=s1["manifest_sha256"],
                    expected_snapshot_sha256=s1["snapshot_sha256"],
                    logical_task_id="task:mid-fence",
                    objective=obj1,
                    allowed_tools=["workspace.read", "workspace.write"],
                    allow_remote_tools=True,
                    remote_actions=[
                        {"tool": "workspace.read", "path": "input.txt"},
                        {"tool": "workspace.write", "path": "should_not_exist.txt", "content": "STALE_OWNER"},
                    ],
                ),
            )

            # 2. Dispatch job to be executed by standalone `worker_daemon.py daemon` OS subprocess.
            obj2 = "Standalone daemon OS process job"
            s2 = workers.preview_snapshot(
                owner,
                RemoteSnapshotPreviewRequest(
                    idempotency_key="b703-snap-daemon-subproc",
                    worker_id=wid,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj2,
                ),
            )
            d_sub = workers.dispatch_job(
                owner,
                RemoteDispatchCreateRequest(
                    idempotency_key="b703-daemon-subproc",
                    worker_id=wid,
                    snapshot_id=s2["snapshot_id"],
                    expected_manifest_sha256=s2["manifest_sha256"],
                    expected_snapshot_sha256=s2["snapshot_sha256"],
                    objective=obj2,
                    allowed_tools=["workspace.read", "workspace.write"],
                    allow_remote_tools=True,
                    remote_actions=[
                        {"tool": "workspace.read", "path": "input.txt"},
                        {"tool": "workspace.write", "path": "daemon_out.txt", "content": "RAN_IN_DAEMON_PROCESS\n"},
                    ],
                ),
            )

        srv.shutdown()
        srv.server_close()
        store.close()

        # Defer d_sub while testing mid-run fencing on d_fence.
        with wstate.transaction() as wdb:
            wdb.execute(
                "UPDATE worker_wakeups SET eligible_at_epoch=? WHERE dispatch_id=?",
                (time.time() + 3600, d_sub["dispatch_id"]),
            )

        def _fence_out_after_step_0(d_id: str, step_idx: int) -> None:
            if d_id == d_fence["dispatch_id"] and step_idx == 0:
                with wstate.transaction() as db_f:
                    db_f.execute(
                        "UPDATE worker_fences SET highest_fencing_token=99, dispatch_id='reclaimed_local' WHERE logical_task_id='task:mid-fence'"
                    )

        wstate.on_step_committed = _fence_out_after_step_0
        res = wstate.execute_pending_work(max_jobs=1)
        assert res["outcomes"][0]["outcome"] == "fenced_out"

        with wstate.transaction() as wdb:
            f_row = wdb.execute(
                "SELECT * FROM worker_jobs WHERE dispatch_id=?", (d_fence["dispatch_id"],)
            ).fetchone()
            assert f_row["status"] == "cancelled"
            assert f_row["error_kind"] == "fenced_out"
            assert int(f_row["steps_completed"]) == 1
            assert not (Path(f_row["workspace_dir"]) / "should_not_exist.txt").exists()

            # Make d_sub eligible now for the standalone OS daemon subprocess!
            wdb.execute(
                "UPDATE worker_wakeups SET eligible_at_epoch=? WHERE dispatch_id=?",
                (time.time() - 1.0, d_sub["dispatch_id"]),
            )
        wstate.close()

        daemon_script = Path(__file__).resolve().parents[2] / "services/supervisor/src/fyp_supervisor/worker_daemon.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(daemon_script),
                "daemon",
                "--state-dir",
                str(worker_dir),
                "--poll-interval",
                "0.1",
                "--max-runtime-sec",
                "1",
            ],
            check=True,
            timeout=10.0,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        assert not (worker_dir / "daemon.pid").exists()

        wstate_check = WorkerState(worker_dir)
        try:
            with wstate_check.transaction() as wdb_c:
                sub_row = wdb_c.execute(
                    "SELECT * FROM worker_jobs WHERE dispatch_id=?", (d_sub["dispatch_id"],)
                ).fetchone()
                assert sub_row["status"] == "succeeded"
                assert int(sub_row["steps_completed"]) == 2
                assert (Path(sub_row["workspace_dir"]) / "daemon_out.txt").read_text(encoding="utf-8") == (
                    "RAN_IN_DAEMON_PROCESS\n"
                )
        finally:
            wstate_check.close()
    finally:
        pass
