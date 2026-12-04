# M2 managed local assistant results

Verified: 9 November 2026, Asia/Karachi. Backlog: B201–B205 and follow-ups F201-1, F201-2, F201-3, F203-1 (F203-2 dropped by owner decision so onboarding stays strictly offline). Closed by `run_20261109T014731Z_antigravity_m2_closeout`; reviewed and hardened by `run_20261109T031603Z_antigravity_m2_review`.

Milestone 2 delivers a complete, local-first desktop assistant slice powered by our own source-built native C++ inference worker (`fyp-inference` built from pinned `llama.cpp` revision `7d7f0287530bc8981690f361d8c1627dbae1c99a` with source provenance and license notices). The assistant inspects hardware and accelerators, guides first-run setup offline without technical jargon or external URLs, discovers and pins official model variants/quantizations independently of the compute backend, resumes interrupted downloads with SHA-256 and GGUF verification, imports offline GGUF and `.fypmodel` bundles, streams and cancels local conversations, recovers from worker crashes and out-of-memory errors without any external fallback, and runs as a packaged native Linux desktop bundle inside an isolated offline namespace.

## Implemented behavior across M2 tasks and follow-ups

| Task | Result | Evidence |
| --- | --- | --- |
| **B201** | Product-owned runtime lifecycle, hardware inspection, readiness probe separated from process liveness, and safe handling of existing processes. | [B201 results](B201_RESULTS.md) |
| **F201-1 / F201-3** | Replaced required stock Ollama dependency with our source-built native `fyp-inference` C++ worker and per-file SHA-256 `backend-manifest.json` verification before launch. | [Source reuse audit](SOURCE_REUSE_AUDIT.md), [B202 & CUDA results](B202_CUDA_RESULTS.md) |
| **F201-2** | Optional native CUDA build (`GGML_CUDA=ON`), accelerator/VRAM inspection, user-selectable `auto`/`gpu`/`cpu` modes with truthful fallback or refusal, configurable hybrid GPU layer offloading (`gpu_layers`, `context_tokens`, `batch_tokens`, `flash_attention`), and real Colab NVIDIA RTX PRO 6000 Blackwell (`sm_120`, 95 GiB VRAM) qualification running `qwen3-coder-next:q4_K_M` (48.49 GiB) with measured memory, streaming, cancellation, and bounded tool-call proposals. | [B202 & CUDA results](B202_CUDA_RESULTS.md), [native-cuda-recheck.json](evidence/native-cuda-recheck.json) |
| **B202** | Backend-independent model library: official OCI variant/quantization discovery, preview without downloading weights, immutable digest pinning, resumable HTTP Range downloads with SHA-256 + GGUF verification, bare `.gguf` and `.fypmodel` archive imports, watched incoming folder, explicit unload/delete, source monitoring, and strict-local gating. | [B202 & CUDA results](B202_CUDA_RESULTS.md) |
| **B203** | Real multi-turn local conversations streamed over replayable events, per-turn model/location badges, thinking trace disclosure, retry/regenerate, and durable cancellation. | [B203 results](B203_RESULTS.md) |
| **B204** | End-to-end inference cancellation, structured failure classification (`out_of_memory`, `crash`) with actionable `recovery_guidance` and memory estimates (`FLG-025`), bounded automatic worker crash recovery (up to 2 restarts with exponential backoff before `failed` state, `FLG-004`), configurable idle model unload (`idle_unload_minutes`), offline UI asset audit, and strict no-external-fallback verification. | [b204-verification.json](evidence/b204-verification.json) |
| **F203-1** | Fully offline guided onboarding card (`Onboarding.tsx`): optional assistant naming (`IDEA-001`), plain-language device summary (`FLG-016`), recommended model card with truthful fit/status badges and expandable alternatives, one-action resumable/cancellable "Set up" flow with step-by-step progress explanations, and connected Playwright + Chrome visual and keyboard inspection at `1100x900` and `760x900`. | [f203-1-onboarding-review.json](evidence/f203-1-onboarding-review.json), [1100px capture](evidence/f203-1-onboarding-1100.png), [760px capture](evidence/f203-1-onboarding-760.png), [Engine capture](evidence/f203-1-engine-1100.png) |
| **B205** | Packaged Linux x86_64 desktop preview bundle (`.local/product/personal-assistant-preview-linux-x86_64.tar.gz`) with 42 hash-verified manifest entries, clean PyInstaller build (`websockets-sansio`, `FLG-010` resolved), repeatable offline desktop smoke runs with and without pre-supplied model weights, fresh-source bootstrap/check verification, and A01–A03 acceptance suite. | [b205-acceptance.json](evidence/b205-acceptance.json), [run 1](evidence/b205-desktop-smoke-run1.json), [run 2](evidence/b205-desktop-smoke-run2.json), [no-runtime](evidence/b205-desktop-smoke-no-runtime.json) |

## Resilience, memory guidance, and strict-local guarantees (B204)

- **Distinct OOM vs. crash states:** `fyp-inference` and `NativeRuntime` classify context exhaustion, GGML/CUDA allocation failure, and process crashes into `RuntimeFailureKind` (`out_of_memory`, `crash`) and attach plain-language `recovery_guidance` with estimated model weights + KV-cache footprint (`FLG-025`).
- **Bounded automatic crash recovery (`FLG-004`):** If the native worker process exits unexpectedly during generation or idle state, `NativeRuntime` records the failure cleanly and performs up to `max_restarts = 2` bounded automatic restarts with exponential backoff (`0.4s`, `0.8s` default) so the next local prompt succeeds without manual intervention. Repeated crashes beyond the bound transition the runtime to `failed` with explicit recovery guidance rather than looping infinitely.
- **Configurable idle model unload (`FLG-004`):** `ComputeSettings.idle_unload_minutes` (`0` = keep loaded, or `1..1440` minutes) automatically unloads the resident model after inactivity (`idle_unloaded: true` in `RuntimeStatus`) to reclaim RAM/VRAM while keeping the selected model configured for transparent reload on the next message.
- **No external fallback:** Even when `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, and `OLLAMA_HOST` exist in the process environment, neither OOM nor native worker crashes trigger any outbound socket connection. All bundled frontend assets (`apps/desktop/dist`) are verified free of external stylesheet, font, script, or API URLs.

## Local guided onboarding and visual/keyboard review (F203-1)

- **Plain-language first run:** New profiles (or users clicking **Guided setup** in the header) see an offline setup card that explains what the assistant will do, lets them optionally name their assistant (`assistant_name` persisted in canonical settings and displayed in the sidebar/chat header), summarizes CPU/RAM/GPU in everyday language alongside an expandable technical view (`FLG-016`), and recommends the best-fitting model profile with a clear reason (`whyChosen`) and a toggle to browse other options.
- **Connected browser visual and keyboard inspection:** Exercised against a live `fyp_supervisor` instance in headless Google Chrome via Playwright at desktop (`1100x900`) and narrow (`760x900`) viewports. Verified zero horizontal overflow (`scrollWidth <= clientWidth`), keyboard `Tab` focus visibility, assistant naming persistence, alternative model picker disclosure, and one-click setup completion.

## Packaged desktop verification and A01–A03 acceptance (B205)

1. **Full repository check (`python3.11 scripts/dev.py check`)**:
   - `check_reuse_boundaries.py`: passed (`15` production Python files, `0` findings).
   - `export_contracts.py --check` and JSON Schema → TypeScript projection check: zero drift.
   - `pytest tests/foundation`: **182 passed, 0 failed, 0 warnings**.
   - `npm run build` (`tsc --noEmit && vite build`) and `node --test tests/frontend/chat_request.test.ts`: **3 passed**.
   - `unittest discover -s tests -v`: **32 passed**.
2. **Fresh-source check (`python3.11 scripts/check_fresh_source.py`)**:
   - Exported tracked source to an isolated directory without `.local/m0` or `.local/dev`, bootstrapped from scratch, and passed all checks (`bootstrap_exit_code: 0`, `check_exit_code: 0`).
3. **Packaged Linux x86_64 desktop bundle (`.local/product/personal-assistant-preview-linux-x86_64.tar.gz`)**:
   - Size: **29,284,747 bytes** (~27.9 MiB), SHA-256: `39b998851c2ba7630dacfd96aa4c25ad0c7fb7cdd875230b4bc9474b5f151399`, 42 manifest-verified files.
   - Passed two consecutive full offline `bwrap --unshare-net` smoke runs with read-only model weights supplied ([run 1](evidence/b205-desktop-smoke-run1.json): probe `2.868s`, streamed reply `1.654s`; [run 2](evidence/b205-desktop-smoke-run2.json): probe `4.68s`, streamed reply `2.175s`) plus a `--no-runtime` offline smoke run ([no-runtime](evidence/b205-desktop-smoke-no-runtime.json)), verifying `native_backend`, `hardware_reported`, `onboarding_settings_persisted`, `runtime_ready`, `chat_completed`, `chat_cancelled`, `chat_persisted`, `runtime_stopped`, and `descriptor_removed`.

## Remaining limitations and next milestone (M3)

- Local laptop hardware (`i5-6300U`, 2C/4T, 11.5 GiB RAM, Intel HD 520 iGPU) runs CPU inference (`qwen3:1.7b` and `qwen3.5:0.8b` qualified locally); native CUDA (`sm_120`) and hybrid CPU+GPU layer offloading were qualified on the authorized Colab NVIDIA RTX PRO 6000 Blackwell (`qwen3-coder-next:q4_K_M`).
- Bounded tool-call proposals are parsed and validated by the native worker, while general file/shell/browser tool execution, persistent folder/personal memory (`.session` outbox projections and FTS recall), external provider grants, and remote workers belong to M3–M8.
- **Next milestone: M3 (`B301`–`B306`)** — Personal and folder memory: workspace root registration, `.session` file projection from committed SQLite state, local full-text retrieval with provenance, personal fact extraction/correction/forgetting, and crash/restore verification.
