# Personal AI Assistant Implementation Backlog

**Status:** Initial backlog, 8 November 2026. No implementation task has started. B001 is ready; other entries are planned and become ready when their listed dependencies and access prerequisites are satisfied.

**Live tracking:** The statements above and below describe the initial planning baseline. Use [the root progress tracker](../../.progress_tracker) for current status, task ownership, evidence, and blockers. Follow [the shared agent workflow](../../.agent): record the prompt before work, record the result afterward, then update the tracker and [handoff](../../.session).

Use alongside [the development plan](DEVELOPMENT_PLAN.md). Requirement IDs refer to [R01–R16](PRODUCT_REQUIREMENTS.md); acceptance IDs refer to [A01–A24](DELIVERY_AND_ACCEPTANCE.md#feature-acceptance-matrix). Dependencies are task IDs, not proof that upstream software is installed.

## Tracking rules

Use `Planned`, `Ready`, `In progress`, `Blocked`, `Review`, and `Done`. When work starts, record its implementer and evidence location. When blocked, name the concrete missing dependency and the independent work that can continue. Do not mark a task done from code generation alone.

A completed task has its stated result, relevant checks, observed output, and any material limitations recorded. Source/configuration/task fixtures identify versions and input data. A task implementing a mandatory feature cannot pass its final runtime gate using mocks alone.

There are **49 tasks**. Only B001 is initially Ready; all others are Planned. The tables define the initial state and dependency graph. Future status updates should be dated and tied to evidence rather than inferred from the existence of this document.

## Discovery and closeout gate

Before every final response or handoff, perform the [mandatory findings review](../../.agent#mandatory-end-of-turn-findings-review). Automatically record important app/plan findings in [.flagged](../../.flagged) with evidence/uncertainty, severity/impact and disposition, including meaningful issues fixed this turn or already covered by the backlog. Deduplicate existing entries. A mapped finding must add a precise FLG-linked scope/acceptance obligation to the relevant task definition or an indexed acceptance addendum here; preserving the original task ID does not mean ignoring discovered requirements.

For new work create a dependency-linked [F-task](followups/README.md), index entry and live tracker row; otherwise name a deferral trigger/reason or owner decision. Update the development plan if milestone scope, order, dependencies or acceptance changes. Closeout requires an explicit `findings_review` in the audit, even when there are no new important findings. Do not claim a whole-app audit from a scoped review, or mark an issue resolved merely because future work is scheduled.

## M0 Foundation experiments

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B001 | Inventory hardware, disk, OS constraints, first desktop target, available test accounts, and candidate model profiles | None | A dated target/hardware record identifies actual resources, missing access, intended model capabilities, and baseline assumptions. **Initial state: Ready.** |
| B002 | Reproduce pinned OpenJarvis/Ollama local inference, one tool task, and a minimal managed-install probe | B001 | E01 has a real response/artifact, reproducible commands, dependency versions, and no manual-configuration assumption hidden from the installer design. |
| B003 | Exercise native retrieval installation, index/query/restart/delete, and scoped retrieval options | B001 | E02/E04 evidence identifies native packaging requirements and what product memory adapters must add. |
| B004 | Probe network/fallback paths and the smallest useful OpenClaw/DeepSeek adapter boundary | B002 | E03/E05 records show actual model/tool behaviour, identified isolation work, event/cancellation compatibility, and a selected capability or replacement approach. |
| B005 | Select component boundaries and validate a disposable packaging skeleton; revise schedule | B001, B002, B003, B004 | M0 decision record pins adopted components, first OS, model baseline, required patches, build responsibilities, and revised estimates. |

Source adoption follows [the owner source reuse policy](SOURCE_REUSE_POLICY.md). Whole assistant applications are not required dependencies; earlier experiment rows record historical tests. F201-3 replaces the stock-runtime boundary without removing any capability requirement.

## M1 Product foundation

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B101 | Create implementation layout, isolated environments, dependency locks, and repeatable checks | B005 | A fresh checkout can prepare its development environment and run the documented fast checks without modifying unrelated global installations. |
| B102 | Add desktop carrier, local service lifecycle, authenticated loopback API, and event connection | B101 | The desktop app starts/connects/stops correctly; unauthorized HTTP/WebSocket clients are rejected. |
| B103 | Define versioned contracts and canonical SQLite migrations for identity, sessions, events, jobs, grants, and artifacts | B101 | Contracts validate example traffic; transactions and stable IDs persist and survive restart; migrations have a restore path. |
| B104 | Implement product policy evaluator, direct-user command boundary, scoped grants, and initial execution gateways | B103 | Denied model/tool requests never execute; untrusted task text cannot create a grant; policy decisions are inspectable. |
| B105 | Connect durable jobs, event/outbox writes, status, cancellation, and basic activity UI | B102, B103, B104 | A bounded synthetic job recovers its committed state after restart; status and cancellation do not depend on a model response. |

## M2 Managed local assistant

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B201 | Implement hardware inspection, runtime process ownership, health/readiness, and safe existing-runtime detection | B105 | The app manages a local runtime, distinguishes health from usable inference, and leaves unrelated runtime settings intact. |
| B202 | Add official-source discovery/monitoring, verified manifests, versions/quantizations, resumable download, automatic folder import, resource checks, unload/delete, and switching | B201 | Managed downloads and supported bare-file/package imports populate the same Models UI without handwritten manifests; variants coexist; incomplete/corrupt/incompatible artifacts have truthful status; transfers recover; source updates preserve pins/rollback; strict-local source traffic is denied. |
| B203 | Connect real model generation/streaming to durable conversations and desktop setup/chat screens | B201, B105 | The user obtains a real local response without configuring a server/API URL; messages and outcomes persist. |
| B204 | Implement inference cancellation, out-of-memory/engine failure handling, offline assets, and no-external-fallback checks | B202, B203, B104 | Prepared disconnected operation works and local failure never triggers an ungranted external probe/call. |
| B205 | Package and demonstrate the first usable local desktop build | B202, B203, B204 | Applicable A01–A03 setup/chat cases pass on a clean target, with installation and failure evidence. |

## M3 Personal and folder memory

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B301 | Persist detailed session events, action/artifact references, and cross-folder session links | B205, B103 | One task can link several folders to the same detailed history and distinguish attempts, failures, and completed work. |
| B302 | Add workspace registration, folder enumeration/watchers, metadata ownership, `.session` projection outbox, and coverage reporting | B301 | Eligible directories receive schema-valid projections; exclusions, pending work, read-only paths, and foreign `.session` files are visible. |
| B303 | Implement authorized local retrieval, context budgets, source references, freshness checks, and context manifests | B301, B104 | Queries retrieve only permitted sources; context shows provenance and respects limits; local embeddings remain optional and local. |
| B304 | Add durable personal-fact extraction, trust/scope, confirmation, correction, supersession, and forgetting | B303 | Cross-session preferences work with sources; extraction survives restart; corrections replace current state without fabricating facts. |
| B305 | Build project/folder history, memory inspection/editing, detailed session resolver, and rename/copy reconciliation UI | B302, B303, B304 | A user can inspect and correct memory and trace a folder summary to exact sessions after restart. |
| B306 | Complete export/import/restore, retention, derived-data deletion, and projection crash recovery | B305 | A04–A07 and applicable A22 cases pass; deletion reaches summaries/indexes/projections; ambiguous identity changes are reconciled. |

## M4 Tools and inspectable execution

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B401 | Implement typed tool registry, execution gateway, timeouts, side-effect classification, and durable tool events | B306, B104 | Tool arguments, policy decisions, results, cancellation, and uncertain effects follow one contract. |
| B402 | Add file search/read/write, changesets/diffs, shell execution, and subprocess filesystem/network confinement | B401 | Useful file/command workflows succeed; path escapes and denied descendant-process access fail with inspectable evidence. |
| B403 | Build activity/session trace inspector, artifacts, effective context, model/location display, and structured errors | B401 | Users can trace visible outputs and actual actions to their session/job/configuration versions. |
| B404 | Add a dedicated browser or app connector workflow through the same permission gateway | B401, B402 | One real authenticated or public workflow completes with account/profile identity where relevant, bounded access, visible effects, and cancellation. |
| B405 | Implement versioned prompts/tools/skills, effective-config validation/rollback, and selected harness/extension adapters | B401, B403, B004 | A working customization/extension example changes behaviour visibly, restores cleanly, and cannot grant itself broader access. |
| B406 | Add capability-aware local model routing and interactive/background resource arbitration; close M4 acceptance | B402, B403, B404, B405 | A08–A10, applicable A16/A21 cases, and earlier offline/privacy regressions pass under real tool/model load. |

## M5 Explicit external intelligence

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B501 | Add provider interface, secure credential references, endpoint/residency metadata, timeouts, and usage accounting | B406 | The selected provider works through the adapter contract without credentials in prompts, exports, or ordinary logs. |
| B502 | Implement manual external commands and turn/job/responsibility grants with expiry, revocation, model allowlist, and limits | B501, B104 | A command creates only its concrete authorized scope; a saved connection or model suggestion creates no grant. |
| B503 | Build outbound context preview/manifest and enforce checks on initial inputs, tool results, retries, and child calls | B502, B303 | Only selected allowed context reaches the provider; restricted derived summaries and later tool output cannot bypass checks. |
| B504 | Validate a real bounded provider call and failure/revocation/no-fallback cases | B503 | A11–A12 task cases, A03, and applicable A21 cases pass with recorded destination, grant, actual result, and resource use. |

## M6 Persistent local agents

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B601 | Implement responsibility definitions, explicit create/start lifecycle, bounded runs, checkpoints, and saved permissions | B406 | Draft agents remain inactive; manually started responsibilities create durable bounded jobs under saved limits. |
| B602 | Add durable time/event wakeups, schedules, deduplication, coalescing, backoff, and next-action reasons | B601, B302 | A relevant event or time wakes the agent once; unchanged state does not cause an unbounded model/notification loop. |
| B603 | Integrate an explicitly enabled background service and startup/restart recovery | B602, B102 | Closing the window and restarting the service preserve enabled work appropriately; quitting/powering off is reported truthfully. |
| B604 | Add steering, pause/resume/stop-all, bounded child-job controls, agent/activity UI, and meaningful notifications | B601, B603, B406 | User direction reaches future steps; child access is constrained; status/stop stays responsive and stopped agents do not respawn jobs. |
| B605 | Run persistence, cancellation, load, and manually granted external-agent acceptance | B604, B504 | A12–A16 and relevant A21 cases pass across restart and background execution; local and external grants remain separate. |

## M7 Remote execution on a VPS

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B701 | Implement worker enrollment, identity verification, authenticated transport, protocol versioning, and capability discovery | B605 | An enrolled host is distinguishable from an impostor or incompatible worker; revocation prevents new authorized work. |
| B702 | Add approved input snapshots, hashes, transfer manifests, durable submission/acknowledgement, leases, and ownership fencing | B701, B503 | Repeated submission reconciles one logical job; only an acknowledged eligible owner executes its next step. |
| B703 | Persist worker jobs/wakeups/checkpoints and run the generic VPS service independently | B702 | The actual remote worker retains all approved inputs/state it needs and executes with the laptop unavailable. |
| B704 | Implement resumable event/artifact sync, changeset conflicts, deletion propagation, cancellation acknowledgement, and lease-expiry behaviour | B703, B306 | Reconnection preserves identities, flags local edits, deduplicates results, and distinguishes requested from confirmed remote cancellation. |
| B705 | Complete real VPS/laptop-off experiment and failure/reconciliation acceptance | B704 | E06, VPS A17, A18–A20, and A24 pass on an available remote host; simulated tests are supplemented by live evidence. |

## M8 Google Cloud and Azure profiles

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B801 | Implement and verify an existing Google Cloud VM enrollment/service profile | B705 | A17–A20 and A24 pass on the Google Cloud target, with its identity, permissions, costs/lifecycle ownership, and configuration documented. |
| B802 | Implement and verify an existing Azure VM enrollment/service profile | B705 | A17–A20 and A24 pass on the Azure target, with equivalent provider-specific evidence. |
| B803 | Finish worker connection diagnostics, target selection, manual agent movement, and provider-profile documentation | B801, B802 | Users can select/inspect each verified target and see actual execution ownership, pending transfers, failures, and cleanup status. |

## M9 Release candidate

| ID | Build or investigate | Depends on | Done when |
| --- | --- | --- | --- |
| B901 | Integrate a second real external-model provider and finish selected harness/extension compatibility checks | B803 (code/diagnostics Done; live cloud-VM verification gated at B904/B905 per OPS028), B504, B405 | Provider-independent grants/manifests work on both tested adapters; extension events, cancellation, isolation, and rollback are demonstrated. |
| B902 | Complete coherent product surfaces, keyboard/accessibility review, first-run guidance, and troubleshooting | B803 (code/diagnostics Done; live cloud-VM verification gated at B904/B905 per OPS028), B305, B403, B604 | All required user journeys work in the desktop app and present consistent privacy, execution, memory, and failure states. |
| B903 | Produce reproducible installer/service packages, native dependencies, attribution/model manifests, and update/rollback handling | B901, B902 | Clean target installation and prepared offline operation pass without a user-installed developer toolchain; dependency provenance is recorded. Stage and atomically publish verified backend bundles without rewriting an executable used by an active worker (FLG-028). |
| B904 | Run the full acceptance matrix, representative task evaluation, crash/migration/restore checks, and resource measurements | B903 | A01–A24 have results for each advertised configuration; mandatory failures are fixed or leave release incomplete. |
| B905 | Review release evidence and deliver the complete candidate package | B904 | The release checklist, supported matrix, user docs, known limitations, recovery result, and owner-review package are complete; publication remains a separate action. |

## Requirement coverage

The mappings identify the main implementation work, not an exemption from testing a requirement in every affected subsystem.

| Requirement | Main implementation tasks |
| --- | --- |
| R01 Unified desktop product | B102, B105, B203, B205, B902, B903 |
| R02 Managed local models | B001, B002, B201–B205, B406 |
| R03 Strict local operation | B004, B104, B204, B303, B402, B504, B904 |
| R04 Personal memory | B303–B306 |
| R05 Folder records | B301, B302, B305, B306 |
| R06 Detailed session history | B103, B301, B305, B403 |
| R07 Assistant tools | B401–B406 |
| R08 Customization and visibility | B004, B403, B405, B901 |
| R09 Intelligence-aware routing | B001, B202, B406, B501–B504 |
| R10 Explicit external models | B501–B504, B605, B901 |
| R11 Persistent agents | B601–B605, B703 |
| R12 VPS/Google/Azure execution | B701–B705, B801–B803 |
| R13 Laptop-off continuity | B602, B603, B702–B705, B801, B802 |
| R14 Component reuse | B002–B005, B101, B201, B303, B405, B901, B903 |
| R15 Privacy policy | B104 and enforcement in every model, memory, tool, agent, and worker task; B904 regression gate |
| R16 Portability and recovery | B103, B105, B306, B603, B702–B705, B903, B904 |

## Acceptance coverage

| Acceptance cases | Main gates |
| --- | --- |
| A01–A03 | B205, B406, B504, B903, B904 |
| A04–A07 | B306, B904 |
| A08–A10 | B406, B904 |
| A11–A12 | B504, B605, B901, B904 |
| A13–A16 | B605, B904 |
| A17–A20 | B705, B801, B802, B803, B904 |
| A21 | B104, B406, B504, B605, B904 |
| A22 | B306, B704, B904 |
| A23 | B903, B904 |
| A24 | B705, B801, B802, B904 |

## Resources that affect readiness

Local model tests need actual model storage and suitable hardware. External integration gates need configured provider credentials and an explicit bounded live-call allowance. VPS/Google/Azure gates need available enrolled hosts and infrastructure permissions. Signing/distribution needs the appropriate packaging credentials if signed installers are advertised.

Missing live access can leave a verification task blocked while contract, fixture, or packaging work continues. It does not justify marking a provider, worker profile, or privacy guarantee verified. B001 should identify these prerequisites early, and the later task's status should record the exact outstanding item.


## Discovery acceptance addenda

- **B304 / FLG-032:** Correction/forgetting must block obsolete source messages and fact-derived replies from all future retrieval/context routes, invalidate affected saved context excerpts, suppress queued re-extraction, and preserve idempotent replay without restoring stale plaintext. Prove cross-session, same-conversation and restart cases. Detailed raw-history/full-backup erasure remains B306; B305 must clearly show that forgetting memory and erasing source history are distinct surfaces.

- **B305 / FLG-034:** Before the memory workflow is user-ready, surface learning on/off, explicit inferred-proposal approval/rejection, trust/scope/source and correction history, pending/failed extraction and retry, and the boundary between forgetting memory and erasing retained source history/backups (B306). Exercise these through ordinary desktop controls, not developer API calls.

- **B304 / FLG-035:** Grant revocation must halt extraction before decode/commit and survive failure, preemption, restart and automatic retry. Only a new explicit owner retry may authorize a new attempt; test revocation during token counting and terminal handling, with no automatic replacement grant.

- **B306 / FLG-032 and FLG-035:** Structured export/import/restore must preserve memory suppression/deletion state and correction lineage so retained source history cannot revive forgotten values. Never treat imported command/grant fields as fresh direct-user authorization: validate original authority/policy for an approved restore or quarantine imported extraction work until explicit owner action. Exercise a portable restore with forgotten source text and revoked/pending extraction; whole-SQLite backup tests alone do not prove this interface.

- **B305 / FLG-034 (resolved):** Delivered in B305 through ordinary desktop controls ([B305 results](../development/B305_RESULTS.md)). Later UI work (B902) must keep the learning toggle, proposal decisions, provenance/correction history, learning activity/retry and the forgetting-versus-erasure boundary at least as visible.

- **B306 / FLG-037:** Identity reconciliation must also cover a directory replaced at the same path whose history should be retired or split rather than inherited, and folders moved across registered workspaces (or record an explicit, visible refusal). Owner reconciliation decisions (`location_history`, `owner_resolution`) must survive export/import/restore.

- **B306 (resolved):** FLG-013 deletion, the FLG-032/035 portable-restore and authority obligations and FLG-037 identity reconciliation were delivered and verified ([B306 results](../development/B306_RESULTS.md)). Later sync work (B704) must propagate the same content-free deletion tombstones and must never revive history deleted on any device.

- **B902 / FLG-038:** Exports are plain JSON with a privacy warning. Before release, decide with the owner whether to offer passphrase-protected exports; if adopted, restore must keep the same inspect-then-approve flow and authority limits.

- **B904 / FLG-040:** Include deletion/retention timing on a large profile (many context manifests) in the resource measurements; index manifest sources if deletion becomes slow.

- **B905 / FLG-039:** The known-limitations document must state the erasure boundary: the app zeroes its database pages, rewrites `.session` files and overwrites backups, but cannot erase filesystem/SSD remnants, snapshots or exports and copies made earlier.

- **B902 / FLG-036:** First-run guidance must disclose local learning from the owner's messages, that it is on by default, what it reads, and where to review it or turn it off (Memory). Owner decision, 10 November 2026: keep the default on.


- **B401 (resolved):** The typed tool registry and execution gateway, durable tool calls (schema v9), timeouts, cancellation, side-effect classes, uncertain-effect reconciliation and the FLG-003 tool-call readiness check were delivered and verified ([B401 results](../development/B401_RESULTS.md)). Every later tool (B402–B405) must be registered through the same gateway contract: declared schema, access, time limit, cancellation and side-effect class; authorization immediately before each call; one durable call row committed before execution; content-free events.

- **B402 / FLG-044:** In-process tools can only be stopped cooperatively; a tool that ignores its stop request keeps running after its limit (recorded as timed out or uncertain, with a late result). File and shell tools must run as confined subprocesses that the gateway terminates as a process group at the time limit or on cancel, including descendants, and must exercise the uncertain-effect path with a real interrupted write (crash and timeout) plus owner reconciliation. File tools that observe or modify registered folders must create session–folder links (observed/modified/attempted/failed) so tool work appears in `.session` projections (FLG-043).

- **B403 / FLG-043:** Tool calls are stored and shown on the Tools screen and as chips under chat replies, but the Projects session detail and `.session` projections do not list them yet. The trace inspector must show each call's tool/version, validated arguments, policy decision, status, error kind, effect status and result or retention summary, linked to its session, message and context manifest (`tools_offered`).

- **B406 / FLG-003 and FLG-045:** Use the runtime `tool_probe` result for capability-aware routing, but treat it only as a format readiness check: Qwen3 0.6B passes it although it failed an M0 tool task. Routing must not claim task-level tool quality from the probe; qualify task use separately and keep model catalog wording accordingly.

- **B402 (resolved):** File search/read/write with changesets and undo, confined read-only and changing commands, owner approval of assistant-proposed changes, folder links for tool work, and the FLG-044 subprocess termination and real interrupted-write evidence were delivered and verified ([B402 results](../development/B402_RESULTS.md)). B404 browser/app connectors must use the same folder/scope, approval and process-group rules.

- **B903 / FLG-048:** Command tools depend on the host's bubblewrap and unprivileged user namespaces (fail closed otherwise). The per-platform installer must either require/install bubblewrap or ship a reviewed copy with its licence, and handle hosts that restrict user namespaces (for example Ubuntu 24.04 AppArmor). B905 must state the limitation.

- **B403 (resolved):** Message and session traces, content-addressed configuration versions for replies and tool calls, classified reply errors, the Activity trace inspector and safe Markdown were delivered and verified ([B403 results](../development/B403_RESULTS.md)). FLG-043 and FLG-011 (B403 part) are resolved; FLG-012 was measured and polling kept.

- **B405 / B403 configurations:** Owner-edited prompts, tool settings and skills must be stored and rolled back as versions that produce these same content-addressed configuration records, so a reply's trace always names the exact version used and a rollback is visible as a version change. New jobs use the new version; running jobs keep theirs (A09).

- **B904 / FLG-012:** Re-measure chat polling (3.1 ms per 200-message poll on the development host) in the packaged app with large conversations; switch to bridge push only if a measured responsiveness or CPU problem appears.

- **B404 (resolved):** A dedicated web reader (no cookies, no sign-in, no files; https only; owner-allowed sites with approval for others; DNS pinning and private-address refusal; sandboxed curl with process-group stop) completed a real public read and was verified through the shared gateway ([B404 results](../development/B404_RESULTS.md)).

- **B904 / FLG-052:** Offline and strict-local verification must also block or observe name lookups through host resolver sockets (for example systemd-resolved under `/run`), not only IP traffic, before claiming "no network activity".

- **FLG-054 (owner decision):** Before B406 closes M4 acceptance A08 ("browser/app tool"), decide whether the static-page reader is sufficient or an interactive browser (JavaScript, forms, sign-in to a dedicated profile) or an authenticated app connector is required for release.

- **Owner decisions, 11 November 2026 (OPS017):**
  - **B405:** include a source-adapted **DeepSeek harness** delegated-harness adapter, not only the product-native extension example, because the owner judged native-only too basic. Bring the selected harness source (pinned revision from B004) into our adapter under the [source reuse policy](SOURCE_REUSE_POLICY.md), with retained notices and local-change records. Do not add it as a required companion application. Its toolchain stays private (the private Node 24.16 already satisfies its Node requirement). Every tool it uses goes through our gateway and permissions; its context comes from our manifests; its events import into our traces; it cannot grant itself access. Acceptance: a real delegated task on the local model completes with a trace, configuration version and rollback, and out-of-grant tool use is refused.
  - **FLG-054:** both an interactive sandboxed browser ([F404-1](followups/F404-1.md), before B406) and an authenticated app connector **only if it can be built reliably** ([F404-2](followups/F404-2.md), after B501/B502, with a reliability gate).
  - **B501–B504 (IDEA-005):**
    - Gemini is the first provider and is used for testing. Anthropic and OpenAI are welcome next; the second provider is due by B901.
    - The owner has several Gemini API keys with free quotas, as stated: 20 calls per key for "Flash 3.8" and 500 per key for "Flash 3.5 Lite". Confirm the exact model IDs at B501.
    - The live-call allowance is the free quota only. Ask the owner for keys and current quotas when needed. Keys are stored only as credential references (OS keyring), never in prompts, exports, logs or this repository.
    - Budget each test run per key. The app does not rotate keys automatically to stretch free limits, because provider terms generally forbid circumventing quotas.
    - B501/B502 must deliver a beginner-friendly connection flow in the UI: choose a provider, follow a link to get a key, paste it, run a one-call test, see where data goes, and set limits. No jargon. B902 reviews it.
  - **B701/B802/B803 (IDEA-006):** the owner has Microsoft Azure free credits for B802 tests (prompt the owner when needed). Cloud connection must have an easy guided onboarding: connect a cloud computer, verify its identity, choose what may run there, and see its cost owner. B902 reviews it. No Google Cloud account has been offered yet for B801; ask the owner when B801 starts.
  - **FLG-038 and FLG-048:** the owner deferred these until necessary (B902/B903 triggers unchanged).

- **F404-1 (implemented; sign-in and FLG-066 trace-identity wiring pending the owner's test account):**
  - The sandboxed system-Firefox browser (WebDriver BiDi, dedicated profile, gated proxy, approvals for typing/pressing, private screenshots) completed a real public interactive workflow ([F404-1 results](../development/F404-1_RESULTS.md)).
  - Remaining definition of done: (1) fix `FLG-066` so `browser.*` tool configurations record the dedicated browser profile and `browser_account_label` (rather than `webreader.PROFILE`), include `account_label` in `result['network']` and `reply_configuration` settings, and display the signed-in account identity on pending `browser.*` approval cards in `Tools.tsx`; and (2) complete one sign-in workflow on an owner-provided test account, with an approved submission and the identity shown in the approval card and trace.
  - B903 must qualify supported Firefox versions (BiDi behaviour can change with host upgrades).

- **B406 / FLG-055:** All tool declarations cost about 1,750 tokens of a 4,096-token context on Qwen3 1.7B (browser about 810, files about 540). Capability-aware routing must choose a relevant tool subset per request and model, rather than offering every enabled tool, and must measure answer quality and latency with and without tools.

- **B405 (resolved):** Versioned `custom_instructions`, tightening-only `tool_settings` and `skills` (`structured_brief` with `BUILTIN_BY_ID` immutability + interactive custom-skill editor and monotonic skill revisions) with rollback, in-flight pinning (`pinned_customizations`), and portability SHA/merge guards, read-only `.session` bind-mount overlays inside writable `shell.run` scopes (`FLG-051`), and the confined source-adapted DeepSeek ACP delegated-harness adapter (`deepseek-ai/deepseek-harness` `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159`, MIT notices retained in `vendor/deepseek-acp/`) with per-run trace isolation and non-blocking cancellation (`FLG-060`, `FLG-063`–`FLG-065`) were delivered, hardened, and verified ([B405 results](../development/B405_RESULTS.md)).

- **B406 (resolved per owner direction OPS021; F404-1 owner sign-in pending tomorrow):** Capability-aware local model routing (`FLG-003`, `FLG-045`), Qwen3 reasoning control with live incremental `<think>` streaming, mid-codepoint UTF-8 truncation safety, and mid-stream truncation/cancellation persistence (`off`/`auto`/`on`, `FLG-015`, `FLG-063`, `FLG-065`), `auto` per-request tool subset selection saving 1,191 tokens and running 2.37× faster on real `qwen3:1.7b` (`FLG-055`, `FLG-061`), strict `AttachmentHint` + `missing_capability` and strict-local/hosted-env refusal without fabrication (`A03`, `A10`, `FLG-065`), interactive-first local resource arbitration with sub-second status (`0.0014 s`) and cancel (`0.0011 s`) (`A16`, `FLG-062`), rebuilt packaged desktop bundle (`f0186b2a…`), both offline desktop smokes (`ui_attachment_refused: true`), and fresh-source verification passed ([B406 results](../development/B406_RESULTS.md)). Marked `Done` closing M4 per explicit owner direction (11 November 2026, `OPS021`) while `F404-1`'s owner test-account sign-in check remains pending owner inspection tomorrow (gating `B904`).

- **B501–B503 (resolved):** Schema v15 external provider/grant/usage/call tables, opaque `cred_<uuid>` keyring/0600 vault credential references with `AIza` + 53-char `AQ.` secret scanning/redaction (`credentials.py`), `GeminiInteractionsAdapter` (`POST /v1beta/interactions`, `Api-Revision: 2026-05-20`, `x-goog-api-key`, `store=false` default with stateless `thought`/`signature` round-tripping, exact Free Tier RPM/TPM/RPD presets from [GEMINI_FREE_TIER_LIMITS.md](GEMINI_FREE_TIER_LIMITS.md) — `gemini-3.5-flash-lite`/`3.1-flash-lite` `15/250K/500`, `gemini-3.8-flash`/`3.6-flash` `5/250K/20`, and Paid-Tier-only `gemini-4-argon`/`4-carbon` `0/0/0` failing closed on `free_quota` without automatic key rotation per `IDEA-005`) and `OpenAICompatibleAdapter` over DNS-pinned TLS 1.2+ with per-message/per-grant/global cooperative socket cancellation (`providers.py`, `FLG-067`, `FLG-071`, `FLG-072`), deterministic `/external grant|run|ask|revoke` & `/mode local` commands (`external.py`, `policy.py`, `FLG-068`, `FLG-071`), beginner-friendly Gemini setup & scoped permission UI (`ExternalProviders.tsx`, `IDEA-005`), outbound context preview & SHA-256 transfer manifest excluding `local_only`/restricted-lineage (including `memory.search` tool-read lineage)/secret sources with paid-tier retention lookup and owner per-source deselection (`context.py`, `Chat.tsx`, `Trace.tsx`, `FLG-069`, `FLG-071`), and re-checked `initial`, `tool_continuation`, `retry`, and `child_call` gates were delivered, reviewed, and verified ([M5 results](../development/M5_RESULTS.md)).

- **F404-2 (triage & reliability gate ready; Blocked on owner target service + disposable test account):** Technical prerequisites `B501` and `B502` are `Done` and the concrete reliability gate rubric is recorded in [`docs/product/followups/F404-2.md`](followups/F404-2.md). Remains `Blocked` (gating `B901` if built) awaiting owner selection of the single target account service (e.g. email or calendar) plus a disposable test account.

- **B504 (resolved — M5 complete):** Bounded `A11` (including live vendor verification on `generativelanguage.googleapis.com/v1beta/interactions` with `gemini-3.5-flash-lite`, `store=false`, `2` calls total within 1 Free Tier key's `500` RPD budget, `AURORA-504` cited, `local_only` excluded, follow-up `409` local isolation, and `raw_key_bytes_absent: true` in [b504-live-gemini.json](../development/evidence/b504-live-gemini.json)), `A12` (expiry, mid-workflow revocation during `diagnostics.wait`, post-flight revocation quota durability, and `/mode local` in-flight TLS socket + download abort), `A03`/`A10` (stopped engine, OOM, crash, and `AttachmentHint` `missing_capability` all staying local with zero external calls), and `A21` (prompt injection across files/memory/echoed slash commands/untrusted `Caller` channels/confined ACP/`strict_local`, plus unoffered remote `function_call` rejection even when `enable_tools=False`; `FLG-070`–`FLG-072` resolved) passed alongside `449` foundation tests, rebuilt packaged Linux x86_64 preview (`2b1602de…`, `29,949,984` bytes, `45` files), both offline desktop smokes (`ui_external_providers`, `external_offline_refused`, `ui_external_preview`, `ui_attachment_refused`, `external_secret_absent_on_disk` all `true`), and clean fresh-source check ([M5 results](../development/M5_RESULTS.md)).

- **B601–B605 (resolved — M6 complete):** Schema v16 persistent `responsibilities`, `agent_wakeups`, bounded `agent_runs` with durable `checkpoint_json` (`AgentCheckpoint`), saved `saved_permissions_json`, `agent_steerings`, `agent_notifications`, and `event_consumers` (`cursor_seq`, `FLG-008` resolved), quarantined `state = 'draft'` portability import (`FLG-073`), scheduled/filesystem/followup/manual wakeups with `.session` & exclusion ignore, burst coalescing, exponential backoff, quiet hours, and pre-inference `cursor_sha256` `skipped_unchanged` silence (`A14`, `FLG-074`), explicit `--background-service` detached mode with Linux main-thread `PR_SET_PDEATHSIG` clearing/restoration, Tauri `try_attach`/`on_window_exit`/`stop` lifecycle, strict `store.lock -> runtime.lock` leaf-lock ordering, and crash/restart `needs_reconciliation` recovery (`FLG-075`, `FLG-078`), mid-run steering with optional `invalidate_grants`, `< 1 s` pause/resume/stop & `/stop all`, bounded non-widening child delegation (`spawn_child_run` + `propose_child_run` & `[DELEGATE_CHILD]` directives), `SessionTrace` `kind == 'agent_run'`, and the dedicated `Responsibilities` desktop screen (`FLG-076`, `FLG-078`), plus `SIGUSR1` mid-decode interactive preemption, desktop CPU thread headroom (`worker_thread_count()`, `8.77×` faster `qwen3:1.7b` decode under normal desktop load), sessionless persistent-agent policy-denial auditing (`_ensure_agent_audit_session`), `O(1)` `/mode local` socket abort (`FLG-077`), and live vendor Free Tier Gemini `responsibility`-grant verification ([b605-live-gemini-agent.json](../development/evidence/b605-live-gemini-agent.json)) passed alongside `482` foundation tests (`32` M6 offline + `1` live opt-in = `33/33`), `21/21` Node UI tests, `4/4` Rust bridge tests, rebuilt packaged Linux x86_64 preview (`0b5a18c6…`, `30,117,535` bytes, `45` files), both offline desktop smokes (`ui_responsibilities: true`, `agent_local_run: true`, `ui_attachment_refused: true`, `descriptor_removed: true`), and clean fresh-source check (`465 passed, 21 skipped`; [M6 results](../development/M6_RESULTS.md)). `F404-1` and `F404-2` remain `Blocked` for later owner inspection per `OPS024`, and `B701` (M7) is `Ready`.

- **B701–B705 (resolved — M7 complete):** Schema v17 `remote_workers`, `remote_grants`, `remote_snapshots`, `remote_dispatches`, `remote_changesets`, `remote_artifacts`, `remote_sync_state`, and `remote_deletion_queue` (`MIGRATION_17`), `fyp.worker.v1` mutual-HMAC protocol (`worker_daemon.py`, `workers.py`) over pinned SSH (`StrictHostKeyChecking=yes`, fd-only `sshpass -d` / OpenSSH `SSH_ASKPASS_REQUIRE=force`, `NumberOfPasswordPrompts=1`, `allow_multiline=True` keyring/vault credentials) and pinned TLS 1.2+ (`pinned_tls_cert_sha256`, `impostor_detected` refusal, `FLG-079`, `FLG-085`), guided `vps` / `gcp_vm` / `azure_vm` cloud onboarding (`IDEA-006`) with unverified M8 profiles strictly gated as `pending_m8_verification` (`FLG-084`), separate `R12` execution classes (`allow_remote_tools` vs `allow_remote_inference`) synchronized to worker `enrollment.json`, SHA-256 outbound snapshot manifests excluding `local_only` facts, secret files, and owner-selected items with live `stale_manifest` re-check, monotonic `(dispatch_id, fencing_token)` leases (`fenced_out`), `ack_uncertain` lost-ack reconciliation (`A20`), and checkpoint-first `/agent move` + `/agent reclaim` (`FLG-080`, `FLG-085`), independent laptop-off VPS daemon execution (`E06` / VPS `A17`) with crash recovery, `command.run` workspace changeset capture, `A14` `skipped_unchanged` wakeup silence, and `A18` `waiting_input` (`missing_dependency`) honesty (`FLG-081`, `FLG-085`), resumable cursor-based event/artifact/changeset sync with SHA-256 tamper refusal, `SessionTrace` remote `job`/`changeset` visibility, portable `export`->`inspect`->`import` quarantining remote responsibilities into `'draft'` local (`portability.py`), `A19` non-destructive conflict review (`conflict_local_modified`, explicit `keep_local` / `apply_remote`), `A22`/`B306` remote deletion propagation (`pending_remote_ack` -> `acknowledged`, VPS SQLite/WAL `VACUUM` & bundle purge, truthful multi-session `DataOverview.remote_copies` in `Data.tsx`), and `A24` `/stop all` + `/remote cancel` (`cancel_requested_pending_ack` -> `confirmed_cancelled` / `lease_expired`, `FLG-082`, `FLG-083`, `FLG-085`), verified end-to-end on the owner-authorized Ubuntu 24.04.5 LTS x86_64 VPS ([b705-live-vps.json](../development/evidence/b705-live-vps.json) & [M7 results](../development/M7_RESULTS.md); `10/10` existing containers untouched, `0` public TCP ports opened, `0` residual processes/files). `B801` and `B802` (M8) are `Ready`; `F404-1` and `F404-2` remain `Blocked` per `OPS024`.

- **B801–B803 (implemented, adversarially reviewed & deterministically verified; Blocked solely on owner-supplied live GCP & Azure Linux VM targets):** Schema v18 (`MIGRATION_18`: `cloud_profile_json`, `profile_configured`, `live_verification_status`, `cost_owner`, and `worker_diagnostics`), stdlib-only Linux `/sys/class/dmi/id` platform attestation (`gcp_compute_engine` vs `azure_vm` vs `generic_linux`) with zero cloud IAM/ARM credentials and zero IMDS calls (`worker_daemon.py`), full `gcp_vm` (`deploy/gcp/`, `scripts/verify_b801_live_gcp.py`) and `azure_vm` (`deploy/azure/`, `scripts/verify_b802_live_azure.py`) validation, onboarding templates, cost/budget acknowledgement (`user_owned`), `R12` hosted-inference decoupling, and `preserve_existing_vm` lifecycle rules (`FLG-086`, `FLG-087`), plus 6-check auditable connection diagnostics (`POST /v1/workers/{id}/diagnose`, `/worker diagnose`, `/remote diagnose`), secret-safe `/worker add` across `vps` / `gcp-vm` / `azure-vm`, atomic pre-validation, mid-handoff failure recovery, `ack_uncertain` reconciliation promotion, `/stop all` remote ownership reset, `max_seconds_per_run` propagation, & cross-worker monotonic `advance_fence` handoffs (`FLG-088`, `FLG-090`, `FLG-091`), `Workers.tsx` & `Responsibilities.tsx` cloud configuration / diagnostic / target-selection / handoff UI, and [cloud worker profile documentation](CLOUD_WORKER_PROFILES.md) ([M8 results](../development/M8_RESULTS.md)). Under `OPS028` (15 November 2026), live Azure ARM inspection confirmed `0` `Microsoft.Compute/virtualMachines` in the enabled subscription (serverless Container Apps/Registry/Storage/Communication resources only), so `B801`–`B803` remain honestly `Blocked` awaiting existing SSH-reachable GCE (`FYP_LIVE_GCP_ENV`) and Azure (`FYP_LIVE_AZURE_ENV`) Linux VMs before `B904`/`B905` release acceptance, while `B901` and `B902` proceed decoupled per explicit owner direction; `F404-1` and `F404-2` remain `Blocked` per `OPS024`.

- **B901–B902 (resolved — `43/49` core B-tasks `Done`, `B903` `Ready`):** Schema v19 (`MIGRATION_19`: `external_providers.provider_kind` expanded to `('gemini', 'anthropic', 'openai_compatible')`), `AnthropicMessagesAdapter` (`POST /v1/messages`, `anthropic-version: 2023-06-01`, `x-api-key`, `thinking`+`signature` round-trip, `tool_use`/`tool_result`, cache/USD accounting, `sk-ant-*` secret redaction) and parallel `OpenAICompatibleAdapter` `tool_calls` coalescing (`FLG-092`), guided Anthropic/Gemini/OpenAI-compatible UI (`ExternalProviders.tsx`, `IDEA-005`), provider-independent grant/manifest/revocation/spend-cap/provenance checks + confined `bwrap --unshare-all` DeepSeek ACP custom-skill/tool-settings/cancellation/revision-pinning (`A09`) verification (`test_b901_providers_and_extensions.py` `4/4`), optional `scrypt` (`n=16384, r=8, p=1`) + OpenSSL `EVP_aes_256_gcm` passphrase-encrypted portable `.enc.json` exports & inspect-then-import restores (`portability.py`, `Data.tsx`, `FLG-038`), Guided setup default-on local-learning disclosure & synchronized toggle (`Onboarding.tsx`, `FLG-036`, `FLG-092`), `safeLinkDisplay` link-scheme redaction (`markdown.ts`, `FLG-011`), persistent global status strip (`main.tsx`), in-app `Troubleshooting` with 5 live readiness checks & 5 recovery playbooks (`Troubleshooting.tsx`, `IDEA-005`, `IDEA-006`), skip link + narrow-viewport wrapping `<nav>` + WCAG 2.1 AA contrast (`>= 5.48:1` minimum across all 18 evaluated pairs in [b902-ui-accessibility-review.json](../development/evidence/b902-ui-accessibility-review.json), `FLG-006`, `FLG-092`), `520 passed, 5 skipped` foundation tests, `30/30` frontend Node tests, `32/32` M0 regressions, `5/5` Rust bridge tests, rebuilt packaged Linux x86_64 preview (`467c426a…`, `32,811,727` bytes, `48` verified files), and both offline desktop smokes (`ui_global_status_strip`, `ui_onboarding_disclosure`, `ui_encrypted_export`, `ui_anthropic_provider`, `ui_troubleshooting`, `export_passphrase_absent_on_disk`, `encrypted_export_redacts_plaintext`, `export_private` all `true`; [B901 & B902 results](../development/B901_B902_RESULTS.md)). `B903` is now `Ready`.

- **B903 (resolved — `44/49` core B-tasks `Done`; `B904` `Blocked` on live M8 cloud VMs & `F404-1`):** Staged atomic native backend publication via `renameat2(RENAME_EXCHANGE)` (`build_inference.py`, `FLG-028`) + `O_DIRECTORY | O_NOFOLLOW` `dir_fd` snapshot-isolated `verify_backend()` (`native_runtime.py`, `FLG-093`) verified against active `fyp-inference` workers (`ETXTBSY` confirmed on `O_WRONLY|O_TRUNC`, `0` concurrent verify errors across `40` tight-loop swaps), deterministic reproducible `.tar.gz` archives (`SOURCE_DATE_EPOCH=1794700800`: portable preview `8947a6f1…`, `33,827,068` B, `58` verified files; rootless installer `41b5943c…`, `33,842,942` B, `reproducible_verified: true`), pure POSIX `/bin/sh` rootless lifecycle controller ([deploy/linux/install.sh](../../deploy/linux/install.sh) / `personal-assistant-ctl`: `preflight`, `verify`, `install`, `status`, `rollback --restore-backup`, disabled-by-default `enable-service`/`disable-service` per `R11`/`B603`, and `uninstall [--purge-data]` with `fyp-supervisor --check-db-state` / `--create-db-backup` `0600` pre-upgrade SQLite snapshots & `A23` fail-closed schema-downgrade guard), embedded `NOTICES/` ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)), [dependency-manifest.json](../development/evidence/b903-dependency-manifest.json) (`35` Python, `81` frontend, `450` Rust, `4` vendored components, `FLG-020` `GLIBC_2.43` ELF ABI floor, `libgcc_s.so.1` excluded), and [model-manifest.json](../development/evidence/b903-model-manifest.json) (`6` Apache-2.0 GGUF entries, `R14`), `MIN_FIREFOX_MAJOR = 128` WebDriver BiDi qualification (`browser.py`, verified on `Firefox 156.0`) and `FLG-048` AppArmor userns diagnostics (`fileworks.py`), `524 passed, 5 skipped` foundation tests (`test_b903_installer_packaging.py` `4/4`), `30/30` frontend, `32/32` M0, `5/5` Rust, clean fresh-source check (`507 passed, 22 skipped`), and both offline `bwrap --unshare-net` smokes including `--from-installer` with `qwen3:1.7b` ([m9-b903-installer-smoke.json](../development/evidence/m9-b903-installer-smoke.json) & [B903 results](../development/B903_RESULTS.md)). `B904` is now gated solely on `B801`–`B803` live cloud VMs and `F404-1` owner test-account sign-in (`B905` retains the `FLG-020`/`FLG-039`/`FLG-048` supported-platform matrix & known-limitations documentation obligation).



