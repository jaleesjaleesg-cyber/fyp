# Personal AI Assistant Development Plan

**Updated:** 15 November 2026, Asia/Karachi. **Status:** M0 component selection, M1 product foundation, M2 managed local assistant, M3 personal and folder memory (`B301`–`B306`), M4 tools and inspectable execution (`B401`–`B406`), M5 explicit external intelligence (`B501`–`B504`, [M5 results](../development/M5_RESULTS.md) & [Gemini Free Tier limits](GEMINI_FREE_TIER_LIMITS.md)), M6 persistent local agents (`B601`–`B605`, [M6 results](../development/M6_RESULTS.md)), M7 remote execution on a VPS (`B701`–`B705`, [M7 results](../development/M7_RESULTS.md)), and Milestone 9 `B901`–`B902` ([B901 & B902 results](../development/B901_B902_RESULTS.md)) completed (`Done`, `43/49` core B-tasks `Done`, `B903` `Ready` next); M8 Google Cloud and Azure profiles (`B801`–`B803`, [M8 results](../development/M8_RESULTS.md) & [cloud worker profiles](CLOUD_WORKER_PROFILES.md)) engineering, post-M8 adversarial review & hardening (`FLG-090`/`FLG-091` resolved, `OPS026` `Done`), deterministic suites, cross-profile diagnostics, manual fenced movement, documentation, and packaged desktop verification completed while `B801`–`B803` remain `Blocked` awaiting existing SSH-reachable GCE (`FYP_LIVE_GCP_ENV`) and Azure (`FYP_LIVE_AZURE_ENV`, `IDEA-006`; live Azure ARM verified `0` existing VMs / serverless Container Apps only under `OPS028`) Linux VM targets (with live M8 cloud-VM verification and [`F404-1`](../development/F404-1_RESULTS.md) gating `B904`/`B905`, and [`F404-2`](followups/F404-2.md) preserved `Blocked` per `OPS024`). See [M1 results](../development/M1_RESULTS.md), [M2 results](../development/M2_RESULTS.md), [B306 results](../development/B306_RESULTS.md), [B404 results](../development/B404_RESULTS.md), [F404-1 results](../development/F404-1_RESULTS.md), [B405 results](../development/B405_RESULTS.md), [B406 results](../development/B406_RESULTS.md), [M5 results](../development/M5_RESULTS.md), [M6 results](../development/M6_RESULTS.md), [M7 results](../development/M7_RESULTS.md), [M8 results](../development/M8_RESULTS.md), and [B901 & B902 results](../development/B901_B902_RESULTS.md). See [the live tracker](../../.progress_tracker), [M0 decision](../development/M0_COMPONENT_DECISION.md) and [measured results](../development/M0_RESULTS.md). **Scope:** All R01–R16 requirements in [the product contract](PRODUCT_REQUIREMENTS.md).

Build a working local assistant first, establish reliable memory and tool execution, then add persistent responsibilities and remote continuity on the same foundations. Keep one product-owned session store, job controller, and permission system throughout. Use the [implementation backlog](DEVELOPMENT_BACKLOG.md) to select and track work; use [the acceptance matrix](DELIVERY_AND_ACCEPTANCE.md#feature-acceptance-matrix) to determine completion.

## Planning assumptions and estimates

The revised forecast is **33 working weeks from M1 start, plus 4–6 weeks contingency** (11 November 2026: +4 weeks for the owner's decisions to add an interactive browser (F404-1), a source-adapted DeepSeek harness in B405 and a conditional authenticated connector (F404-2); confirmed unchanged at the 13 November 2026 M7 re-estimation gate), assuming one full-time developer with coding assistance and the current single-desktop-platform scope. The earlier 24-week/four-week-contingency estimate preceded the measured native packaging, scope enforcement, routing and lifecycle work. This revision preserves every feature; it is a planning estimate, not a promised date or a development rate inferred from short experiments. Part-time availability, additional operating systems and upstream changes increase elapsed time.

The baseline includes one supported desktop release OS, Linux remote workers, enrollment of existing VPS/Google Cloud/Azure VMs, and tested external-model adapters. M0 selected Fedora 44 Linux x86_64 for the first desktop release candidate and proved a disposable Tauri/Python/native bundle. Installed-product acceptance remains later work. Ubuntu 24.04 headless component compatibility and M7 persistent-worker continuity (`B705`: `E06`, VPS `A17`, `A18`–`A20`, `A22`, `A24`) passed on the owner-authorized shared VPS; Ubuntu desktop acceptance remains pending (`B903`). Windows and macOS are not advertised as supported until their own acceptance cases pass. This does not remove the requested desktop product or cloud features.

Select and exercise representative external providers during M5 and M9. The existing Colab-compatible API is the current integration-test substrate; vendor-specific routes are still unqualified. Validate one in M5 and a second before release to prove that provider support is an adapter boundary rather than a hard-coded single service. Actual calls need configured accounts and bounded budgets. Existing VM enrollment is the initial cloud implementation; automated purchase/provisioning of paid infrastructure is a separate reviewed capability.

The owner has also authorized experiments through the existing Google Colab CLI. A task-scoped G4 allocation has demonstrated approximately 95 GiB VRAM and 177 GiB system RAM. Use this tier to evaluate larger models independently of the laptop's CPU profile. Colab experiments supplement local/offline acceptance and do not establish an always-on worker; Drive caches remain optional and unconnected. Record each model's revision, task outcomes, and runtime cleanup in the experiment evidence.

Use [the reusable Colab API infrastructure](../../experiments/cloud/README.md) for model-dependent tests. Keep deterministic application contract checks, real adapter/transport integration, and model task quality in separate result fields. Preserve [the full managed-model lifecycle](MODEL_LIFECYCLE_AND_TESTING.md): official-source discovery/updates, automatic supported folder imports, validated versions/quantizations in the Models UI, and local operation without cloud setup. The current product model library is described in [B202 results](../development/B202_CUDA_RESULTS.md). Cloud API experiments remain separate engineering equipment; they do not complete B501 or whole-product acceptance.

Re-estimate at the end of M0, M3, and M7. If an implementation choice fails, replace that choice or change the schedule; do not quietly remove a requested feature.

**Owner source clarification (9 November 2026):** follow [source reuse policy](SOURCE_REUSE_POLICY.md). OPS008/F201-3 replace the stock Ollama application with our source-built native worker; source-adapt useful OpenJarvis/OpenClaw/DeepSeek capabilities rather than require companion apps. See [the audit](../development/SOURCE_REUSE_AUDIT.md). The owner brought F201-2 CUDA/hybrid qualification first, followed by the full B202 model/version/quantization workflow, B204 resilience/offline enforcement, F203-1 offline guided onboarding, and the B205 packaged desktop demonstration. See [M2 results](../development/M2_RESULTS.md) and [B202 & CUDA results](../development/B202_CUDA_RESULTS.md).

## Milestones and schedule

Weeks below start with M1; completed M0 experiments are outside the remaining-work forecast. Re-estimate after the first durable end-to-end application slice and again at M3/M7.

| Milestone | Relative weeks from M1 | Working result | Prerequisites | Backlog |
| --- | --- | --- | --- | --- |
| M0 Foundation experiments | Completed component gate | Pinned reuse/OS/model decisions, real component and packaging probes | Current specification | B001–B005 |
| M1 Product foundation | Completed foundation gate (original forecast 1–2) | Authenticated local service, desktop shell, durable sessions/jobs and initial policy | M0 | B101–B105 |
| M2 Managed local assistant | Completed local assistant gate (original forecast 3–5) | Real streamed conversation, managed native runtime, CUDA/hybrid offload, offline guided onboarding and plug-and-play model setup | M1 | B201–B205, F201-1–F201-3, F203-1 |
| M3 Personal and folder memory | Completed memory gate (original forecast 6–9) | Recall, `.session` coverage, provenance, corrections, erasure, retention and portable restore | M2 | B301–B306 |
| M4 Tools and inspectable execution | 10–16 | File/shell/web reader and interactive browser workflows, traces, customization with a DeepSeek harness adapter, and local routing | M3 | B401–B406, F404-1 |
| M5 Explicit external intelligence | 17–19 | Inspectable manually granted hosted calls (Gemini first, beginner setup), bounded grants and revocation; conditional authenticated connector | M4 | B501–B504, F404-2 |
| M6 Persistent local agents | 20–23 | Manually started responsibilities, wakeups, steering, restart, pause and stop | M4; M5 for external cases | B601–B605 |
| M7 Remote execution on a VPS | 24–27 | Durable remote ownership, laptop-off work, reconciliation and cancel | M6 | B701–B705 |
| M8 Google Cloud and Azure profiles | 28–29 | Same worker contract separately verified on both providers | M7 | B801–B803 |
| M9 Release candidate | 30–33 | Installers, complete UI, migration/restore/privacy/resource acceptance | M0–M8 | B901–B905 |
| Contingency | 34–39 if needed | Resolve demonstrated integration/reliability failures, budget 4–6 weeks | Re-estimation gates | Prioritized defects |

The original delivery phases remain valid. M0 maps to Phase 0; M1–M2 to Phase 1; M3 to Phase 2; M4 to Phase 3; M5 to Phase 4; M6 to Phase 5; M7–M8 to Phase 6; M9 to Phase 7. This plan adds work breakdown and timing without changing the product contract.

## Dependency order

```mermaid
flowchart LR
    M0[Reuse and packaging experiments] --> M1[Supervisor policy and durable state]
    M1 --> M2[Managed local assistant]
    M2 --> M3[Memory and folder history]
    M3 --> M4[Tools traces and customization]
    M4 --> M5[Manual external models]
    M4 --> M6[Persistent responsibilities]
    M5 --> M6
    M6 --> M7[VPS continuity]
    M7 --> M8[Google and Azure profiles]
    M8 --> M9[Release validation]
```

The critical path is durable local state → reliable tool execution → persistent agent lifecycle → remote ownership and reconciliation. UI work accompanies each stage. Privacy controls, packaging probes, and recovery tests start with the capabilities they protect; they are not reserved for M9.

## M0 Foundation experiments

Use the source revisions in [the reuse assessment](UPSTREAM_REUSE.md) as the initial reproducible baseline. Do not assume the latest upstream revision has the same behaviour.

Run E01–E05 from [the experiment list](DELIVERY_AND_ACCEPTANCE.md#first-technical-experiments), with installation and isolation probes bounded to this project's environment. Test real inference, one actual tool action, persistence after restart, native retrieval packaging, and the unavailable-local-engine path while external credentials are configured in an isolated test profile.

Inspect and probe the smallest useful OpenClaw/DeepSeek integration surface before committing to an adapter. Choose specific capability gaps to address; do not start by merging entire applications. Prepare E06's remote protocol experiment with a simulated worker; its real remote/laptop-off result belongs to M7.

**Completed evidence:** [M0 component decision](../development/M0_COMPONENT_DECISION.md), [boundary results](../development/ADAPTER_BOUNDARY_RESULTS.md), [packaging experiment](../../experiments/packaging/README.md), hardware/model manifests and bounded shared-VPS compatibility. This does not pass later clean-machine installer, full privacy or UI acceptance automatically.

**Deliverables:** Hardware/model baseline, selected first OS, pinned dependency/model manifests, experiment records, and architecture decisions explaining adopted/replaced modules. Record task results and observed network behaviour, not only installation logs.

**Exit gate:** A real local model/tool path is reproduced, retrieval dependencies are understood, the product's ownership boundaries are implementable, and the schedule is re-estimated. A failed module is replaced or isolated before later milestones depend on it.

## M1 Product foundation

**Implemented and verified:** [M1 results](../development/M1_RESULTS.md). Synthetic jobs passed native desktop restart/recovery/cancellation, 23 foundation tests, 32 existing regressions and fresh-source bootstrap/check. Broader assistant and installer acceptance remain future gates. The remaining schedule is still an estimate; one foundation slice does not establish later model/tool/remote integration speed.

Create the implementation repository layout, isolated development environments, dependency locks, and repeatable checks. The desktop carrier connects to an authenticated loopback API; the supervisor owns process lifecycle, configuration, and a canonical SQLite store.

Define versioned records for projects, folders, sessions, events, jobs, artifacts, and grants. Implement migrations and transactional event/outbox writes. Provide durable task acknowledgement, activity streaming, cancellation signals, structured errors, and a minimal local model/tool policy gateway before introducing general agent execution.

**Deliverables:** Desktop home/conversation shell, local API, canonical storage, policy contracts, development commands, and focused contract tests.

**Exit gate:** Start the desktop app, submit a synthetic bounded job, restart the service, and recover its committed state. An unauthenticated client is rejected, and a denied tool/model request never executes. Synthetic execution validates plumbing, not model intelligence.

## Flagged findings and follow-up tasks

Before every turn ends, agents perform the [mandatory findings review](../../.agent#mandatory-end-of-turn-findings-review): inspect the affected app behavior, adjacent risks and missing requirements/acceptance proportionately to the work. Important findings are recorded automatically in [.flagged](../../.flagged), including meaningful issues already covered or resolved during that turn; owner ideas remain in [.owner_random_ideas](../../.owner_random_ideas). Capture evidence/uncertainty, severity and practical impact, deduplicate existing IDs, then triage before yielding.

A mapping must add the precise FLG-linked obligation and verification/acceptance note to an existing B/F-task. New work becomes `F<parent>-<n>` with a [follow-up file](followups/README.md), index and tracker row; deferred work names a concrete trigger and reason. Material product/privacy/consent/cost trade-offs are marked for owner decision. Update this plan for changes to milestone scope, sequence, dependencies or acceptance. Follow-ups are part of the same dependency order, not a separate optional list. Planned work is not a resolved finding.

Every turn's audit outcome records `findings_review`: scope inspected, evidence and limits, FLG IDs and planning changes, or explicitly `No new important findings`. A documentation-only turn needs a documentation review, not a fresh full-app runtime audit. Recording/triage is automatic and needs no repeated permission; implementation still follows the authorized scope and existing owner boundaries.

## M2 Managed local assistant

**Implemented and verified:** [M2 results](../development/M2_RESULTS.md), [B201 results](../development/B201_RESULTS.md), [B202 & CUDA results](../development/B202_CUDA_RESULTS.md), and [B203 results](../development/B203_RESULTS.md). All M2 backlog tasks (`B201`–`B205`) and follow-ups ([`F201-1`, `F201-2`, `F201-3`, `F203-1`](followups/README.md)) are complete and verified (`F203-2` was dropped by owner decision so onboarding stays strictly offline). The packaged Linux x86_64 preview bundle passes repeated offline `bwrap --unshare-net` smoke runs with and without pre-supplied model weights, 177 foundation tests, 32 legacy regressions, and the applicable A01–A03 acceptance suite.

Implement runtime ownership and health, hardware inspection, a model catalog with verified artifact metadata, resumable downloads, offline import, loading/unloading, switching, and failure recovery. Reuse a compatible existing runtime only without altering unrelated settings; otherwise use a product-managed instance.

Connect real generation and streaming to the desktop conversation. Expose setup progress, installed/loading/ready/error states, cancellation, and resource information. Validate all resources needed by a prepared disconnected installation, including UI assets and any model-dependent templates.

**Deliverables:** An installable development build that completes local conversations without asking the user to configure a server or API URL.

**Exit gate:** Demonstrate setup on a clean supported test machine, recover an interrupted model download, import offline weights, generate locally, cancel inference, and handle a failed engine without cloud fallback. Target A01–A03. Complete relevant A01–A03 cases again after tools and memory are added.

## M3 Personal and folder memory

M3 is complete (B301–B306); see [detailed history](../development/B301_RESULTS.md), [workspace coverage](../development/B302_RESULTS.md), [scoped retrieval/context](../development/B303_RESULTS.md), [personal-fact lifecycle](../development/B304_RESULTS.md), [memory/projects management UI](../development/B305_RESULTS.md) and [portability, retention, erasure and identity reconciliation](../development/B306_RESULTS.md). The exit gate passed for the local single-device scope, and `A22`'s remote-deletion propagation cases completed and passed in `B704`/`B705` ([M7 results](../development/M7_RESULTS.md)). Both the M3 re-estimate (in the B306 results) and the M7 re-estimate ([M7 results](../development/M7_RESULTS.md)) leave the overall forecast unchanged.

Implement stable identities and canonical detailed history before generating summaries. A session may link to multiple folders. Register authorized workspace roots, enumerate eligible directories incrementally, and project `.session` files from committed state through a durable outbox.

Add local full-text retrieval, bounded context assembly with provenance, personal fact extraction, tentative/confirmed facts, corrections, and explicit forgetting. Add local embeddings only when they improve measured retrieval within the hardware budget; the search interface must support them without making them mandatory for offline functionality.

Provide project/folder views, a memory inspector, and a session detail resolver. Support read-only and conflicting metadata files, interrupted writes, renames/copies, export/restore, retention settings, and deletion from derived indexes/projections.

**Deliverables:** The user returns after restart and receives a source-grounded account of prior work, with inspectable folder and personal memory.

**Exit gate:** Pass A04–A07 and the applicable A22 cases. Verify no cross-project context leak, no invented work in untouched folders, and repair after a database-committed/projection-interrupted crash. Re-estimate from storage and retrieval results.

B305 delivered the ordinary desktop controls that FLG-034 required (now resolved). Originally: B304's local extraction and lifecycle backend/bridge was not by itself a user-ready memory workflow; B305 had to expose the learning toggle, proposal decisions, provenance/scope/trust, extraction failures/retry and forgetting/history-retention boundary (FLG-034). B304 also closes the alternate-history resurrection route for corrected/forgotten facts (FLG-032); full source/backups erasure remains B306.

## M4 Tools and inspectable execution

Build a constrained tool gateway with file search/read/write, patch/diff production, shell execution, and a dedicated browser profile or selected app connector. Introduce broad side effects only through declared capabilities and the product policy evaluator.

Every operation emits durable tool identity, validated arguments, result, and actual completion status. The activity view shows events, artifacts, effective context, selected model, and execution location. Advanced configuration versions prompts, model parameters, tool schemas, and skills, with validation and rollback.

Use E05 results to implement selected upstream adapters or a product-native interface that fulfils the same capability requirement. Add local capability-aware model selection and resource arbitration; model confidence is not a routing guarantee.

**Progress (11–12 November 2026):** B406 done ([results](../development/B406_RESULTS.md)) — capability-aware routing (`FLG-003`, `FLG-045`), Qwen3 reasoning control with live incremental `<think>` streaming & mid-codepoint UTF-8 truncation safety (`FLG-015`, `FLG-063`, `FLG-065`), `auto` tool-subset routing saving 1,191 tokens (`2.37×` faster on CPU, `FLG-055`), strict `AttachmentHint` + `missing_capability` & strict-local refusal (`A03`, `A10`, `FLG-065`), interactive-first resource arbitration (`0.0014 s` status / `0.0011 s` cancel, `A16`), rebuilt preview archive, both offline packaged smokes, and fresh-source check passed; marked `Done` per owner direction (`OPS021`, 11 November 2026) while F404-1's owner test-account sign-in check remains pending owner inspection tomorrow (gating `B904`). B405 done — versioned customizations/skills with built-in immutability, interactive editors, rollback, in-flight pinning, read-only `.session` protection (`FLG-051`), and confined source-adapted DeepSeek ACP delegated harness with per-run trace isolation ([results](../development/B405_RESULTS.md)). F404-1 built and verified with a real public interactive workflow (owner test-account sign-in workflow + `FLG-066` profile-identity stamping pending owner inspection tomorrow, gating `B904`; [results](../development/F404-1_RESULTS.md)). Owner decisions (OPS017) scheduled F404-1, conditional F404-2 after B501/B502, and a source-adapted DeepSeek harness adapter in B405, updating the forecast to 33 working weeks (+4–6 contingency). B404 done — dedicated web reader connector with a real public read ([results](../development/B404_RESULTS.md)). B403 done — reply/session traces with content-addressed configuration versions, error kinds and safe Markdown ([results](../development/B403_RESULTS.md)); FLG-043 resolved. B402 done — file/command tools confined by the system sandbox, changesets with undo and owner approval of assistant changes ([results](../development/B402_RESULTS.md)); FLG-044 resolved; FLG-048 adds a B903 installer decision. B401 done — typed tool registry/gateway, durable tool calls, read-only assistant tools and the FLG-003 tool-call check ([results](../development/B401_RESULTS.md)).

**Deliverables:** Useful project tasks with real artifacts and inspectable execution, plus a working extension/customization example.

**Exit gate:** Pass A08–A10, the initial A16 cases, and relevant A21 cases. Test denied paths, malicious retrieved instructions, shell children, plugin network access, cancellation, and config rollback. Keep status/stop usable while inference is busy.

## M5 Explicit external intelligence

Implement secure credential references, provider adapters, and deterministic manual commands. Construct outbound context manifests and create grants scoped to a turn, job, or named responsibility, with provider/model identity, permitted data, expiry, and limits.

Build an external-request UI showing the actual destination and selected inputs. Recheck permission for later tool results, retries, and child calls. Show a stronger-model suggestion without making a call until an applicable explicit grant exists.

**Progress (11–12 November 2026):** M5 (`B501`–`B504`) completed (`Done`; [M5 results](../development/M5_RESULTS.md), [Gemini Free Tier limits](GEMINI_FREE_TIER_LIMITS.md), [live Gemini evidence](../development/evidence/b504-live-gemini.json)): schema v15 external provider/grant/usage/call store, opaque `cred_<uuid>` keyring/0600 vault credential references with `AIza` + 53-char `AQ.` secret scanning/redaction (`FLG-067`, `FLG-072`), Gemini Interactions (`/v1beta/interactions`, `Api-Revision: 2026-05-20`, `store=false` default with stateless `thought`/`signature` round-tripping, exact Free Tier RPM/TPM/RPD presets — `gemini-3.5-flash-lite` & `gemini-3.1-flash-lite` `15 RPM / 250K TPM / 500 RPD`, `gemini-3.8-flash` & `gemini-3.6-flash` `5 RPM / 250K TPM / 20 RPD`, and Paid-Tier-only `gemini-4-argon` & `gemini-4-carbon` `0 / 0 / 0` failing closed before network on `free_quota` without key rotation per `IDEA-005` & `FLG-072`) and OpenAI-compatible adapters over DNS-pinned TLS 1.2+ with cooperative socket abort (`FLG-071`), deterministic `/external grant|run|ask|revoke` & `/mode local` commands (`FLG-068`), beginner-friendly setup & permission UI (`ExternalProviders.tsx`), outbound context preview & SHA-256 transfer manifest excluding `local_only`/restricted-lineage (including `memory.search` tool-read lineage)/secret sources with owner per-source deselection (`FLG-069`, `FLG-071`), re-checked `initial`/`tool_continuation`/`retry`/`child_call` gates, sessionless/post-commit policy-denial & post-flight revocation quota durability (`FLG-070`, `FLG-071`), bounded live vendor verification on `generativelanguage.googleapis.com/v1beta/interactions` (`gemini-3.5-flash-lite`, `2` calls, `AURORA-504` cited, `local_only` excluded, `raw_key_bytes_absent: true`), rebuilt packaged desktop preview (`2b1602de…`) passing both offline smokes, and clean fresh-source check. [`F404-2`](followups/F404-2.md) remains `Blocked` awaiting owner choice of target account service + disposable test account (gating `B901` if built).

**Deliverables:** One real provider integration plus the shared adapter contract, manual invocation, context inspection, revocation, and spend accounting. Add the second provider by M9.

**Exit gate:** Pass A11–A12 for available task cases, A03, and relevant A21 cases. A local task remains local merely because a provider connection exists. Provider credentials and live call allowance are execution prerequisites, not permissions created by this plan.

## M6 Persistent local agents

Separate persistent responsibility definitions from bounded jobs. Implement create/start/pause/resume/stop, objectives, checkpoints, schedules, event triggers, next-wakeup reasons, budgets, and notification policies.

Persist triggers and job ownership. Coalesce file changes, ignore internal metadata writes, back off repeated checks, and avoid idle LLM loops. Keep interactive conversation available through priority scheduling. Add visible child-job relationships and inherited permission limits when delegation is enabled.

Integrate an explicitly enabled per-user background service. Show the difference between closing the window, stopping a responsibility, quitting the service, and powering off the host. Do not promise local execution while the computer is off.

**Progress (12–13 November 2026):** M6 (`B601`–`B605`) completed (`Done`; [M6 results](../development/M6_RESULTS.md), [live Gemini agent evidence](../development/evidence/b605-live-gemini-agent.json)): schema v16 responsibilities/wakeups/runs/notifications/service store, draft-by-default `/agent` lifecycle (`A13`), coalesced file-event & timer wakeups with `skipped_unchanged` silence (`A14`), opt-in background service (`off` by default), cooperative mid-run steering & bounded non-widening child delegation (`A15`), `SIGUSR1` interactive-first preemption (`A16`), and bounded single-key Free Tier Gemini external-responsibility verification (`A12`, `A21`).

**Deliverables:** A manually launched agent that keeps an authorized project responsibility across conversations and service restarts.

**Exit gate:** Pass A12–A16 for local agents. Verify crash recovery, no duplicate wakeups, no notification for unchanged state, steering at a safe boundary, and no new work after stop. Re-run privacy cases from earlier stages on background jobs.

## M7 Remote execution on a VPS

Implement host enrollment and identity verification, worker capability discovery, approved input manifests, encrypted transfers, durable submission/acknowledgement, execution leases/fencing, event cursors, and artifact retrieval.

A remote worker stores enough instructions, inputs, permissions, and wakeup state to continue independently. Move an agent only after checkpoint and durable acknowledgement. Treat lost acknowledgement as an uncertain delivery to reconcile using the same job identity.

Return changes relative to the dispatched base; never overwrite later local edits. Add remote cancellation acknowledgement, lease-expiry behaviour, deletion propagation, and honest disconnected-worker status.

**Progress & M7 Schedule Re-Estimation (13 November 2026):** M7 (`B701`–`B705`) completed (`Done`; [M7 results](../development/M7_RESULTS.md), [live Ubuntu 24.04.5 LTS VPS evidence](../development/evidence/b705-live-vps.json)): schema v17 (`MIGRATION_17`) remote worker/grant/snapshot/dispatch/changeset/artifact/sync/deletion store, `fyp.worker.v1` mutual-HMAC protocol over pinned SSH (`StrictHostKeyChecking=yes`, fd-only `sshpass -d` / OpenSSH `SSH_ASKPASS_REQUIRE=force`, `NumberOfPasswordPrompts=1`) and pinned TLS 1.2+ (`pinned_tls_cert_sha256`, `impostor_detected` refusal, `FLG-079`), guided `vps` / `gcp_vm` / `azure_vm` cloud onboarding (`IDEA-006`) with unverified M8 profiles visibly marked and enforced as `pending_m8_verification` (`FLG-084`), separate `R12` execution classes (`allow_remote_tools` vs `allow_remote_inference`) synced to worker `enrollment.json`, SHA-256 outbound snapshot manifests excluding `local_only` facts, secret files, and owner-excluded items with live `stale_manifest` re-check, monotonic `(dispatch_id, fencing_token)` leases (`fenced_out`), `ack_uncertain` lost-ack reconciliation (`A20`), and checkpoint-first `/agent move` + `/agent reclaim` (`FLG-080`, `FLG-085`), real laptop-off independent execution (`E06` / VPS `A17`) with crash recovery, `command.run` workspace changeset capture, `A14` `skipped_unchanged` wakeup silence, and `A18` `waiting_input` (`missing_dependency`) honesty (`FLG-081`, `FLG-085`), resumable cursor-based event/artifact/changeset sync with SHA-256 artifact tamper refusal, `A19` non-destructive conflict review (`conflict_local_modified`, `keep_local` / `apply_remote`), `A22`/`B306` remote deletion propagation (`pending_remote_ack` -> `acknowledged`, VPS SQLite/WAL `VACUUM` & bundle purge, truthful multi-session `DataOverview.remote_copies` in `Data.tsx`), and `A24` `/stop all` + `/remote cancel` (`cancel_requested_pending_ack` -> `confirmed_cancelled` / `lease_expired`, `FLG-082`, `FLG-083`, `FLG-085`), verified end-to-end on the owner-authorized Ubuntu 24.04.5 LTS x86_64 VPS (`10/10` existing containers untouched, `0` public TCP ports opened, `0` residual processes/files). **Schedule re-estimation:** Because `B701`–`B705` delivered the complete generic worker protocol, snapshot/fencing/sync engine, deletion/cancellation reconciliation, and guided cloud onboarding templates within the allocated M7 window (`weeks 24–27`), M8 (`B801` Google Cloud VM, `B802` Azure VM, `B803` cross-profile diagnostics; `weeks 28–29`) reuses the identical protocol and supervisor/daemon implementation without architectural rework. The **33 working weeks from M1 start, plus 4–6 weeks contingency** forecast therefore **holds unchanged** entering M8 (`weeks 28–29`) and M9 (`weeks 30–33`, including `FLG-020` `GLIBC 2.43` vs `GLIBC 2.39` native binary ABI matrix in `B903`). When starting M8, ask the owner for the Google Cloud VM target (`B801`) and prompt the owner to provide/set up free Azure credits (`IDEA-006`) for `B802`.

**Deliverables:** Generic existing-VPS profile and a demonstrable laptop-off workflow.

**Exit gate:** Complete E06 and pass the VPS portions of A17, plus A18–A20 and A24. Use an actual available remote host for continuity; loopback simulations alone do not pass. Re-estimate before adding provider profiles.

## M8 Google Cloud and Azure profiles

Reuse the proven worker protocol. Add provider-specific enrollment guidance/configuration, host setup, credentials, capability checks, and lifecycle reporting for existing Google Cloud and Azure VMs. Test actual access and persistence separately on each provider.

Do not couple a cloud VM profile to hosted inference. Run with an allowed model location, and enforce the same selected-data transfer rules. Identify the owner of compute/storage costs and show whether cleanup completed; connecting to an existing VM must not imply deleting it when a job stops.

**Progress & M8 Schedule Re-Estimation (13 November 2026):** M8 (`B801`–`B803`) engineering, deterministic verification, cross-profile diagnostics, manual agent movement, documentation, and packaged desktop verification completed ([M8 results](../development/M8_RESULTS.md), [cloud worker profiles](CLOUD_WORKER_PROFILES.md), [M8 verification evidence](../development/evidence/m8-verification.json)); `B801`, `B802`, and `B803` are honestly recorded as `Blocked` in `.progress_tracker` **solely awaiting owner-supplied live Google Cloud Compute Engine (`FYP_LIVE_GCP_ENV`) and Microsoft Azure free-credit (`FYP_LIVE_AZURE_ENV`, `IDEA-006`) Linux VM targets**:
- **Schema v18 & typed M8 contracts (`B801`–`B803`)**: `MIGRATION_18` (`cloud_profile_json`, `profile_configured`, `live_verification_status`, `cost_owner` on `remote_workers`, plus `worker_diagnostics` table & private pre-migration backup), `CloudVmProfileConfig`, `WorkerCleanupSummary`, `WorkerDiagnosticCheck`, and `WorkerDiagnosticReport` synced across Python, JSON Schema, and TypeScript (`FLG-086`).
- **Google Cloud Compute Engine (`B801`) & Microsoft Azure VM (`B802`) profiles**: stdlib-only Linux `/sys/class/dmi/id` platform attestation (`gcp_compute_engine` vs `azure_vm` vs `generic_linux`) with zero cloud IAM/ARM control-plane keys and zero IMDS calls, cross-provider mismatch refusal, `deploy/gcp/{bootstrap_gcp_vm.sh,fyp-worker-gcp.service}` (`ssh_direct`, `gcp_iap_tunnel`, `pinned_https`) and `deploy/azure/{bootstrap_azure_vm.sh,fyp-worker-azure.service}` (`ssh_direct`, `azure_nsg_ssh`, `azure_bastion_tunnel`, `pinned_https`), strict `R12` separation from Gemini/Vertex AI and Azure OpenAI/Foundry, explicit `budget_alert_acknowledged=true` + `cost_owner='user_owned'` + `vm_lifecycle_policy='preserve_existing_vm'`, and opt-in live verifiers [`scripts/verify_b801_live_gcp.py`](../../scripts/verify_b801_live_gcp.py) and [`scripts/verify_b802_live_azure.py`](../../scripts/verify_b802_live_azure.py) (`FLG-087`).
- **Cross-profile diagnostics, target selection & manual movement (`B803`)**: 6-check `POST /v1/workers/{worker_id}/diagnose` (`/worker diagnose`, `/remote diagnose`), secret-safe `/worker add` across `vps` / `gcp-vm` / `azure-vm`, atomic pre-validation in `Workers.move_responsibility` (`FLG-088`) plus cross-worker monotonic `advance_fence` handoffs (`laptop -> GCE -> Azure -> laptop`), `Workers.tsx` cloud configuration + 6-check diagnostic report + cleanup visibility, and `Responsibilities.tsx` remote ownership + target selector + manual move/retarget/reclaim controls.
- **Schedule re-estimation & `OPS028` sequencing update entering M9:** All M8 code, host bootstrap/systemd recipes, diagnostics, UI controls, post-M8 adversarial review fixes (`FLG-090`/`FLG-091`), and packaged desktop checks landed within the allocated M8 window (`weeks 28–29`), and the two live-VM verification scripts (`verify_b801_live_gcp.py`, `verify_b802_live_azure.py`) are ready to execute as bounded single-command gates as soon as existing SSH-reachable GCE (`FYP_LIVE_GCP_ENV`) and Azure (`FYP_LIVE_AZURE_ENV`) Linux VMs are supplied (live Azure ARM check on 15 November 2026 confirmed `0` existing VMs in the enabled subscription — serverless Container Apps/Registry/Storage/Communication resources only — and no paid VM was provisioned unasked under `preserve_existing_vm`). Per explicit owner direction (`OPS028`), `B901` and `B902` proceed immediately in parallel with pending live cloud-VM verification, while `B904` and `B905` remain gated on live M8 cloud-VM verification (or explicit owner scope adjustment) and `F404-1`. The **33 working weeks from M1 start, plus 4–6 weeks contingency** forecast **holds unchanged** entering M9 (`weeks 30–33`).

**Deliverables:** Tested Google Cloud and Azure worker profiles with connection diagnostics and documented supported configurations.

**Exit gate:** Pass A17–A20 and A24 separately for each advertised profile. A missing account/VM blocks verification for that profile, not development of the generic protocol. Keep unverified profiles visibly pending.

## M9 Release candidate

Complete coherent onboarding and all product surfaces: conversation, projects/folders, memory, sessions/activity, agents, models, connections/workers, privacy, and advanced settings. Validate the second external provider, selected harness adapters, and a clean extension install/rollback path.

Produce a reproducible installer containing the required native components. Run clean-machine, disconnected, heavy-load, crash, migration, retention/deletion, export/restore, and end-to-end remote tests. Profile the product on the selected hardware class and document measured limits.

**Progress (15 November 2026):** `B901`, `B902`, and `B903` completed (`Done`, `44/49` core B-tasks `Done`; [B901 & B902 results](../development/B901_B902_RESULTS.md), [B903 results](../development/B903_RESULTS.md), [Linux installer guide](../../deploy/linux/README.md), [third-party notices](THIRD_PARTY_NOTICES.md), [B903 verification evidence](../development/evidence/m9-b903-verification.json)): schema v19 (`MIGRATION_19`) adding `AnthropicMessagesAdapter` (`POST /v1/messages`, `anthropic-version: 2023-06-01`, `thinking`+`signature` round-trip, `tool_use`/`tool_result`, cache/USD accounting, `sk-ant-*` redaction) and `OpenAICompatibleAdapter` parallel `function_call` coalescing alongside `GeminiInteractionsAdapter` (`A11`, `A12`, `A21`), optional `scrypt` + OpenSSL `AES-256-GCM` passphrase-encrypted portable export/restore (`FLG-038`), safe Markdown scheme display redaction (`FLG-011`), first-run local-learning onboarding disclosure & inline toggle (`FLG-036`), persistent global status strip + 5-area live `Troubleshooting` diagnostics & recovery playbooks + WCAG 2.1 AA contrast (`>= 5.48:1` minimum) & narrow-viewport navigation (`FLG-006`, `FLG-092`), `renameat2(RENAME_EXCHANGE)` staged atomic native backend publication + `O_DIRECTORY | O_NOFOLLOW` `dir_fd` snapshot-isolated `verify_backend()` (`FLG-028`, `FLG-093`), bit-for-bit reproducible Linux `x86_64` portable preview (`8947a6f1…`, `33,827,068` bytes, `58` verified files) and rootless POSIX `/bin/sh` installer (`41b5943c…`, `33,842,942` bytes, `SOURCE_DATE_EPOCH=1794700800`, disabled-by-default `systemd --user` unit, `0600` pre-upgrade SQLite backups, `A23` fail-closed rollback schema-downgrade guard, embedded `NOTICES/` + `dependency-manifest.json` + `model-manifest.json`, `FLG-020` ELF `GLIBC_2.43` ABI preflight guard, `FLG-048` AppArmor `bwrap` diagnostics, and `MIN_FIREFOX_MAJOR = 128` WebDriver BiDi qualification), passing both offline `bwrap --unshare-net` smokes (including `--from-installer` with real `qwen3:1.7b` in [m9-b903-installer-smoke.json](../development/evidence/m9-b903-installer-smoke.json)) and clean fresh-source check (`507 passed, 22 skipped`). `B904` and `B905` remain gated behind live M8 cloud-VM verification (`B801`–`B803`) and `F404-1` owner test-account sign-in.

**Deliverables:** Installed release candidate, user setup/troubleshooting guide, dependency/model/attribution manifests, supported-platform matrix, acceptance evidence, and recovery instructions.

**Exit gate:** All A01–A24 pass for the advertised configuration matrix, or the exact unsupported configuration is removed from advertised support without representing a mandatory capability as complete. A mandatory feature lacking its required runtime evidence leaves the full release incomplete.

## Proposed implementation layout

These directories describe the intended application structure. Documentation, environment inspection, and M0 experiment scripts exist today; the application structure below has not yet been implemented.

```text
apps/desktop/              Desktop carrier, React UI, desktop bridge
services/supervisor/       API, commands, policy, sessions, memory, job control
services/worker/           Local/remote bounded execution and worker protocol
packages/contracts/       Versioned event, command, tool, and worker schemas
packages/adapters/        OpenJarvis, Ollama, providers, harnesses, connectors
tests/contract/            API, schema, and adapter contract checks
tests/integration/         Runtime, memory, policy, jobs, worker tests
tests/acceptance/          A01–A24 scenario harnesses and fixtures
tests/fixtures/            Synthetic projects and consented evaluation material
deploy/                   Installer, background service, VPS/GCP/Azure profiles
scripts/                  Repeatable local development and verification commands
docs/decisions/            Architecture decisions and integration evidence
docs/product/             Current product and development documents
```

Use one set of schema definitions across API, workers, and UI. Choose a generation or validation approach during M1 rather than maintaining incompatible handwritten copies. Keep borrowed upstream packages outside product-owned canonical state and policy modules.

## Next ten working-day packages

These are M1 work packages following M0, not promises that uncertain work takes exactly one day. Move unfinished work explicitly and revise estimates from the first integrated slice.

| Package | Intended work | Evidence produced |
| --- | --- | --- |
| 1 | Product layout, separate experiment/runtime state, isolated Python and Node bootstrap (B101) | Documented environment commands and exact dependencies |
| 2 | Fresh-source preparation, locked frontend/service builds and fast checks (B101) | Repeatable checks without global installation changes |
| 3 | Versioned identity/project/session/event/job/grant contracts (B103) | Valid examples, rejected invalid records and schema ownership |
| 4 | Canonical SQLite migrations and restore path (B103) | Persistence/restart and migration failure/restore results |
| 5 | Desktop carrier and real service lifecycle (B102) | Owned process start/readiness/exit/crash handling |
| 6 | Authenticated loopback/event connection and client-origin checks (B102) | Unauthorized clients rejected; desktop reconnect works |
| 7 | Direct-user command boundary and scoped grants (B104) | Explicit provenance, expiry/revocation and denied-operation evidence |
| 8 | Initial model/tool execution gateways (B104) | Untrusted text cannot grant access; failed local routes do not escape |
| 9 | Durable queue, event/outbox, cancel/status and basic activity surface (B105) | Bounded synthetic work with durable acknowledgement |
| 10 | Restart/denial/cancellation demonstration (B105) | Integrated M1 evidence and updated estimates/tracker |

## Engineering workflow

Each task has one implementer and, where review is available, a separate reviewer. These are responsibility roles, not an instruction to launch agents. Use short-lived changes around a demonstrable feature or contract.

For every task: identify its requirement and predecessor; implement the smallest complete slice; run checks appropriate to the changed behaviour; inspect the actual result; record evidence and limitations; then complete the mandatory end-of-turn findings review and update its status. A task cannot be marked Done with important discoveries left only in prose: record/triage them and link resulting task/plan obligations first. Add tests for meaningful policy, data, recovery, and integration behaviour. Ordinary visual/copy adjustments need proportionate review, not tests that merely mirror their implementation.

Run fast contract/unit checks during iteration. Use real models and providers for integration gates, and disposable resources for failure tests. Use synthetic or explicitly approved task material. Verify native desktop behaviour through the packaged app; a working browser development server is insufficient evidence for desktop readiness.

At milestone completion, update the existing source/architecture decisions only when implementation evidence supports the change. Keep requirement IDs and acceptance IDs stable. A milestone demonstration supports technical progress; it does not imply publication or paid provisioning approval.

## Dependencies and risk responses

| Risk or prerequisite | Resolve by | Response if unavailable or failing |
| --- | --- | --- |
| Insufficient RAM/VRAM or unsupported accelerator | M0 | Measure a smaller profile, queue heavy work, and state measured limitations; external use remains explicit |
| OpenJarvis packaging/API mismatch | M0–M2 | Isolate or replace the affected adapter/native component; revise estimate |
| Strict local boundary cannot contain tools on the selected OS | Before M4 tool release | Disable the unsafe execution path until enforced isolation works; do not claim strict-local tool support |
| Cloud/provider accounts and live test budgets missing | Before M5/M7/M8 gate | Continue fixture/protocol work; keep live acceptance pending rather than fabricating success |
| Multiple desktop OSes required initially | M0 | Add platform-specific packaging/isolation work and re-estimate; do not assume feature parity |
| Upstream breaking changes | Every adoption/upgrade | Keep pinned versions; evaluate upgrades against product contracts before replacing them |
| Duplicate or uncertain remote effects | M6–M8 | Use idempotency and ownership fencing; route unresolved external outcomes to reconciliation |
| Memory leakage, stale facts, or deletion gaps | M3 onward | Block release of affected path; repair scope/provenance/index projection semantics |
| Extra requirements added during implementation | Any milestone | Add explicit backlog/requirement entries and expose their effect on schedule |

M0–M7 and Milestone 9 `B901`–`B902` are complete (`Done`, `43/49` core B-tasks `Done`, `B903` `Ready` next), and M8 (`B801`–`B803`) code, post-M8 adversarial review (`FLG-090`/`FLG-091`), deterministic suites, cross-profile diagnostics, manual agent movement, documentation, and packaged desktop verification are complete while `B801`–`B803` remain `Blocked` awaiting existing SSH-reachable GCE (`FYP_LIVE_GCP_ENV`) and Azure (`FYP_LIVE_AZURE_ENV`; `0` existing VMs in subscription verified under `OPS028`) Linux VM targets (`B904`/`B905` remain gated on `B903`, live cloud-VM verification, and `F404-1`). Use the tracker for live ownership/status. The owner authorized the existing Colab model experiments and bounded tests on the shared VPS, with secret references in `.agent`; keep existing services intact and own test resources isolated. The plan alone does not authorize starting persistent product agents, spending hosted-provider credits, or provisioning paid infrastructure merely to satisfy a planning milestone.
