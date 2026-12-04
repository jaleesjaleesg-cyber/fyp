# B405 — Versioned customizations, skills, and confined DeepSeek ACP delegated harness

Implementation date: 11–12 November 2026, Asia/Karachi. Runs `run_20261111T135840Z_antigravity_b405_b406_exec`, review/hardening pass `run_20261111T171655Z_antigravity_b405_b406_review` / `run_20261111T183143Z_antigravity_b405_b406_review_resume`, and independent post-recovery audit `run_20261111T201814Z_antigravity_b405_b406_audit` (Antigravity, Gemini 3.1 Pro). Measured evidence is in [the B405 verification summary](evidence/b405-verification.json) and `.progress_tracker`.

## What the owner can now do in the desktop app

**Tools → Custom instructions & skills**:
- Save versioned **custom instructions**, tightened **per-tool settings** (`enabled`, shorter `timeout_ms`, or `require_approval` on read-only tools via `details[data-tool-limits]`), and **skills** (including the built-in product-native **Structured brief** skill plus full interactive custom-skill creation, editing, `allowed_tools` restriction, and deletion via `details[data-custom-skill-editor]`).
- Inspect immutable customization revisions (`revision_number`, `action`, `effective_sha256`, summary, and timestamp) and **Restore** any earlier revision in one click. Rollback creates a new visible revision (`action: "rollback"`, `rolled_back_to_revision`) whose canonical digest matches the restored state.
- Running replies, local checks, and delegated harness tasks pin the revision active when they were admitted (`pinned_customizations`), so editing or rolling back customizations affects new work without mutating work in flight (`A09`).

**Tools → Delegated ACP harness (`DeepSeek ACP`, source-adapted)**:
- Delegate bounded local tasks to the source-adapted **DeepSeek ACP** worker (`acp_worker.mjs`, adapted under MIT license from `deepseek-ai/deepseek-harness` commit `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159`), optionally scoped to one registered workspace folder and skill.
- Watch semantic ACP updates (`acp.message_chunk`, `acp.thought_chunk`, `acp.tool_call`, `acp.tool_call_update`, `acp.usage_update`), stop or revoke a running delegated task, and open **How this was made** (`HarnessTracePanel`) to inspect its grants, configuration SHA-256, `ContextManifest`, tool calls, and ACP session lineage.

## Behaviour and guarantees

- **Tightening only (`A21`)**: validation in `customization.py` fails closed. Customizations and skills cannot disable mandatory owner approval (`files.write`, `shell.run`, `web.read`, `browser.*`), raise `timeout_ms` above a tool's safety ceiling, enable internal tools, pre-authorize write/network/approval-gated tools in `allowed_tools`, delete or modify built-in skill definitions (`BUILTIN_BY_ID` immutability — only `enabled` may change, and custom skills cannot claim `built_in=True`), or inject chat/tool protocol markers (`<|im_start|>`, `<tool_call>`, `<think>`, etc.). Deleting and later recreating a custom skill with the same `id` inspects prior `customization_revisions` so its `version` advances monotonically rather than resetting to `1`.
- **Source-reuse compliance (`OPS017`, `SOURCE_REUSE_POLICY.md`)**:
  - Retained upstream MIT `LICENSE`, `SAFETY.md`, and unmodified reference protocol files with SHA-256 verification in `vendor/deepseek-acp/provenance.json` (`scripts/check_reuse_boundaries.py`).
  - Zero companion application, external CLI, Cordis DI runtime, or external MCP server is required or permitted.
  - Both the supervisor HTTP boundary and the confined ACP worker's `session/new` guard reject `mcpServers` and `additionalDirectories` (`-32602`).
- **Confinement, cancellation, trace isolation, and authority**:
  - `acp_worker.mjs` runs inside `bubblewrap` with `--unshare-all` (no network, no user files mounted, private `/tmp`, cleared environment, `--die-with-parent`).
  - Context comes strictly from `Context.build_for_session` manifests (`Context.for_session_request` isolates per-run manifests even when multiple delegated runs share one `session_id`).
  - Model generation routes back over stdio (`host/model.generate`) under the run's `model.generate` grant and pinned customization revision; partial streamed reasoning (`reasoning_hex`) is persisted to `harness_runs.thought_text` even when a turn is cancelled mid-`<think>` or encounters a mid-stream engine error, `_AcpProcess.close(join_workers=True)` joins active RPC worker threads before finalizing run state or releasing the interactive arbitration slot, and `_AcpProcess.abort()` synchronizes `_closed` / `proc.stdin.close()` under `_write_lock` and signals the worker process group (`SIGTERM`) without blocking HTTP `Harness.cancel()`.
  - Tool proposals route back over stdio (`host/tool.propose`) through `ToolGateway.run_proposal` under the run's `tool.observe` grant; write or unapproved external tools are held as `needs_approval`, never executed by the harness. Delegated tool events record `run_id` so `Traces.harness()` and `Traces.session()` isolate tool calls and events per `run_id` across shared sessions and portable export/import.
- **Read-only `.session` protection (`FLG-051`)**: `fileworks.readonly_session_overlays` mounts existing `.session` projection files (both at the folder root and in nested subfolders) read-only (`--ro-bind`) inside writable `shell.run` sandboxes so shell commands cannot overwrite or unlink assistant session projections while normal folder writes succeed.
- **Erasure and portability**: deleting a delegated session erases its `harness_runs` and `pinned_customizations` rows (refusing deletion while a run is active); portable exports include `skills`, `customization_revisions`, and session `harness_runs` without grants or commands, require non-empty matching 64-hex `effective_sha256` digests on import, and require matching `effective_sha256 == customization_sha256` before linking `harness_runs.customization_revision` in `merge` mode.

## Interfaces

| Operation | Route | Bridge |
| --- | --- | --- |
| Inspect / save / roll back customizations | `GET /v1/customizations`, `POST /v1/customizations`, `POST /v1/customizations/rollback` | `customizations`, `customizations_update`, `customizations_rollback` |
| Delegated ACP harness status & runs | `GET /v1/harness`, `POST /v1/harness/runs`, `GET /v1/harness/runs/{id}`, `POST /v1/harness/runs/{id}/cancel`, `POST /v1/harness/runs/{id}/revoke` | `harness`, `harness_start`, `harness_get`, `harness_cancel`, `harness_revoke` |
| Delegated run trace | `GET /v1/traces/harness/{id}` | `trace_harness` |

Schema v14 adds `skills`, `customization_revisions`, `pinned_customizations`, and `harness_runs`, plus `message_traces.reasoning_text`. Health advertises `customization.manage` and `harness.delegate`.

## Verification

Measured in `tests/foundation/test_b405_customization_harness.py` (13/13 passed) and recorded in [evidence/b405-verification.json](evidence/b405-verification.json):
- **Real `qwen3:1.7b` customization & rollback (`A09`)**: enabling `structured_brief` visibly formatted the reply into `## Summary`, `## Evidence`, and `## Next step` (revision 2, configuration `cc3cf68f…`); rolling back to revision 1 created revision 3 (`rolled_back_to_revision: 1`, configuration `a90e8e7f…`) and restored plain output.
- **Real `qwen3:1.7b` confined DeepSeek ACP delegated task**: delegated workspace inspection scoped to `notes` read `plan.md` via `ToolGateway` (`files.read:succeeded`), reported `ORBIT405` (`794` prompt tokens, `101` output tokens, `40.731s`, configuration `ecf9acdc…`), recorded `HarnessTrace` with `model.generate` + `tool.observe` grants, and left zero stray `acp_worker.mjs` processes on teardown.
- **Review & audit hardening regressions (`FLG-051`, `FLG-060`, `FLG-063`–`FLG-065`)**: monotonic custom-skill `version` across delete-and-recreate, built-in skill immutability & portability SHA/merge guards, shared-session `Traces.harness()` / `Traces.session()` run isolation across export/import, non-blocking thread-safe `_AcpProcess.abort()`, partial `thought_text` persistence across mid-stream cancellation and runtime errors, interactive UI custom-skill + tool-limit round-trip in offline packaged desktop smokes (`b406-desktop-smoke-no-model.json` and `b406-desktop-smoke.json`), and **`FLG-051`** read-only `.session` bind-mount protection.
