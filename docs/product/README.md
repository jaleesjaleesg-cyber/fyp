# Personal AI Assistant Product Documentation

**Status:** Initial product specification, version 0.1. **Date:** 8 November 2026, Asia/Karachi.

For cross-tool development, read the root [agent workflow](../../.agent), [live progress tracker](../../.progress_tracker), and [current handoff](../../.session). Record the prompt before work and the actual outcome afterward. The workflow is discoverable through [AGENTS.md](../../AGENTS.md), [.agents](../../.agents), CLAUDE.md, and GEMINI.md. Every turn ends with a proportionate review of affected app behavior and planning gaps; important findings are automatically recorded/triaged in [.flagged](../../.flagged), linked to task acceptance/follow-ups or named triggers, and summarized in the audit as `findings_review`, including no-new-findings outcomes. See [the mandatory gate](../../.agent#mandatory-end-of-turn-findings-review).

The product is one installable personal assistant that manages its own local model runtime, remembers the user and their work, records activity against the folders where it happened, and supports visible, customizable tool execution. The user can explicitly enable larger external models or move a responsibility to their own server. Persistent agents keep assigned work moving between conversations.

The complete vision is in scope. Phases sequence delivery; they do not replace the product with a chat-only or reduced feature set.

Current implementation: [source reuse audit and native worker](../development/SOURCE_REUSE_AUDIT.md). The [owner source reuse policy](SOURCE_REUSE_POLICY.md) supersedes whole-application integration proposals.

## Read the specification

| Document | Purpose |
| --- | --- |
| [Product requirements](PRODUCT_REQUIREMENTS.md) | Every requested feature, user journeys, scope, and measurable acceptance criteria |
| [System architecture](ARCHITECTURE.md) | The full stack, component boundaries, runtime management, interfaces, and deployment design |
| [Memory and folder sessions](MEMORY_AND_SESSIONS.md) | Personal context, hierarchy, `.session` files, detailed history, retrieval, and recovery |
| [Agents and cloud execution](AGENTS_AND_CLOUD.md) | Dot-style responsibilities, intelligence routing, manual commands, remote workers, and continuity |
| [Privacy and permissions](PRIVACY_AND_PERMISSIONS.md) | Local-only operation, data movement, grants, plugins, and enforceable execution boundaries |
| [Upstream reuse assessment](UPSTREAM_REUSE.md) | OpenJarvis, Ollama, OpenClaw, and DeepSeek Harness evidence and reuse decisions |
| [Delivery and acceptance](DELIVERY_AND_ACCEPTANCE.md) | Implementation phases, integration experiments, release gates, and open decisions |
| [Development plan](DEVELOPMENT_PLAN.md) | Milestone schedule, dependencies, technical deliverables, first ten working days, and development workflow |
| [Implementation backlog](DEVELOPMENT_BACKLOG.md) | 49 dependency-linked tasks, definitions of done, and requirement/acceptance coverage |
| [Folder session schema](schemas/folder-session.schema.json) | Proposed machine-readable format for folder metadata |
| [Example folder session](examples/folder.session.json) | A complete example of the proposed `.session` file |
| [Source manifest](sources.json) | Reviewed revisions, source links, and verification level |
| [Model lifecycle and testing](MODEL_LIFECYCLE_AND_TESTING.md) | Plug-and-play imports/downloads, versions/quantizations, and separate application/model test evidence |
| [Gemini Free Tier rate limits](GEMINI_FREE_TIER_LIMITS.md) | Owner-recorded Free Tier RPM/TPM/RPD rate limits across Gemini 3.x/4.x, Live API, Gemma 4, embeddings, and grounding tools (`IDEA-005`) |
| [M0 component and packaging decision](../development/M0_COMPONENT_DECISION.md) | Selected baseline, actual desktop/native/VPS probes, build responsibilities and revised forecast |
| [M1 implementation results](../development/M1_RESULTS.md) | Implemented desktop/service, durable jobs and scoped permissions; 55 tests, native offline smoke and next phase |
| [B201 managed runtime results](../development/B201_RESULTS.md) | Owned pinned Ollama, hardware inspection, health vs real-answer readiness, crash handling, read-only external runtime detection; real and packaged offline evidence |
| [B203 local conversation results](../development/B203_RESULTS.md) | Durable streamed chat from the owned local engine, stop/failure/restart handling, migration v2, chat screen, interim UI review |
| [B301 detailed history](../development/B301_RESULTS.md) | Canonical session events, action/artifact references and cross-folder history |
| [B302 workspace coverage](../development/B302_RESULTS.md) | Registered folders, projections, reconciliation and coverage |
| [B303 scoped context](../development/B303_RESULTS.md) | Authorized retrieval, exact native token budgets and inspectable manifests |
| [B304 personal facts](../development/B304_RESULTS.md) | Local proposals, owner confirmation, correction, forgetting and future-context suppression; management UI remains B305 |
| [M5 implementation results](../development/M5_RESULTS.md) | Explicit external intelligence (`B501`–`B504`), Gemini Free Tier live verification, scoped grants, outbound manifests, and `/mode local` abort |
| [M6 implementation results](../development/M6_RESULTS.md) | Persistent local agents (`B601`–`B605`), `draft`→`start` responsibilities, unchanged-state silence, explicit `--background-service`, steering, `/stop all`, and live Gemini agent verification |
| [M7 implementation results](../development/M7_RESULTS.md) | Remote execution on a VPS (`B701`–`B705`), `fyp.worker.v1` mutual-HMAC SSH/TLS worker protocol, snapshot manifests, fencing, laptop-off continuity (`E06`), resumable sync, conflict review, remote deletion propagation, and live Ubuntu 24.04.5 LTS VPS verification |
| [Cloud worker profiles](CLOUD_WORKER_PROFILES.md) | Side-by-side specification of user-owned `vps`, `gcp_vm`, and `azure_vm` worker profiles, DMI attestation, ingress modes, `R12` separation, cost/lifecycle rules, 6-check diagnostics, and manual fenced movement |
| [M8 implementation results](../development/M8_RESULTS.md) | Google Cloud & Microsoft Azure worker profiles (`B801`–`B803`), schema v18, DMI attestation, 6-check diagnostics, `/worker add`, cross-worker fenced movement, packaged desktop smokes, and live-VM gate status |
| [B901 & B902 implementation results](../development/B901_B902_RESULTS.md) | Anthropic Claude Messages v1 adapter & confined extension compatibility (`B901`, schema v19), AES-256-GCM passphrase-encrypted exports (`FLG-038`), Guided setup learning disclosure (`FLG-036`), global status strip, WCAG AA contrast (`FLG-006`), safe Markdown link redaction (`FLG-011`), and in-app Troubleshooting (`B902`) |
| [Third-party notices](THIRD_PARTY_NOTICES.md) | Retained licenses, upstream revisions, local patch attributions, and curated GGUF model provenance (`R14`, `B903`) |
| [B903 implementation results](../development/B903_RESULTS.md) | Reproducible Linux `x86_64` rootless installer (`41b5943c…`) & disabled-by-default `systemd --user` unit, `renameat2(RENAME_EXCHANGE)` + `dir_fd` atomic backend publication (`FLG-028`, `FLG-093`), ELF `GLIBC` ABI manifest (`FLG-020`), Firefox `>= 128` BiDi & AppArmor `bwrap` diagnostics (`FLG-048`), and `A23` rollback schema-downgrade guard |
| [Development commands](../development/DEVELOPMENT.md) | Private bootstrap, generated contracts, checks, preview build and smoke test |

## Requirements authority

The source is [the owner's thoughts](../../what_i_have_in_mind/thouhgts), with these later directions taking precedence:

1. Ignore the original proposal and documents; build the idea in the thoughts.
2. Include all features in those thoughts.
3. Investigate OpenJarvis and reuse established components where they fit.
4. “Dots” means an always-on agent, referencing ChatGPT dots.

The note about importing features from the original documents is superseded by direction 1. Screen-time tracking, coaching, gamification, and iPhone screenshot parsing are therefore not requirements here. The current source file is preserved unchanged.

## Product decisions in this draft

- Deliver one product identity, installer, conversation surface, memory system, permissions system, and activity view.
- Use OpenJarvis as the primary foundation candidate behind product-owned interfaces. Reuse Ollama for model execution. Evaluate OpenClaw and DeepSeek Harness as optional capability adapters; avoid making three independent assistants compete for control.
- Keep strict local operation available. External inference and remote execution are separate choices, each initiated by an explicit user command.
- Store detailed records centrally. Give each eligible folder a compact, timestamped `.session` file linked to those records by stable IDs.
- Treat dot-style agents as persistent responsibilities with durable jobs and wakeups. Starting one does not authorize cloud access.
- Keep the conversational assistant responsive while bounded background jobs run, subject to hardware limits.

These are proposed engineering decisions. They are not claims that integrations have already been built or validated.

## Evidence boundary

The initial documentation review inspected source, configuration, and test-file presence at the revisions in [the source manifest](sources.json); it did not execute those components. Subsequent M0 experiments installed pinned OpenJarvis components and a private Ollama runtime, downloaded models, and exercised real local/cloud inference and native retrieval. Read [M0 results](../development/M0_RESULTS.md) for actual successes, failures, and boundaries. The product is partly implemented; the full delivery and acceptance matrix remains incomplete. Consult [the live tracker](../../.progress_tracker) and [current handoff](../../.session) for verified current status rather than treating this historical source review as implementation evidence.

ChatGPT dots are a behavioural reference, not a bundled component or an assumed reusable implementation. Official documentation describes cloud-based continuity and background work; this product supplies its own local-first execution design. See the [official dots guide](https://learn.chatgpt.com/docs/dots).

## How to review

Read the requirements first, then the memory and agent documents. The main implementation decisions to revisit after technical experiments are the exact OpenJarvis integration boundary, first release operating systems, and which external harness adapters provide enough benefit to ship. None of these removes a requested capability from the full product.
