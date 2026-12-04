# B406 Results — Capability-Aware Local Model Routing, Interactive Arbitration & M4 Acceptance

- **Date:** 11–12 November 2026
- **Runs:** `run_20261111T135840Z_antigravity_b405_b406_exec`, `run_20261111T171655Z_antigravity_b405_b406_review`, `run_20261111T183143Z_antigravity_b405_b406_review_resume`, `run_20261111T201814Z_antigravity_b405_b406_audit`
- **Status:** **Done** (implemented, hardened, and verified end-to-end; marked `Done` per owner direction 11 November 2026 [`OPS021`] while [`F404-1`](F404-1_RESULTS.md)'s owner test-account browser sign-in check remains pending owner inspection tomorrow and gates `B904`).
- **Evidence files:**
  - [`docs/development/evidence/b406-verification.json`](evidence/b406-verification.json)
  - [`docs/development/evidence/b405-verification.json`](evidence/b405-verification.json)
  - [`docs/development/evidence/b406-desktop-smoke-no-model.json`](evidence/b406-desktop-smoke-no-model.json)
  - [`docs/development/evidence/b406-desktop-smoke.json`](evidence/b406-desktop-smoke.json) (and [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json))
  - [`docs/development/evidence/fresh-source-check.json`](evidence/fresh-source-check.json)

---

## 1. Delivered Capabilities

### 1.1 Format Readiness vs. Task Qualification (`FLG-003`, `FLG-045`, `R02`, `R09`)
- [`services/supervisor/src/fyp_supervisor/routing.py`](../../services/supervisor/src/fyp_supervisor/routing.py) (`MODEL_QUALIFICATIONS`, `model_qualification()`, `routing_overview()`) and [`services/supervisor/src/fyp_supervisor/catalog.json`](../../services/supervisor/src/fyp_supervisor/catalog.json) explicitly separate single-call JSON tool-format probe readiness (`tool_format_ready`) from task-level reliability (`task_qualified`):
  - **`qwen3:0.6b`**: `tier = "format_only_unqualified"`, `tool_format_ready = true`, `task_qualified = false`, `recommended_alternatives = ["qwen3:1.7b"]`, with a plain-language warning surfaced in `/v1/routing`, `Chat`, and `Tools`.
  - **`qwen3:1.7b`**: `tier = "qualified"`, `tool_format_ready = true`, `task_qualified = true`, `warning = null`.
  - **`qwen3:4b`** / **`qwen3-coder-next:q4_K_M`**: `tier = "unverified"` / `"qualified_gpu_hybrid"` with honest hardware/qualification disclosures; owner-imported GGUFs report `tier = "imported_unverified"` (`task_qualified = false`).
- `routing_overview()` snapshots `runtime.status()` and `runtime.configuration()` once per request so polling `/v1/routing` never repeats per-model status/manifest checks.

### 1.2 Resource-Aware Qwen3 Reasoning Control & Incremental `<think>` Streaming (`FLG-015`, `FLG-063`, `FLG-065`)
- Added canonical setting `reasoning_mode` (`off` | `auto` | `on`, default `off` for fast CPU turns) exposed on `Tools` and `Chat` and recorded in content-addressed reply/harness configurations (`configuration.body.routing.thinking` and `configuration.body.runtime.reasoning`).
- `resolve_thinking()` enables `<think>...</think>` on Qwen3 models when `reasoning_mode == "on"` or when `reasoning_mode == "auto"` detects multi-step reasoning prompts (`step by step`, `prove`, `derive`, `solve`, `root cause`, etc.) with sufficient context budget (`>= 2048` tokens).
- `services/inference/worker.cpp` splits `<think>...</think>` out of streamed `piece_hex` tokens, streams incremental `reasoning_hex` chunks in real time (holding up to 7 bytes for partial `</think>` boundaries), treats an unclosed `<think>` block at `max_tokens` truncation or cancellation as reasoning rather than leaking raw `<think>` markup into visible replies, and serializes JSON frames with `nlohmann::json::error_handler_t::replace` while `native_runtime.py` decodes incremental UTF-8 streams with `errors='replace'` so mid-codepoint multi-byte UTF-8 truncation on `max_tokens` or `SIGUSR1` never crashes the worker or raises `UnicodeDecodeError`. Both `Conversations._generate` and `Harness._execute` persist partial streamed `reasoning_text` / `thought_text` across owner cancellation and mid-stream engine errors.
- **Measured on real `qwen3:1.7b` (`b406-verification.json`):**
  - `reasoning_mode = "off"`: `99` prompt tokens (`used_input_tokens = 99`), `1` output token (`"Paris"`), `0` reasoning chars, `1.368s`, configuration `a21a820f8dbe…`.
  - `reasoning_mode = "on"` (`x + 5 = 12, what is 3 * x?`): `812` prompt tokens (`used_input_tokens = 812`), `211` output tokens (`21`), `411` reasoning chars persisted separately in `reasoning_text` (zero `<think>` tags in visible reply), `58.124s`, distinct configuration `cd86353b7bb3…`; `max_tokens = 16` truncation check and multi-byte UTF-8 truncation check verified live incremental `reasoning_hex` streaming and clean UTF-8 replacement with zero `<think>` leak or worker crash.

### 1.3 Per-Request Tool Subset Selection & Multi-Round Context Headroom (`FLG-055`, `FLG-061`)
- Added canonical setting `tool_routing` (`auto` | `all`, default `auto`) implemented in `route_tools()`:
  - Always keeps lightweight core observe tools (`time.now`, `memory.search`) when eligible, always honors restricted skills' `allowed_tools` (`restrict_to_allowed_tools = true`), and includes `files.*`, `shell.*`, `web.read`, or `browser.*` only when prompt intent, explicit tool names, or active skill filters call for them — while strictly obeying `tool_settings` disablement (`B405`). Empty `memory.search` results include a concise non-personal guidance note so small models do not mistake `count: 0` for a numeric answer.
- Hardened multi-round tool continuation (`Context.build`, `Context.build_for_session`, `Conversations._generate`, `Harness._execute`): reserves `160` tokens of Round-1 headroom when `>= 1024` tokens remain above base + output reserve + tool declarations, and clamps `round_max_tokens` on `rounds > 0` to remaining `n_ctx - prompt_tokens` while keeping `tools` declared (required by `worker.cpp` whenever `role == "tool"` turns are present) so dense FTS5 retrieved history cannot trip `worker.cpp` (`count + maximum > llama_n_ctx`).
- **Measured 3-way comparison on real `qwen3:1.7b` (`b406-verification.json`, `context_tokens = 4096`, `assistant_browser = "on"`):**

| Mode | Offered tools | Tool framing tokens | Total prompt tokens | Latency (CPU) | Outcome |
| --- | ---: | ---: | ---: | ---: | --- |
| Without tools (factual QA) | 0 | 0 | 99 | 1.368 s | Answered `"Paris"` accurately |
| Without tools (workspace `plan.md`) | 0 | 0 | 98 | 6.130 s | Honest refusal (`"I cannot read or analyze files directly…"`, zero fabrication) |
| `tool_routing = "all"` (workspace `plan.md`) | 16 | 1,749 | 1,914 | 57.087 s | Executed `files.read`, returned `ORBIT406` |
| `tool_routing = "auto"` (workspace `plan.md`) | 4 (`files_read`, `files_search`, `memory_search`, `time_now`) | 558 | 723 | **24.108 s** | Executed `files.read`, returned `ORBIT406` (**1,191 tokens saved / 2.37× faster**) |

### 1.4 Missing-Capability & Strict-Local Refusal Without Fabrication or Hosted Fallback (`A03`, `A10`, `FLG-065`)
- Strict `AttachmentHint` contract (`SendMessage.attachments: list[AttachmentHint]`), composer attachment staging in `Chat.tsx` (`input[data-composer-file-input]`, `button[data-composer-attach]`, `[data-attachment-item]` pills, and `prepareAttempt` idempotency hashing), and `check_missing_capabilities()` detect image/audio/video attachments, inline `data:image|audio|video/...;base64` payloads, and media/OCR inspection prompts (including `summarize clip.mp4`) against text-only local models, failing closed with `error_kind = "missing_capability"`, `capability.missing` trace events, empty assistant content (zero fabricated guesses), and zero model or external API calls. `traces.classify()` uses explicit phrasing rather than bare `'capability'`/`'modality'` substrings so ordinary runtime errors are never misclassified.
- Hosted provider environment variables (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`) are reported in `/v1/routing` (`ignored_external_env`) and stripped from worker environments; unavailable local engine requests fail closed with local model guidance and an explicit notice that external API keys are ignored.

### 1.5 Interactive-First Resource Arbitration & Sub-Second Controls (`A16`)
- [`services/supervisor/src/fyp_supervisor/arbitration.py`](../../services/supervisor/src/fyp_supervisor/arbitration.py) (`Arbitrator`) coordinates interactive turns (`chat:*` and foreground delegated runs) against deferrable background work (`memory_extraction`, `job:*` synthetic checks, and background `harness:*` runs) without holding `store.lock` or `runtime.io` (`Conversations._memory_busy` delegates to `arbitrator.interactive_busy()`).
- Removed the premature 2.0-second `max_wait` cap in `Jobs._run` in favor of a 120-second deferral window with lock-free `_cancelled_jobs` wakeup (`Arbitrator.notify()`), so background jobs stay genuinely deferred throughout multi-second real LLM turns while cancelling immediately on owner request (`FLG-062`).
- **Measured while `qwen3:1.7b` was actively streaming (`b406-verification.json`):**
  - `runtime.status()` latency: **`0.0014 s`** (`< 1.0 s`)
  - `chats.cancel()` latency: **`0.0011 s`** (`< 1.0 s`)
  - Queued background work deferred (`deferrals_count = 1`) while the interactive turn was active, then completed cleanly after the foreground turn settled.

---

## 2. M4 Acceptance Matrix Verification

| Case | Scope verified in M4 (`B401`–`B406`, `F404-1`) | Status |
| --- | --- | --- |
| **A01–A03** (re-verified with tools, memory & harness) | Offline startup, local-only generation, sub-second stop, OOM/context-budget classification, unavailable local engine with `OPENAI_API_KEY` / `GEMINI_API_KEY` set in env — zero external traffic | **Passed** |
| **A08** (constrained tool gateway & connectors) | Scoped `files.search`/`read`/`write` with diffs & undo, confined `shell.inspect`/`shell.run` with process-group stop & `.session` read-only overlays (`FLG-051`), owner-gated `web.read`, sandboxed Firefox BiDi browser (`F404-1`) | **Public & offline passed**; **owner test-account sign-in check pending (`F404-1`)** |
| **A09** (versioned customizations, rollback & pinning) | Versioned `custom_instructions`, tightening-only `tool_settings`, and `skills` (`structured_brief` + custom skills) with SHA-256 configurations, built-in skill immutability, rollback, and in-flight pinning across replies, jobs, and confined DeepSeek ACP runs (`B405`) | **Passed** |
| **A10** (capability-aware local routing & honest limits) | `tool_format_ready` separated from `task_qualified` (`0.6B` vs `1.7B`), Qwen3 thinking `off`/`auto`/`on`, `auto` tool subset routing saving 1,191 tokens (`2.37×` faster), strict `AttachmentHint` + `missing_capability` fail-closed without fabrication | **Passed** |
| **A16** (initial local arbitration & responsive controls) | `interactive_first` preemption/deferral across chat, memory extraction, synthetic checks, and background ACP runs; `0.0014 s` status and `0.0011 s` cancel while streaming | **Passed** |
| **A21** (prompt injection, path escape, child confinement, harness isolation) | Untrusted tool/web/retrieved content never grants permissions; symlink/path traversal refused; `bwrap --unshare-all` ACP worker has zero host env/network/files and `mcpServers`/`additionalDirectories` are refused | **Passed** |

---

## 3. Packaged Desktop Build, Offline Smokes & Fresh-Source Verification

1. **Full repository check (`python3 scripts/dev.py check`):**
   - `check_reuse_boundaries.py`: `31` production Python files, `0` findings (`passed: true`).
   - Foundation suite: **`426 passed, 2 skipped`** across all foundation tests (`13/13` in `test_b405_customization_harness.py`, `9/9` in `test_b406_routing_acceptance.py`).
   - Rust bridge tests (`cargo test --locked`): `2 passed`.
   - Desktop TypeScript/Vite build + `17/17` Node UI unit tests + `32/32` M0 boundary/gateway/model-store regressions: all passed.
2. **Packaged Linux x86_64 preview archive (`python3 scripts/build_desktop.py`):**
   - Archive: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`
   - SHA-256: `f0186b2a063e874f1f995b2a538fce7e68137897ca86d12134eca32f5a087461` (`29,803,311` bytes, `45` verified files, including native `fyp-inference` `6d7899c8…`, bundled `acp_worker.mjs`, and retained `vendor/deepseek-acp/` MIT notices).
3. **Offline extracted desktop smokes (`bwrap --unshare-net`, source and dev Python hidden):**
   - Without model weights (`docs/development/evidence/b406-desktop-smoke-no-model.json`): **`passed: true`** (`ui_customizations` including interactive custom-skill creation + per-tool limit tightening + rollback, `harness_confined`, `routing_verified`, `arbitration_reported`, browser/web/files/shell/memory/portability all `true`).
   - With read-only local `qwen3:1.7b` (`docs/development/evidence/b406-desktop-smoke.json` & `m1-desktop-smoke.json`): **`passed: true`** (`chat_tool_use: true` offering routed subset `["memory_search", "time_now"]`, `chat_file_approval: true`, `memory_extraction: true`, `delegated_harness_run: true`, `ui_attachment_refused: true`, `deleted_marker_absent_on_disk: true`, `export_private: true`).
4. **Fresh clean-source copy check (`python3 scripts/check_fresh_source.py`):**
   - `docs/development/evidence/fresh-source-check.json`: **`passed: true`** (`bootstrap_exit_code: 0`, `check_exit_code: 0`, `410 passed, 18 skipped` without private/M0 assets, `m0_state_copied: false`, `private_state_copied: false`).
5. **Remaining external prerequisite to flip `B406` (and `F404-1`) to `Done`:**
   - One owner-supervised sign-in workflow on an owner test account in the dedicated Firefox profile (`Tools → Browser → Open to sign in`, followed by an approved `browser.type`/`browser.press` submission showing the account label).
