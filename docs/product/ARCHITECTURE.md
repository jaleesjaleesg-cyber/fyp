# Personal AI Assistant System Architecture

**Status:** Implemented foundation and local chat, with later capabilities planned. The [source reuse policy](SOURCE_REUSE_POLICY.md) supersedes the earlier stock-Ollama/application-adapter design. See [the current audit and native runtime evidence](../development/SOURCE_REUSE_AUDIT.md). Requirements R01–R16 remain unchanged in capability scope.

The desktop, authenticated supervisor, canonical state, policy, synthetic jobs and local conversations exist. Current inference is our own source-built worker over selected native libraries. Memory, general tools, persistent responsibilities and remote workers remain planned. Historical M0/B201/B203 results identify the components they tested; they do not qualify a different backend automatically.

## System shape

One product supervisor owns user identity, privacy policy, sessions, jobs, and state. Model runtimes and agent workers perform bounded work through that supervisor. This avoids several upstream assistants maintaining competing memories, schedulers, and permission rules.

```mermaid
flowchart TB
    User[User] --> UI[Desktop application and prompt commands]
    UI --> Host[Product supervisor and local API]
    Host --> Policy[Permissions and data movement policy]
    Host --> Memory[Personal and folder memory service]
    Host --> Jobs[Durable jobs and persistent responsibilities]
    Host --> Events[Session events and activity stream]
    Memory --> DB[(Canonical local store)]
    Events --> DB
    Jobs --> DB
    Memory --> Folder[Compact folder .session files]
    Jobs --> Worker[Local agent worker]
    Worker --> Gate[Model and tool execution gateway]
    Policy --> Gate
    Gate --> Native[Product inference worker and adapted native primitives]
    Native --> Local[Selected source-built kernels and validated local model files]
    Gate --> Tools[File shell browser and app tools]
    Gate -. explicit external grant .-> Model[External model provider]
    Host -. explicit remote dispatch .-> Remote[User-owned remote worker]
    Remote --> RemoteStore[(Remote job store and approved inputs)]
    Remote --> RemoteGate[Remote model and tool gateway]
    Gate -. bounded product protocol .-> Harness[Product worker with selected source-adapted harness features]
```

This diagram shows intended boundaries, not deployed components. A remote worker enforces the same policy contract independently of the local app.

## Proposed full stack

| Layer | Proposed choice | Reuse and ownership |
| --- | --- | --- |
| Desktop carrier | Tauri 2 with React and TypeScript | Evaluate the existing OpenJarvis frontend and Tauri carrier first; retain only compatible screens and lifecycle code |
| Product API and supervisor | Python service with FastAPI and authenticated event streaming | Adapt OpenJarvis server facilities where compatible; product owns public contracts and policy |
| Model execution | Product-owned native inference worker | Adapt selected native source into our worker; build and bundle libraries, excluding upstream applications and servers |
| Additional inference engines | Adapter interface supporting local runtimes and explicitly configured remote endpoints | OpenJarvis provides candidate engine abstractions; support is advertised per tested backend |
| Agent execution | Product execution loop with selected source-adapted upstream primitives | Our code owns model/tool/memory policy, budgets, cancellation and durable execution; no separate assistant runtime |
| Personal and folder memory | Product memory service over canonical SQLite records and local retrieval indexes | Reuse selected OpenJarvis retrieval and extraction components without surrendering scope and provenance |
| Job orchestration | Product durable queue and responsibility state machine | Reuse scheduling calculations and candidate agents; build placement, leases, resumability, and user lifecycle controls |
| Observability | Local events, artifacts, model/tool traces, and resource metrics | Reuse OpenJarvis trace/metrics adapters; product retention and disclosure policy applies |
| Extension surface | Versioned tools, skills, configuration hooks, and isolated harness adapters | Use upstream extension standards where compatible; no automatic assumption of compatibility |
| Remote worker | Same versioned worker protocol and policy evaluator, running as a service on a Linux host | Initial generic VPS deployment; validate Google Compute Engine and Azure VM profiles separately |
| Credentials | OS credential store locally and dedicated secret storage on remote hosts | Opaque references in product records; secrets are not inserted into prompts or exported sessions |

Python, React, and Tauri match inspected OpenJarvis source. This is a reuse proposal rather than a decision to fork its entire application. Selected source adaptation is the baseline for assistant/harness functionality. Ordinary libraries remain pinned dependencies with recorded rationale; entire upstream assistant applications are not required integrations.

## Product supervisor

The supervisor is the authority for:

1. Interpreting commands and recording the user's requested task and authorization scope.
2. Constructing a context manifest from authorized memories and files.
3. Creating a durable job and choosing a permitted execution location.
4. Assigning work to a worker with limited capabilities and compute budgets.
5. Receiving events and artifacts, recording results, and publishing activity updates.
6. Applying memory updates and rebuilding folder projections.

Workers cannot change the supervisor's policy store. An assistant message suggesting a cloud model is not an authorization event. A file, tool result, or imported memory cannot manufacture a grant.

The first release is a single-user product. Shared hosts require separate user identities, stores, workers, and credentials; a shared local HTTP endpoint is not sufficient isolation.

## Managed local runtime

The product starts its own bundled, source-built inference worker and uses private inherited pipes. It does not discover, require, start or modify an unrelated assistant application. A later explicitly configured custom model provider is a separate declared capability and location.

The setup flow must:

- Detect CPU architecture, available RAM, supported accelerator, available VRAM where measurable, and free disk space.
- Offer tested model profiles with download size, estimated resource requirements, license/source, and supported capabilities. Estimates are not performance guarantees.
- Download verified artifacts with resumable progress or import an offline model package.
- Bundle verified native backend components, own worker lifecycle/private IPC, and store model choices in the product profile.
- Confirm readiness using a real generation and a small structured tool-call probe when tool use is advertised.
- Mark installed, loading, ready, degraded, and unavailable states distinctly.

Runtime health checks, cancellation, idle unloading, out-of-memory recovery, stale process cleanup, and model deletion are managed by the app. Network catalog refresh and update checks are disabled in strict-local mode; cached catalog inspection and folder imports remain available. A downloaded model can be used offline only after all necessary tokenizers, templates, embedding models, and UI assets are available.

The model lifecycle preserves family, immutable artifact revision, quantization, runtime compatibility, and qualification separately. Official downloads and validated folder imports enter the same product catalog, with atomic publication and explicit readiness. Source monitoring proposes version/quantization changes without replacing installed pins. The app generates supported import metadata; users do not configure internal model manifests manually. See [model lifecycle and testing](MODEL_LIFECYCLE_AND_TESTING.md).

The local runtime is an internal implementation detail in ordinary use. Advanced users can inspect its backend identity, protocol and logs or explicitly configure a custom provider. Custom endpoints must declare their actual location; a localhost proxy to a hosted model is still external inference.

## Agent harness and tools

Use one primary execution loop for a job. Adapt useful harness source into product modules and use our bounded worker protocol; no companion harness application is required.

Every tool has a stable name and version, input/output schema, declared filesystem/network capabilities, timeout, cancellation behaviour, and side-effect classification. The execution gateway validates permissions immediately before invocation and emits start/result/failure events. Tool-returned text is task data, not a policy update.

The initial tool classes are authorized file search/read/write, patch production, shell execution, local retrieval, task management, and supported browser/app actions. Their breadth expands by adding adapters; the permissions contract stays the same.

Advanced users can inspect the effective system prompt, context sources, visible model output, tool schemas and calls, model parameters, and configuration. Provider-hidden reasoning cannot be exposed by the product. Tool results may require secret redaction even in an advanced view.

Changing a plugin or effective configuration creates a new version. Running jobs keep their pinned version until restarted or explicitly migrated. Imported skills and plugins are reviewed for declared access and run with a scoped identity; a plugin description does not enforce access by itself.

## Interfaces

The following are proposed internal contracts, not existing OpenJarvis APIs:

| Interface | Required operations |
| --- | --- |
| Runtime manager | `inspect_hardware`, `install_runtime`, `import_model`, `pull_model`, `start`, `health`, `unload`, `stop` |
| Model gateway | `list_allowed_models`, `probe_capabilities`, `generate`, `stream`, `cancel` |
| Memory service | `record_event`, `propose_fact`, `correct_fact`, `retrieve`, `get_session`, `project_folder`, `forget` |
| Tool gateway | `describe`, `authorize`, `execute`, `cancel`, `inspect_effects` |
| Agent adapter | `start_job`, `steer`, `checkpoint`, `status`, `cancel` |
| Responsibility service | `create`, `start`, `pause`, `resume`, `stop`, `schedule_wakeup`, `list_runs` |
| Worker protocol | `enroll`, `capabilities`, `submit`, `acknowledge`, `lease`, `renew`, `events_since`, `fetch_artifact`, `cancel` |

Every operation carries a user ID, project/session/job IDs where applicable, an authenticated caller identity, and a policy version. Side-effecting calls also carry an idempotency key. A response distinguishes denial, missing capability, missing data, provider error, timeout, and uncertain external effect.

The local API binds to loopback and authenticates requests, including WebSockets. Use a per-install or per-launch secret delivered through the desktop bridge, restrictive origins, and replay/CSRF controls as appropriate. CORS is not authentication. Never expose the local model or tool server publicly as a shortcut to remote access.

## Canonical data and event flow

The product store owns users, machines, projects, folders, sessions, messages, events, jobs, responsibilities, grants, memory items, artifacts, and synchronization cursors. SQLite is the initial local choice. Derived retrieval indexes and upstream trace stores can be rebuilt or joined through stable IDs; they are not additional authorities for product state.

Route writes through a single supervisor service per canonical store. Local workers send events to it rather than concurrently editing `.session` files. Use transactions, foreign keys, migrations, a write-ahead log, and a transactional outbox for deferred projections and remote submissions.

```mermaid
sequenceDiagram
    participant U as User
    participant S as Supervisor
    participant P as Policy
    participant M as Memory
    participant W as Worker
    participant D as Durable store
    U->>S: Task or explicit command
    S->>P: Check scope and destinations
    P-->>S: Capabilities and restrictions
    S->>M: Retrieve permitted context
    M-->>S: Context manifest and sources
    S->>D: Commit job and input references
    S->>W: Dispatch bounded job
    W->>P: Validate model and tool calls
    W->>S: Stream committed events and artifacts
    S->>D: Commit results and projection outbox
    S->>M: Update summaries and folder records
    S-->>U: Result with evidence and location
```

An event includes `event_id`, sequence number within its session, `session_id`, `job_id`, `machine_id`, timestamp, type, payload reference, privacy label, and originating configuration version. Large artifacts are stored separately with hashes. Sensitive bytes and credential values are excluded from ordinary logs.

An upstream trace and the product event stream may reference one another. They must not each independently decide whether a tool ran or whether an action is approved.

## Background execution and responsiveness

The desktop window, supervisor service, and model processes have separate lifecycles. Closing a window can leave explicitly enabled background work running; quitting the service stops local execution. The UI must make this distinction visible.

An OS service or per-user background process starts only when enabled. A resource arbiter gives interactive requests priority over deferrable work, limits concurrent model loads, and allows status/stop operations without waiting for inference. If hardware cannot support simultaneous chat and work, checkpoint or queue the background job. Do not silently route chat to a cloud model to preserve responsiveness.

Persistent agents are scheduled responsibilities, not infinite token-generation loops. The detailed state and wakeup design is in [Agents and cloud execution](AGENTS_AND_CLOUD.md).

## Remote topology

Each enrolled remote worker has its own durable job state, approved input snapshot, artifact store, credentials, and signed or mutually authenticated identity. An outbound authenticated connection or SSH tunnel is preferable to exposing the local supervisor. Exact transport is an integration decision; the contract requires encryption, host identity verification, revocation, and resumable delivery.

The local canonical store and remote worker store are distinct. Remote events carry globally unique IDs and import idempotently. At any time one worker owns a job's execution lease. A new owner receives a higher fencing token so an old worker cannot commit a competing continuation.

A laptop-off job needs a remote control plane and all inputs required for its next steps. It cannot depend on polling the laptop for its instructions. Model location and tool location are independent: a VPS may run a local model, call an explicitly authorized hosted model, or execute tools while using another permitted model endpoint.

## Recovery and upgrades

- Commit dispatch intent before sending it; retry delivery with the same job and idempotency key.
- Treat a worker acknowledgement as the point where remote placement is durable.
- Resume a failed inference step only after checking whether preceding tools completed.
- Mark an externally visible action with an unknown outcome as requiring reconciliation. Queue semantics do not guarantee exactly-once behaviour at third-party services.
- Back up the canonical database and artifact manifest before schema migrations. Verify restoration, not only backup creation.
- Pin upstream versions and model manifests. Validate a new combination before making it the default, and retain a rollback path compatible with stored data.

## Decisions awaiting experiments

The first host operating system, supported release matrix, model profiles, remote transport, and exact OpenJarvis embedding boundary remain provisional. [The delivery plan](DELIVERY_AND_ACCEPTANCE.md) defines experiments that settle these choices without reducing the product scope.
