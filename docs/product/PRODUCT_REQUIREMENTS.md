# Personal AI Assistant Product Requirements

**Version:** 0.1. **Status:** Proposed product contract. **Owner direction:** All features from the current thoughts, excluding the superseded reference to the original documents.

## Product purpose

Give a person an assistant that belongs to their computing environment: easy to start, useful with local models, aware of their preferences and project history, able to act through tools, and transparent enough to inspect and customize. More powerful external models and user-owned remote machines extend its capabilities when the user explicitly chooses them.

Success means a user can install the product, work with it, close a conversation, and return later with the assistant able to explain what happened, where it happened, and what remains. An assigned persistent responsibility can continue without an open chat window and can continue while the computer is off if the user has explicitly placed it on an available remote worker.

## Intended users

- People who want local AI without assembling a model server, API configuration, agent framework, and memory tools themselves.
- People working across folders and projects who need reliable continuity rather than a separate forgotten chat for each task.
- Advanced users who want to inspect prompts, context, tool execution, routing, and configuration or supply their own models and plugins.
- Users with a VPS, Google Cloud, or Microsoft Azure resources who want work to continue on infrastructure they control.

## Full feature requirements

All requirements below belong to the full product. The final column identifies whether the owner requested the capability directly or whether it is an engineering requirement needed to make that capability work reliably.

| ID | Required capability and behaviour | Acceptance evidence | Origin |
| --- | --- | --- | --- |
| R01 | A unified desktop product owns setup, conversation, projects, memory, jobs, permissions, and activity. Internal dependencies must not require separate onboarding by the user. | A fresh user completes a local task in one application without configuring an API URL or launching another product manually. | Owner |
| R02 | Managed local model hosting: hardware detection, official-source catalog discovery, version and quantization selection, resumable downloads, validated folder imports, start/stop, health, streaming, model switching, and resource limits. Complete imported/downloaded variants appear in the Models UI with distinct integrity, compatibility, and readiness status. | Clean-machine installation, interrupted download recovery, automatic supported-file import without handwritten metadata, coexisting versions/quantizations, corrupt/partial artifact rejection, local tool call, and restart are demonstrated. | Owner |
| R03 | Strict local mode runs inference, embeddings, memory extraction, summarization, tools, storage, and UI assets without external connections. | A prepared installation completes a representative task and memory retrieval with zero non-loopback egress attempts from product processes. | Owner |
| R04 | Personal memory builds editable context about preferences, decisions, ongoing work, and useful facts across sessions. Facts retain provenance, scope, dates, and correction history. | A new session recalls an approved preference with its source; correcting it supersedes the old value; deleting it removes it from retrieval. | Owner |
| R05 | Folder memory creates a timestamped `.session` record in every eligible folder of an enabled workspace, recording its work history and links to detailed sessions. | Parent and child folders can explain their own activity; untouched folders show no recorded work; exclusions and write failures are visible. | Owner |
| R06 | Detailed session records have stable IDs and contain messages, actions, results, affected paths, decisions, artifacts, and unresolved work. Folder files provide compact access to this history. | Opening a folder reference reaches the correct detailed record after restart; a cross-folder task links to all affected folders without copying full logs. | Owner |
| R07 | Personal assistant capabilities include answering with project context, searching and reading authorized files, producing or editing artifacts, running permitted commands, using approved browser or app tools, and managing assigned tasks. | Representative search, edit, command, and browser/app workflows return inspectable results and actual operation status. | Owner |
| R08 | A customizable, inspectable harness exposes model settings, prompts, tool definitions, skills, context selection, action traces, logs, and versioned configuration through simple and advanced views. | A user can change a tool or prompt, see the effective configuration and effect in a trace, and restore the earlier version. | Owner |
| R09 | Intelligence-aware execution matches task needs to model capabilities, context, tools, hardware, and budgets. It can suggest a larger model and explain why. | A task needing unavailable capabilities stops or offers supported alternatives; it never silently changes privacy boundaries. | Owner |
| R10 | External closed-source models are supported through provider adapters and enabled by an explicit prompt command for a bounded turn, task, or responsibility. The user can inspect the data selected for transmission. | A manually authorized external call succeeds; the same call without its grant is blocked; expiry or revocation prevents subsequent calls. | Owner |
| R11 | Manually launched dot-style agents retain an ongoing responsibility, create bounded jobs, wait for events or time, wake to continue, accept steering, and report meaningful results or required decisions. | A responsibility survives app restart, wakes for a relevant change, remains quiet when nothing actionable changes, and can be paused or stopped. | Owner, clarified in conversation |
| R12 | Explicit prompt commands can run a job or persistent agent on a user-owned VPS, Google Cloud, or Microsoft Azure worker. Remote inference and remote tool execution can be configured separately. | A supported remote worker is enrolled and an authorized job runs there; no remote placement occurs without a grant. Each advertised provider is tested separately. | Owner |
| R13 | Approved remote work continues while the local computer is powered off. Inputs, checkpoints, results, ownership, and changes reconcile when it reconnects. | The computer is disconnected during a remote job; the worker finishes from supplied inputs; results are imported without overwriting changed local files. | Owner |
| R14 | Adapt selected established runtime, assistant, memory, tool and harness source into our implementation with recorded provenance; complete upstream applications are not required dependencies. The user sees one product rather than several loosely connected installations. | A source-pinned adaptation passes product acceptance tests with upstream applications absent; upstream identity and notices are retained where required; provenance distinguishes reused and new modules. | Owner |
| R15 | Customer privacy policy governs all inference, tools, memories, logs, connectors, plugins, and remote jobs. Policy applies to background and delegated execution as well as chat. | Denied paths and destinations remain denied in tools, subprocesses, derived summaries, plugins, retries, and child jobs. | Owner plus engineering detail |
| R16 | Export, import, backup, retention, crash recovery, and explicit deletion keep personal history portable and recoverable. | A backed-up workspace and store restore correct references; deletion reaches indexes and generated folder summaries; interrupted writes reconcile. | Engineering support for R04–R06 and R11–R13 |

## Source coverage

| Owner's thought | Requirements | Detailed design |
| --- | --- | --- |
| Personal assistant on the system | R01, R07 | [Architecture](ARCHITECTURE.md) |
| Local models out of the box, without manual Ollama/server/API setup | R02 | [Managed runtime](ARCHITECTURE.md#managed-local-runtime) |
| Can stay local without reaching external servers | R03, R15 | [Privacy](PRIVACY_AND_PERMISSIONS.md) |
| Knows the user and builds context across sessions | R04 | [Memory](MEMORY_AND_SESSIONS.md) |
| Timestamped `.session` for each directory, hierarchy, and identifiable detailed records | R05, R06 | [Folder format](MEMORY_AND_SESSIONS.md#folder-session-format) |
| Ollama model hosting plus OpenClaw assistant capabilities | R02, R07, R14 | [Reuse assessment](UPSTREAM_REUSE.md) |
| DeepSeek Harness style customization, visibility, and raw access | R08, R14 | [Harness boundary](ARCHITECTURE.md#agent-harness-and-tools) |
| More intelligence when needed, subject to privacy | R09, R10, R15 | [Model routing](AGENTS_AND_CLOUD.md#intelligence-aware-model-routing) |
| Dots, manually launched | R11 | [Persistent responsibilities](AGENTS_AND_CLOUD.md#persistent-responsibilities) |
| External closed-source models launched manually by command | R10 | [Command contract](AGENTS_AND_CLOUD.md#proposed-prompt-commands) |
| Own VPS, Google or Microsoft cloud, manually selected when the system will be off | R12, R13 | [Remote execution](AGENTS_AND_CLOUD.md#remote-execution-and-continuity) |
| Reuse OpenJarvis to assemble the full stack | R14 | [OpenJarvis assessment](UPSTREAM_REUSE.md#openjarvis-as-the-primary-foundation-candidate) |

The original-documents line is explicitly superseded. It is not an incomplete requirement or a reason to reintroduce the former screen-time product.

## Main user journeys

### Install and work locally

The user installs the application, chooses local-only use, and sees hardware and disk requirements before downloading a model or importing an offline model package. The application manages its runtime and confirms readiness with a real inference check. The user enables a workspace and asks a question about its files. The response identifies its sources and its local execution location.

No cloud account, API key, terminal command, external model call, telemetry consent, or manual runtime configuration is necessary for local use. Model weights must be present before disconnected operation can begin.

The user can choose an available model version/quantization inside the app or place a manually downloaded supported model/package in its displayed import folder. The app generates internal metadata, validates completeness/integrity/compatibility, and shows the variant with its load status. Official-source monitoring proposes updates while online; it never replaces pinned working artifacts silently and remains disabled in strict-local mode. See [the lifecycle and testing contract](MODEL_LIFECYCLE_AND_TESTING.md).

### Return to a project

The user opens a previously enabled folder and asks what happened last time. The assistant retrieves current folder and project summaries, then the relevant detailed events. It gives an account grounded in those records, including unfinished work and whether an earlier attempt succeeded. It does not present an unverified plan as a completed change.

### Run a demanding task

The assistant detects that a request exceeds the active model's capabilities or available resources. It can choose another already installed and permitted local model or explain the limitation. If an external model would help, it proposes one. Only an explicit external command creates the scoped authorization. Unapproved files and unrelated personal memory remain excluded.

### Assign an ongoing responsibility

The user explicitly starts an agent with a responsibility such as keeping a project's documentation aligned with source changes. The saved definition includes project scope, permitted actions, triggers, compute limits, and when to notify. The assistant remains available for conversation while the agent executes bounded jobs. It wakes on relevant changes or a saved follow-up time rather than consuming tokens continuously.

### Continue while the computer is off

The user selects an enrolled remote target and explicitly dispatches the responsibility. The application prepares an allowed input snapshot, shows its destination and scope, and receives a durable acknowledgement before reporting that the job has moved. The remote worker executes independently. Local file changes made since dispatch become merge conflicts or reviewable changesets when results return.

### Inspect and customize

A user opens the advanced view to inspect a session's retrieved memory, effective prompt, selected model, tool arguments and results, errors, and resource use. They can edit versioned configuration and install a compatible tool or skill within their permissions. “Raw” access means inspectable product inputs and execution records; it does not promise hidden reasoning from models that do not expose it.

## Product surfaces

| Surface | User purpose |
| --- | --- |
| Home and conversation | Talk to the assistant, steer active work, and see decisions needing attention |
| Projects and folders | Enable workspaces, inspect `.session` coverage, and recover folder context |
| Memory | Review personal facts, decisions, source references, scope, and corrections |
| Activity and sessions | Inspect running jobs, completed actions, artifacts, errors, and detailed history |
| Persistent agents | Start, configure, pause, resume, stop, and inspect ongoing responsibilities |
| Models | Install/import, switch, inspect capabilities, and manage compute use |
| Connections and workers | Configure explicit external providers, app tools, VPS, Google Cloud, and Azure targets |
| Privacy and permissions | Set local mode, file boundaries, destination permissions, and revoke grants |
| Advanced configuration | Inspect and customize prompts, tools, plugins, effective configuration, and traces |

## Quality requirements

- **Truthful status:** Distinguish queued, running, waiting, interrupted, failed, and completed work using durable evidence.
- **Responsive interaction:** Background work must not block pause, stop, status, or steering. On constrained hardware, queue or suspend heavy inference and explain the delay.
- **Traceability:** Every material action belongs to a session and job, with a model or tool identity, timestamp, policy decision, and result.
- **Recoverability:** Durable acknowledged jobs and committed events survive restart. No guarantee is made for tokens not yet committed.
- **Resource control:** Bound context, parallelism, disk growth, runtime, and external spending. Local operation still consumes electricity and hardware resources.
- **Accessibility:** Core flows work with keyboard navigation, readable text, clear focus, and status text that does not depend on colour alone.
- **Portability:** Use versioned data formats and stable IDs. A path rename must not silently create a different project identity.

## Product scope boundaries

The product does not require training a foundation model or rebuilding an inference engine. It does require an integrated experience and product-owned guarantees around memory, permissions, state, and recovery.

No universal claim is made that every local model can complete every task, that every upstream plugin works unchanged, or that all existing OpenClaw or DeepSeek Harness features are automatically inherited. Specific integrations must be enumerated and tested. Their capability classes remain in scope through the product's own interfaces.

Development tests may use explicitly authorized Colab-hosted models through a private API. Application policy/state/transport guarantees are evaluated independently of model task success. Cloud test access does not become a prerequisite for the local product or satisfy installed/offline acceptance by itself.

Voice, mobile applications, an animated mascot, team collaboration, and a public plugin marketplace are optional future product choices. They are not inferred from the dots reference. The requested always-on behaviour, local operation, remote continuity, and customization remain required.
