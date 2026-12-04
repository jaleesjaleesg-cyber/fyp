"""B603: Explicitly enabled background service (`--background-service`, `service_status`,
`service_control`, parent-death survival on window close, headless wakeup execution,
re-attachment, truthful quit/power-off reporting), startup/crash/restart checkpoint
recovery without duplicate tool side effects, uncertain-tool reconciliation gating,
local runtime warmup deferral, and independent per-consumer event cursors (`FLG-008`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

from fastapi.testclient import TestClient

from fyp_contracts.models import (
    BackgroundServiceStatus,
    ResponsibilityDetail,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store, now
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import wait_for
from test_b406_routing_acceptance import FakeQualifiedRuntime


def key() -> str:
    return "k_" + identifier().replace("-", "")


def auth_headers(token: str = "secret") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _http_json(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        if hasattr(exc, "code") and hasattr(exc, "read"):
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {"raw": raw}
        raise


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        try:
            parts = stat_path.read_text().split()
            if len(parts) >= 3 and parts[2] == "Z":
                return False
        except OSError:
            return False
    return True


def test_detached_background_service_survives_window_close_runs_wakeups_and_quits_truthfully(tmp_path: Path):
    """Real OS process test: enabling background_service clears parent-death SIGTERM so the
    supervisor survives desktop launcher exit, detects and processes due wakeups headlessly,
    supports re-attachment via connection.json, and quits truthfully on quit_service.
    """
    profile_dir = tmp_path / "bg_profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "bg_workspace"
    workspace_dir.mkdir()
    (workspace_dir / "status.md").write_text("Headless background check v1\n", encoding="utf-8")

    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    py_paths = [
        str(repo_root / "services/supervisor/src"),
        str(repo_root / "packages/contracts/src"),
    ]
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    # Spawn a simulated desktop parent process that launches fyp_supervisor with --parent-pid <parent_pid>.
    launcher_code = (
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([\n"
        "    sys.executable, '-m', 'fyp_supervisor',\n"
        "    '--state', sys.argv[1],\n"
        "    '--parent-pid', str(os.getpid()),\n"
        "    '--no-runtime-autostart',\n"
        "    '--isolated-secrets',\n"
        "], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "time.sleep(60)\n"
    )
    launcher = subprocess.Popen(
        [sys.executable, "-c", launcher_code, str(profile_dir)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    sup_pid: int | None = None
    try:
        conn_file = profile_dir / "connection.json"
        conn = wait_for(
            lambda: json.loads(conn_file.read_text()) if conn_file.is_file() else None,
            lambda c: isinstance(c, dict) and bool(c.get("url")) and bool(c.get("token")),
            10,
        )
        base_url = conn["url"].rstrip("/")
        token = conn["token"]
        sup_pid = int(conn["pid"])
        assert conn.get("background_service") is False

        # 1) Initial service_status: off by default, truthful window-close vs stop vs quit vs power-off notices.
        code, st0 = _http_json(f"{base_url}/v1/service/status", token)
        assert code == 200
        parsed0 = BackgroundServiceStatus.model_validate(st0, strict=False)
        assert parsed0.enabled is False
        assert parsed0.detached is False
        assert "off" in parsed0.window_close_behavior.lower()
        assert "Stopping a responsibility" in parsed0.responsibility_stop_behavior
        assert "Quitting the background service" in parsed0.service_quit_behavior
        assert "sleep" in parsed0.host_poweroff_notice.lower() and "power" in parsed0.host_poweroff_notice.lower()
        assert "desktop_ui" in parsed0.consumer_cursors
        assert "agent_scheduler" in parsed0.consumer_cursors

        # 2) Explicitly enable background service via /v1/service/control.
        code, st1 = _http_json(
            f"{base_url}/v1/service/control",
            token,
            method="POST",
            payload={"idempotency_key": key(), "action": "enable"},
        )
        assert code == 200
        parsed1 = BackgroundServiceStatus.model_validate(st1, strict=False)
        assert parsed1.enabled is True
        assert parsed1.detached is True
        assert "keeps the local background service" in parsed1.window_close_behavior
        conn_updated = json.loads(conn_file.read_text())
        assert conn_updated.get("background_service") is True

        # 3) Close the simulated desktop parent process -> supervisor MUST survive!
        launcher.terminate()
        launcher.wait(timeout=5)
        time.sleep(0.5)
        assert _pid_alive(sup_pid), "Supervisor died when parent window exited despite background_service='enabled'!"
        code, health = _http_json(f"{base_url}/v1/health", token)
        assert code == 200 and health["status"] == "ready"

        # 4) Register a watched workspace and start a filesystem-watching responsibility while headless;
        # mutate disk while no desktop parent exists and prove the background scheduler thread wakes up,
        # fires the wakeup, creates the bounded run record, and advances `agent_scheduler` cursor.
        code, reg = _http_json(
            f"{base_url}/v1/workspaces",
            token,
            method="POST",
            payload={"root_path": str(workspace_dir), "name": "BgWorkspace"},
        )
        assert code in (200, 201, 202), reg
        project_id = reg["project_id"]
        wait_for(
            lambda: _http_json(f"{base_url}/v1/workspaces/{project_id}", token)[1],
            lambda c: c.get("registration_state") == "ready",
            10,
        )

        code, created = _http_json(
            f"{base_url}/v1/agents",
            token,
            method="POST",
            payload={
                "idempotency_key": key(),
                "name": "Headless filesystem monitor",
                "objective": "Watch status.md while desktop window is closed.",
                "project_id": project_id,
                "trigger_config": {
                    "run_on_start": False,
                    "watch_filesystem": True,
                    "min_wakeup_seconds": 1,
                },
            },
        )
        assert code == 201, created
        resp_id = created["responsibility_id"]

        code, started = _http_json(
            f"{base_url}/v1/agents/{resp_id}/start",
            token,
            method="POST",
            payload={"idempotency_key": key(), "run_immediately": False},
        )
        assert code == 200, started
        assert started["state"] == "waiting"

        # Mutate the watched workspace while headless!
        time.sleep(0.2)
        (workspace_dir / "status.md").write_text("Headless background check v2 — changed!\n", encoding="utf-8")

        # Re-read connection.json ("re-attaching" like reopening desktop window) and verify the headless
        # scheduler thread detected the change, fired the `filesystem_change` wakeup, and recorded the run!
        reattached_conn = json.loads(conn_file.read_text())
        assert reattached_conn["pid"] == sup_pid
        detail = wait_for(
            lambda: _http_json(
                f"{reattached_conn['url'].rstrip('/')}/v1/agents/{resp_id}",
                reattached_conn["token"],
            )[1],
            lambda d: any(w["kind"] == "filesystem_change" and w["state"] == "fired" for w in d.get("wakeups", []))
            and len(d.get("runs", [])) >= 1,
            10,
        )
        parsed_detail = ResponsibilityDetail.model_validate(detail, strict=False)
        assert parsed_detail.runs[0].trigger_kind == "filesystem_change"
        code, st_after = _http_json(f"{base_url}/v1/service/status", token)
        assert code == 200 and st_after["consumer_cursors"]["agent_scheduler"] > 0

        # 5) Explicitly quit background service -> supervisor exits cleanly and unlinks connection.json.
        code, quit_res = _http_json(
            f"{base_url}/v1/service/control",
            token,
            method="POST",
            payload={"idempotency_key": key(), "action": "quit_service"},
        )
        assert code == 200
        assert "quitting now" in quit_res["window_close_behavior"]

        wait_for(lambda: not conn_file.exists() and not _pid_alive(sup_pid), lambda ok: ok, 8)
        sup_pid = None

        # Verify durable audit events in canonical.sqlite (`service.background_enabled` and `service.quit`).
        check_store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
        try:
            kinds = [r[0] for r in check_store.db.execute("SELECT kind FROM events ORDER BY seq ASC").fetchall()]
            assert "service.background_enabled" in kinds
            assert "service.quit" in kinds
        finally:
            check_store.close()

        # 6) Also verify direct `--background-service` CLI launch sets background_service='enabled' immediately.
        profile2 = tmp_path / "cli_bg_profile"
        profile2.mkdir()
        bg_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "fyp_supervisor",
                "--state",
                str(profile2),
                "--background-service",
                "--no-runtime-autostart",
                "--isolated-secrets",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            conn2_file = profile2 / "connection.json"
            c2 = wait_for(
                lambda: json.loads(conn2_file.read_text()) if conn2_file.is_file() else None,
                lambda c: isinstance(c, dict) and bool(c.get("url")),
                10,
            )
            assert c2.get("background_service") is True
            code, st2 = _http_json(f"{c2['url'].rstrip('/')}/v1/service/status", c2["token"])
            assert code == 200 and st2["enabled"] is True and st2["detached"] is True
            _http_json(
                f"{c2['url'].rstrip('/')}/v1/service/control",
                c2["token"],
                method="POST",
                payload={"idempotency_key": key(), "action": "quit_service"},
            )
            bg_proc.wait(timeout=8)
        finally:
            if bg_proc.poll() is None:
                bg_proc.kill()
                bg_proc.wait()
    finally:
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait()
        if sup_pid is not None and _pid_alive(sup_pid):
            try:
                os.kill(sup_pid, signal.SIGKILL)
            except OSError:
                pass


class InterruptAfterStepOneRuntime(FakeQualifiedRuntime):
    """Executes Step 1 (`files.read`) normally, then blocks Step 2 until interrupted so graceful shutdown
    checkpoints Step 1 cleanly; a fresh runtime on restart then completes Step 2 without re-reading.
    """

    def __init__(self, step2_entered: threading.Event, *, profile: Path):
        read_call = {
            "type": "function",
            "function": {"name": "files_read", "arguments": {"path": "roadmap.md"}},
        }
        super().__init__(
            [
                ('<tool_call>\n{"name": "files_read", "arguments": {"path": "roadmap.md"}}\n</tool_call>', [read_call]),
                ("Should be interrupted before completing.", []),
            ],
            active="qwen3:1.7b",
            profile=profile,
        )
        self.step2_entered = step2_entered
        self._call_idx = 0

    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
        self._call_idx += 1
        if self._call_idx == 2:
            self.step2_entered.set()
            cancel.wait(timeout=10.0)
            if cancel.is_set():
                return
        yield from super().stream_chat(
            target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
        )


def test_graceful_shutdown_and_crash_recovery_resume_from_step_checkpoint_without_duplicate_tools(tmp_path: Path):
    """Service shutdown during Step 2 checkpoints Step 1 (`files.read` already committed); restarting
    the supervisor recovers the run at Step 2 (`attempt_number == 2`, same `logical_task_id`) with
    prior tool results in context and ZERO duplicate `files.read` executions, plus resets `processing` wakeups.
    """
    profile_dir = tmp_path / "recover_profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "recover_repo"
    workspace_dir.mkdir()
    (workspace_dir / "roadmap.md").write_text("Milestone 6 checkpoint token: ALPHA-603\n", encoding="utf-8")

    store = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    caller = Caller(store.identity["user_id"], "direct_ui")
    ws = Workspaces(store)
    ws.start()
    try:
        reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(workspace_dir), name="RecoverRepo"))
        project_id = reg["project_id"]
        wait_for(lambda: ws.coverage(caller, project_id), lambda c: c["registration_state"] == "ready", 10)
    finally:
        ws.close()
    store.close()

    # Phase 1: Start responsibility; Step 1 commits `files.read`, Step 2 blocks while supervisor closes cleanly.
    step2_entered = threading.Event()
    rt1 = InterruptAfterStepOneRuntime(step2_entered, profile=profile_dir)
    store1 = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    resp_id = ""
    logical_task_id = ""
    session_id = ""
    try:
        app1 = create_app(store1, "secret", runtime=rt1)
        with TestClient(app1, base_url="http://127.0.0.1") as client1:
            app1.state.agents.scheduler_interval = 3600.0
            c = client1.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Roadmap checkpoint reader",
                    "objective": "Read roadmap.md and report its token.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "limits": {"max_steps_per_run": 3},
                },
            )
            assert c.status_code == 201, c.text
            resp_id = c.json()["responsibility_id"]
            session_id = c.json()["session_id"]

            s = client1.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            assert s.status_code == 200, s.text
            assert step2_entered.wait(timeout=8.0), "Run never entered Step 2"
            d_in_flight = client1.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json()
            logical_task_id = d_in_flight["runs"][0]["logical_task_id"]
        # Exiting TestClient runs lifespan shutdown -> agents.close() checkpoints the in-flight run!

        row = store1.db.execute(
            "SELECT status, error_kind, steps_completed, checkpoint_json FROM agent_runs WHERE responsibility_id=?",
            (resp_id,),
        ).fetchone()
        assert row is not None
        assert row["status"] == "checkpointed"
        assert row["error_kind"] == "interrupted"
        assert row["steps_completed"] == 1
        ckpt = json.loads(row["checkpoint_json"])
        assert ckpt["step"] == 1
        assert len(ckpt["completed_tool_keys"]) == 1

        # Also insert a simulated mid-crash `processing` wakeup to prove recover() resets stale
        # `processing` wakeups back to `scheduled` without losing them.
        past_iso = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        stamp = now()
        with store1.transaction() as db:
            db.execute(
                """INSERT INTO agent_wakeups(
                    id, responsibility_id, user_id, kind, reason, next_action_reason,
                    scope_json, dedup_key, dependent_run_id, eligible_at,
                    coalesced_count, backoff_attempt, cursor_sha256, state,
                    resulting_run_id, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,'{}',?,NULL,?,1,0,NULL,'processing',NULL,?,?)""",
                (
                    identifier(),
                    resp_id,
                    caller.user_id,
                    "manual",
                    "Interrupted during simulated crash before enqueue",
                    "Crash recovery check",
                    f"crash_wakeup:{resp_id}",
                    past_iso,
                    stamp,
                    stamp,
                ),
            )
    finally:
        store1.close()

    # Phase 2: Reopen supervisor with a runtime that ONLY returns final text (would fail if Step 1 re-ran!).
    seen_messages: list[list[dict]] = []

    class ResumeStepTwoRuntime(FakeQualifiedRuntime):
        def __init__(self, *, profile: Path):
            super().__init__(
                [("Recovered cleanly at Step 2 with ALPHA-603 from prior checkpoint. [COMPLETED]", [])],
                active="qwen3:1.7b",
                profile=profile,
            )

        def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
            seen_messages.append(list(messages))
            yield from super().stream_chat(
                target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
            )

    rt2 = ResumeStepTwoRuntime(profile=profile_dir)
    store2 = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    try:
        app2 = create_app(store2, "secret", runtime=rt2)
        with TestClient(app2, base_url="http://127.0.0.1") as client2:
            app2.state.agents.scheduler_interval = 3600.0
            detail = wait_for(
                lambda: client2.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json(),
                lambda d: any(r["attempt_number"] == 2 and r["status"] == "succeeded" for r in d.get("runs", [])),
                10,
            )
            runs_by_attempt = sorted(detail["runs"], key=lambda r: r["attempt_number"])
            assert len(runs_by_attempt) == 2
            assert runs_by_attempt[0]["attempt_number"] == 1
            assert runs_by_attempt[0]["status"] == "checkpointed"
            assert runs_by_attempt[1]["attempt_number"] == 2
            assert runs_by_attempt[1]["logical_task_id"] == logical_task_id
            assert runs_by_attempt[1]["trigger_kind"] == "recovery"
            assert runs_by_attempt[1]["steps_completed"] == 2
            assert "ALPHA-603" in runs_by_attempt[1]["output_summary"]

            # Prove Step 1's `files.read` was executed ONLY ONCE across both attempts!
            tool_count = store2.db.execute(
                "SELECT COUNT(*) FROM tool_calls WHERE session_id=? AND tool_name='files.read'",
                (session_id,),
            ).fetchone()[0]
            assert tool_count == 1
            # Prove prior tool summary ('roadmap.md') was injected into Step 2's prompt on recovery!
            assert len(seen_messages) == 1
            joined_prompt = "\n".join(str(m.get("content", "")) for m in seen_messages[0])
            assert "roadmap.md" in joined_prompt

            # Prove the stale `processing` wakeup was reset to `scheduled` by recover() (0 stuck in `processing`,
            # and either awaiting tick in `scheduled` or already executed into `fired`).
            stuck = store2.db.execute(
                "SELECT COUNT(*) FROM agent_wakeups WHERE state='processing'"
            ).fetchone()[0]
            assert stuck == 0
            rec_ev = store2.db.execute(
                "SELECT data FROM events WHERE kind='agent.recovery_completed' ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            assert rec_ev is not None and json.loads(rec_ev[0])["reset_wakeups"] == 1
            reset_recovered = store2.db.execute(
                "SELECT COUNT(*) FROM agent_wakeups WHERE dedup_key=? AND state IN ('scheduled', 'fired', 'cancelled')",
                (f"crash_wakeup:{resp_id}",),
            ).fetchone()[0]
            assert reset_recovered == 1
    finally:
        store2.close()


def test_uncertain_changing_tool_recovery_blocks_until_owner_reconciles(tmp_path: Path):
    """If a crash leaves an in-flight run with an unchecked uncertain changing tool call (`files.write`),
    startup recovery marks the run `needs_reconciliation` and responsibility `needs_input` with zero
    duplicate executions, refuses `resume` while unreconciled, and resumes cleanly after reconciliation.
    """
    profile_dir = tmp_path / "uncertain_profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "uncertain_repo"
    workspace_dir.mkdir()

    store = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    caller = Caller(store.identity["user_id"], "direct_ui")
    ws = Workspaces(store)
    ws.start()
    try:
        reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(workspace_dir), name="UncertainRepo"))
        project_id = reg["project_id"]
        wait_for(lambda: ws.coverage(caller, project_id), lambda c: c["registration_state"] == "ready", 10)
    finally:
        ws.close()

    # Create a draft responsibility, then simulate a crash mid-run with an uncertain `files.write` tool call.
    rt_init = FakeQualifiedRuntime([], active="qwen3:1.7b", profile=profile_dir)
    app_init = create_app(store, "secret", runtime=rt_init)
    with TestClient(app_init, base_url="http://127.0.0.1") as client:
        app_init.state.agents.scheduler_interval = 3600.0
        c = client.post(
            "/v1/agents",
            headers=auth_headers(),
            json={
                "idempotency_key": key(),
                "name": "Report writer",
                "objective": "Write summary.txt once reconciled.",
                "project_id": project_id,
                "allowed_tools": ["files.write"],
            },
        )
        assert c.status_code == 201, c.text
        resp_id = c.json()["responsibility_id"]
        session_id = c.json()["session_id"]

    uncertain_call_id = identifier()
    crashed_run_id = identifier()
    logical_id = identifier()
    stamp = now()
    args_str = json.dumps({"path": "summary.txt", "content": "partial"})
    args_sha = hashlib.sha256(args_str.encode("utf-8")).hexdigest()
    with store.transaction() as db:
        db.execute("UPDATE responsibilities SET state='active', updated_at=? WHERE id=?", (stamp, resp_id))
        db.execute(
            """INSERT INTO agent_runs(
                id, responsibility_id, parent_run_id, session_id, user_id,
                command_id, grant_id, tool_grant_id, external_grant_id, wakeup_id,
                attempt_number, logical_task_id, trigger_kind, trigger_reason, objective,
                status, allowed_tools_json, project_id, folder_id,
                max_steps, steps_completed, max_tokens, tokens_used, max_seconds,
                checkpoint_json, steering_applied_seq, output_summary, reasoning_text,
                state_changed, error_kind, error, model_used, location_used,
                customization_revision, customization_sha256, configuration_sha256,
                created_at, started_at, updated_at, ended_at
            ) VALUES (?,?,NULL,?,?,NULL,NULL,NULL,NULL,NULL,
                      1,?,'manual_start','Initial run','Write summary.txt once reconciled.',
                      'running','["files.write"]',?,NULL,
                      6,0,4096,0,120,
                      ?,0,'',NULL,
                      0,NULL,NULL,'qwen3:1.7b','local_runtime',
                      NULL,NULL,NULL,
                      ?,?,?,NULL)""",
            (
                crashed_run_id,
                resp_id,
                session_id,
                caller.user_id,
                logical_id,
                project_id,
                json.dumps({"step": 0, "completed_tool_keys": [f"{crashed_run_id}:0:0"]}),
                stamp,
                stamp,
                stamp,
            ),
        )
        db.execute(
            """INSERT INTO tool_calls(
                id, user_id, session_id, message_id, command_id, grant_id, idempotency_key,
                source, tool_name, tool_version, side_effect, arguments_json, arguments_sha256,
                status, error_kind, error, policy_json, result_json, result_summary_json, result_sha256,
                side_effect_status, timeout_ms, created_at, started_at, ended_at,
                reconciliation, reconciled_at, project_id, folder_id, approved_at
            ) VALUES (?,?,?,NULL,NULL,NULL,?,
                      'model_proposal','files.write',1,'local_edit',?,?,
                      'uncertain','uncertain_effect','Supervisor crashed mid-write','{"allowed":true}',NULL,NULL,NULL,
                      'uncertain',5000,?,?,?,
                      NULL,NULL,?,NULL,?)""",
            (
                uncertain_call_id,
                caller.user_id,
                session_id,
                f"{crashed_run_id}:step1:1",
                args_str,
                args_sha,
                stamp,
                stamp,
                stamp,
                project_id,
                stamp,
            ),
        )
    store.close()

    # Reopen supervisor -> recover() MUST block auto-replay and mark needs_reconciliation!
    rt_after = FakeQualifiedRuntime(
        [("Reconciled and completed cleanly without duplicate write. [COMPLETED]", [])],
        active="qwen3:1.7b",
        profile=profile_dir,
    )
    store2 = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    try:
        app2 = create_app(store2, "secret", runtime=rt_after)
        with TestClient(app2, base_url="http://127.0.0.1") as client2:
            app2.state.agents.scheduler_interval = 3600.0
            d = client2.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json()
            assert d["responsibility"]["state"] == "needs_input"
            assert d["runs"][0]["run_id"] == crashed_run_id
            assert d["runs"][0]["status"] == "needs_reconciliation"
            assert rt_after.requests == []

            # Notification of kind `needs_input` was recorded for the owner.
            overview = client2.get("/v1/agents", headers=auth_headers()).json()
            assert any(
                n["responsibility_id"] == resp_id and n["kind"] == "needs_input"
                for n in overview["notifications"]
            )

            # Attempting to resume BEFORE reconciling the uncertain changing tool call is refused!
            refused = client2.post(
                f"/v1/agents/{resp_id}/resume",
                headers=auth_headers(),
                json={"idempotency_key": key(), "reason": "Try premature resume"},
            )
            assert refused.status_code == 409
            assert "uncertain tool call" in refused.json()["detail"].lower()

            # Owner inspects and reconciles the uncertain tool call (`outcome='none'`).
            rec = client2.post(
                f"/v1/tools/calls/{uncertain_call_id}/reconcile",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "outcome": "none",
                },
            )
            assert rec.status_code == 200, rec.text
            assert rec.json()["side_effect_status"] == "none"

            # Now owner resume succeeds cleanly (`attempt_number == 2`, same `logical_task_id`)!
            resumed = client2.post(
                f"/v1/agents/{resp_id}/resume",
                headers=auth_headers(),
                json={"idempotency_key": key(), "reason": "Reconciled summary.txt"},
            )
            assert resumed.status_code == 200, resumed.text
            final_detail = wait_for(
                lambda: client2.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json(),
                lambda data: any(r["attempt_number"] == 2 and r["status"] == "succeeded" for r in data["runs"]),
                10,
            )
            attempt2 = [r for r in final_detail["runs"] if r["attempt_number"] == 2][0]
            assert attempt2["logical_task_id"] == logical_id
            assert final_detail["responsibility"]["state"] == "completed"
    finally:
        store2.close()


def test_flg008_independent_event_consumers_and_warmup_deferral(tmp_path: Path):
    """FLG-008 + B603 warmup guard:
    1) `desktop_ui` and `agent_scheduler` maintain independent cursors on `/v1/events/pending` and `/v1/events/ack`.
    2) While the local runtime is still warming up (`state='starting'`, `ready=False`), due `local` wakeups stay
       `scheduled` rather than failing; once `ready=True`, the scheduler dispatches and completes them.
    """
    profile_dir = tmp_path / "flg008_profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "flg008_repo"
    workspace_dir.mkdir()
    (workspace_dir / "item.txt").write_text("Warmup check\n", encoding="utf-8")

    class WarmupRuntime(FakeQualifiedRuntime):
        def __init__(self, *, profile: Path):
            super().__init__(
                [("Completed after local runtime finished warming up.", [])],
                active="qwen3:1.7b",
                profile=profile,
            )
            self.warming = False

        def set_warming(self, warming: bool) -> None:
            self.warming = warming
            self.ready = not warming

        def status(self) -> dict:
            base = super().status()
            if self.warming:
                base["state"] = "starting"
            return base

    rt = WarmupRuntime(profile=profile_dir)
    store = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    try:
        caller = Caller(store.identity["user_id"], "direct_ui")
        ws = Workspaces(store)
        ws.start()
        try:
            reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(workspace_dir), name="WarmupRepo"))
            project_id = reg["project_id"]
            wait_for(lambda: ws.coverage(caller, project_id), lambda c: c["registration_state"] == "ready", 10)
        finally:
            ws.close()

        app = create_app(store, "secret", runtime=rt)
        app.state.agents.scheduler_interval = 3600.0
        with TestClient(app, base_url="http://127.0.0.1") as client:
            agents = app.state.agents
            # Wait briefly for the single initial startup tick of `_scheduler_loop` to settle.
            time.sleep(0.05)
            sched_before = client.get("/v1/events/pending?consumer=agent_scheduler", headers=auth_headers()).json()["cursor"]

            # Simulate local runtime warming up (`state='starting'`, `ready=False`) BEFORE scheduling due wakeup.
            rt.set_warming(True)
            assert agents._local_runtime_warming_up() is True

            due_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            c = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Warmup-aware local check",
                    "objective": "Run once local runtime finishes starting.",
                    "project_id": project_id,
                },
            )
            assert c.status_code == 201, c.text
            resp_id = c.json()["responsibility_id"]
            s = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            assert s.status_code == 200, s.text
            w = client.post(
                f"/v1/agents/{resp_id}/wakeups",
                headers=auth_headers(),
                json={"idempotency_key": key(), "kind": "one_time", "eligible_at": due_at, "reason": "Startup due"},
            )
            assert w.status_code == 201, w.text

            # Wait briefly in case `schedule_wakeup` woke `_scheduler_loop` while warming up.
            time.sleep(0.05)
            # Emit one more responsibility update so new unconsumed events exist for BOTH consumers!
            u = client.post(
                f"/v1/agents/{resp_id}/update",
                headers=auth_headers(),
                json={"idempotency_key": key(), "persistent_notes": "Consumer isolation check"},
            )
            assert u.status_code == 200, u.text

            # Check independent pending events BEFORE acknowledging `desktop_ui`.
            ui_pending = client.get("/v1/events/pending?consumer=desktop_ui", headers=auth_headers())
            sched_pending = client.get("/v1/events/pending?consumer=agent_scheduler", headers=auth_headers())
            assert ui_pending.status_code == 200 and sched_pending.status_code == 200
            ui_events = ui_pending.json()["events"]
            sched_events_before = sched_pending.json()["events"]
            assert len(ui_events) > 0 and len(sched_events_before) > 0
            top_seq = ui_events[-1]["seq"]
            sched_cur = sched_pending.json()["cursor"]
            assert sched_cur >= sched_before and sched_cur < top_seq

            # Acknowledge ONLY `desktop_ui` through `top_seq` -> `agent_scheduler` MUST still see its unconsumed events!
            ack_ui = client.post(
                "/v1/events/ack",
                headers=auth_headers(),
                json={"through": top_seq, "consumer": "desktop_ui"},
            )
            assert ack_ui.status_code == 200
            assert client.get("/v1/events/pending?consumer=desktop_ui", headers=auth_headers()).json()["events"] == []
            sched_still = client.get("/v1/events/pending?consumer=agent_scheduler", headers=auth_headers()).json()
            assert sched_still["cursor"] == sched_cur
            assert [e["seq"] for e in sched_still["events"]] == [e["seq"] for e in sched_events_before]

            # Invalid consumer name is rejected cleanly with 400.
            bad_cons = client.get("/v1/events/pending?consumer=../bad", headers=auth_headers())
            assert bad_cons.status_code == 400

            tick1 = agents.tick_scheduler(wait=True)
            assert tick1["launched_runs"] == []
            assert len(tick1["deferred_wakeups"]) == 1
            d_warm = client.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json()
            assert d_warm["wakeups"][0]["state"] == "scheduled"
            assert d_warm["runs"] == []
            # Scheduler advanced its own event cursor without disturbing `desktop_ui`!
            st_cursors = client.get("/v1/service/status", headers=auth_headers()).json()["consumer_cursors"]
            assert st_cursors["desktop_ui"] == top_seq
            assert st_cursors["agent_scheduler"] >= top_seq

            # Now finish warming up (`ready=True`) -> next tick dispatches and completes the deferred wakeup!
            rt.set_warming(False)
            tick2 = agents.tick_scheduler(wait=True)
            assert len(tick2["launched_runs"]) == 1
            d_done = client.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json()
            assert d_done["runs"][0]["status"] == "succeeded"
            assert "Completed after local runtime finished warming up" in d_done["runs"][0]["output_summary"]
    finally:
        store.close()
