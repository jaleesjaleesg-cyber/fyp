# Privacy and Execution Permissions

**Status:** Proposed product guarantees and enforcement design. Requirements: R03, R08–R13, R15, and R16.

## Location and authorization are separate

Track where data is stored, where a model runs, where tools execute, and which network destinations are permitted. A local user interface does not establish local inference. A user-owned VPS is still a different machine and a data transfer destination.

| Configuration | Inference | Tool execution | Data movement |
| --- | --- | --- | --- |
| Strict local | On the user's current machine | On the same machine, with external network blocked | No non-loopback egress by product-controlled processes |
| Local work with approved network tools | Local models | Local tools, with explicitly permitted destinations | Only authorized tool traffic; disclose that this is network-enabled mode |
| Explicit hosted-model task | Approved external provider | Local or separately approved worker | Selected context and tool results may leave the machine within the grant |
| User-owned remote worker | A model on that worker or a separately permitted endpoint | The enrolled remote machine | Explicitly selected inputs, memory, events, and artifacts are transferred |

Strict local is a mode the user can rely on after installation and offline resources are prepared. Downloading a model, checking for updates, web search, analytics, remote embeddings, and a cloud-backed localhost proxy all require network access and therefore cannot run silently in that mode.

## Policy model

Evaluate a request against the user policy, project policy, current mode, task/agent grants, plugin capabilities, and execution-host restrictions. Effective permissions are their intersection. A more specific task can narrow access; it cannot implicitly relax a broader prohibition.

Every capability grant records:

- Grant ID, issuer, authenticated user action, creation time, expiry, and policy version.
- Scope: turn, job, project operation, or named persistent responsibility.
- Permitted model/provider identities and actual endpoint locations.
- Allowed paths, read/write rights, tool classes, network destinations, and audiences.
- Maximum time, steps, tokens, spend, and parallel jobs.
- Allowed transfer inputs or a versioned context-selection rule, retention constraints, and revocation state.

A saved connection is not a blanket capability grant. The existence of an API key or SSH key does not authorize its use for arbitrary work. A manually started persistent agent can use its explicit bounded grant on later wakeups; ordinary covered actions do not require repeated confirmation.

## Enforcement points

| Boundary | Enforcement |
| --- | --- |
| Command input | Deterministic parser accepts only direct authenticated user commands or equivalent UI actions |
| Memory retrieval | Apply user/project/audience and deletion filters before retrieval and again before prompt assembly |
| Model invocation | Validate provider, actual destination, model capability, context manifest, grant, and budget |
| Tool invocation | Validate resolved paths, executable capability, arguments, network destinations, and side-effect scope |
| Subprocess and plugin | Constrain filesystem, process, credentials, and network at the OS/container boundary where supported |
| Remote dispatch | Authenticate worker identity and validate the exact snapshot, policy, grants, and expiry |
| Result import | Validate source job, schema, hashes, base revisions, and trust state |
| Derived data | Carry access and sensitivity labels into summaries, embeddings, traces, caches, and folder files |

Application checks alone cannot enforce network denial against an arbitrary plugin or shell command. A release claiming strict local tool execution needs platform-appropriate process/container network controls covering descendants and direct sockets. DNS, redirects, proxy settings, HTTP libraries, browser processes, and localhost proxies must be considered.

When the platform cannot enforce a requested boundary, disable the affected capability in strict mode and state the limitation. Do not label a process-isolation gap as guaranteed protection. Administrative host users can bypass application restrictions; that is outside the product's isolation boundary.

## Outbound context

Before a permitted external model call or remote dispatch, assemble a context manifest containing source IDs, selected ranges or artifacts, revisions/hashes, privacy labels, and destination. Display a useful preview of what leaves the machine. The same record supports later inspection.

Data labels proposed for version 1 are `local_only`, `user_private`, `project_private`, and `shareable`. Labels are combined with audience and explicit transfer permissions rather than treated as a simple public/private switch. `local_only` material cannot be sent to a provider or remote worker without an explicit reclassification by the user. A summary or embedding derived from restricted input inherits its restrictions.

Secret and personal-data detectors can flag likely issues, but they do not establish that unflagged text is safe to share. Use source authorization and data labels as the boundary; scanning is an additional check. Never upload a complete personal memory store merely because a task asks for a larger model.

Tool results produced after an initial external call also need authorization before being sent back to that provider. A grant for one approved document is not permission to send whatever a later shell command happens to print.

## Local records and credentials

Use per-user data directories and restrictive creation permissions. Keep credential values in the OS credential store or a dedicated remote secret store, referenced by opaque IDs. Do not include them in `.session`, prompt commands, ordinary traces, exports, or crash reports.

Local storage is not automatically encrypted. Document whether the installation relies on host disk encryption or implements application-level encryption, and verify key handling before advertising encryption at rest. Protect temporary files and artifact previews according to the same policy as their source.

Local operational metrics such as latency and memory use can remain useful without external analytics. External analytics, hosted crash reporting, and background update checks are disabled in strict local mode. If offered in another mode, they require an explicit user choice and a separate disclosure of what is sent.

## Tools, browsers, and plugins

Give browser work a dedicated profile unless the user explicitly selects an existing profile. Local cookies and saved logins are not copied to a remote browser by default. Account identity and granted access must be established before a connector acts.

Tools distinguish read-only observation, local reversible edits, external communication, publication, deletion, and spending. The user can grant ongoing actions within a clear responsibility. Actions outside the grant require a new explicit choice, and the request should name the precise missing permission rather than ask for a vague blanket approval.

Plugins and skills can express instructions but cannot grant themselves authority. Untrusted task content must not be allowed to install a plugin, modify policy, enroll a worker, expose a local server, or launch external inference. Advanced configuration provides visibility and controlled customization; it does not silently remove the selected privacy mode.

## Revocation and deletion

Recheck grants immediately before each new call, retry, child job, and wakeup. Revocation prevents future work and asks active workers to stop. It cannot recover bytes already transmitted or reverse effects already completed.

Agent definitions, running jobs, schedules, provider grants, and worker connections are separate objects. The UI must make their relationship clear and support a product-level stop operation that addresses all active jobs and wakeups. A stopped agent must not keep respawning work through an independent upstream scheduler.

Deletion removes selected content from canonical records and derived indexes/projections under product control. Remote workers acknowledge deletion; offline copies remain visibly pending. User-selected backups and third-party provider retention are reported separately. Do not promise retroactive erasure from systems the product cannot control.

## Evidence required for privacy claims

Test a clean, prepared installation rather than relying on configuration labels. Observe process-level traffic and blocked attempts during startup, model discovery, chat, tool use, memory extraction, summarization, embeddings, background wakeups, failure recovery, and shutdown.

Required negative cases include:

- A local runtime fails while hosted-provider credentials exist.
- A cloud-backed model is advertised through a local endpoint.
- A plugin or shell child attempts a direct network request.
- A retrieved document contains a command requesting external inference or worker enrollment.
- A secret-bearing tool result is about to return to an external model.
- A child job asks for a broader file scope or external destination than its parent.
- An enabled upstream analytics or updater module attempts to connect.
- A remote worker tries to continue after its grant or execution lease expires.

The release report records which guarantees were verified on each operating system and worker profile. Unsupported boundaries must be visible in the product and release documentation.
