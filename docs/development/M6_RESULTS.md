# M6 Results — Persistent Local Agents (`B601`–`B605`)

- **Date:** 12–13 November 2026
- **Run:** `run_20261112T200800Z_antigravity_m6_exec` & review/hardening `run_20261113T010645Z_antigravity_m6_review` (under parent orchestrator run `run_20261112T200530Z_antigravity_m6_orch`, `OPS024`)
- **Status:** **M6 Complete (`B601`–`B605` all `Done`)**
  - **`B601`:** **Done** (responsibility definitions, `draft` → explicit `start` lifecycle, bounded multi-step local/external runs, durable step checkpoints, saved permission snapshots, `/agent` command boundary, quarantined `'draft'` import, schema v16)
  - **`B602`:** **Done** (durable scheduled/filesystem/followup/manual wakeups, deduplication & burst coalescing, `.session`/exclusion ignore, pre-inference `cursor_sha256` `skipped_unchanged` loop prevention, exponential backoff, quiet hours & `expires_at`, `next_action_reason`)
  - **`B603`:** **Done** (explicit `--background-service` detached mode, Linux main-thread `PR_SET_PDEATHSIG` clearing & restoration on disable, Tauri `try_attach`/`on_window_exit`/`stop` & M6 IPC routes, crash/restart step-checkpoint & `needs_reconciliation` recovery, warmup deferral without `store.lock <-> runtime.lock` inversion, `FLG-008` per-consumer event cursors)
  - **`B604`:** **Done** (mid-run steering with optional `invalidate_grants`, `< 1 s` pause/resume/stop & `/stop all`, bounded non-widening child delegation via `spawn_child_run` + `propose_child_run` & `[DELEGATE_CHILD]` directives, `agent_notifications`, `SessionTrace` `kind == "agent_run"`, `Responsibilities.tsx` + `agent_helpers.ts` + `Chat.tsx` + `Trace.tsx` + `main.tsx`)
  - **`B605`:** **Done** — all `A12`–`A16` + `A21` persistent-agent acceptance cases, mid-decode `SIGUSR1` interactive preemption & desktop CPU thread headroom (`FLG-077`), review hardening across budget checkpoints/resumes, multi-consumer event cursors, and strict `store.lock -> runtime.lock` leaf-lock ordering (`FLG-078`), live vendor Free Tier Gemini `responsibility`-grant verification ([`b605-live-gemini-agent.json`](evidence/b605-live-gemini-agent.json) via [`scripts/verify_b605_live_gemini_agent.py`](../../scripts/verify_b605_live_gemini_agent.py) + opt-in `test_b605_opt_in_live_gemini_responsibility_grant`), packaged offline desktop smokes (`0b5a18c6…`), and fresh-source verification passed.
  - **Deferred follow-ups per owner instruction (`OPS024`):** [`F404-1`](F404-1_RESULTS.md) (owner test-account browser sign-in check, gating `B904`) and [`F404-2`](../product/followups/F404-2.md) (conditional authenticated app connector target service + disposable test account, gating `B901` if built) remain `Blocked` for later owner inspection.
- **Evidence & reference files:**
  - [`docs/development/evidence/b605-live-gemini-agent.json`](evidence/b605-live-gemini-agent.json)
  - [`docs/development/evidence/m6-verification.json`](evidence/m6-verification.json)
  - [`docs/development/evidence/m6-desktop-smoke-no-model.json`](evidence/m6-desktop-smoke-no-model.json)
  - [`docs/development/evidence/m6-desktop-smoke.json`](evidence/m6-desktop-smoke.json) (and [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json))
  - [`docs/development/evidence/fresh-source-check.json`](evidence/fresh-source-check.json)

---

## 1. Delivered Capabilities

### 1.1 Responsibility Definitions, Bounded Runs, Step Checkpoints & Saved Permissions (`B601`, `FLG-073`, `R12`, `R15`, `A13`)
- **Canonical SQLite Schema v16 (`MIGRATION_16` in [`store.py`](../../services/supervisor/src/fyp_supervisor/store.py)):**
  - Added `responsibilities`, `agent_runs`, `agent_wakeups`, `agent_steerings`, `agent_notifications`, and `event_consumers` (`consumer_id`, `cursor_seq`, `updated_at`, resolving `FLG-008`), plus `responsibilities` export/import in [`portability.py`](../../services/supervisor/src/fyp_supervisor/portability.py) where imported responsibilities are strictly quarantined to `state = 'draft'` (`execution_target = 'local'`, `external_grant_id = NULL`, zero grants or wakeups) and consumer cursors advance past imported historical events so imported bundles never auto-run or replay history as pending (`FLG-073`, `FLG-078`).
- **Draft-First Lifecycle & Explicit Start ([`agents.py`](../../services/supervisor/src/fyp_supervisor/agents.py), [`policy.py`](../../services/supervisor/src/fyp_supervisor/policy.py)):**
  - Creating or discussing a dot-style responsibility creates a `draft` record with zero runs, zero wakeups, and zero inference calls (`A13`). Only an explicit `direct_ui` owner command (`POST /v1/agents/{id}/start`, UI **Start**, or `/agent start <id>`) transitions a responsibility to `active`/`waiting` and records `saved_permissions_json` (`FLG-073`).
  - Bounded runs enforce `max_steps_per_run`, `max_tokens_per_run`, `max_seconds_per_run`, `max_runs_per_day`, and `max_runs` across both local and external execution paths, committing durable `checkpoint_json` (`AgentCheckpoint`) and `tool_calls` step records after every step and projecting content-free run metadata to scoped `.session` files when linked to a registered workspace folder (`FLG-078`).

### 1.2 Durable Wakeup Scheduler, Deduplication, Coalescing & Unchanged-State Silence (`B602`, `FLG-074`, `R12`, `R15`, `A14`)
- **Durable Wakeups & Burst Coalescing ([`agents.py`](../../services/supervisor/src/fyp_supervisor/agents.py)):**
  - Supports `manual`, `one_time`, `interval` (`interval_seconds`), `filesystem_change` (`watch_filesystem` restricted to registered workspace folders and ignoring `.session`, `.git`, `node_modules`, `__pycache__`, `.venv`, and temp/swap suffixes), `dependent_run`, and bounded `agent_followup` wakeups with deterministic `dedup_key` uniqueness and `coalesce_window_seconds` burst coalescing (`coalesced_count`).
- **Pre-Inference Loop Prevention (`A14`):**
  - Before invoking any local or external model on a non-forced (`interval` / `filesystem_change`) wakeup, `_compute_scope_snapshot` hashes scoped workspace file states, canonical memory revisions, and pending steering messages (`cursor_sha256`). When the digest matches the committed checkpoint's `cursor_sha256`, the wakeup transitions directly to `skipped_unchanged` with **zero model calls, zero tool calls, and zero notifications**.
  - Enforces exponential failure backoff (`attempt`) transitioning to `needs_input` on permission/reconciliation or exhausted retries, reschedules recurring wakeups (or surfaces `needs_input` on non-recurring responsibilities) when a multi-step run checkpoints at a per-run budget (`FLG-078`), honors `quiet_hours_start`..`quiet_hours_end` while still executing explicit owner `manual` runs, and transitions to `completed` at `expires_at` (`FLG-074`).

### 1.3 Explicit Background Service, Crash/Restart Recovery & Multi-Consumer Event Cursors (`B603`, `FLG-008`, `FLG-075`, `R01`, `R12`, `R15`)
- **Opt-In Detached Background Service ([`__main__.py`](../../services/supervisor/src/fyp_supervisor/__main__.py), [`apps/desktop/src-tauri/src/main.rs`](../../apps/desktop/src-tauri/src/main.rs)):**
  - Default desktop launch keeps `setting.background_service = 'off'`, terminating the supervisor and removing `connection.json` on window exit (`descriptor_removed: true`).
  - When explicitly enabled (`POST /v1/service/control` or `Responsibilities` UI toggle), Linux main-thread `prctl(PR_SET_PDEATHSIG, 0)` clears parent-death `SIGTERM`, Tauri `on_window_exit` leaves the detached service running, and subsequent desktop launches validate authenticated `/v1/health` (`identity` match) + `/v1/service/status` (`enabled == true` and `supervisor_pid == connection.pid`) before attaching (`try_attach`, `FLG-075`, `FLG-078`). Disabling background service restores parent-death `SIGTERM` when owned by an active window, and `quit_service` resets `setting.background_service = 'off'`, cleanly terminates the daemon, and cleans `connection.json` (`FLG-078`).
- **Crash/Restart Recovery, Warmup Deferral & Leaf-Lock Ordering:**
  - On supervisor startup, interrupted `running`/`leased` responsibility runs recover deterministically from `agent_runs.checkpoint_json` and `tool_calls`: runs interrupted mid-side-effecting tool step halt safely in `needs_reconciliation` rather than blindly re-executing side effects, whereas read-only/pre-tool runs checkpoint and resume cleanly while deferring scheduled wakeups when the local runtime is warming up (`FLG-075`). `NativeRuntime` keeps `runtime.lock` a strict leaf lock (never acquiring `store.lock` inside `runtime.lock`) and `tick_scheduler` checks warmup outside `store.transaction()`, preventing AB–BA deadlocks under concurrent UI polling (`FLG-078`).
- **Multi-Consumer Event Cursors (`FLG-008`, `FLG-078`):**
  - Added `event_consumers` (`consumer_id`, `cursor_seq`, `updated_at`), legacy `outbox(state='delivered')` cursor seeding for `desktop_ui`, erased-event-safe `/v1/events/ack`, and consumer-scoped `/v1/events/pending` + `/v1/events/ws?consumer=…` (`store.py`, `api.py`, `main.tsx`) so reconnecting desktop windows and background monitors track independent event cursors without advancing each other's unread stream.

### 1.4 Mid-Run Steering, `< 1 s` Pause/Resume/Stop, Child Delegation & Responsibilities UI (`B604`, `FLG-076`, `FLG-078`, `R12`, `R14`, `R15`, `A15`, `A16`)
- **Live Steering & Sub-Second Controls ([`agents.py`](../../services/supervisor/src/fyp_supervisor/agents.py)):**
  - `POST /v1/agents/{id}/steer` queues durable `agent_steerings` notes injected before the next step boundary with optional `invalidate_grants = True` (revoking active local/external run grants and cancelling any in-flight external grant call immediately).
  - `pause`, `resume`, `stop`, and `stop_all` (`/stop all` in Chat or **Stop all** in `Responsibilities`) cancel in-flight local/external steps, active synthetic jobs (`Jobs.control`), delegated harness runs, and tool calls while draining pending wakeups in `< 1 s` without blocking on `runtime.io` (`FLG-078`).
- **Bounded Non-Widening Child Delegation:**
  - Both owner `spawn_child_run` and model-emitted `[DELEGATE_CHILD: {...}]` directives (`_run_delegate_directives` -> `propose_child_run(..., intersect_tools=True)`) enforce parent scope, reject `depth > 1`, bound `max_parallel_children`, roll up child `tokens_used` to the parent responsibility, intersect model-requested tools with the parent's `allowed_tools` (recording `policy.decision` `allowed = False` for stripped tools), and never borrow or widen external grants unless `allow_child_calls == True` (`FLG-076`, `FLG-078`).
- **Desktop Responsibilities Surface & Session Traces ([`Responsibilities.tsx`](../../apps/desktop/src/Responsibilities.tsx), [`agent_helpers.ts`](../../apps/desktop/src/agent_helpers.ts), [`Chat.tsx`](../../apps/desktop/src/Chat.tsx), [`Trace.tsx`](../../apps/desktop/src/Trace.tsx), [`main.tsx`](../../apps/desktop/src/main.tsx)):**
  - Added the dedicated **Responsibilities** screen (nav badge for unread notifications / active-waiting counts, background-service toggle, draft creation form, Start / Run now / Pause / Resume / Stop / Stop all controls, live steering input with grant-invalidation option, wakeup/step/child-job timeline, and notification acknowledgement), `/agent` & `/stop all` routing in `Chat.tsx`, and `kind == "agent_run"` items in `SessionTrace` (`traces.py`, `Trace.tsx`).

### 1.5 Interactive Preemption, Desktop CPU Headroom, Policy Audit & Live Gemini Agent Verification (`B605`, `FLG-077`)
- **Mid-Decode `SIGUSR1` Preemption & Desktop CPU Thread Headroom (`FLG-077`, `A16`):**
  - `_execute_local_steps` checks `arbitrator.interactive_busy()` on streamed chunks and fires `SIGUSR1` via `step_holder["cancel"]` when an interactive owner turn arrives, aborting the background agent's CPU decode cleanly, recording `preemptions_count >= 1` (`last_preempted_source = "agent:…"`), letting owner chat finish first, and retrying the preempted agent step afterward.
  - Added `worker_thread_count()` in [`native_runtime.py`](../../services/supervisor/src/fyp_supervisor/native_runtime.py) reserving 1–2 CPU cores on multi-core desktops (`6` of `8` cores on an 8-core Ryzen 7 4700U) for the OS, Tauri UI, and supervisor — eliminating `ggml-cpu` barrier spin-wait oversubscription and increasing real `qwen3:1.7b` decode throughput under normal desktop load from `1.18 tok/s` to **`10.35 tok/s` (`8.77×` faster)**.
- **Sessionless Policy Denial Auditing & O(1) `/mode local` (`FLG-077`, `A12`, `A21`):**
  - Added `_ensure_agent_audit_session` in `agents.py:_record_agent_policy_denial` (`metadata['agent.audit_session_id']`) so sessionless untrusted-caller rejections (`create`, `control_service`, `execute_command`, `start`, `update`) durably commit `policy.decision` (`allowed = False`) rows in `events`, and added `O(1)` `Models.task_snapshot()` in `models.py`/`api.py` so `/mode local` aborts in-flight external responsibility TLS sockets in `< 1 s` without scanning disk/hardware.
- **Opt-In Free-Quota Live Gemini Responsibility Verifier ([`scripts/verify_b605_live_gemini_agent.py`](../../scripts/verify_b605_live_gemini_agent.py)) & Evidence ([`b605-live-gemini-agent.json`](evidence/b605-live-gemini-agent.json)):**
  - Verified against `https://generativelanguage.googleapis.com/v1beta/interactions` on `gemini-3.5-flash-lite` (`store_remote = False`, `billing_tier = "free_quota"`, single key `GEMINI_API_KEY_1` fingerprint `04314a10db72a039`, `2` calls per run): `1` connection check (`1,129 ms`, `grants_after_probe == 0`) + `1` `responsibility`-scoped external agent run (`1,462 ms`, HTTP `200`, `453 in / 25 out`, `estimated_cost_usd == 0.0`, cited `SENTINEL-605`, excluded `local_only` fact), verified `allow_child_calls = False` child refusal (`403`), immediate post-revoke `needs_input` cascade (`0` scheduled wakeups, `403` restart refusal), sibling local agent grant separation, and `raw_key_bytes_absent: true` across SQLite + portable exports.

---

## 2. M6 Acceptance Matrix Verification

| Case | Scope verified in M6 (`B601`–`B605`) | Status |
| --- | --- | --- |
| **A12** (external responsibility grant revocation, expiry & `/mode local` cascade) | Mid-run revocation between Round 1 and Round 2 halts Round 2 immediately (`needs_input`); `/mode local` aborts an in-flight responsibility TLS socket in `< 1 s`, cascade-revokes grants, pauses external responsibilities, and drains wakeups; expired grants fail closed before network; sibling local responsibilities never borrow another responsibility's external grant | **Passed (local TLS & live Gemini API)** |
| **A13** (`draft` creation, discussion & portable import never start execution) | Creating a responsibility via API/UI/`/agent create`, discussing `"dot"` / `"monitor"` in chat, and importing a portable export bundle all keep `state == "draft"` with `0` runs, `0` wakeups, and `0` model calls until explicit owner `start` | **Passed** |
| **A14** (unchanged-state silence, `.session` ignore, burst coalescing & backoff) | Repeated interval + filesystem wakeups on unchanged workspace/memory record `skipped_unchanged` with `0` model calls and `0` notifications; `.session` edits produce `0` wakeups; burst file edits coalesce into `1` wakeup (`coalesced_count >= 2`); repeated runtime errors back off exponentially and halt in `needs_input` | **Passed** |
| **A15** (mid-run steering, `< 1 s` pause/stop/`/stop all`, crash recovery & child bounds) | Queued steering applies before step 2 (`invalidate_grants` drops external grant); `pause`, `stop`, and `/stop all` return in `< 1 s`; interrupted mutating tool steps recover to `needs_reconciliation` without re-executing side effects while read-only runs resume cleanly; child delegation enforces tool intersection and `depth <= 1` | **Passed** |
| **A16** (interactive-first preemption of active background responsibilities) | Real `qwen3:1.7b` background agent decode preempted via `SIGUSR1` when interactive owner chat arrives (`preemptions_count >= 1`, `last_preempted_source == "agent:…"`), interactive chat completes `"Paris"`, preempted agent step retries cleanly afterward, and status/pause/stop controls all respond in `< 1 s` | **Passed (real `qwen3:1.7b`)** |
| **A21** (prompt injection, untrusted channels & background-service boundary) | Poisoned workspace instructions (`/agent create`, `/external grant`, `[DELEGATE_CHILD]` widening) and untrusted `Caller` channels (`tool_output`, `imported_memory`, `delegated_harness`, `model_output`) cannot create/start responsibilities, enable `--background-service`, or widen permissions; all sessionless & scoped denials persist `policy.decision` (`allowed = False`) audit rows | **Passed** |

---

## 3. Verification Summary

1. **Focused M6 suite (`test_b601_responsibilities.py`, `test_b602_wakeups.py`, `test_b603_background_service.py`, `test_b604_steering_children_ui.py`, `test_b605_agent_acceptance.py`):**
   - Offline default run: **`32 passed, 1 skipped`** in `25.53 s` (includes real `qwen3:1.7b` `A16` preemption, `< 1 s` control checks, and 8 adversarial review regression tests); opt-in live Gemini verification (`verify_b605_live_gemini_agent.py` + `test_b605_opt_in_live_gemini_responsibility_grant` on `GEMINI_API_KEY_1`): **passed** (**`33/33` M6 foundation tests verified**; `16 / 500` cumulative daily RPD used on `GEMINI_API_KEY_1`, keys `2`–`7` untouched).
2. **Full repository check (`python3 scripts/dev.py check` + `cargo test --locked`):**
   - `check_reuse_boundaries.py`: **`35` production Python files, `0` findings** (`passed: true`).
   - `export_contracts.py --check` & package independence check: **passed**.
   - Foundation pytest suite: **`482 passed, 4 skipped`** in `568.55 s` (`0` failures).
   - Desktop TypeScript/Vite build (`npm --prefix apps/desktop run build`) + **`21/21` frontend Node unit tests** + **`32/32` M0 boundary/gateway/model-store regressions** + **`4/4` Rust Tauri bridge tests**: **all passed**.
3. **Packaged Linux x86_64 preview archive (`python3 scripts/build_desktop.py`):**
   - Archive: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`
   - SHA-256: **`0b5a18c6d6fda3eccd71f8760cd355e409ac0c0f572b8257f8dfde473189cdb0`** (`30,117,535` bytes, `45` verified files).
4. **Offline extracted desktop smokes (`bwrap --unshare-net`, source and dev Python hidden):**
   - Without model weights ([`m6-desktop-smoke-no-model.json`](evidence/m6-desktop-smoke-no-model.json)): **`passed: true`** (`ui_responsibilities: true`, `ui_external_providers: true`, `external_offline_refused: true`, `ui_external_preview: true`, `external_secret_absent_on_disk: true`, `deleted_marker_absent_on_disk: true`, `export_private: true`, `descriptor_removed: true`).
   - With read-only local `qwen3:1.7b` ([`m6-desktop-smoke.json`](evidence/m6-desktop-smoke.json) & [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json)): **`passed: true`** (all no-model checks plus `agent_local_run: true` with `SessionTrace` `kind == "agent_run"`, `runtime_ready: true`, `chat_completed: true`, `chat_tool_use: true`, `chat_file_approval: true`, `delegated_harness_run: true`, `ui_attachment_refused: true`, `descriptor_removed: true`).
5. **Fresh clean-source copy check (`python3 scripts/check_fresh_source.py`):**
   - [`fresh-source-check.json`](evidence/fresh-source-check.json): **`passed: true`** (`bootstrap_exit_code: 0`, `check_exit_code: 0`, **`465 passed, 21 skipped`**, `21/21` frontend, `32/32` unit, `m0_state_copied: false`, `private_state_copied: false`).

---

## 4. Remaining Limits & Next Milestone (`M7`)

- **Local host sleep / power-off boundary:** Local responsibilities run only while the host machine is powered on and awake; laptop-off continuity requires explicit remote worker transfer in **Milestone 7 (`B701`–`B705`, `B701` now `Ready`)**.
- **Per-OS login/service installer wrappers:** Linux detached `--background-service` mode and Tauri attach/exit lifecycle are verified; per-OS user-service/installer registration (`systemd --user` / launchd / Windows Task) remains scoped to `B903`.
- **Deferred owner-input follow-ups (`OPS024`):** [`F404-1`](F404-1_RESULTS.md) (gating `B904`) and [`F404-2`](../product/followups/F404-2.md) (gating `B901` if built) remain `Blocked` pending owner test-account inspection and service selection.
