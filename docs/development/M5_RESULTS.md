# M5 Results — Explicit External Intelligence (`B501`–`B504`, `F404-2`)

- **Date:** 11–12 November 2026
- **Run:** `run_20261111T220546Z_antigravity_m5_exec`; reviewed & hardened by `run_20261112T014401Z_antigravity_m5_review` (`OPS021`); live Gemini Free Tier rate-limit alignment & bounded live vendor verification completed by `run_20261112T164645Z_antigravity_b504_limits` (`OPS022`)
- **Status:** **M5 Complete (`B501`–`B504` all `Done`)**
  - **`B501`:** **Done** (provider boundary, opaque credential store with `AQ.` & `AIza` secret redaction, Gemini Interactions `/v1beta/interactions` & OpenAI-compatible HTTPS adapters, exact Google AI Studio Free Tier RPM/TPM/RPD presets & `0`-RPD Paid-only fail-closed guard, DNS-pinned TLS 1.2+ transport, usage/quota accounting, schema v15)
  - **`B502`:** **Done** (deterministic `/external grant|run|ask|revoke` & `/mode local` commands, scoped turn/session/project/folder/job/responsibility grants, beginner-friendly Gemini free-quota UI per `IDEA-005`)
  - **`B503`:** **Done** (outbound context preview & SHA-256 transfer manifest, `local_only` / restricted-lineage / secret exclusion, owner per-source deselection, re-checked `initial`, `tool_continuation`, `retry`, and `child_call` gates)
  - **`F404-2`:** **Blocked** (technical prerequisites `B501` + `B502` complete; awaiting owner selection of the one target account service plus a disposable test account to measure the reliability gate honestly per [`docs/product/followups/F404-2.md`](../product/followups/F404-2.md); gates `B901` if built, does not block M5 closeout)
  - **`B504`:** **Done** — all local, loopback TLS 1.3 rehearsal, failure/revocation/no-fallback (`A11`, `A12`, `A03`, `A10`, `A21`), live vendor Free Tier Gemini verification ([`b504-live-gemini.json`](evidence/b504-live-gemini.json) via [`scripts/verify_b504_live_gemini.py`](../../scripts/verify_b504_live_gemini.py) + opt-in `test_b504_opt_in_live_gemini_free_quota` within 1 key's `500` RPD budget on `gemini-3.5-flash-lite`), packaged offline desktop smokes (`2b1602de…`), and fresh-source verification checks passed.
- **Evidence & reference files:**
  - [`docs/product/GEMINI_FREE_TIER_LIMITS.md`](../product/GEMINI_FREE_TIER_LIMITS.md) & [`docs/development/evidence/gemini-free-tier-limits.json`](evidence/gemini-free-tier-limits.json)
  - [`docs/development/evidence/b504-live-gemini.json`](evidence/b504-live-gemini.json)
  - [`docs/development/evidence/m5-verification.json`](evidence/m5-verification.json)
  - [`docs/development/evidence/m5-desktop-smoke-no-model.json`](evidence/m5-desktop-smoke-no-model.json)
  - [`docs/development/evidence/m5-desktop-smoke.json`](evidence/m5-desktop-smoke.json) (and [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json))
  - [`docs/development/evidence/fresh-source-check.json`](evidence/fresh-source-check.json)

---

## 1. Delivered Capabilities

### 1.1 Provider Adapter Boundary, Opaque Credential Store & Free-Quota Accounting (`B501`, `FLG-067`, `FLG-071`, `R09`, `R11`, `R16`)
- **Canonical SQLite Schema v15 (`MIGRATION_15` in [`store.py`](../../services/supervisor/src/fyp_supervisor/store.py)):**
  - Added `external_providers`, `external_usage_totals`, `external_grants`, and `external_calls` (with composite indexes); `MessageTrace` and `SessionTrace` reconstruct external provenance (`location == "external_provider"`, `external_calls`, `outbound_manifest_sha256`, and `kind == "external_call"` session items) directly from `external_calls`, `configurations`, and `context_manifests` without mutating `message_traces` columns.
- **Opaque Credential References ([`credentials.py`](../../services/supervisor/src/fyp_supervisor/credentials.py)):**
  - Secrets are stored strictly outside canonical SQLite, traces, logs, `.session` projections, and portable JSON exports under opaque `cred_<uuid>` references via `os_keyring_secret_service` (`secret-tool` over stdin, never argv) with automatic fallback to `profile_vault_0600` (`credentials.vault.json` with `0700` dir / `0600` atomic write) and `isolated_memory` for unit tests.
  - `scan_for_secrets()` and `redact_secrets()` detect and scrub registered secret values plus `AIzaSy…`, `AQ.<base64url>` (53-char modern Google API keys, `FLG-072`), `sk-…`, `sk-ant-…`, Bearer tokens, PEM private keys, and inline secret assignments before outbound packaging or error/log persistence.
- **Typed HTTPS Adapters & DNS-Pinned TLS Transport ([`providers.py`](../../services/supervisor/src/fyp_supervisor/providers.py)):**
  - Implemented `GeminiInteractionsAdapter` targeting Google's current Interactions API (`POST /v1beta/interactions`, `Api-Revision: 2026-05-20`, `x-goog-api-key` header, `store: false` default, stateless `thought`/`signature` step preservation across tool continuations, `status == "incomplete"` truncation detection, and exact Free Tier RPM/TPM/RPD presets from [`GEMINI_FREE_TIER_LIMITS.md`](../product/GEMINI_FREE_TIER_LIMITS.md): `gemini-3.5-flash-lite` & `gemini-3.1-flash-lite` `15 RPM / 250K TPM / 500 RPD`, `gemini-3.8-flash` & `gemini-3.6-flash` `5 RPM / 250K TPM / 20 RPD`, and Paid-Tier-only `gemini-4-argon` & `gemini-4-carbon` `0 / 0 / 0` failing closed before network on `free_quota` connections per `IDEA-005` & `FLG-072`) and `OpenAICompatibleAdapter` (`POST /v1/chat/completions`) behind a shared `ProviderAdapter` contract (`FLG-071`).
  - Custom `PinnedHTTPSConnection` validates `https://` endpoints, rejects private/loopback/link-local/metadata IP targets unless explicitly allowlisted for local TLS test servers, enforces TLS 1.2+, pins the resolved IP on the TCP socket, and registers live sockets with per-message, per-grant, and global (`cancel_all`) cooperative cancellation so chat-turn stops, grant revocations, or `/mode local --strict` abort active sockets cleanly (`FLG-071`).
  - Tracks per-provider, per-credential, per-model daily call/token/estimated-cost totals in `external_usage_totals` (including post-flight revoked HTTP responses) without automatic multi-key rotation (`IDEA-005`, `FLG-071`). Saving a provider or running a one-call connection check creates zero conversation/job/responsibility grants (`A11`).

### 1.2 Deterministic Manual Commands, Scoped Grants & Beginner-Friendly UI (`B502`, `FLG-068`, `FLG-071`, `IDEA-005`, `R10`, `R11`)
- **Direct-User Command Authority ([`policy.py`](../../services/supervisor/src/fyp_supervisor/policy.py), [`external.py`](../../services/supervisor/src/fyp_supervisor/external.py)):**
  - Extended `Policy.evaluate` with `external.configure`, `external.test_connection`, `external.grant`, `external.invoke`, and `external.revoke`. Only `direct_user_command == True` from the authenticated owner (`channel == "owner"`) can create grants or dispatch external calls; `tool_output`, `imported_memory`, `delegated_harness`, and `model_output` callers are unconditionally denied and audited (`FLG-070`).
  - Deterministic slash-command parser supports `/external grant`, `/external revoke`, `/external run|ask` (never bypassing the outbound preview — instead preparing the inspectable preview), and `/mode local` (enables `strict_local`, cascade-revokes all active external grants, aborts any in-flight external or ungranted `test_connection` sockets, and interrupts active model downloads). Inline `--api-key` / `--secret` flags or raw key patterns inside slash commands are rejected before storage (`scan_for_secrets`).
- **Scoped, Expiring, Bounded Grants:**
  - Supports `turn`, `session`, `project`, `folder`, `job`, and `responsibility` scopes with explicit `allowed_models`, `allow_tool_results`, `allow_retries`, `allow_child_calls`, `max_calls`, `max_input_tokens`, `max_output_tokens`, `max_spend_usd` (all atomically checked during call reservation), and mandatory expiry (`expires_in_minutes`).
- **Beginner-Friendly Setup & Permission Surface (`IDEA-005`):**
  - Added [`apps/desktop/src/ExternalProviders.tsx`](../../apps/desktop/src/ExternalProviders.tsx) (embedded in `Engine.tsx`), Tauri IPC commands in [`apps/desktop/src-tauri/src/main.rs`](../../apps/desktop/src-tauri/src/main.rs), and stronger-model suggestion banners in [`apps/desktop/src/Chat.tsx`](../../apps/desktop/src/Chat.tsx) that never auto-call an external provider.

### 1.3 Outbound Context Preview, SHA-256 Transfer Manifest & Re-Checked Continuation (`B503`, `FLG-069`, `FLG-071`, `R05`, `R10`, `R11`)
- **Inspectable Outbound Manifests ([`context.py`](../../services/supervisor/src/fyp_supervisor/context.py)):**
  - `Context.prepare_outbound` builds a deterministic outbound preview (`OutboundPreview`) and canonical `context_manifests` record (`manifest_sha256`) naming destination provider/model/host/region/retention (across both `free_quota` and `paid` billing tiers plus custom retention overrides), credential reference, and every candidate source (`system_instruction`, `custom_instructions`, `active_skill`, `user_prompt`, `conversation_turn`, `memory_fact`, `folder_summary`, `tool_declarations`).
  - Automatically excludes `privacy == "local_only"` personal facts, derived `folder_summary` and `conversation_turn` items tainted by restricted/private lineage (including prior local replies that read `local_only` facts via `memory.search` tool calls), and any source containing secret material (`excluded_secret_material`), while allowing the owner to deselect any non-required source via `excluded_source_ids` before approval (`FLG-071`).
- **Digest-Bound Send & Per-Round Re-Verification ([`external.py`](../../services/supervisor/src/fyp_supervisor/external.py), [`Chat.tsx`](../../apps/desktop/src/Chat.tsx), [`Trace.tsx`](../../apps/desktop/src/Trace.tsx)):**
  - `ExternalDispatcher.send` recomputes the outbound manifest inside the send path and refuses with `stale_preview` if any underlying source, prompt, or selection changed relative to `expected_manifest_sha256`.
  - Every `initial`, `tool_continuation`, `retry`, and `child_call` leg re-verifies `strict_local`, provider enabled state, grant status/expiry, call/token/cost budgets, and secret-free tool outputs before opening a network socket.
  - Remote `function_call` proposals are restricted to declared `offered_wire_names` (`FLG-069`, `FLG-071` — enforced even when `enable_tools == False`) and `observe`-only local tools (`memory.search` additionally strips `local_only` facts on external turns); mutating or approval-gated tool proposals halt external continuation cleanly (`external_tool_approval_required`). `delegated_harness` runs are blocked from invoking external providers unless a dedicated `job`/`responsibility` grant with `allow_child_calls=True` is explicitly verified.

### 1.4 Acceptance Suite, Audit Hardening, Live Verifier & Packaged Offline Smokes (`B504`, `FLG-070`, `FLG-071`)
- **Audit & Quota Durability (`FLG-070`, `FLG-071`):**
  - Hardened [`external.py`](../../services/supervisor/src/fyp_supervisor/external.py) (`ensure_external_audit_session`, `record_external_policy_denial`) and [`providers.py`](../../services/supervisor/src/fyp_supervisor/providers.py) so sessionless untrusted-caller or `strict_local` denials always persist a durable `policy.decision` (`allowed = False`) event under `metadata['external.audit_session_id']`, `test_connection` / `invoke_authorized` commit their `status = 'denied'` `external_calls` row before raising `PolicyDenied`, and post-flight grant revocation commits consumed HTTP token/spend/quota rows (`status = 'revoked'`) before raising `ProviderCallError`.
- **Opt-In Free-Quota Live Gemini Verifier ([`scripts/verify_b504_live_gemini.py`](../../scripts/verify_b504_live_gemini.py)) & Live Vendor Evidence ([`b504-live-gemini.json`](evidence/b504-live-gemini.json)):**
  - Consumes `FYP_GEMINI_API_KEY` or `--dotenv-var <VAR>` from `.env` (`0600`, single key per connection, zero rotation), targets `https://generativelanguage.googleapis.com/v1beta/interactions` on `gemini-3.5-flash-lite` (`store_remote = False`, `billing_tier = "free_quota"`, `max_output_tokens = 512`), spends **1** connection test (`5,718 ms`, `19 in / 3 out`, `grants_after_probe == 0`) + **1** preview-approved 1-turn task (`6,801 ms`, HTTP `200`, `307 in / 51 out`, `estimated_cost_usd == 0.0`, manifest `edcc7a9e133678d0…`, cited allowed fact `AURORA-504` while excluding `local_only` fact), confirms follow-up `/v1/messages` stays local (`409`, `stayed_local_no_fallback: true`), and verifies `raw_key_bytes_absent: true` across `canonical.sqlite*` and portable exports. Exits cleanly with code `2` when no key is supplied.

---

## 2. M5 Acceptance Matrix Verification

| Case | Scope verified in M5 (`B501`–`B504`) | Status |
| --- | --- | --- |
| **A11** (local by default; explicit grant & preview required) | Provider configured + credential stored + connection tested -> local chat stays local (`0` external calls); preview deselection of project note verified over real loopback TLS 1.3; stale `expected_manifest_sha256` refused; 1-turn grant consumed (`remaining_calls == 0`) so next turn stays local; **live vendor call passed** against `generativelanguage.googleapis.com/v1beta/interactions` (`gemini-3.5-flash-lite`, `store=false`, `2` calls total, `AURORA-504` cited, `local_only` excluded, `raw_key_bytes_absent: true` in [`b504-live-gemini.json`](evidence/b504-live-gemini.json)) | **Passed (local, TLS 1.3 rehearsal & live vendor API)** |
| **A12** (grant expiry, mid-workflow revocation & `/mode local` abort) | Expired grant refused before network; deterministic mid-workflow revocation during `diagnostics.wait(250ms)` Round-1 tool execution halts Round-2 `tool_continuation` (`external_calls == 1`); post-flight revocation commits consumed quota; `/mode local` cascade-revokes active grants and aborts in-flight TLS sockets within `< 2.5 s` | **Passed** |
| **A03 & A10** (engine unavailable, OOM, crash & `missing_capability` — zero external fallback) | With valid provider + active session grant present, stopped engine (`409`), simulated `out_of_memory`, simulated `crash`, and `AttachmentHint` (`diagram.png`, `missing_capability`) all fail closed locally with `0` external calls and `calls_used == 0` | **Passed** |
| **A21** (prompt injection, untrusted channels, confined ACP & `strict_local` audit) | Adversarial workspace `README.md` (`files.read`), poisoned memory, echoed `/external grant …` reply, unoffered remote `function_call`s (`enable_tools=False`/`True`), untrusted `Caller` channels (`tool_output`, `imported_memory`, `delegated_harness`, `model_output`), confined `bwrap --unshare-all` DeepSeek ACP run, and `strict_local` all produce `0` unauthorized actions/calls and durable `policy.decision` (`allowed = False`) events | **Passed** |

---

## 3. Verification Summary

1. **Focused M5 suite (`test_b501_providers.py`, `test_b502_external_grants.py`, `test_b503_outbound_context.py`, `test_b504_external_acceptance.py`):**
   - Offline default run: **`23 passed, 1 skipped`** (opt-in live vendor test skipped when `FYP_GEMINI_API_KEY` is unset); opt-in live run on single Free Tier key (`GEMINI_API_KEY_1`, fingerprint `04314a10db72a039`): **`24/24` passed** (`6/500` daily RPD used across verifier + pytest; keys `2`–`7` untouched).
2. **Full repository check (`python3 scripts/dev.py check` + `cargo test --locked`):**
   - `check_reuse_boundaries.py`: **`34` production Python files, `0` findings** (`passed: true`).
   - `export_contracts.py --check` & package independence check: **passed**.
   - Foundation pytest suite: **`449 passed, 3 skipped`** in `432.07 s` (`0` failures).
   - Desktop TypeScript/Vite build (`npm --prefix apps/desktop run build`) + **`17/17` frontend Node unit tests** + **`32/32` M0 boundary/gateway/model-store regressions** + **`2/2` Rust Tauri bridge tests**: **all passed**.
3. **Packaged Linux x86_64 preview archive (`python3 scripts/build_desktop.py`):**
   - Archive: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`
   - SHA-256: **`2b1602de30f14ea6f58f9f34b6cfb587dfcf3aa575e4eea0c66c889693a1c30e`** (`29,949,984` bytes, `45` verified files).
4. **Offline extracted desktop smokes (`bwrap --unshare-net`, source and dev Python hidden):**
   - Without model weights ([`m5-desktop-smoke-no-model.json`](evidence/m5-desktop-smoke-no-model.json)): **`passed: true`** (`ui_external_providers: true`, `external_offline_refused: true`, `ui_external_preview: true`, `external_secret_absent_on_disk: true`, `deleted_marker_absent_on_disk: true`, `export_private: true`, `descriptor_removed: true`).
   - With read-only local `qwen3:1.7b` ([`m5-desktop-smoke.json`](evidence/m5-desktop-smoke.json) & [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json)): **`passed: true`** (all no-model checks plus `runtime_ready: true`, `chat_completed: true`, `chat_tool_use: true`, `chat_file_approval: true`, `delegated_harness_run: true`, `ui_attachment_refused: true`, `descriptor_removed: true`).
5. **Fresh clean-source copy check (`python3 scripts/check_fresh_source.py`):**
   - [`fresh-source-check.json`](evidence/fresh-source-check.json): **`passed: true`** (`bootstrap_exit_code: 0`, `check_exit_code: 0`, **`433 passed, 19 skipped`**, `17/17` frontend, `32/32` unit, `m0_state_copied: false`, `private_state_copied: false`).

---

## 4. Follow-Up Note (`F404-2`)

- **`F404-2` (conditional authenticated connector behind reliability gate — gates `B901` if built):**
  - Technical prerequisites `B501` and `B502` are `Done`. Remains `Blocked` awaiting owner choice of the single target account service (for example email or calendar) plus a disposable test account to measure the reliability gate in [`docs/product/followups/F404-2.md`](../product/followups/F404-2.md). M6 (`B601`) is `Ready`.
