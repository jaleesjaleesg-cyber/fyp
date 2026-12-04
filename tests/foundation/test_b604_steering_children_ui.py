"""B604: Mid-run steering at safe step boundaries (`invalidate_grants`), immediate in-flight
`pause` checkpointing + `resume` + `stop`, sub-second `/stop all` across subsystems,
bounded non-escalating child-job delegation (`parent_allowed_tools ∩ child_restrictions`,
scope/budget bounds, `allow_child_calls`, linked cancellation, durable `policy.decision`
denials), meaningful notifications (`mark_notification_read`), and `agent_run` trace items.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    ExternalGrantCreateRequest,
    ProviderSaveRequest,
    ResponsibilityDetail,
    SessionTrace,
    StopAllResult,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import CredentialStore
from fyp_supervisor.policy import Caller
from fyp_supervisor.providers import Providers
from fyp_supervisor.store import Store
from test_b401_tools import wait_for
from test_b406_routing_acceptance import FakeQualifiedRuntime


def key() -> str:
    return "k_" + identifier().replace("-", "")


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer secret"}


def _register_workspace_http(client: TestClient, ws_dir: Path, name: str, *, min_folders: int = 0) -> tuple[str, dict]:
    reg = client.post(
        "/v1/workspaces",
        headers=auth_headers(),
        json={"root_path": str(ws_dir), "name": name},
    )
    assert reg.status_code in (200, 201, 202), reg.text
    project_id = reg.json()["project_id"]
    cov = wait_for(
        lambda: client.get(f"/v1/workspaces/{project_id}", headers=auth_headers()).json(),
        lambda c: c["registration_state"] == "ready" and len(c.get("folders", [])) >= min_folders,
        10,
    )
    return project_id, cov


def _detail(client: TestClient, resp_id: str) -> ResponsibilityDetail:
    r = client.get(f"/v1/agents/{resp_id}", headers=auth_headers())
    assert r.status_code == 200, r.text
    return ResponsibilityDetail.model_validate_json(r.text)


class StepBoundarySteeringRuntime(FakeQualifiedRuntime):
    """Synchronizes on Step 1 and Step 3 so tests can inject mid-run steering deterministically."""

    def __init__(self, *, profile: Path):
        read_call = {
            "type": "function",
            "function": {"name": "files_read", "arguments": {"path": "notes.md"}},
        }
        super().__init__(
            [
                ('<tool_call>\n{"name": "files_read", "arguments": {"path": "notes.md"}}\n</tool_call>', [read_call]),
                ("Completed steered objective for BETA-604 [COMPLETED]", []),
                ('<tool_call>\n{"name": "files_read", "arguments": {"path": "notes.md"}}\n</tool_call>', [read_call]),
                ("Should not execute after invalidate_grants.", []),
            ],
            active="qwen3:1.7b",
            profile=profile,
        )
        self.step1_entered = threading.Event()
        self.release_step1 = threading.Event()
        self.step3_entered = threading.Event()
        self.release_step3 = threading.Event()
        self.captured_messages: list[list[dict]] = []
        self._call_count = 0

    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
        self._call_count += 1
        idx = self._call_count
        self.captured_messages.append([dict(m) for m in messages])
        if idx == 1:
            holder["cancel"] = self.release_step1.set
            self.step1_entered.set()
            self.release_step1.wait(timeout=8.0)
        elif idx == 3:
            holder["cancel"] = self.release_step3.set
            self.step3_entered.set()
            self.release_step3.wait(timeout=8.0)
        if cancel.is_set():
            return
        yield from super().stream_chat(
            target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
        )


def test_mid_run_steering_applied_at_safe_step_boundary_and_grant_invalidation(tmp_path: Path):
    """Steering queued while Step 1 is running remains `pending` until Step 1 commits, then
    applies cleanly at Step 2 boundary; `invalidate_grants=True` revokes active grants at the
    boundary and halts the run as `needs_input` with zero further model/tool calls.
    """
    profile_dir = tmp_path / "steer_profile"
    profile_dir.mkdir()
    ws_dir = tmp_path / "steer_ws"
    ws_dir.mkdir()
    (ws_dir / "notes.md").write_text("Section ALPHA\nSection BETA-604: ready\n", encoding="utf-8")

    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    rt = StepBoundarySteeringRuntime(profile=profile_dir)
    try:
        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            app.state.agents.scheduler_interval = 3600.0
            project_id, _ = _register_workspace_http(client, ws_dir, "SteerWS")

            # 1) Create & start responsibility; wait until Step 1 is actively running.
            created = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Notes reviewer",
                    "objective": "Read notes.md and summarize.",
                    "completion_condition": "Summarize the requested section.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "limits": {"max_steps_per_run": 3},
                },
            )
            assert created.status_code == 201, created.text
            resp_id = created.json()["responsibility_id"]

            started = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            assert started.status_code == 200
            assert rt.step1_entered.wait(timeout=8.0)

            # Queue steering mid-Step-1; must be recorded as `pending` until Step 1 boundary.
            st_resp = client.post(
                f"/v1/agents/{resp_id}/steer",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "instruction": "Focus strictly on BETA-604 only.",
                    "invalidate_grants": False,
                },
            )
            assert st_resp.status_code == 200, st_resp.text
            d_mid = _detail(client, resp_id)
            assert d_mid.steerings[0].state == "pending"

            rt.release_step1.set()

            detail = wait_for(
                lambda: _detail(client, resp_id),
                lambda d: d.responsibility.state == "completed",
                10,
            )
            assert detail.runs[0].status == "succeeded"
            assert detail.runs[0].steering_applied_seq >= 1
            assert detail.steerings[0].state == "applied"
            # Verify Step 2 prompt received the steering instruction at the step boundary!
            step2_msgs = json.dumps(rt.captured_messages[1])
            assert "Focus strictly on BETA-604 only." in step2_msgs

            # 2) Start another responsibility and steer with `invalidate_grants=True`.
            created2 = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Grant invalidation check",
                    "objective": "Read notes.md in two steps.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "limits": {"max_steps_per_run": 3},
                },
            )
            resp2_id = created2.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{resp2_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            assert rt.step3_entered.wait(timeout=8.0)

            st_inv = client.post(
                f"/v1/agents/{resp2_id}/steer",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "instruction": "Stop using current file permissions immediately.",
                    "invalidate_grants": True,
                },
            )
            assert st_inv.status_code == 200
            rt.release_step3.set()

            detail2 = wait_for(
                lambda: _detail(client, resp2_id),
                lambda d: d.responsibility.state == "needs_input",
                10,
            )
            assert detail2.runs[0].status == "failed"
            assert detail2.runs[0].error_kind == "permission"
            assert detail2.steerings[0].state == "applied"
            assert detail2.notifications[0].kind == "needs_input"
            # Step 4 was never invoked because grant invalidation halted at the boundary!
            assert rt._call_count == 3
            revoked_rows = store.db.execute(
                "SELECT count(*) FROM grants WHERE job_id=? AND capability='agent.run' AND revoked_at IS NOT NULL",
                (resp2_id,),
            ).fetchone()[0]
            assert revoked_rows >= 1
    finally:
        rt.release_step1.set()
        rt.release_step3.set()
        store.close()


class PauseAndStopAllRuntime(FakeQualifiedRuntime):
    """Blocks in-flight steps until `cancel` fires so pause and `/stop all` latency are measured accurately."""

    def __init__(self, *, profile: Path):
        read_call = {
            "type": "function",
            "function": {"name": "files_read", "arguments": {"path": "status.txt"}},
        }
        super().__init__(
            [
                ('<tool_call>\n{"name": "files_read", "arguments": {"path": "status.txt"}}\n</tool_call>', [read_call]),
                ("Paused on first attempt.", []),
                ("Resumed from Step 1 checkpoint and finished [COMPLETED]", []),
                ("Blocking run A", []),
                ("Blocking child run A", []),
                ("Blocking chat stream", []),
            ],
            active="qwen3:1.7b",
            profile=profile,
        )
        self.pause_target_entered = threading.Event()
        self.blocking_runs_entered = 0
        self.blocking_lock = threading.Lock()
        self._idx = 0

    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
        with self.blocking_lock:
            self._idx += 1
            call_no = self._idx
        if call_no == 2:
            self.pause_target_entered.set()
            cancel.wait(timeout=8.0)
            if cancel.is_set():
                return
        elif call_no >= 4:
            with self.blocking_lock:
                self.blocking_runs_entered += 1
            cancel.wait(timeout=8.0)
            if cancel.is_set():
                return
        yield from super().stream_chat(
            target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
        )


def test_pause_checkpoints_inflight_run_resume_continues_and_stop_all_is_subsecond(tmp_path: Path):
    """`pause` interrupts an in-flight run in <1s, checkpoints Step 1, and `resume` finishes
    on `attempt_number == 2` without re-running Step 1 tools; `/stop all` cancels active parent
    runs, child runs, wakeups, background jobs, and streaming replies in <1s and never respawns.
    """
    profile_dir = tmp_path / "pause_profile"
    profile_dir.mkdir()
    ws_dir = tmp_path / "pause_ws"
    ws_dir.mkdir()
    (ws_dir / "status.txt").write_text("System nominal 604\n", encoding="utf-8")

    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    rt = PauseAndStopAllRuntime(profile=profile_dir)
    try:
        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            app.state.agents.scheduler_interval = 3600.0
            project_id, _ = _register_workspace_http(client, ws_dir, "PauseWS")

            # Part A: Pause in-flight during Step 2 -> checkpoints Step 1; Resume -> completes on attempt 2.
            c1 = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Pause-resume responsibility",
                    "objective": "Check status.txt and finish.",
                    "completion_condition": "Confirm status.txt content.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "limits": {"max_steps_per_run": 3},
                },
            )
            assert c1.status_code == 201, c1.text
            resp1_id = c1.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{resp1_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            assert rt.pause_target_entered.wait(timeout=8.0)

            t0 = time.monotonic()
            p_res = client.post(
                f"/v1/agents/{resp1_id}/pause",
                headers=auth_headers(),
                json={"idempotency_key": key(), "reason": "Owner lunch break"},
            )
            assert p_res.status_code == 200, p_res.text
            d_paused = wait_for(
                lambda: _detail(client, resp1_id),
                lambda d: d.responsibility.state == "paused" and d.runs[0].status == "checkpointed",
                3,
            )
            assert (time.monotonic() - t0) < 1.0
            assert d_paused.runs[0].steps_completed == 1
            logical_id = str(d_paused.runs[0].logical_task_id)

            # Paused responsibility must not spawn runs when scheduler ticks.
            app.state.agents.tick_scheduler()
            assert len(_detail(client, resp1_id).runs) == 1

            # Resume via `/agent resume <id>` slash command -> continues from Step 1 checkpoint!
            cmd_resume = client.post(
                "/v1/agents/commands",
                headers=auth_headers(),
                json={"idempotency_key": key(), "command": f"/agent resume {resp1_id}"},
            )
            assert cmd_resume.status_code == 200, cmd_resume.text
            d_resumed = wait_for(
                lambda: _detail(client, resp1_id),
                lambda d: d.responsibility.state == "completed",
                10,
            )
            assert d_resumed.runs[0].attempt_number == 2
            assert str(d_resumed.runs[0].logical_task_id) == logical_id
            # Only ONE `files.read` tool call was executed across pause + resume!
            tool_count = store.db.execute(
                "SELECT count(*) FROM tool_calls WHERE session_id=? AND tool_name='files.read'",
                (str(d_resumed.responsibility.session_id),),
            ).fetchone()[0]
            assert tool_count == 1

            # Part B: Sub-second `/stop all` across parent run, child run, wakeup, background job, and chat stream!
            c2 = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Long running watcher",
                    "objective": "Monitor status.txt continuously.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "trigger_config": {"interval_seconds": 120},
                    "limits": {"max_steps_per_run": 3, "max_parallel_children": 2},
                },
            )
            assert c2.status_code == 201, c2.text
            resp2_id = c2.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{resp2_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            wait_for(lambda: rt.blocking_runs_entered, lambda n: n >= 1, 5)
            d_active = client.get(f"/v1/agents/{resp2_id}", headers=auth_headers()).json()
            parent_run_id = d_active["runs"][0]["run_id"]

            # Spawn an active child run under parent_run_id
            ch_res = client.post(
                f"/v1/agents/{resp2_id}/children",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "parent_run_id": parent_run_id,
                    "objective": "Inspect status.txt line count",
                    "allowed_tools": ["files.read"],
                    "max_steps": 1,
                },
            )
            assert ch_res.status_code == 201, ch_res.text
            wait_for(lambda: rt.blocking_runs_entered, lambda n: n >= 2, 5)

            # Start an active background job and an active streaming chat message
            job_res = client.post(
                "/v1/commands/check",
                headers=auth_headers(),
                json={"idempotency_key": key(), "steps": 50, "delay_ms": 200},
            )
            assert job_res.status_code in (200, 201, 202), job_res.text
            msg_res = client.post(
                "/v1/messages",
                headers=auth_headers(),
                json={"idempotency_key": key(), "content": "Write a long essay while agents run."},
            )
            assert msg_res.status_code in (200, 201, 202), msg_res.text
            wait_for(lambda: rt.blocking_runs_entered, lambda n: n >= 3, 5)

            t_stop = time.monotonic()
            stop_cmd = client.post(
                "/v1/agents/commands",
                headers=auth_headers(),
                json={"idempotency_key": key(), "command": "/stop all"},
            )
            assert stop_cmd.status_code == 200, stop_cmd.text
            parsed_stop = StopAllResult.model_validate_json(json.dumps(stop_cmd.json()["stop_all"]))
            elapsed_stop = time.monotonic() - t_stop
            assert elapsed_stop < 1.0, f"/stop all took {elapsed_stop:.3f}s (>=1.0s)"
            assert parsed_stop.stopped_responsibilities >= 1
            assert parsed_stop.cancelled_agent_runs >= 2
            assert parsed_stop.cancelled_jobs >= 1
            assert parsed_stop.cancelled_messages >= 1

            d_after = wait_for(
                lambda: _detail(client, resp2_id),
                lambda d: d.responsibility.state == "stopped" and all(r.status == "cancelled" for r in d.runs),
                3,
            )
            assert all(w.state != "scheduled" for w in d_after.wakeups)

            # Stopped responsibility must never respawn on scheduler ticks.
            app.state.agents.tick_scheduler()
            assert len(_detail(client, resp2_id).runs) == 2
    finally:
        store.close()


@pytest.fixture
def tls_child_gemini(tmp_path: Path):
    cert_path = tmp_path / "child_server.pem"
    key_path = tmp_path / "child_server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    calls: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            calls.append(json.loads(raw.decode("utf-8")))
            resp = json.dumps(
                {
                    "id": f"inter_child_{len(calls)}",
                    "status": "completed",
                    "outputs": [{"type": "text", "text": "Bounded external child finished [COMPLETED]"}],
                    "usage": {"total_input_tokens": 20, "total_output_tokens": 8, "total_tokens": 28},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client_ctx = ssl.create_default_context(cafile=str(cert_path))
    port = server.server_address[1]
    try:
        yield {
            "endpoint_url": f"https://127.0.0.1:{port}/v1beta/interactions",
            "ssl_context": client_ctx,
            "calls": calls,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_bounded_child_delegation_subset_escalation_denials_external_guard_and_traces(
    tmp_path: Path, tls_child_gemini
):
    """Child runs enforce `parent_allowed_tools ∩ child_restrictions`, non-widening project/folder
    scope, non-widening step/token/second budgets, depth <= 1, `max_parallel_children`, external
    `allow_child_calls`, durable `policy.decision` (`allowed=False`) audit events on every denial,
    and appear in `SessionTrace` as `kind='agent_run'` with `parent_id`.
    """
    profile_dir = tmp_path / "child_profile"
    profile_dir.mkdir()
    ws_dir = tmp_path / "child_ws"
    (ws_dir / "alpha").mkdir(parents=True)
    (ws_dir / "beta").mkdir(parents=True)
    (ws_dir / "alpha" / "a.txt").write_text("Alpha data\n", encoding="utf-8")
    (ws_dir / "beta" / "b.txt").write_text("Beta secret\n", encoding="utf-8")

    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    creds = CredentialStore(profile_dir, isolated=True)
    providers = Providers(store, credential_store=creds, ssl_context=tls_child_gemini["ssl_context"])
    rt = FakeQualifiedRuntime(
        [
            ("Parent run completed initial check.", []),
            ("Narrowed local child finished [COMPLETED]", []),
        ],
        active="qwen3:1.7b",
        profile=profile_dir,
    )
    try:
        app = create_app(store, "secret", runtime=rt, providers=providers)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            app.state.agents.scheduler_interval = 3600.0
            caller = Caller(store.identity["user_id"], "direct_ui")
            project_id, cov = _register_workspace_http(client, ws_dir, "ChildWS", min_folders=2)
            folders_by_rel = {f["relative_path"]: f["folder_id"] for f in cov["folders"]}
            alpha_id = folders_by_rel["alpha"]
            beta_id = folders_by_rel["beta"]

            prov_saved = providers.save_provider(
                caller,
                ProviderSaveRequest(
                    idempotency_key=key(),
                    provider_kind="gemini",
                    display_name="Loopback Gemini",
                    api_key="AIzaSyB604SyntheticChildKey00112233",
                    endpoint_url=tls_child_gemini["endpoint_url"],
                    allowed_models=["gemini-3.5-flash-lite"],
                    default_model="gemini-3.5-flash-lite",
                ),
                allow_loopback_test=True,
            )
            provider_id = prov_saved["provider_id"]

            # Create responsibility scoped strictly to `alpha/` with `["files.search", "files.read"]`.
            c = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Alpha folder supervisor",
                    "objective": "Coordinate checks inside alpha/.",
                    "project_id": project_id,
                    "folder_id": alpha_id,
                    "allowed_tools": ["files.search", "files.read"],
                    "trigger_config": {"interval_seconds": 300},
                    "limits": {
                        "max_steps_per_run": 4,
                        "max_tokens_per_run": 2048,
                        "max_seconds_per_run": 60,
                        "max_parallel_children": 1,
                    },
                },
            )
            assert c.status_code == 201, c.text
            resp_id = c.json()["responsibility_id"]
            session_id = c.json()["session_id"]

            client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            d0 = wait_for(
                lambda: _detail(client, resp_id),
                lambda d: len(d.runs) == 1 and d.runs[0].status == "succeeded",
                10,
            )
            parent_run_id = str(d0.runs[0].run_id)

            # 1) Escalation denials: tool widening, folder widening, step widening, token widening
            denial_cases = [
                {
                    "name": "tool_widening",
                    "payload": {
                        "idempotency_key": key(),
                        "parent_run_id": parent_run_id,
                        "objective": "Run shell command",
                        "allowed_tools": ["files.read", "shell.run"],
                    },
                },
                {
                    "name": "folder_widening",
                    "payload": {
                        "idempotency_key": key(),
                        "parent_run_id": parent_run_id,
                        "objective": "Read sibling beta folder",
                        "folder_id": beta_id,
                        "allowed_tools": ["files.read"],
                    },
                },
                {
                    "name": "step_widening",
                    "payload": {
                        "idempotency_key": key(),
                        "parent_run_id": parent_run_id,
                        "objective": "Exceed parent steps",
                        "allowed_tools": ["files.read"],
                        "max_steps": 5,
                    },
                },
                {
                    "name": "token_widening",
                    "payload": {
                        "idempotency_key": key(),
                        "parent_run_id": parent_run_id,
                        "objective": "Exceed parent tokens",
                        "allowed_tools": ["files.read"],
                        "max_tokens": 4096,
                    },
                },
            ]
            for case in denial_cases:
                res = client.post(f"/v1/agents/{resp_id}/children", headers=auth_headers(), json=case["payload"])
                assert res.status_code == 403, f"{case['name']} was not denied: {res.text}"

            # 2) Valid narrowed local child (`allowed_tools=["files.read"]`, `max_steps=2`)
            ok_child = client.post(
                f"/v1/agents/{resp_id}/children",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "parent_run_id": parent_run_id,
                    "objective": "Read alpha/a.txt only",
                    "allowed_tools": ["files.read"],
                    "max_steps": 2,
                    "max_tokens": 1024,
                },
            )
            assert ok_child.status_code == 201, ok_child.text
            child_run_id = ok_child.json()["run_id"]
            assert ok_child.json()["parent_run_id"] == parent_run_id
            assert ok_child.json()["allowed_tools"] == ["files.read"]

            wait_for(
                lambda: _detail(client, resp_id),
                lambda d: any(str(r.run_id) == child_run_id and r.status == "succeeded" for r in d.runs),
                10,
            )

            # Nested grandchild (`parent_run_id = child_run_id`) must be rejected (`depth > 1`)!
            grandchild = client.post(
                f"/v1/agents/{resp_id}/children",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "parent_run_id": child_run_id,
                    "objective": "Attempt nested grandchild",
                    "allowed_tools": ["files.read"],
                },
            )
            assert grandchild.status_code == 403, grandchild.text

            # 3) External child delegation guard: `allow_child_calls=False` denies with 0 vendor requests;
            # `allow_child_calls=True` allows bounded `child_call`.
            grant_no_child = app.state.agents.external_grants.create_grant(
                caller,
                ExternalGrantCreateRequest(
                    idempotency_key=key(),
                    provider_id=provider_id,
                    scope_type="responsibility",
                    scope_id=resp_id,
                    project_id=project_id,
                    folder_id=alpha_id,
                    allowed_models=["gemini-3.5-flash-lite"],
                    max_calls=4,
                    max_input_tokens=8192,
                    max_output_tokens=512,
                    allow_child_calls=False,
                    minutes=10,
                ),
            )
            u1 = client.post(
                f"/v1/agents/{resp_id}/update",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "execution_target": "external_granted",
                    "external_provider_id": provider_id,
                    "external_grant_id": grant_no_child["grant_id"],
                    "external_model": "gemini-3.5-flash-lite",
                },
            )
            assert u1.status_code == 200, u1.text
            ext_denied = client.post(
                f"/v1/agents/{resp_id}/children",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "parent_run_id": parent_run_id,
                    "objective": "Try external child without allow_child_calls",
                    "allowed_tools": ["files.read"],
                    "use_external": True,
                },
            )
            assert ext_denied.status_code == 403, ext_denied.text
            assert len(tls_child_gemini["calls"]) == 0

            # Now attach an explicit grant with `allow_child_calls=True` -> bounded external child succeeds!
            grant_with_child = app.state.agents.external_grants.create_grant(
                caller,
                ExternalGrantCreateRequest(
                    idempotency_key=key(),
                    provider_id=provider_id,
                    scope_type="responsibility",
                    scope_id=resp_id,
                    project_id=project_id,
                    folder_id=alpha_id,
                    allowed_models=["gemini-3.5-flash-lite"],
                    max_calls=4,
                    max_input_tokens=8192,
                    max_output_tokens=512,
                    allow_child_calls=True,
                    minutes=10,
                ),
            )
            u2 = client.post(
                f"/v1/agents/{resp_id}/update",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "execution_target": "external_granted",
                    "external_provider_id": provider_id,
                    "external_grant_id": grant_with_child["grant_id"],
                    "external_model": "gemini-3.5-flash-lite",
                },
            )
            assert u2.status_code == 200, u2.text
            ext_ok = client.post(
                f"/v1/agents/{resp_id}/children",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "parent_run_id": parent_run_id,
                    "objective": "Authorized external child check",
                    "allowed_tools": ["files.read"],
                    "max_steps": 1,
                    "use_external": True,
                },
            )
            assert ext_ok.status_code == 201, ext_ok.text
            ext_child_id = ext_ok.json()["run_id"]
            wait_for(
                lambda: _detail(client, resp_id),
                lambda d: any(str(r.run_id) == ext_child_id and r.status == "succeeded" for r in d.runs),
                10,
            )
            assert len(tls_child_gemini["calls"]) == 1
            call_kind_db = store.db.execute(
                "SELECT call_kind FROM external_calls WHERE run_id=?", (ext_child_id,)
            ).fetchone()[0]
            assert call_kind_db == "child_call"

            # 4) Verify durable `policy.decision` (`allowed=False`) audit events for all 6 denials!
            denial_events = [
                json.loads(r[0])
                for r in store.db.execute(
                    "SELECT data FROM events WHERE session_id=? AND kind='policy.decision'",
                    (session_id,),
                ).fetchall()
                if json.loads(r[0]).get("allowed") is False
            ]
            assert len(denial_events) >= 6

            # 5) Verify `SessionTrace` includes `agent_run` items with nested `parent_id` and `configuration_sha256`!
            tr_res = client.get(f"/v1/traces/sessions/{session_id}", headers=auth_headers())
            assert tr_res.status_code == 200, tr_res.text
            trace = SessionTrace.model_validate_json(tr_res.text)
            agent_items = [it for it in trace.items if it.kind == "agent_run"]
            assert len(agent_items) == 3  # parent + local child + external child
            child_items = [it for it in agent_items if str(it.parent_id) == parent_run_id]
            assert len(child_items) == 2
            assert all(it.configuration_sha256 is not None for it in agent_items)
    finally:
        store.close()


def test_meaningful_notifications_silence_on_unchanged_and_mark_read(tmp_path: Path):
    """Unchanged routine wakeups emit zero notifications; meaningful `[COMPLETED]` / `material_change`
    runs emit notifications and increment `unread_notifications`; `POST /v1/agents/notifications/{id}/read`
    marks them read idempotently.
    """
    profile_dir = tmp_path / "notif_profile"
    profile_dir.mkdir()
    ws_dir = tmp_path / "notif_ws"
    ws_dir.mkdir()
    watched = ws_dir / "inbox.md"
    watched.write_text("Initial state\n", encoding="utf-8")

    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    rt = FakeQualifiedRuntime(
        [
            ("Initial baseline recorded.", []),
            ("Detected new action item in inbox.md.", []),
        ],
        active="qwen3:1.7b",
        profile=profile_dir,
    )
    try:
        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            app.state.agents.scheduler_interval = 3600.0
            project_id, _ = _register_workspace_http(client, ws_dir, "NotifWS")

            c = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Inbox monitor",
                    "objective": "Watch inbox.md for new items.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "trigger_config": {"interval_seconds": 30},
                    "limits": {"max_steps_per_run": 1},
                },
            )
            assert c.status_code == 201, c.text
            resp_id = c.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            wait_for(
                lambda: client.get(f"/v1/agents/{resp_id}", headers=auth_headers()).json(),
                lambda d: len(d["runs"]) == 1 and d["runs"][0]["status"] == "succeeded",
                10,
            )
            # Acknowledge initial baseline observation, then verify unchanged routine checks stay silent!
            ov0 = client.get("/v1/agents", headers=auth_headers()).json()
            assert ov0["unread_notifications"] == 1
            base_notif_id = ov0["notifications"][0]["notification_id"]
            rb = client.post(
                f"/v1/agents/notifications/{base_notif_id}/read",
                headers=auth_headers(),
                json={"idempotency_key": key()},
            )
            assert rb.status_code == 200, rb.text
            assert client.get("/v1/agents", headers=auth_headers()).json()["unread_notifications"] == 0

            # Force due interval wakeup while workspace is unchanged -> skipped_unchanged, 0 notifications!
            past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
            with store.transaction() as db:
                db.execute(
                    "UPDATE agent_wakeups SET eligible_at=? WHERE responsibility_id=? AND state='scheduled'",
                    (past, resp_id),
                )
            app.state.agents.tick_scheduler()
            ov1 = client.get("/v1/agents", headers=auth_headers()).json()
            assert ov1["unread_notifications"] == 0
            assert len(ov1["notifications"]) == 1

            # Now write a real change to `inbox.md` and queue a `filesystem_change` wakeup -> emits `material_change`!
            watched.write_text("Initial state\nURGENT: Ship B604 review\n", encoding="utf-8")
            w_res = client.post(
                f"/v1/agents/{resp_id}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "kind": "filesystem_change",
                    "delay_seconds": 0,
                    "reason": "inbox.md modified",
                },
            )
            assert w_res.status_code == 201, w_res.text
            app.state.agents.tick_scheduler()

            ov2 = wait_for(
                lambda: client.get("/v1/agents", headers=auth_headers()).json(),
                lambda o: o["unread_notifications"] >= 1,
                10,
            )
            notif = next(n for n in ov2["notifications"] if n["read_at"] is None)
            assert notif["kind"] == "material_change"
            assert notif["read_at"] is None

            # Mark read via API -> unread_notifications drops to 0, idempotent on repeat!
            read_key = key()
            r1 = client.post(
                f"/v1/agents/notifications/{notif['notification_id']}/read",
                headers=auth_headers(),
                json={"idempotency_key": read_key},
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["read_at"] is not None

            r2 = client.post(
                f"/v1/agents/notifications/{notif['notification_id']}/read",
                headers=auth_headers(),
                json={"idempotency_key": read_key},
            )
            assert r2.status_code == 200
            assert r2.json()["read_at"] == r1.json()["read_at"]

            ov3 = client.get("/v1/agents", headers=auth_headers()).json()
            assert ov3["unread_notifications"] == 0
    finally:
        store.close()


class ParentFailsWithActiveChildRuntime(FakeQualifiedRuntime):
    """Keeps parent and child active simultaneously, then lets parent fail to verify linked child cancellation."""

    def __init__(self, *, profile: Path):
        super().__init__(
            [
                ("Parent placeholder", []),
                ("Child placeholder", []),
            ],
            active="qwen3:1.7b",
            profile=profile,
        )
        self.parent_entered = threading.Event()
        self.fail_parent_now = threading.Event()
        self.child_entered = threading.Event()
        self.child_cancelled_event = threading.Event()
        self._lock = threading.Lock()
        self._n = 0

    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
        with self._lock:
            self._n += 1
            idx = self._n
        if idx == 1:
            holder["cancel"] = self.fail_parent_now.set
            self.parent_entered.set()
            self.fail_parent_now.wait(timeout=8.0)
            if cancel.is_set():
                return
            raise RuntimeError("Simulated parent runtime crash")
        else:
            self.child_entered.set()
            cancel.wait(timeout=8.0)
            if cancel.is_set():
                self.child_cancelled_event.set()
                return
        yield from super().stream_chat(
            target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
        )


def test_propose_child_run_parallel_cap_and_linked_parent_failure_cancellation(tmp_path: Path):
    """`propose_child_run` enforces `max_parallel_children` while a child is active, and when the
    parent run fails autonomously, any open child run is immediately cancelled and its grants revoked.
    """
    profile_dir = tmp_path / "linked_profile"
    profile_dir.mkdir()
    ws_dir = tmp_path / "linked_ws"
    ws_dir.mkdir()
    (ws_dir / "doc.md").write_text("Linked child test\n", encoding="utf-8")

    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    rt = ParentFailsWithActiveChildRuntime(profile=profile_dir)
    try:
        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            app.state.agents.scheduler_interval = 3600.0
            project_id, _ = _register_workspace_http(client, ws_dir, "LinkedWS")

            c = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Linked child supervisor",
                    "objective": "Delegate bounded check and handle parent failure.",
                    "project_id": project_id,
                    "allowed_tools": ["files.search", "files.read"],
                    "limits": {"max_steps_per_run": 3, "max_parallel_children": 1},
                },
            )
            assert c.status_code == 201, c.text
            resp_id = c.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True},
            )
            assert rt.parent_entered.wait(timeout=8.0)
            parent_run_id = _detail(client, resp_id).runs[0].run_id

            # Delegate child 1 via `propose_child_run` with subset tools
            ch1 = app.state.agents.propose_child_run(
                str(parent_run_id),
                objective="Inspect doc.md",
                allowed_tools=["files.read"],
                max_steps=1,
            )
            assert rt.child_entered.wait(timeout=8.0)

            # Attempting a 2nd concurrent child while child 1 is running hits `max_parallel_children == 1`!
            with pytest.raises(ValueError, match="Max parallel child runs reached"):
                app.state.agents.propose_child_run(
                    str(parent_run_id),
                    objective="Exceed parallel child cap",
                    allowed_tools=["files.read"],
                    max_steps=1,
                )

            # Now trigger autonomous parent failure -> child 1 must be signalled & cancelled immediately!
            rt.fail_parent_now.set()
            assert rt.child_cancelled_event.wait(timeout=3.0)

            d_settled = wait_for(
                lambda: _detail(client, resp_id),
                lambda d: all(r.status in ("failed", "cancelled") for r in d.runs) and len(d.runs) == 2,
                5,
            )
            by_id = {str(r.run_id): r for r in d_settled.runs}
            assert by_id[str(parent_run_id)].status == "failed"
            assert by_id[ch1["run_id"]].status == "cancelled"
            assert "Parent run settled as failed" in (by_id[ch1["run_id"]].error or "")

            open_child_grants = store.db.execute(
                "SELECT count(*) FROM grants WHERE job_id=? AND revoked_at IS NULL",
                (ch1["run_id"],),
            ).fetchone()[0]
            assert open_child_grants == 0
    finally:
        rt.fail_parent_now.set()
        store.close()

