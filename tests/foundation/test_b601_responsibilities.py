"""B601: Persistent responsibility definitions, explicit create/start lifecycle,
bounded runs, step checkpoints, saved permissions, and quarantine/erasure rules.
"""
from __future__ import annotations

import json
import sqlite3
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    AgentCommandRequest,
    AgentCommandResult,
    AgentLimits,
    AgentTriggerConfig,
    CreateResponsibilityRequest,
    DeleteHistoryRequest,
    ExportRequest,
    ImportInspectRequest,
    ImportRequest,
    ResponsibilitiesOverview,
    ResponsibilityDetail,
    ResponsibilityLifecycleRequest,
    ResponsibilityRecord,
    StartResponsibilityRequest,
    UpdateResponsibilityRequest,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.policy import Caller, PolicyDenied
import fyp_supervisor.store as store_mod
from fyp_supervisor.store import REBUILDS, SCHEMA_VERSION, Store
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import wait_for
from test_b406_routing_acceptance import FakeQualifiedRuntime


def key() -> str:
    return "k_" + identifier().replace("-", "")


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer secret"}


def test_schema_v16_migration_backup_and_tables(tmp_path: Path):
    """Upgrading a v15 database to v16 writes a 0600 backup and creates all M6 tables cleanly."""
    assert SCHEMA_VERSION >= 16
    db_path = tmp_path / "upgrade.sqlite"
    conn = sqlite3.connect(db_path)
    conn.isolation_level = None
    v15_migrations = [
        (
            getattr(store_mod, "MIGRATION" if idx == 1 else f"MIGRATION_{idx}"),
            getattr(store_mod, "CHECKSUM" if idx == 1 else f"CHECKSUM_{idx}"),
        )
        for idx in range(1, 16)
    ]
    for idx, (script, checksum) in enumerate(v15_migrations, start=1):
        rebuild = idx in REBUILDS
        if rebuild:
            conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(
            "BEGIN IMMEDIATE;"
            + script
            + f"INSERT INTO metadata VALUES ('migration_{idx}_sha256','{checksum}');"
            + f"PRAGMA user_version={idx};"
            + "COMMIT;"
        )
        if rebuild:
            conn.execute("PRAGMA foreign_keys=ON")
    conn.close()

    store = Store(db_path, isolated_secrets=True)
    try:
        backups = list(tmp_path.glob("upgrade.sqlite.before-v16-*"))
        assert len(backups) == 1
        assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600

        with store.lock:
            version = store.db.execute("PRAGMA user_version").fetchone()[0]
            assert version == SCHEMA_VERSION
            tables = {
                r[0]
                for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            assert {
                "responsibilities",
                "agent_runs",
                "agent_wakeups",
                "agent_steerings",
                "agent_notifications",
                "event_consumers",
            } <= tables
            indexes = {
                r[0]
                for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            assert "agent_wakeups_active_dedup" in indexes
            assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        store.close()


def test_draft_responsibility_stays_inactive_and_non_owner_callers_rejected(tmp_path: Path):
    """Draft creation performs zero model/tool/wakeup work; non-direct_ui callers are denied."""
    rt = FakeQualifiedRuntime([("Should never run while draft", [])], active="qwen3:1.7b", profile=tmp_path)
    store = Store(tmp_path / "state.sqlite", isolated_secrets=True)
    try:
        with TestClient(create_app(store, "secret", runtime=rt), base_url="http://127.0.0.1") as client:
            # Create via REST endpoint
            create_key = key()
            res = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": create_key,
                    "name": "Monitor build notes",
                    "objective": "Summarize open build notes cleanly.",
                    "completion_condition": "All open notes summarized.",
                    "allowed_tools": ["time.now"],
                    "trigger_config": {"interval_seconds": 60, "min_wakeup_seconds": 10},
                },
            )
            assert res.status_code == 201, res.text
            draft = ResponsibilityRecord.model_validate(res.json(), strict=False)
            assert draft.state == "draft"
            assert draft.started_at is None
            assert draft.runs_completed == 0
            assert draft.next_wakeup_at is None
            assert draft.saved_permissions.approved_by_command_id is None
            assert rt.requests == []

            # Replay with same idempotency_key returns identical draft; altered body fails 409
            replay = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": create_key,
                    "name": "Monitor build notes",
                    "objective": "Summarize open build notes cleanly.",
                    "completion_condition": "All open notes summarized.",
                    "allowed_tools": ["time.now"],
                    "trigger_config": {"interval_seconds": 60, "min_wakeup_seconds": 10},
                },
            )
            assert replay.status_code == 201
            assert replay.json()["responsibility_id"] == str(draft.responsibility_id)

            mismatch = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": create_key,
                    "name": "Different name",
                    "objective": "Summarize open build notes cleanly.",
                },
            )
            assert mismatch.status_code == 409

            # Create via `/agent create` slash command also remains inactive `draft`
            cmd_res = client.post(
                "/v1/agents/commands",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "command": "/agent create Inbox watcher :: Check inbox notes once started",
                },
            )
            assert cmd_res.status_code == 200, cmd_res.text
            cmd_parsed = AgentCommandResult.model_validate(cmd_res.json(), strict=False)
            assert cmd_parsed.action == "created"
            assert cmd_parsed.responsibility is not None
            assert cmd_parsed.responsibility.state == "draft"

            # Verify zero runs, zero grants, zero wakeups exist in SQLite
            with store.lock:
                assert store.db.execute("SELECT count(*) FROM agent_runs").fetchone()[0] == 0
                assert store.db.execute("SELECT count(*) FROM agent_wakeups").fetchone()[0] == 0
                assert (
                    store.db.execute("SELECT count(*) FROM grants WHERE capability='agent.run'").fetchone()[0]
                    == 0
                )

            # Non-direct_ui callers (prompt injection / model output / tool output / workspace file) rejected!
            agents_mgr = client.app.state.agents
            uid = store.identity["user_id"]
            for untrusted_source in ("model_output", "tool_output", "workspace_file", "remote_worker"):
                bad_caller = Caller(uid, untrusted_source)
                with pytest.raises(PolicyDenied):
                    agents_mgr.create(
                        bad_caller,
                        CreateResponsibilityRequest(idempotency_key=key(), name="Injected", objective="Run"),
                    )
                with pytest.raises(PolicyDenied):
                    agents_mgr.start(
                        bad_caller,
                        str(draft.responsibility_id),
                        StartResponsibilityRequest(idempotency_key=key()),
                    )
                with pytest.raises(PolicyDenied):
                    agents_mgr.execute_command(
                        bad_caller,
                        AgentCommandRequest(
                            idempotency_key=key(),
                            command=f"/agent start {draft.responsibility_id}",
                        ),
                    )
            with pytest.raises(PolicyDenied):
                agents_mgr.start(
                    Caller(identifier(), "direct_ui"),
                    str(draft.responsibility_id),
                    StartResponsibilityRequest(idempotency_key=key()),
                )
    finally:
        store.close()


def test_manual_start_executes_bounded_steps_checkpoints_and_enforces_limits(tmp_path: Path):
    """Explicit start runs multi-step tool loop, commits step checkpoints, and enforces step/token/run caps."""
    time_call = {"type": "function", "function": {"name": "time_now", "arguments": {}}}
    script = [
        # Run 1 (2 steps: tool call -> completion)
        ('<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>', [time_call]),
        ("Checked current timestamp; summary is up to date. [COMPLETED]", []),
        # Run 2 (exceeds max_steps_per_run=2: proposes tools on both steps and stops cleanly at step 2)
        ('<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>', [time_call]),
        ('<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>', [time_call]),
        ("Should NOT execute step 3!", []),
    ]
    rt = FakeQualifiedRuntime(script, active="qwen3:1.7b", profile=tmp_path)
    store = Store(tmp_path / "state.sqlite", isolated_secrets=True)
    try:
        with TestClient(create_app(store, "secret", runtime=rt), base_url="http://127.0.0.1") as client:
            created = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Timestamp Auditor",
                    "objective": "Check the current clock and report a brief status.",
                    "completion_condition": "Clock checked once.",
                    "allowed_tools": ["time.now"],
                    "limits": {
                        "max_steps_per_run": 3,
                        "max_seconds_per_run": 30,
                        "max_tokens_per_run": 4096,
                        "max_runs": 1,
                    },
                },
            ).json()
            resp_id = created["responsibility_id"]

            started = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            assert started.status_code == 200, started.text
            done_view = ResponsibilityRecord.model_validate(started.json(), strict=False)
            assert done_view.state == "completed"
            assert done_view.runs_completed == 1
            assert done_view.checkpoint.step == 2
            assert len(done_view.checkpoint.completed_tool_keys) == 1
            assert done_view.saved_permissions.approved_by_command_id is not None
            assert done_view.customization_revision == 1

            detail = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert len(detail.runs) == 1
            run_rec = detail.runs[0]
            assert run_rec.status == "succeeded"
            assert run_rec.steps_completed == 2
            assert run_rec.tokens_used > 0
            assert run_rec.model_used == "qwen3:1.7b"
            assert run_rec.configuration_sha256 is not None
            assert len(detail.notifications) == 1
            assert detail.notifications[0].kind == "result"

            # Verify durable step checkpoint events and revoked run-level grants
            events = client.get("/v1/events", headers=auth_headers()).json()["events"]
            ckpt_events = [
                e for e in events if e["kind"] == "agent.step_checkpointed" and e["data"]["run_id"] == str(run_rec.run_id)
            ]
            assert [e["data"]["step"] for e in ckpt_events] == [1, 2]

            with store.lock:
                run_row = store.db.execute("SELECT * FROM agent_runs WHERE id=?", (str(run_rec.run_id),)).fetchone()
                for gid in (run_row["grant_id"], run_row["tool_grant_id"]):
                    grow = store.db.execute("SELECT revoked_at FROM grants WHERE id=?", (gid,)).fetchone()
                    assert grow["revoked_at"] is not None

            # Starting again when max_runs=1 is reached must be refused with 409!
            over_limit = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            assert over_limit.status_code == 409
            assert "max_runs" in over_limit.json()["detail"]

            # Update limits to max_steps_per_run=2, max_runs=2 and run again: stops cleanly at 2 steps!
            upd = client.post(
                f"/v1/agents/{resp_id}/update",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "limits": {
                        "max_steps_per_run": 2,
                        "max_seconds_per_run": 30,
                        "max_tokens_per_run": 4096,
                        "max_runs": 2,
                    },
                },
            )
            assert upd.status_code == 200
            second_run = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            assert second_run.status_code == 200
            detail2 = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json(),
                strict=False,
            )
            latest = detail2.runs[0]
            assert latest.status == "succeeded"
            assert latest.steps_completed == 2
            # Step 3 in script was never consumed!
            assert len(rt.script) == 1
    finally:
        store.close()


def test_saved_allowed_tools_and_write_approval_boundary(tmp_path: Path):
    """Saved read-only tools run while global assistant_tools='off'; unlisted tools deny; writes require approval."""
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    (ws_dir / "notes.txt").write_text("sprint-goal: zero regressions\n", encoding="utf-8")

    read_ok = {"type": "function", "function": {"name": "files_read", "arguments": {"path": "notes.txt"}}}
    unlisted_time = {"type": "function", "function": {"name": "time_now", "arguments": {}}}
    write_attempt = {
        "type": "function",
        "function": {"name": "files_write", "arguments": {"path": "notes.txt", "content": "overwritten"}},
    }
    script = [
        # Step 1: proposes allowed `files.read` AND unlisted read-only `time.now`
        (
            '<tool_call>\n{"name": "files_read", "arguments": {"path": "notes.txt"}}\n</tool_call>',
            [read_ok, unlisted_time],
        ),
        # Step 2: proposes approval-gated `files.write` -> must pause in waiting_input without modifying disk!
        (
            '<tool_call>\n{"name": "files_write", "arguments": {"path": "notes.txt", "content": "overwritten"}}\n</tool_call>',
            [write_attempt],
        ),
    ]
    rt = FakeQualifiedRuntime(script, active="qwen3:1.7b", profile=tmp_path / "profile")
    (tmp_path / "profile").mkdir(parents=True, exist_ok=True)
    store = Store(tmp_path / "profile" / "state.sqlite", isolated_secrets=True)
    try:
        # Global chat assistant_tools remains 'off'!
        assert store.setting("assistant_tools") == "off"
        caller = Caller(store.identity["user_id"], "direct_ui")
        ws = Workspaces(store)
        ws.start()
        try:
            reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(ws_dir), name="Repo"))
            proj_id = reg["project_id"]
            cov = wait_for(
                lambda: ws.coverage(caller, proj_id),
                lambda c: c["registration_state"] == "ready" and len(c["folders"]) >= 1,
                10,
            )
            root_folder_id = next(f["folder_id"] for f in cov["folders"] if f["relative_path"] in ("", "."))
        finally:
            ws.close()

        with TestClient(create_app(store, "secret", runtime=rt), base_url="http://127.0.0.1") as client:
            created = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Scoped Note Reviewer",
                    "objective": "Inspect notes.txt in Repo and draft updates.",
                    "project_id": proj_id,
                    "folder_id": root_folder_id,
                    "allowed_tools": ["files.read", "files.write"],
                },
            )
            assert created.status_code == 201, created.text
            resp_id = created.json()["responsibility_id"]

            started = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            assert started.status_code == 200, started.text
            view = ResponsibilityRecord.model_validate(started.json(), strict=False)
            assert view.state == "needs_input"

            # Verify disk file was NOT modified!
            assert (ws_dir / "notes.txt").read_text(encoding="utf-8") == "sprint-goal: zero regressions\n"

            # Verify exact tool_calls statuses in SQLite
            with store.lock:
                calls = store.db.execute(
                    "SELECT tool_name, status, error FROM tool_calls ORDER BY rowid ASC"
                ).fetchall()
                by_tool = {r["tool_name"]: (r["status"], r["error"]) for r in calls}
                assert by_tool["files.read"][0] == "succeeded"
                assert by_tool["time.now"][0] == "denied"
                assert "allowed tools" in (by_tool["time.now"][1] or "")
                assert by_tool["files.write"][0] == "needs_approval"

            ov = ResponsibilitiesOverview.model_validate(
                client.get("/v1/agents", headers=auth_headers()).json(),
                strict=False,
            )
            assert ov.unread_notifications >= 1
            assert any(n.kind == "needs_input" for n in ov.notifications)
    finally:
        store.close()


def test_local_agent_never_uses_external_provider_and_quarantines_on_import(tmp_path: Path):
    """Local responsibilities never call configured external providers; export/import quarantines active agents."""
    rt = FakeQualifiedRuntime([("Completed local note check. [COMPLETED]", [])], active="qwen3:1.7b", profile=tmp_path / "prof")
    (tmp_path / "prof").mkdir(parents=True, exist_ok=True)
    store = Store(tmp_path / "prof" / "state.sqlite", isolated_secrets=True)
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    try:
        with TestClient(create_app(store, "secret", runtime=rt), base_url="http://127.0.0.1") as client:
            # Configure an external provider in the profile
            prov_res = client.post(
                "/v1/providers",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "provider_kind": "gemini",
                    "display_name": "Gemini Free Quota",
                    "api_key": "AIzaSyTestFakeKeyValueForLocalAgentCheck0001",
                    "billing_tier": "free_quota",
                },
            )
            assert prov_res.status_code == 200, prov_res.text

            # 0) Normal local text responsibility runs locally and never touches external provider
            local_ok = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Local Status Note",
                    "objective": "Summarize local release notes.",
                },
            ).json()
            local_started = client.post(
                f"/v1/agents/{local_ok['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            ).json()
            assert local_started["state"] == "completed"

            # 1) Create a responsibility asking for an unsupported capability (vision inspection of .png)
            img_resp = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Diagram Inspector",
                    "objective": "Inspect architecture.png and summarize its visual layout.",
                },
            ).json()
            img_started = client.post(
                f"/v1/agents/{img_resp['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            ).json()
            assert img_started["state"] == "needs_input"
            assert img_started["suggested_external_model"] is not None
            assert "Gemini Free Quota" in img_started["suggested_external_model"]

            # Zero external provider calls were attempted!
            with store.lock:
                assert store.db.execute("SELECT count(*) FROM external_calls").fetchone()[0] == 0

            # Stop the needs_input responsibility so export is permitted
            client.post(
                f"/v1/agents/{img_resp['responsibility_id']}/stop",
                headers=auth_headers(),
                json={"idempotency_key": key(), "reason": "Done checking capability refusal"},
            )

            # 2) Create a paused responsibility and verify active responsibilities block export until paused/stopped
            active_wait = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Scheduled Checker",
                    "objective": "Check release checklist.",
                    "trigger_config": {"interval_seconds": 300, "min_wakeup_seconds": 30, "run_on_start": False},
                },
            ).json()
            client.post(
                f"/v1/agents/{active_wait['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            # Active ('waiting') responsibility blocks session deletion!
            del_active = client.post(
                f"/v1/history/sessions/{active_wait['session_id']}/delete",
                headers=auth_headers(),
                json={"idempotency_key": key()},
            )
            assert del_active.status_code == 409

            # Pause so no run is executing, then export
            client.post(
                f"/v1/agents/{active_wait['responsibility_id']}/pause",
                headers=auth_headers(),
                json={"idempotency_key": key()},
            )
            exp_res = client.post(
                "/v1/data/export",
                headers=auth_headers(),
                json={"directory": str(export_dir)},
            )
            assert exp_res.status_code == 201, exp_res.text
            export_file = exp_res.json()["path"]

            # Stop and delete session cleanly
            client.post(
                f"/v1/agents/{active_wait['responsibility_id']}/stop",
                headers=auth_headers(),
                json={"idempotency_key": key()},
            )
            del_stopped = client.post(
                f"/v1/history/sessions/{active_wait['session_id']}/delete",
                headers=auth_headers(),
                json={"idempotency_key": key()},
            )
            assert del_stopped.status_code == 200, del_stopped.text

        # Import into a fresh profile: paused responsibility must be quarantined as inactive `draft` with 0 grants!
        dest_dir = tmp_path / "imported_profile"
        dest_dir.mkdir()
        dest_store = Store(dest_dir / "imported.sqlite", isolated_secrets=True)
        try:
            with TestClient(create_app(dest_store, "secret", runtime=rt), base_url="http://127.0.0.1") as client2:
                insp = client2.post(
                    "/v1/data/import/inspect",
                    headers=auth_headers(),
                    json={"path": export_file},
                )
                assert insp.status_code == 200, insp.text
                imp = client2.post(
                    "/v1/data/import",
                    headers=auth_headers(),
                    json={
                        "idempotency_key": key(),
                        "path": export_file,
                        "expected_sha256": insp.json()["file_sha256"],
                    },
                )
                assert imp.status_code == 201, imp.text
                ov2 = ResponsibilitiesOverview.model_validate(
                    client2.get("/v1/agents", headers=auth_headers()).json(),
                    strict=False,
                )
                imported_sched = next(r for r in ov2.responsibilities if r.name == "Scheduled Checker")
                assert imported_sched.state == "draft"
                assert imported_sched.execution_target == "local"
                assert imported_sched.external_grant_id is None
                assert imported_sched.saved_permissions.approved_by_command_id is None
                with dest_store.lock:
                    assert dest_store.db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
                    assert dest_store.db.execute("SELECT count(*) FROM agent_wakeups").fetchone()[0] == 0
        finally:
            dest_store.close()
    finally:
        store.close()


def test_token_and_wall_clock_run_budgets_enforced(tmp_path: Path):
    """Per-run token and wall-clock budgets checkpoint cleanly instead of looping unboundedly."""
    import time as time_mod

    time_call = {"type": "function", "function": {"name": "time_now", "arguments": {}}}

    class SlowStepRuntime(FakeQualifiedRuntime):
        def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
            time_mod.sleep(1.1)
            yield from super().stream_chat(
                target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
            )

    script = [
        # Token-capped run: step 1 consumes prompt+eval > 128 tokens, halting before step 2!
        ('<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>\nStep one note.', [time_call]),
        ("Should NOT run step 2 under 128-token budget!", []),
    ]
    rt_tok = FakeQualifiedRuntime(script, active="qwen3:1.7b", profile=tmp_path / "tok")
    store = Store(tmp_path / "tok.sqlite", isolated_secrets=True)
    try:
        with TestClient(create_app(store, "secret", runtime=rt_tok), base_url="http://127.0.0.1") as client:
            resp = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Token Budget Guard",
                    "objective": "Verify max_tokens_per_run halts multi-step loop.",
                    "allowed_tools": ["time.now"],
                    "limits": {
                        "max_steps_per_run": 4,
                        "max_seconds_per_run": 30,
                        "max_tokens_per_run": 128,
                        "max_runs": 5,
                    },
                },
            ).json()
            client.post(
                f"/v1/agents/{resp['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            det = client.get(f"/v1/agents/{resp['responsibility_id']}", headers=auth_headers()).json()
            assert det["runs"][0]["status"] == "checkpointed"
            assert det["runs"][0]["steps_completed"] == 1
            assert len(rt_tok.script) == 1
    finally:
        store.close()

    # Wall-clock cap (max_seconds_per_run=5 can't be <5 by contract, so test 5 steps * 1.1s where max_seconds_per_run=5 stops before step 6!)
    slow_script = [
        (f'<tool_call>\n{{"name": "time_now", "arguments": {{}}}}\n</tool_call>\nStep {i}', [time_call])
        for i in range(1, 8)
    ]
    rt_sec = SlowStepRuntime(slow_script, active="qwen3:1.7b", profile=tmp_path / "sec")
    store_sec = Store(tmp_path / "sec.sqlite", isolated_secrets=True)
    try:
        with TestClient(create_app(store_sec, "secret", runtime=rt_sec), base_url="http://127.0.0.1") as client:
            resp_s = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Time Budget Guard",
                    "objective": "Verify max_seconds_per_run halts multi-step loop.",
                    "allowed_tools": ["time.now"],
                    "limits": {
                        "max_steps_per_run": 7,
                        "max_seconds_per_run": 5,
                        "max_tokens_per_run": 8192,
                        "max_runs": 5,
                    },
                },
            ).json()
            client.post(
                f"/v1/agents/{resp_s['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "wait": True},
            )
            det_s = client.get(f"/v1/agents/{resp_s['responsibility_id']}", headers=auth_headers()).json()
            assert det_s["runs"][0]["status"] == "checkpointed"
            assert 1 <= det_s["runs"][0]["steps_completed"] < 7
    finally:
        store_sec.close()

