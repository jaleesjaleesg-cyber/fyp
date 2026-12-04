# Milestone 9 (`B901` & `B902`) Results — Additional Provider & Extension Compatibility, Coherent Product Surfaces, Encrypted Portability & Troubleshooting

- **Date:** 14–15 November 2026
- **Run:** `run_20261114T202439Z_antigravity_m8rev_az_m9` (`OPS028`, also recovering & closing `OPS026` / `FLG-090`–`FLG-091`)
- **Status:** **`B901` (`Done`) and `B902` (`Done`) Complete (`43/49` Core B-Tasks `Done`); `B903` Transitioned to `Ready`; Live Cloud-VM Verification (`B801`–`B803`) & Test-Account Follow-Ups (`F404-1`, `F404-2`) Remain Honestly `Blocked` Before `B904`/`B905`**
- **Evidence & reference files:**
  - [`docs/development/evidence/m9-b901-b902-verification.json`](evidence/m9-b901-b902-verification.json)
  - [`docs/development/evidence/b902-ui-accessibility-review.json`](evidence/b902-ui-accessibility-review.json)
  - [`docs/development/evidence/m9-b902-desktop-smoke-no-model.json`](evidence/m9-b902-desktop-smoke-no-model.json)
  - [`docs/development/evidence/m9-b902-desktop-smoke.json`](evidence/m9-b902-desktop-smoke.json) (and [`m1-desktop-smoke.json`](evidence/m1-desktop-smoke.json))
  - [`docs/development/evidence/fresh-source-check.json`](evidence/fresh-source-check.json)

---

## 1. Delivered Capabilities

### 1.1 `B901` — Second Vendor External-Model Provider (`AnthropicMessagesAdapter`) & Extension Compatibility (`R08`, `R10`, `R14`, `A09`, `A11`–`A12`, `IDEA-005`)
- **Canonical SQLite Schema v19 (`MIGRATION_19` in [`store.py`](../../services/supervisor/src/fyp_supervisor/store.py)):**
  - Rebuilt `external_providers` (`REBUILDS = {8, 10, 17, 19}`) with automatic `0600` pre-v19 SQLite backup (`_backup_before_migration`) to expand `provider_kind CHECK` to `('gemini', 'anthropic', 'openai_compatible')`, preserving all existing providers, credentials, usage ledgers, grants, and calls.
- **`AnthropicMessagesAdapter` & Parallel `OpenAICompatibleAdapter` Tool Coalescing ([`providers.py`](../../services/supervisor/src/fyp_supervisor/providers.py), `FLG-092`):**
  - Implemented `AnthropicMessagesAdapter` speaking Anthropic Messages v1 (`POST /v1/messages`, `anthropic-version: 2023-06-01`, `x-api-key`) over DNS-pinned TLS 1.2+ with cooperative socket cancellation, system prompt mapping, stateless `thinking` + `signature` block preservation, `tool_use` / `tool_result` multi-round continuation, `cache_creation_input_tokens` + `cache_read_input_tokens` accounting, `max_tokens` truncation classification, and `sk-ant-*` secret scanning/redaction.
  - Hardened `OpenAICompatibleAdapter` so consecutive `function_call` steps in a single assistant turn coalesce into one `assistant` `tool_calls` array followed by matching `role: "tool"` messages (`FLG-092`).
  - Proved provider-independent grants, SHA-256 outbound transfer manifests (`local_only` and secret-source exclusion), per-round `tool_continuation` re-checks, mid-flight grant revocation, `/mode local` socket abort, daily USD spend-cap enforcement, external trace provenance, and zero raw secret persistence across `gemini`, `anthropic`, and `openai_compatible` in [`test_b901_providers_and_extensions.py`](../../tests/foundation/test_b901_providers_and_extensions.py) (`4/4` passed).
- **Beginner-Friendly Multi-Provider UI ([`ExternalProviders.tsx`](../../apps/desktop/src/ExternalProviders.tsx), `IDEA-005`):**
  - Added guided Anthropic Claude setup (`claude-sonnet-4-5`, `claude-haiku-4-5`, console instructions, zero-retention paid-API note, keyring/vault storage, 1-call connection test, and daily call/spend caps) alongside Google Gemini Free Tier and OpenAI-compatible endpoints; verified in packaged desktop smokes (`ui_anthropic_provider: true`).
- **Confined Extension & Delegated-Harness Compatibility (`B405` / `B901`, `A09`):**
  - Verified custom skill creation, tightening-only `tool_settings`, out-of-grant tool denial (`files.write` refused inside `observe`-only ACP skill), mid-flight cancellation, and in-flight revision pinning + rollback (`A09`: active run retains `v1` configuration hash while subsequent runs use rolled-back revision) inside `bwrap --unshare-all` with the source-adapted DeepSeek ACP worker (`vendor/deepseek-acp/acp_worker.mjs`).

### 1.2 `B902` — Encrypted Portability, First-Run Learning Disclosure, Coherent Status Strip, Safe Markdown, Accessibility & In-App Troubleshooting (`R01`, `R15`, `R16`, `FLG-006`, `FLG-011`, `FLG-036`, `FLG-038`, `FLG-092`, `IDEA-005`, `IDEA-006`)
- **Passphrase-Encrypted Portable Exports & Restores (`FLG-038`, [`portability.py`](../../services/supervisor/src/fyp_supervisor/portability.py), [`api.py`](../../services/supervisor/src/fyp_supervisor/api.py), [`Data.tsx`](../../apps/desktop/src/Data.tsx)):**
  - Added optional passphrase encryption (`personal-assistant-export-*.enc.json`, `0600` owner-only permissions) using `hashlib.scrypt` (`n=16384, r=8, p=1, dklen=32`) + OpenSSL `libcrypto.so.3` `EVP_aes_256_gcm` AEAD (12-byte random nonce, 16-byte authentication tag, canonical envelope header bound as AAD) with zero external Python wheel dependencies.
  - Preserved the exact `B306` inspect-then-import workflow (`POST /v1/data/inspect` -> `POST /v1/data/import` with `expected_sha256` on the outer `.enc.json` file), authority quarantine (zero exported commands/grants, quarantined extraction items, `'draft'` responsibilities), fail-closed `409` rejection on missing/wrong passphrase or ciphertext/AAD tamper, exclusion of `passphrase` from SQLite `commands` hashing, and separation of background `data_overview` polling errors from user-action alerts in `Data.tsx` (`FLG-092`).
  - Verified in packaged offline smokes: `ui_encrypted_export: true`, `export_passphrase_absent_on_disk: true`, `encrypted_export_redacts_plaintext: true`, and `export_private: true`.
- **First-Run Guided Setup Local-Learning Disclosure (`FLG-036`, [`Onboarding.tsx`](../../apps/desktop/src/Onboarding.tsx)):**
  - Added prominent `data-onboarding-learning-disclosure` card explaining the owner's default-on local learning policy (reads only new direct user messages on the local model, never sends to external AI services, holds suggestions in Memory until approved), an inline `personal_fact_extraction` toggle (`data-onboarding-learning-toggle`) backed by fresh component-owned `settings` synchronization (`FLG-092`), and a 1-click **Review or change anytime in Memory** shortcut (`data-onboarding-open-memory`). Verified in both packaged smokes (`ui_onboarding_disclosure: true`).
- **Safe Markdown Link-Scheme Redaction (`FLG-011`, [`markdown.ts`](../../apps/desktop/src/markdown.ts), [`MarkdownView.tsx`](../../apps/desktop/src/MarkdownView.tsx)):**
  - Added `safeLinkDisplay()` to redact executable and local-file URI schemes (`javascript:`, `vbscript:`, `data:`, `file:`, including control-character/whitespace obfuscation) so assistant Markdown never renders copy-pasteable `javascript:` or `file:` targets while keeping raw HTML literal (`no_dangerously_set_inner_html: true`) and never rendering clickable external `<a>` anchors in chat replies.
- **Global Status Strip & In-App Troubleshooting Playbooks (`IDEA-005`, `IDEA-006`, [`troubleshooting_helpers.ts`](../../apps/desktop/src/troubleshooting_helpers.ts), [`Troubleshooting.tsx`](../../apps/desktop/src/Troubleshooting.tsx), [`main.tsx`](../../apps/desktop/src/main.tsx)):**
  - Added persistent `<div data-global-status-strip role="region" aria-label="System status">` in `<main><header>` surfacing privacy mode (`Local & approved sources` vs `Strict local`), local engine readiness, background-service state, live attention badges (waiting memory suggestions, pending tool approvals, uncertain tool effects, folder reconciliations, active external grants, and remote worker conflicts/impostors/handoffs), and a 1-click `Help` button (`ui_global_status_strip: true`).
  - Added the `Troubleshooting` workspace screen (`view === 'help'`) running 5 live readiness checks (`local_engine`, `privacy_mode`, `linux_sandbox`, `external_providers`, `cloud_workers`) with direct recovery navigation plus 5 plain-language step-by-step recovery playbooks (`local-engine`, `privacy-mode`, `linux-sandbox`, `external-providers`, `cloud-workers`; `ui_troubleshooting: true`).
- **Keyboard, Landmark, Narrow-Viewport & WCAG 2.1 AA Contrast Review (`FLG-006`, [`style.css`](../../apps/desktop/src/style.css), [`b902-ui-accessibility-review.json`](evidence/b902-ui-accessibility-review.json)):**
  - Added `<a className="skip-link" href="#main">Skip to main content</a>`, `aria-current="page"` across all 11 workspace navigation buttons, Escape-key dismissal on confirmation dialogs, and narrow-viewport (`<= 600px`) horizontal-wrapping `<nav>` (fixing `.sidebar nav { display: none }` which previously hid workspace navigation on narrow windows; `FLG-092`).
  - Audited and darkened muted/kicker/badge/button foreground tokens so all 18 evaluated foreground/background pairs exceed WCAG 2.1 AA `4.5:1` (minimum measured ratio **`5.48:1`** on `pill_succeeded`, `6.35:1`–`13.63:1` across body, muted, sidebar, kicker, alert, and button tokens; recorded in [`b902-ui-accessibility-review.json`](evidence/b902-ui-accessibility-review.json)).

---

## 2. Verification Summary

1. **Full Repository Check (`python3 scripts/dev.py check` + Rust Tauri bridge tests):**
   - `check_reuse_boundaries.py`: **`37` production Python files, `0` findings** (`passed: true`).
   - `export_contracts.py --check` & TypeScript generated contract parity: **passed**.
   - Foundation pytest suite (`tests/foundation`): **`520 passed, 5 skipped` (`0` failures)** — including `test_b901_providers_and_extensions.py` (`4/4`), `test_b902_surfaces_onboarding_troubleshooting.py` (`2/2`), and `test_b803_diagnostics_targets_movement.py` (`4/4` with `FLG-091` post-M8 adversarial fixes).
   - Desktop TypeScript + Vite production build (`tsc --noEmit && vite build`): **passed (`0` errors)**.
   - Frontend Node 24 unit tests (`tests/frontend/*.test.ts`): **`30/30` passed** (`0` failures).
   - M0 legacy unit regressions (`unittest discover -s tests`): **`32/32` passed** (`0` failures).
   - Rust Tauri bridge unit tests (`cargo test` with `.local/packaging/sdk`): **`5/5` passed** (`0` failures).
2. **Packaged Linux x86_64 Preview & Offline Bubblewrap Smokes (`bwrap --unshare-net`):**
   - Archive: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz` — SHA-256 `467c426ae223cca57f16b4cce2707d2b14bdd063ebf63590956293c8539e1cdb` (`32,811,727` bytes, `48` verified files; native `fyp-inference` SHA-256 `6d7899c8b187562cf6fb0e49866cd8eec490d766577b1ccde022201fc5d21d7d`).
   - `--no-runtime` smoke ([`m9-b902-desktop-smoke-no-model.json`](evidence/m9-b902-desktop-smoke-no-model.json)): **`passed: true`** (`ui_global_status_strip: true`, `ui_onboarding_disclosure: true`, `ui_encrypted_export: true`, `ui_anthropic_provider: true`, `ui_troubleshooting: true`, `export_passphrase_absent_on_disk: true`, `encrypted_export_redacts_plaintext: true`, `export_private: true`).
   - Full `qwen3:1.7b` model-supplied offline smoke ([`m9-b902-desktop-smoke.json`](evidence/m9-b902-desktop-smoke.json)): **`passed: true`** (`runtime_probe_seconds: 3.05`, `tool_probe_seconds: 3.862`, `chat_reply_seconds: 6.514`, `agent_local_run: true`, `delegated_harness_run: true`, `memory_extraction: true`, `ui_global_status_strip: true`, `ui_onboarding_disclosure: true`, `ui_encrypted_export: true`, `ui_anthropic_provider: true`, `ui_troubleshooting: true`, `export_passphrase_absent_on_disk: true`, `encrypted_export_redacts_plaintext: true`, `deleted_marker_absent_on_disk: true`, `external_secret_absent_on_disk: true`, `worker_secret_absent_on_disk: true`, `descriptor_removed: true`).
3. **Clean Fresh-Source Verification ([`fresh-source-check.json`](evidence/fresh-source-check.json)):**
   - Clean copy without `.local` / M0 state bootstrapped and passed `scripts/dev.py check` (`passed: true`, `m0_state_copied: false`, `private_state_copied: false`; `503 passed, 22 skipped` foundation pytest + `30/30` Node 24 frontend tests + `32/32` M0 unittest).

---

## 3. Remaining Milestone 9 Gates & Honest Boundaries

- **`B903` (`Ready` next):** Reproducible installer/service packaging, native dependency & model/attribution manifests, bubblewrap/userns host handling (`FLG-048`), ABI baseline qualification (`FLG-020`), Firefox BiDi version qualification, and staged atomic backend publication without overwriting an active worker binary (`FLG-028`).
- **Live external/cloud target & test-account gates (`Blocked`, gating `B904`/`B905`):**
  - **`B801`–`B803`:** Ready for single-command live verification (`scripts/verify_b801_live_gcp.py`, `scripts/verify_b802_live_azure.py`) as soon as existing SSH-reachable GCE (`FYP_LIVE_GCP_ENV`) and Azure (`FYP_LIVE_AZURE_ENV`) Linux VMs are supplied (live Azure ARM check on 15 November 2026 confirmed `0` `Microsoft.Compute/virtualMachines` in the enabled subscription — serverless Container Apps/Registry/Storage/Communication resources only — and no paid VM was provisioned unasked under `preserve_existing_vm`).
  - **`F404-1`:** Pending owner disposable `https://` test-account sign-in (`Tools → Browser → Open to sign in`) + `FLG-066` `browser_account_label` trace/approval-card wiring before `B904`.
  - **`F404-2`:** Pending owner selection of target account service + disposable test account (conditional on reliability gate).
  - **Live Anthropic API call:** `AnthropicMessagesAdapter` is verified against deterministic local TLS/HTTP wire fixtures and full grant/manifest/revocation gates (`test_b901_providers_and_extensions.py`); no paid Anthropic API key was supplied or charged (live vendor Free Tier calls were executed on Google Gemini in `B504` and `B605`).
