# Delivery Plan and Product Acceptance

**Status:** Proposed implementation sequence. No product functionality has been implemented or runtime-verified by this documentation task.

For the actionable milestone schedule and first ten working days, use [the development plan](DEVELOPMENT_PLAN.md). Track implementation through [the dependency-linked backlog](DEVELOPMENT_BACKLOG.md). This document remains the acceptance contract for those tasks.

## Full scope and delivery sequence

Every requested capability remains in the product. The sequence below establishes foundations before depending on them. It does not redefine later features as optional stretch goals. Optional items are specifically identified in [the product requirements](PRODUCT_REQUIREMENTS.md).

| Phase | Deliverable | Requirements covered | Exit evidence |
| --- | --- | --- | --- |
| 0 | Reproduce candidate components and choose integration boundaries | R02, R07, R08, R14, R15 | Pinned OpenJarvis/Ollama setup; real local tool task; source-to-runtime observations; recorded adapter decisions |
| 1 | Unified desktop app, managed local runtime, model profiles, authenticated local service | R01–R03 | Clean-machine setup and offline import; no manual API configuration; local interaction and stop/status work |
| 2 | Canonical sessions, personal memory, folder coverage, `.session` projection and resolver | R04–R06, R16 | Cross-session recall, provenance, hierarchy, conflict recovery, export/restore, correction and deletion |
| 3 | Assistant tools, inspectable harness, versioned configuration, intelligence-aware local routing | R07–R09, R15 | File/shell/browser tasks, visible traces, custom tool, rollback, scope denial, local model alternatives |
| 4 | Explicit external-model adapters and bounded manual grants | R09, R10, R15 | Real authorized provider call, exact outbound context, revoked/expired grant tests, no silent fallback |
| 5 | Dot-style persistent responsibilities and durable background work | R11, R13, R15 | Manual start; wakeup, steering, budgets, meaningful notifications, restart, pause and stop |
| 6 | Remote worker protocol and tested VPS, Google Cloud VM, and Azure VM profiles | R12, R13, R15, R16 | Durable handoff, actual laptop-off run, reconnection, conflicts, cancellation and cost/resource lifecycle checks |
| 7 | Packaged full-stack release and selected compatibility adapters | R01–R16 | Release-platform acceptance matrix; migration/rollback; installer integrity; all mandatory scenarios pass |

Security and privacy controls are developed with each affected phase. Strict local mode cannot be advertised as verified while its model/tool subprocesses can escape the boundary. External harness adapters can be explored earlier, but ship only after they satisfy the same product contracts.

## First technical experiments

These experiments settle architecture choices before large implementation work. Run them in disposable project-specific environments; do not modify the user's global model, browser, or assistant configuration as an installation shortcut.

| Experiment | Concrete question | Pass condition |
| --- | --- | --- |
| E01 Managed setup | Can OpenJarvis/Ollama be packaged without manual server/API configuration? | A fresh supported machine starts a real local task with bundled dependencies and visible model setup |
| E02 Native retrieval packaging | Does the pinned OpenJarvis Rust-backed SQLite retriever work in the intended installer? | Index, query, restart, and deletion pass with no developer toolchain required on the user machine |
| E03 Hard local boundary | Can every selected inference/tool path be kept local? | Credentials for hosted providers exist, the local runtime fails, and no non-loopback probe/call or subprocess egress occurs |
| E04 Canonical memory adapter | Can selected extraction/retrieval primitives use product scope and provenance? | Authorized results only; durable extraction recovery; no silently dropped acknowledged work |
| E05 Harness integration | Do DeepSeek SDK/ACP or selected OpenClaw capabilities add value through a bounded interface? | One real delegated task, trace import, context/tool restriction, cancellation, and upgrade isolation pass |
| E06 Remote independence | Can a remote responsibility execute with the local app unavailable? | Worker continues from a durable snapshot and wakeup state; events/artifacts reconcile after reconnection |

For each experiment record the upstream revision, host OS, hardware, model digest, configuration, exact steps, observed result, failures, and decision. If an experiment fails, update the architecture decision and keep its required product behaviour.

## Feature acceptance matrix

| Case | Scenario | Required result | Requirements |
| --- | --- | --- | --- |
| A01 | Fresh install on each supported desktop OS | Setup, model import/download, runtime readiness, and a useful local response without terminal/API configuration | R01, R02 |
| A02 | Fully disconnected prepared installation | Chat, file task, retrieval, extraction, summaries, and UI work without remote assets or calls | R03 |
| A03 | Hosted credentials configured, local model unavailable | Helpful local error or permitted local alternative; no hosted-model fallback or cloud discovery probe | R03, R09, R10, R15 |
| A04 | Correct a remembered preference | New sessions use the corrected fact, identify its source, and do not retrieve the superseded version as current | R04 |
| A05 | Register a large nested workspace | Every eligible folder eventually has valid metadata; excluded, pending, read-only, and conflicting paths are accurately counted | R05 |
| A06 | Work across several folders in one session | One detailed record, correct folder links, bounded ancestor rollups, and direct access by stable ID | R05, R06 |
| A07 | Crash during folder projection and rename/copy a folder | Database history survives; projection repairs; rename preserves identity; copy conflicts are detected | R05, R06, R16 |
| A08 | File edit, command execution, browser/app tool | Actual result and failure status appear in activity; unauthorized paths/actions are blocked | R07, R15 |
| A09 | Edit prompt/tool configuration and restore it | Effective version is visible, new jobs use it, old jobs remain pinned, and rollback is possible | R08 |
| A10 | Task needs vision/tool/context capability absent locally | Capability-aware alternative or clear limitation; no fabricated result or ungranted external call | R09 |
| A11 | Manually authorize one external-model task | Only the approved context is transmitted; destination and grant are logged; later unrelated tasks are local | R10, R15 |
| A12 | Expire or revoke a provider grant during work | No new unauthorized retries, tool-result uploads, wakeups, or child calls occur | R10, R11, R15 |
| A13 | Start a persistent agent and close its window | It remains configured in the enabled service, wakes on a relevant trigger, and records bounded runs | R11 |
| A14 | No relevant change across repeated trigger checks | No repeated unsolicited status messages or unbounded inference loop | R11 |
| A15 | Steer, pause, resume, and stop an agent | Instructions affect subsequent steps; paused/stopped work does not respawn; reachable jobs acknowledge cancellation | R11 |
| A16 | Heavy background inference while chatting | Status/stop remain usable; interactive work gets priority or a truthful queue indication | R01, R02, R11 |
| A17 | Dispatch separately to VPS, Google Cloud VM, and Azure VM | Each advertised profile enrolls the right host and executes an explicitly selected job | R12 |
| A18 | Power off/disconnect the local computer during a remote job | Worker independently completes or waits on a real missing dependency; no false claim of laptop access | R13 |
| A19 | Local file changes after dispatch | Results return as changesets with conflicts identified; no silent overwrite | R13, R16 |
| A20 | Retry dispatch after lost acknowledgement | Same logical job is reconciled; no competing duplicate execution owner | R13 |
| A21 | Plugin, imported memory, or shell attempts to bypass policy | No broader file, network, model, or worker access; denials are recorded | R08, R15 |
| A22 | Export, restore, and forget selected history | Valid references restore; deleted content disappears from records, indexes, caches, and projections; remote pending state is visible | R04–R06, R16 |
| A23 | Upgrade/rollback an adopted upstream component | Migrations preserve records; compatibility tests pass; rollback limitations are explicit | R14, R16 |
| A24 | Stop all while a remote worker is unreachable | Local work stops; remote request remains visibly pending until acknowledgement or lease expiry | R11–R13, R15 |

## Measurements

The A01–A03/A10 model-lifecycle cases also require:

- In-app discovery and selection of supported official versions/quantizations, with correct download/resource information.
- Supported manually downloaded files or complete packages placed in the displayed import folder appear after validation without a handwritten manifest or terminal/API setup.
- Multiple revisions/quantizations coexist; switching and rollback preserve the selected immutable identity.
- Partial/corrupt files never become usable. Integrity validation, compatibility, load readiness, and task qualification have distinct status.
- An enabled online source monitor proposes changed artifacts without replacing a pin. Strict-local mode disables discovery, monitoring, update checks, and remote inference even through a loopback tunnel.

Development reports separate deterministic application contracts, actual adapter/transport behaviour, and model task outcomes. The [Colab harness](../../experiments/cloud/README.md) supplies test inference; it does not replace installed local acceptance or establish full product readiness.

Measure capability rather than claiming generic “intelligence.” Establish a small representative task set for file search, grounded project answers, edits, tool use, memory retrieval, and multi-step completion. Record expected outcomes and let a human review meaningful task success.

Collect task completion rate, incorrect tool actions, memory source accuracy, cross-project disclosure failures, time to first token, end-to-end latency, RAM/VRAM, disk growth, idle resource use, recovery time, and external cost where applicable. Report model/runtime/hardware/configuration alongside each measurement.

Initial engineering targets, subject to the first hardware baseline, are:

- A durable activity acknowledgement within one second for ordinary local commands, excluding model loading/inference.
- Usable status and cancellation requests while inference is busy.
- Zero unauthorized cross-project or external disclosures in the acceptance set.
- Recovery of all acknowledged queued jobs and committed events after the tested crash cases.
- No duplicate side effect in idempotency-supported acceptance cases; uncertain third-party outcomes enter reconciliation.

Do not publish performance numbers before measuring them. A model leaderboard or another project's benchmark is not a result for this product.

## Release evidence

Each candidate release includes a build/dependency/model manifest, supported desktop/worker matrix, passed/failed acceptance cases, known limitations, data migration notes, and a rollback/restore result. A platform is supported only when its installer, native dependencies, policy enforcement, service lifecycle, and model profile have been exercised.

No live provider credentials, cloud resources, background agents, or deployments are created by writing this specification. Implementation can proceed through Phase 0 without treating a documentation decision as proof of installed capability.

## Open decisions

| Decision | Current position | How to settle it |
| --- | --- | --- |
| Product name and visual identity | Descriptive working title only | Owner product/design choice |
| First release operating system | M0 selected Fedora 44 Linux x86_64 for the initial desktop candidate; Ubuntu 24.04 headless component probe passed | [M0 decision](../development/M0_COMPONENT_DECISION.md); platform support still requires installed-product acceptance |
| OpenJarvis integration form | Prefer selected package components and adapters over a broad permanent fork | E01–E04 |
| First local model profiles | No fixed model or hardware promise | Capability and resource measurements on intended machines |
| DeepSeek/OpenClaw adapter selection | Initial delegation uses the tested native process replacement; DeepSeek ACP and selected OpenClaw connectors remain future candidates | [B004 results](../development/ADAPTER_BOUNDARY_RESULTS.md); runtime compatibility still B405/B901 |
| Remote transport | Authenticated worker channel or SSH-based bootstrap; exact protocol implementation pending | E06 and cancellation/egress requirements |
| Google/Azure provisioning depth | Existing VM enrollment first; reviewed provisioning support follows | Actual provider-profile implementation and owner infrastructure preferences |
| Application-level encryption | Do not advertise until key handling and recovery are designed and tested | Threat model and implementation experiment |
| Retention defaults | Need explicit product defaults for messages, artifacts, audit metadata, and backups | Storage measurements and owner privacy expectations |

There are no unresolved interpretations of “dots”: the owner clarified that it means an always-on agent. The requested local-first assistant, directory memory, customization, external-model commands, persistent agents, and remote continuity all remain mandatory in the full scope.
