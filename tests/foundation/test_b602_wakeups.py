"""B602: Durable time/event wakeups, schedules, deduplication, rapid-burst coalescing,
internal `.session` projection ignoring, unchanged-state loop prevention (`A14`),
exponential backoff, dependent-run triggers, quiet hours/expiry, and non-escalating follow-ups.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    AgentWakeupRecord,
    ResponsibilitiesOverview,
    ResponsibilityDetail,
    WorkspaceRegisterRequest,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import wait_for
from test_b406_routing_acceptance import FakeQualifiedRuntime


def key() -> str:
    return "k_" + identifier().replace("-", "")


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer secret"}


class BarrierRuntime(FakeQualifiedRuntime):
    """Test runtime that can pause an active generation on a threading Event."""

    def __init__(self, enter_ev: threading.Event, release_ev: threading.Event, *, fail: bool = False, profile: Path | None = None):
        super().__init__(
            [
                ("Prerequisite finished cleanly. [COMPLETED]", []),
                ("Dependent summary complete.", []),
            ],
            active="qwen3:1.7b",
            profile=profile,
        )
        self.enter_ev = enter_ev
        self.release_ev = release_ev
        self.should_fail = fail
        self._first = True

    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None, think=None):
        if self._first:
            self._first = False
            self.enter_ev.set()
            self.release_ev.wait(timeout=10.0)
            if self.should_fail:
                raise RuntimeError("Simulated prerequisite runtime failure")
        yield from super().stream_chat(
            target, messages, cancel, holder=holder, max_tokens=max_tokens, tools=tools, think=think
        )


def test_one_time_deadline_and_interval_unchanged_state_backoff_zero_llm_loop(tmp_path: Path):
    """One-time deadlines fire once; unchanged interval checks skip LLM inference with backoff and zero spam (`A14`)."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "watched_repo"
    workspace_dir.mkdir()
    note_file = workspace_dir / "notes.md"
    note_file.write_text("Sprint item 1: ship wakeup scheduler.\n", encoding="utf-8")

    rt = FakeQualifiedRuntime(
        [
            ("One-time audit complete: 1 open item.", []),
            ("Initial interval check: Sprint item 1 open.", []),
            ("Updated interval check: Sprint item 1 + Sprint item 2 observed.", []),
        ],
        active="qwen3:1.7b",
        profile=profile_dir,
    )
    store = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    try:
        caller = Caller(store.identity["user_id"], "direct_ui")
        ws = Workspaces(store)
        ws.start()
        try:
            reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(workspace_dir), name="WatchedRepo"))
            project_id = reg["project_id"]
            wait_for(
                lambda: ws.coverage(caller, project_id),
                lambda c: c["registration_state"] == "ready",
                10,
            )
        finally:
            ws.close()

        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            # Pause background timer thread so we drive deterministic clock ticks cleanly.
            agents = app.state.agents
            agents.scheduler_interval = 3600.0

            base_dt = datetime.now(timezone.utc).replace(microsecond=0)
            deadline_dt = base_dt + timedelta(minutes=10)

            # 1) One-time deadline responsibility (`run_immediately=False`)
            c1 = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "One-time release check",
                    "objective": "Verify release notes once at deadline.",
                    "project_id": project_id,
                    "trigger_config": {
                        "one_time_at": deadline_dt.isoformat(),
                        "min_wakeup_seconds": 10,
                    },
                },
            )
            assert c1.status_code == 201, c1.text
            one_id = c1.json()["responsibility_id"]

            s1 = client.post(
                f"/v1/agents/{one_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            assert s1.status_code == 200, s1.text
            assert s1.json()["state"] == "waiting"
            assert len(rt.requests) == 0

            # Before deadline: does not fire.
            tick_early = agents.tick_scheduler(now_utc=base_dt + timedelta(minutes=5), wait=True)
            assert tick_early["launched_runs"] == []
            assert len(rt.requests) == 0

            # At deadline: fires exactly once and completes!
            tick_due = agents.tick_scheduler(now_utc=deadline_dt + timedelta(seconds=1), wait=True)
            assert len(tick_due["launched_runs"]) == 1
            assert len(rt.requests) == 1
            det_one = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{one_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert det_one.responsibility.state == "completed"
            assert det_one.responsibility.runs_completed == 1
            assert any(w.kind == "one_time" and w.state == "fired" for w in det_one.wakeups)

            # Subsequent ticks never repeat the one-time responsibility.
            tick_after = agents.tick_scheduler(now_utc=deadline_dt + timedelta(hours=1), wait=True)
            assert tick_after["launched_runs"] == []
            assert len(rt.requests) == 1

            # 2) Recurring `interval` responsibility with unchanged-state loop prevention (`A14`)
            c2 = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Interval sprint watcher",
                    "objective": "Check sprint notes periodically and report only material updates.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "limits": {
                        "max_steps_per_run": 4,
                        "max_seconds_per_run": 30,
                        "max_tokens_per_run": 4000,
                        "max_runs": 10,
                    },
                    "trigger_config": {
                        "interval_seconds": 20,
                        "min_wakeup_seconds": 10,
                    },
                },
            )
            assert c2.status_code == 201, c2.text
            iv_id = c2.json()["responsibility_id"]

            # Start with immediate initial run (#1):
            s2 = client.post(
                f"/v1/agents/{iv_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True, "wait": True},
            )
            assert s2.status_code == 200, s2.text
            assert s2.json()["state"] == "waiting"
            assert s2.json()["runs_completed"] == 1
            assert len(rt.requests) == 2  # 1 from one-time + 1 from initial interval run

            ov_before = ResponsibilitiesOverview.model_validate(
                client.get("/v1/agents", headers=auth_headers()).json(),
                strict=False,
            )
            iv_notifs_before = [n for n in ov_before.notifications if str(n.responsibility_id) == iv_id]
            assert len(iv_notifs_before) == 1  # Initial material observation

            det_iv_0 = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{iv_id}", headers=auth_headers()).json(),
                strict=False,
            )
            sched_0 = [w for w in det_iv_0.wakeups if w.state == "scheduled"]
            assert len(sched_0) == 1
            t_due_1 = sched_0[0].eligible_at

            # Tick #1 with UNCHANGED workspace: must skip BEFORE LLM call, emit 0 notifications, backoff to 40s (x2)!
            res_skip_1 = agents.tick_scheduler(now_utc=t_due_1 + timedelta(seconds=1), wait=True)
            assert res_skip_1["launched_runs"] == []
            assert len(res_skip_1["skipped_unchanged"]) == 1
            assert len(rt.requests) == 2  # ZERO additional model calls!

            det_iv_1 = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{iv_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert det_iv_1.responsibility.unchanged_streak == 1
            assert "unchanged" in det_iv_1.responsibility.next_action_reason.lower()
            assert "40s" in det_iv_1.responsibility.next_action_reason
            assert any(w.state == "skipped_unchanged" for w in det_iv_1.wakeups)
            sched_1 = [w for w in det_iv_1.wakeups if w.state == "scheduled"]
            assert len(sched_1) == 1
            assert sched_1[0].backoff_attempt == 1
            delta_1 = (sched_1[0].eligible_at - (t_due_1 + timedelta(seconds=1))).total_seconds()
            assert 39.0 <= delta_1 <= 41.0

            # Tick #2 still UNCHANGED: skips again, 0 model calls, 0 notifications, backoff to 80s (x4)!
            t_due_2 = sched_1[0].eligible_at
            res_skip_2 = agents.tick_scheduler(now_utc=t_due_2 + timedelta(seconds=1), wait=True)
            assert res_skip_2["launched_runs"] == []
            assert len(res_skip_2["skipped_unchanged"]) == 1
            assert len(rt.requests) == 2  # STILL zero new LLM calls!

            ov_mid = ResponsibilitiesOverview.model_validate(
                client.get("/v1/agents", headers=auth_headers()).json(),
                strict=False,
            )
            iv_notifs_mid = [n for n in ov_mid.notifications if str(n.responsibility_id) == iv_id]
            assert len(iv_notifs_mid) == 1  # ZERO unsolicited status notifications!

            det_iv_2 = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{iv_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert det_iv_2.responsibility.unchanged_streak == 2
            sched_2 = [w for w in det_iv_2.wakeups if w.state == "scheduled"]
            assert len(sched_2) == 1
            assert sched_2[0].backoff_attempt == 2
            delta_2 = (sched_2[0].eligible_at - (t_due_2 + timedelta(seconds=1))).total_seconds()
            assert 79.0 <= delta_2 <= 81.0

            # Now mutate a scoped file -> next due interval wakes the agent, resets streak & backoff, and notifies!
            note_file.write_text(
                "Sprint item 1: ship wakeup scheduler.\nSprint item 2: verify crash recovery.\n",
                encoding="utf-8",
            )
            t_due_3 = sched_2[0].eligible_at
            res_fire = agents.tick_scheduler(now_utc=t_due_3 + timedelta(seconds=1), wait=True)
            assert len(res_fire["launched_runs"]) == 1
            assert len(rt.requests) == 3

            det_iv_3 = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{iv_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert det_iv_3.responsibility.runs_completed == 2
            assert det_iv_3.responsibility.unchanged_streak == 0
            sched_3 = [w for w in det_iv_3.wakeups if w.state == "scheduled"]
            assert len(sched_3) == 1
            assert sched_3[0].backoff_attempt == 0

            ov_after = ResponsibilitiesOverview.model_validate(
                client.get("/v1/agents", headers=auth_headers()).json(),
                strict=False,
            )
            iv_notifs_after = [n for n in ov_after.notifications if str(n.responsibility_id) == iv_id]
            assert len(iv_notifs_after) == 2
    finally:
        store.close()


def test_filesystem_burst_coalescing_min_wakeup_and_internal_session_projection_ignored(tmp_path: Path):
    """Rapid file bursts coalesce into one wakeup; `.session` projection & excluded writes never trigger wakeups."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    workspace_dir = tmp_path / "fs_project"
    workspace_dir.mkdir()
    (workspace_dir / "src").mkdir()
    (workspace_dir / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")

    rt = FakeQualifiedRuntime(
        [
            ("Reviewed coalesced burst of 5 source files.", []),
            ("Reviewed follow-up edit after min_wakeup_seconds cooldown.", []),
        ],
        active="qwen3:1.7b",
        profile=profile_dir,
    )
    store = Store(profile_dir / "state.sqlite", isolated_secrets=True)
    try:
        caller = Caller(store.identity["user_id"], "direct_ui")
        ws = Workspaces(store)
        ws.start()
        try:
            reg = ws.register(caller, WorkspaceRegisterRequest(root_path=str(workspace_dir), name="FsProject"))
            project_id = reg["project_id"]
            wait_for(
                lambda: ws.coverage(caller, project_id),
                lambda c: c["registration_state"] == "ready",
                10,
            )
        finally:
            ws.close()

        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            agents = app.state.agents
            agents.scheduler_interval = 3600.0

            create_res = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Scoped filesystem watcher",
                    "objective": "Inspect source file edits inside FsProject.",
                    "project_id": project_id,
                    "allowed_tools": ["files.read"],
                    "trigger_config": {
                        "watch_filesystem": True,
                        "min_wakeup_seconds": 30,
                    },
                },
            )
            assert create_res.status_code == 201, create_res.text
            resp_id = create_res.json()["responsibility_id"]

            start_res = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            assert start_res.status_code == 200, start_res.text
            assert start_res.json()["state"] == "waiting"

            t0 = datetime.now(timezone.utc)

            # 1) Internal `.session` projection writes, `.fyp-session-*` staging files, and excluded dirs (`.git`, `node_modules`)
            (workspace_dir / ".session").write_text('{"internal":"projection_update"}\n', encoding="utf-8")
            (workspace_dir / "src" / ".session").write_text('{"internal":"subfolder_projection"}\n', encoding="utf-8")
            (workspace_dir / ".fyp-session-tmp123").write_text("staging", encoding="utf-8")
            (workspace_dir / ".git").mkdir(exist_ok=True)
            (workspace_dir / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (workspace_dir / "node_modules").mkdir(exist_ok=True)
            (workspace_dir / "node_modules" / "pkg.js").write_text("module.exports = {};\n", encoding="utf-8")

            tick_internal = agents.tick_scheduler(now_utc=t0 + timedelta(seconds=5), wait=True)
            assert tick_internal["scanned_fs_wakeups"] == 0
            assert tick_internal["launched_runs"] == []
            assert len(rt.requests) == 0

            # 2) Rapid multi-file burst across two scans before firing -> coalesced into ONE scheduled wakeup!
            (workspace_dir / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
            (workspace_dir / "src" / "util.py").write_text("def helper(): return 1\n", encoding="utf-8")
            (workspace_dir / "src" / "config.py").write_text("DEBUG = False\n", encoding="utf-8")
            scan_1 = agents.scan_watched_workspaces(now_dt=t0 + timedelta(seconds=10))
            assert len(scan_1) == 1

            (workspace_dir / "src" / "routes.py").write_text("ROUTES = []\n", encoding="utf-8")
            (workspace_dir / "README.md").write_text("# FsProject\n", encoding="utf-8")
            (workspace_dir / "src" / "app.py").write_text("print('v3')\n", encoding="utf-8")
            scan_2 = agents.scan_watched_workspaces(now_dt=t0 + timedelta(seconds=11))
            assert len(scan_2) == 1
            assert scan_2[0]["wakeup_id"] == scan_1[0]["wakeup_id"]  # Coalesced into the exact same wakeup!
            assert scan_2[0]["coalesced_count"] == 6
            with store.lock:
                raw_scope = json.loads(
                    store.db.execute("SELECT scope_json FROM agent_wakeups WHERE id=?", (scan_2[0]["wakeup_id"],)).fetchone()[0]
                )
            assert set(raw_scope["paths"]) == {
                "README.md",
                "src/app.py",
                "src/config.py",
                "src/routes.py",
                "src/util.py",
            }

            # Fire the coalesced wakeup -> exactly 1 bounded run executes!
            tick_burst = agents.tick_scheduler(now_utc=t0 + timedelta(seconds=12), scan_fs=False, wait=True)
            assert len(tick_burst["launched_runs"]) == 1
            assert len(rt.requests) == 1

            run_end_dt = datetime.now(timezone.utc)
            # 3) Immediate edit 2s after run finishes must obey `min_wakeup_seconds=30` cooldown!
            (workspace_dir / "src" / "util.py").write_text("def helper(): return 2\n", encoding="utf-8")
            scan_cool = agents.scan_watched_workspaces(now_dt=run_end_dt + timedelta(seconds=2))
            assert len(scan_cool) == 1
            elig_dt = datetime.fromisoformat(scan_cool[0]["eligible_at"]).astimezone(timezone.utc)
            assert (elig_dt - run_end_dt).total_seconds() >= 29.0

            # Ticking at +5s keeps it queued without running early.
            tick_too_soon = agents.tick_scheduler(now_utc=run_end_dt + timedelta(seconds=5), scan_fs=False, wait=True)
            assert tick_too_soon["launched_runs"] == []
            assert len(rt.requests) == 1

            # Ticking after the 30s cooldown fires cleanly!
            tick_cooled = agents.tick_scheduler(now_utc=elig_dt + timedelta(seconds=1), scan_fs=False, wait=True)
            assert len(tick_cooled["launched_runs"]) == 1
            assert len(rt.requests) == 2
    finally:
        store.close()


def test_wakeup_deduplication_and_dependent_run_success_vs_failure(tmp_path: Path):
    """Duplicate dedup_keys coalesce; dependent_run wakeups wait on active prerequisites and cancel if prerequisite fails."""
    # Part A: prerequisite succeeds -> dependent wakeup fires
    enter_ok = threading.Event()
    release_ok = threading.Event()
    rt_ok = BarrierRuntime(enter_ok, release_ok, fail=False, profile=tmp_path)
    store = Store(tmp_path / "state_ok.sqlite", isolated_secrets=True)
    try:
        app = create_app(store, "secret", runtime=rt_ok)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            agents = app.state.agents
            agents.scheduler_interval = 3600.0

            r_pre = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Prerequisite indexer",
                    "objective": "Build index before dependent summary runs.",
                },
            ).json()
            r_dep = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Dependent summarizer",
                    "objective": "Summarize output once prerequisite run succeeds.",
                    "trigger_config": {"interval_seconds": 3600, "min_wakeup_seconds": 5},
                },
            ).json()

            # Start prerequisite (blocks inside BarrierRuntime) and dependent (`run_immediately=False`)
            s_pre = client.post(
                f"/v1/agents/{r_pre['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True, "wait": False},
            )
            assert s_pre.status_code == 200
            assert enter_ok.wait(timeout=5.0)
            pre_detail = client.get(f"/v1/agents/{r_pre['responsibility_id']}", headers=auth_headers()).json()
            pre_run_id = pre_detail["runs"][0]["run_id"]

            client.post(
                f"/v1/agents/{r_dep['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )

            # Schedule dependent_run wakeup twice with same dedup_key -> coalesced into 1 row!
            wk_key = key()
            w1 = client.post(
                f"/v1/agents/{r_dep['responsibility_id']}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": wk_key,
                    "kind": "dependent_run",
                    "dependent_run_id": pre_run_id,
                    "dedup_key": "after-indexer",
                    "reason": "Run after prerequisite indexer completes",
                },
            )
            assert w1.status_code == 201, w1.text
            # Idempotent replay returns exact same count == 1
            w1_replay = client.post(
                f"/v1/agents/{r_dep['responsibility_id']}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": wk_key,
                    "kind": "dependent_run",
                    "dependent_run_id": pre_run_id,
                    "dedup_key": "after-indexer",
                    "reason": "Run after prerequisite indexer completes",
                },
            )
            assert w1_replay.status_code == 201
            assert w1_replay.json()["wakeup_id"] == w1.json()["wakeup_id"]
            assert w1_replay.json()["coalesced_count"] == 1

            # Distinct command with same dedup_key coalesces onto existing active wakeup!
            w2 = client.post(
                f"/v1/agents/{r_dep['responsibility_id']}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "kind": "dependent_run",
                    "dependent_run_id": pre_run_id,
                    "dedup_key": "after-indexer",
                    "reason": "Updated reason for prerequisite indexer",
                },
            )
            assert w2.status_code == 201
            assert w2.json()["wakeup_id"] == w1.json()["wakeup_id"]
            assert w2.json()["coalesced_count"] == 2

            # While prerequisite is still running, scheduler defers dependent wakeup!
            tick_while_running = agents.tick_scheduler(wait=True)
            assert w1.json()["wakeup_id"] in tick_while_running["deferred_wakeups"]
            dep_det_mid = client.get(f"/v1/agents/{r_dep['responsibility_id']}", headers=auth_headers()).json()
            assert dep_det_mid["responsibility"]["runs_completed"] == 0
            assert pre_run_id[:8] in dep_det_mid["responsibility"]["next_action_reason"]

            # Release prerequisite -> settles as succeeded -> next scheduler tick fires dependent wakeup once!
            release_ok.set()
            wait_for(
                lambda: client.get(f"/v1/agents/runs/{pre_run_id}", headers=auth_headers()).json(),
                lambda r: r["status"] == "succeeded",
                10,
            )
            agents.tick_scheduler(wait=True)
            dep_det_done = wait_for(
                lambda: client.get(f"/v1/agents/{r_dep['responsibility_id']}", headers=auth_headers()).json(),
                lambda d: d["responsibility"]["runs_completed"] == 1,
                10,
            )
            wk_ok_row = next(w for w in dep_det_done["wakeups"] if w["wakeup_id"] == w1.json()["wakeup_id"])
            assert wk_ok_row["state"] == "fired"
    finally:
        release_ok.set()
        store.close()

    # Part B: prerequisite fails -> dependent wakeup cancels cleanly without running!
    enter_fail = threading.Event()
    release_fail = threading.Event()
    rt_fail = BarrierRuntime(enter_fail, release_fail, fail=True, profile=tmp_path)
    store_fail = Store(tmp_path / "state_fail.sqlite", isolated_secrets=True)
    try:
        app_f = create_app(store_fail, "secret", runtime=rt_fail)
        with TestClient(app_f, base_url="http://127.0.0.1") as client:
            agents_f = app_f.state.agents
            agents_f.scheduler_interval = 3600.0

            r_pre_f = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={"idempotency_key": key(), "name": "Failing prereq", "objective": "Will fail."},
            ).json()
            r_dep_f = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={"idempotency_key": key(), "name": "Dependent on failing", "objective": "Must not run if prereq fails."},
            ).json()

            client.post(
                f"/v1/agents/{r_pre_f['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True, "wait": False},
            )
            assert enter_fail.wait(timeout=5.0)
            fail_run_id = client.get(f"/v1/agents/{r_pre_f['responsibility_id']}", headers=auth_headers()).json()["runs"][0]["run_id"]

            client.post(
                f"/v1/agents/{r_dep_f['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            wk_fail = client.post(
                f"/v1/agents/{r_dep_f['responsibility_id']}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "kind": "dependent_run",
                    "dependent_run_id": fail_run_id,
                    "delay_seconds": 300,
                    "reason": "Only if prereq succeeds",
                },
            ).json()

            release_fail.set()
            wait_for(
                lambda: client.get(f"/v1/agents/runs/{fail_run_id}", headers=auth_headers()).json(),
                lambda r: r["status"] == "failed",
                10,
            )
            tick_cancel = agents_f.tick_scheduler(wait=True)
            assert tick_cancel["launched_runs"] == []
            dep_f_det = client.get(f"/v1/agents/{r_dep_f['responsibility_id']}", headers=auth_headers()).json()
            assert dep_f_det["responsibility"]["runs_completed"] == 0
            wk_row = next(w for w in dep_f_det["wakeups"] if w["wakeup_id"] == wk_fail["wakeup_id"])
            assert wk_row["state"] == "cancelled"
            assert "failed" in wk_row["next_action_reason"]
    finally:
        release_fail.set()
        store_fail.close()


def test_quiet_hours_expiry_and_non_escalating_agent_followup(tmp_path: Path):
    """Quiet hours defer wakeups; expires_at retires schedules; agent follow-ups obey min_wakeup_seconds/max_runs and never escalate."""
    rt = FakeQualifiedRuntime(
        [
            ("Step 1 observation. [FOLLOWUP_SECONDS: 2 :: Re-check build status]", []),
            ("Step 2 observation after bounded follow-up. [FOLLOWUP_SECONDS: 2 :: Try third run]", []),
            ("Quiet-hours deferred run executed cleanly. [COMPLETED]", []),
        ],
        active="qwen3:1.7b",
        profile=tmp_path,
    )
    store = Store(tmp_path / "state_qh.sqlite", isolated_secrets=True)
    try:
        app = create_app(store, "secret", runtime=rt)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            agents = app.state.agents
            agents.scheduler_interval = 3600.0

            # 1) Agent-requested `[FOLLOWUP_SECONDS: ...]` clamped to `min_wakeup_seconds=45`, capped by `max_runs=2`, non-escalating!
            c_fu = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Bounded follow-up monitor",
                    "objective": "Check status and request bounded follow-up.",
                    "allowed_tools": ["time.now"],
                    "limits": {
                        "max_steps_per_run": 3,
                        "max_seconds_per_run": 30,
                        "max_tokens_per_run": 4000,
                        "max_runs": 2,
                    },
                    "trigger_config": {"min_wakeup_seconds": 45},
                },
            )
            assert c_fu.status_code == 201, c_fu.text
            fu_id = c_fu.json()["responsibility_id"]

            t_before = datetime.now(timezone.utc)
            s_fu = client.post(
                f"/v1/agents/{fu_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": True, "wait": True},
            )
            assert s_fu.status_code == 200, s_fu.text
            assert s_fu.json()["state"] == "waiting"
            assert s_fu.json()["runs_completed"] == 1
            assert s_fu.json()["allowed_tools"] == ["time.now"]

            det_fu = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{fu_id}", headers=auth_headers()).json(),
                strict=False,
            )
            fu_wakes = [w for w in det_fu.wakeups if w.kind == "agent_followup" and w.state == "scheduled"]
            assert len(fu_wakes) == 1
            assert (fu_wakes[0].eligible_at - t_before).total_seconds() >= 44.0

            # Fire follow-up run #2 -> reaches `max_runs=2`, so responsibility completes and refuses any further follow-up!
            tick_fu2 = agents.tick_scheduler(now_utc=fu_wakes[0].eligible_at + timedelta(seconds=1), wait=True)
            assert len(tick_fu2["launched_runs"]) == 1
            det_fu_done = ResponsibilityDetail.model_validate(
                client.get(f"/v1/agents/{fu_id}", headers=auth_headers()).json(),
                strict=False,
            )
            assert det_fu_done.responsibility.state == "completed"
            assert det_fu_done.responsibility.runs_completed == 2
            assert not any(w.state == "scheduled" for w in det_fu_done.wakeups)
            with pytest.raises(PolicyDenied):
                agents.propose_followup_wakeup(str(det_fu_done.runs[0].run_id), delay_seconds=10, reason="Escalation attempt")

            # 2) Quiet hours (`22 -> 6` UTC) + `expires_at` enforcement
            base_day = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=23, minute=15, second=0, microsecond=0)
            exp_dt = base_day + timedelta(hours=12)  # 11:15 UTC next morning
            c_qh = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Quiet hours & expiry check",
                    "objective": "Defer during overnight quiet hours and retire at expires_at.",
                    "trigger_config": {
                        "quiet_hours_start": 22,
                        "quiet_hours_end": 6,
                        "expires_at": exp_dt.isoformat(),
                        "min_wakeup_seconds": 10,
                    },
                },
            )
            assert c_qh.status_code == 201, c_qh.text
            qh_id = c_qh.json()["responsibility_id"]
            client.post(
                f"/v1/agents/{qh_id}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )

            # Scheduling at 23:15 UTC automatically defers eligible_at to 06:00 UTC!
            wk_qh_res = client.post(
                f"/v1/agents/{qh_id}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "kind": "one_time",
                    "eligible_at": base_day.isoformat(),
                    "reason": "Nightly check",
                },
            )
            assert wk_qh_res.status_code == 201, wk_qh_res.text
            wk_qh = AgentWakeupRecord.model_validate(wk_qh_res.json(), strict=False)
            assert wk_qh.eligible_at.hour == 6
            assert wk_qh.eligible_at.minute == 0

            # Scheduling past expires_at is rejected (409)
            past_exp_res = client.post(
                f"/v1/agents/{qh_id}/wakeups",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "kind": "one_time",
                    "eligible_at": (exp_dt + timedelta(hours=2)).isoformat(),
                    "reason": "Past expiry",
                },
            )
            assert past_exp_res.status_code == 409

            # Tick via HTTP endpoint `/v1/agents/scheduler/tick` works cleanly
            http_tick = client.post("/v1/agents/scheduler/tick", headers=auth_headers(), json={})
            assert http_tick.status_code == 200

            # At 06:05 UTC (outside quiet hours, before expires_at), wakeup fires cleanly!
            tick_morning = agents.tick_scheduler(now_utc=wk_qh.eligible_at + timedelta(minutes=5), wait=True)
            assert len(tick_morning["launched_runs"]) == 1

            # Create a recurring responsibility with expires_at and verify expiry retirement
            c_exp = client.post(
                "/v1/agents",
                headers=auth_headers(),
                json={
                    "idempotency_key": key(),
                    "name": "Expiring poller",
                    "objective": "Poll until expires_at.",
                    "trigger_config": {
                        "interval_seconds": 60,
                        "expires_at": exp_dt.isoformat(),
                        "min_wakeup_seconds": 10,
                    },
                },
            ).json()
            client.post(
                f"/v1/agents/{c_exp['responsibility_id']}/start",
                headers=auth_headers(),
                json={"idempotency_key": key(), "run_immediately": False},
            )
            agents.tick_scheduler(now_utc=exp_dt + timedelta(seconds=5), wait=True)
            exp_det = client.get(f"/v1/agents/{c_exp['responsibility_id']}", headers=auth_headers()).json()
            assert exp_det["responsibility"]["state"] == "completed"
            assert "expires_at" in exp_det["responsibility"]["next_action_reason"]
    finally:
        store.close()
