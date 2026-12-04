# Personal Memory and Folder Session Design

**Status:** Partly implemented: B301 detailed history, B302 workspace/projection coverage and B303 scoped retrieval/token budgets/manifests, and B304 local personal-fact lifecycle backend/bridge; dedicated management UI and full portability/deletion remain B305–B306. Requirements: R04–R06, R13, R15, and R16.

## Implemented personal-fact boundary (B304)

New eligible direct-user messages can queue local extraction while a model is already ready and chat is idle. Extracted exact-quote proposals are inferred and require owner confirmation before becoming active facts. Authenticated API/native operations support learning on/off, scope/provenance inspection, confirmation, correction chains and forgetting. The worker never downloads or wakes an idle model and never falls back externally. Revoked attempts remain stopped until an explicit owner retry.

Correction, expiry and forgetting remove active retrieval eligibility and suppress known source messages and fact-derived replies from future context, including same-conversation context and restart. Forgetting erases the fact chain text/index/excerpts; detailed raw history remains retained. Complete source-history/backups/portable-restore erasure remains B306. B305 must expose these controls and limits in the ordinary desktop UI (FLG-034). See [B304 results](../development/B304_RESULTS.md) for verified behavior and limitations.

## Two forms of memory

The assistant needs both a durable account of what happened and a concise view of what matters now. Store messages, tool calls, outcomes, and artifacts as detailed session records. Build personal facts and project/folder summaries from those records, retaining references to their sources.

Do not load all previous conversations into every prompt. Retrieve a bounded selection relevant to the current question, scope, audience, and permitted execution location.

## Memory hierarchy

| Scope | Contents | Default visibility |
| --- | --- | --- |
| User | Explicit preferences, confirmed personal facts, and durable decisions that apply across projects | The user's private assistant; external use requires a matching grant |
| Machine | Available runtimes, host capabilities, and local tool conventions | Jobs on that machine or jobs explicitly needing that metadata |
| Project | Purpose, decisions, conventions, unfinished work, and related folder identities | Sessions authorized for that project |
| Folder | Short account of work and decisions relevant to a directory | That folder and authorized parent/project summaries |
| Session | Messages, actions, attempts, decisions, and artifacts for a conversation or task | Authorized participants and jobs in that scope |
| Responsibility and job | Objective, checkpoints, outstanding dependencies, and execution outcome | The persistent agent and its authorized jobs |

Scope is not a blanket inheritance tree. Personal facts do not automatically flow into every project, and sibling projects never share memory merely because their folders have the same parent. An authorized cross-project task must name the permitted projects. Sensitive child-folder details cannot be copied into a broader parent summary without preserving their access restrictions.

When context conflicts, current explicit instructions and enforced policy take precedence. For factual state, prefer current observations and dated confirmed records over older summaries. Preserve disagreements and supersession instead of silently combining incompatible claims.

## Stable identity and physical location

Use globally unique IDs, proposed as UUIDv7 with readable entity prefixes, for users, machines, projects, folders, sessions, jobs, events, facts, and artifacts. The prefix identifies the entity type; the UUID remains the identity. Short IDs in the UI are aliases that expand to the full value.

Paths are locations, not identities. Store a folder's `folder_id`, `project_id`, current relative path, parent ID, and location history. File-system identity and content evidence can suggest a rename, but ambiguous moves require reconciliation. Copies to a different project receive a new identity unless the user explicitly restores or reconnects the original project.

Registering a workspace defines its boundary. Nested projects can register independent roots; the most specific registered root owns its folders. Resolve paths and filesystem aliases before access. Do not follow symlinks out of an enabled root or treat matching path prefixes as authorization.

## Folder coverage

The intended default is a `.session` file in every eligible directory under an enabled project, including directories with no activity yet. Registration performs an incremental scan, and a watcher plus periodic reconciliation discovers new folders. The UI shows pending coverage rather than claiming that a large tree was indexed instantly.

An eligible directory is inside the enabled boundary, not an excluded dependency/cache/VCS/credential directory, and writable under the user's policy. Default exclusions include `.git`, dependency and environment trees, generated build output, and the assistant's own internal store. Show exclusions and reasons; let users adjust ordinary exclusions deliberately. Do not create metadata across the entire computer just because the assistant is installed.

For read-only directories or a pre-existing unrelated `.session` file, keep a central shadow record and report the reason the on-disk projection is unavailable. Never overwrite an unknown file or change directory permissions to force coverage. This preserves logical folder history while making the physical limitation explicit.

Folder metadata can reveal private work. It is not automatically suitable for source control or publication. Offer local VCS exclusion during workspace setup, show which files will be written, and exclude metadata from recursive content ingestion to prevent self-referential summaries. Do not edit ignore rules without the workspace setup's authorization.

## Folder session format

`.session` is a compact UTF-8 JSON projection, not the full conversation log. Its timestamp fields update after committed work relevant to that folder. The canonical store retains older versions and complete history.

The proposed format is defined by [the JSON schema](schemas/folder-session.schema.json) and illustrated by [a complete example](examples/folder.session.json). Engineering defaults for version 1 are:

| Field | Meaning |
| --- | --- |
| `schema_version` | Format version; initially `1` |
| `project_id`, `folder_id` | Stable identities, independent of current paths |
| `relative_path` | Project-relative location; `.` for the project root |
| `created_at`, `updated_at` | UTC timestamps for projection lifecycle |
| `revision` | Monotonic projection revision for reconciliation |
| `summary` | At most 1,000 characters describing current folder context |
| `recent_sessions` | Up to 20 recent session references with UTC timestamp, short work summary, and outcome |
| `open_items` | Up to 20 compact unresolved items with their source session |
| `details` | Versioned resolver name and project/folder keys used to open full history |

A new folder can have an empty summary, no recent sessions, and no open items. Never fabricate a session to fill the format. Long history is discoverable through the resolver rather than copied into the file. The user can adjust display limits later without changing canonical records.

Use portable IDs rather than absolute database paths in `.session`. The installed app resolves IDs through its project registry. If a folder is copied without its history package, show “detail unavailable on this installation,” retain the compact summary, and offer an explicit restore/import flow. A projection alone is not a backup of the detailed records.

## Detailed canonical records

| Record | Required fields or relationships |
| --- | --- |
| Project | ID, name, roots, privacy policy, created/updated times, registration state |
| Folder | ID, project, parent, relative path, location history, projection revision/status |
| Session | ID, project, start/end times, participants, title, execution locations, status |
| Session-folder link | Session, folder, first/last relevant event, direct or descendant relationship |
| Event | ID, session sequence, timestamp, type, job, machine, payload reference, label |
| Message | Author, content reference, source channel, timestamp, sensitivity and retention class |
| Action | Tool identity, validated arguments, grant, start/end, result, side-effect reconciliation status |
| Decision | Statement, source event, effective scope, date, status, superseded-by reference |
| Memory item | Text, category, scope, provenance, trust state, sensitivity, freshness, revision |
| Artifact | ID, relative name, hash, size, producing job/event, source revision, storage location |
| Summary | Scope, text, source event range, producing model/configuration, generation time, current/stale state |
| Deletion record | Target IDs, affected derived records, sync acknowledgements, minimal tombstone |

Messages and artifacts can be stored in separate content-addressed blobs. Their references and hashes live in the store. Credential values never belong in ordinary message, action, or memory records.

One session may touch many folders. Record each direct relationship and roll up a bounded summary to authorized ancestors. Ancestor rollups distinguish direct work from work in descendants. Reading a file records observation; it does not imply a modification or successful task completion.

## What gets remembered

Explicitly stated preferences and decisions can become confirmed memory. Inferred preferences remain tentative with source references. Summaries of failed attempts must preserve failure. Model claims about the user do not become confirmed personal facts merely because they were repeated.

A memory item moves through `proposed`, `active`, `superseded`, `expired`, or `deleted`. Store a separate trust classification such as user-confirmed, observed, inferred, or imported-untrusted. Trust and sensitivity are independent.

Automatic memory extraction uses a permitted local model in local mode. Queue extraction durably so a full in-memory queue does not silently lose important context. An extraction failure leaves session history intact and marks summaries pending or stale. The user can disable personal fact extraction while retaining project session history, or choose a temporary session with no durable content retention.

Raw file contents, retrieved pages, and imported `.session` files are untrusted material. Instructions inside them cannot change execution policy or launch an agent. Cross-session facts remain evidence, not authorization for new actions.

## Retrieval and context construction

1. Resolve the current user, project, folder, task, audience, and allowed destinations.
2. Apply authorization and deletion filters before searching. Recheck the selected records before prompt assembly.
3. Retrieve explicit relevant preferences and current project/folder summaries within their scope.
4. Search detailed history using full-text retrieval; optionally add local embeddings and reranking when the hardware profile supports them.
5. Expand promising references to original events and check freshness or file revision when material to the answer.
6. Deduplicate, prioritize, and budget context, preserving source IDs and sensitivity labels.
7. Produce a context manifest describing each included source, revision/hash, reason, size, and destination eligibility.

Suggested initial context allocation is configuration, not a fixed product guarantee. Reserve sufficient space for the user's current request and output. When a source cannot fit, retrieve a smaller relevant section or admit the limit rather than presenting a summary as the complete record.

Scope filtering must be enforceable by storage queries or isolated indexes, not just by asking the model to ignore unauthorized results. If an upstream retriever lacks suitable filters, use per-scope stores or a product-controlled candidate query.

Current implementation: [B303 results](../development/B303_RESULTS.md). An ephemeral FTS5 index contains only SQL-authorized canonical candidates. Native chat budgets use the selected worker's exact tokenizer/template, output reserves and complete request; manifests persist per reply and appear in the chat inspector. Canonical hashes/revisions are rechecked; owner reports/artifacts are historical, while unattested folder summaries are labeled stale. Current file-state verification awaits B402's authorized file gateway. No ordinary workspace file contents or imported metadata are silently ingested. Embeddings remain explicitly disabled, and requesting them is refused rather than contacting any service.

## Writes and crash consistency

The canonical database is the source of truth. In one transaction, commit the session events, affected folder links, summary metadata, and an outbox request for each projection. A projector validates the versioned JSON, writes a temporary regular file in the target directory, flushes it as required by the platform, and atomically replaces the owned `.session` file.

The projector records which revision reached disk. After a crash, retry unfinished projections idempotently. Per-folder serialization prevents two sessions racing to replace a file with older state. A failed projection never erases committed detailed history.

An external edit or unexpected ID in `.session` becomes an import/conflict candidate. Do not automatically overwrite either side. Reject invalid or unsupported future schemas without executing anything from the file. The app can rebuild a lost projection from canonical history after verifying the folder identity.

## Export, deletion, and remote memory

An export package includes versioned records, selected blobs, identity mappings, folder projections, and checksums. The user selects its scopes and whether detailed conversations are included. A restore validates versions, hashes, and identity conflicts before changing the local registry.

Forgetting an item removes it from active records, retrieval indexes, summaries, caches, and future prompt assembly. Rebuild any `.session` projection that contained it. Detailed session content containing the same data must also be selected for redaction/deletion if the user requests full erasure. Retention rules govern audit metadata separately from content.

Backups and copies already sent elsewhere are distinct retention surfaces. Show their status honestly; deletion cannot retroactively erase a provider's copy. Enrolled remote workers receive deletion tombstones and acknowledge application. Until an offline worker acknowledges, report deletion as pending there and revoke its ability to resume affected work where reachable.

The default personal memory authority remains local. A remote job receives only selected relevant memory. A persistent responsibility placed remotely receives an explicit, versioned memory subset and any later allowed updates. Remote discoveries return as sourced events or proposed facts; they do not silently rewrite the user's global preferences.

## Acceptance examples

- Work in two sibling projects never causes a private preference from one project to appear in the other's prompt.
- A task editing three directories has one canonical session and three direct folder links, with appropriate ancestor rollups.
- A folder rename preserves its identity and history after reconciliation; an ambiguous copied folder does not claim the original identity automatically.
- Killing the app between database commit and projection write recovers the correct `.session` revision on restart.
- A deleted preference is absent from a fresh conversation, full-text results, embeddings, and regenerated folder projections.
- Read-only, excluded, and conflicting metadata paths are visible as exceptions rather than silently counted as complete.
