# Product development environment

Product code is separate from M0 probes: `apps/desktop` contains React/Tauri, `services/supervisor` owns state/policy/jobs/API, `packages/contracts` owns versioned schemas, and future worker/adapters have separate boundaries. Experiments and private credentials are not installed as product dependencies.

Before ending any work turn, follow the [mandatory findings review](../../.agent#mandatory-end-of-turn-findings-review): review affected behavior and adjacent risks, automatically record important new or meaningfully resolved findings in [.flagged](../../.flagged), link task/plan obligations, and record `findings_review` with evidence and limits or `No new important findings`. This documentation workflow does not require a full runtime test suite for documentation-only edits.

Current development target: Linux x86_64. Prerequisites: a system Python 3.11+ to run the bootstrap script and an installed `uv` executable. Rust/native desktop build prerequisites are separate; the fast environment/check path needs no compiler, model, cloud account or M0 checkout.

```bash
python3 scripts/dev.py bootstrap
python3 scripts/dev.py check
python3 scripts/check_fresh_source.py
```

Bootstrap verifies the pinned official Node archive from `toolchains.json`, installs private npm and an isolated pinned Python environment, uses `uv.lock` and `npm ci`, and disables npm lifecycle scripts. Runtime files/caches live under ignored `.local/dev/`; no global Python/Node packages, model runtimes, public endpoints or background agents are installed. Initial acquisition needs network access. Existing global uv is the bootstrap prerequisite; it is not installed or upgraded automatically.

The initial lock generation is an explicit maintainer action: `python3 scripts/dev.py bootstrap --refresh-locks`. Ordinary bootstrap never updates locks. Python workspace packages install editable in the private environment. Root uv and frontend npm lockfiles are source-controlled inputs, not hand-edited deployment state.

The clean-source checker copies source and locks into a new ignored directory, excludes every `.local`, `.venv`, `node_modules`, build output and M0 runtime, then independently bootstraps and runs checks. It preserves its private log and writes a public success/failure summary. This tests fresh-source setup without relying on another project's environment; it does not claim installer acceptance or a byte-reproducible native release build.

Commands `python3 scripts/dev.py frontend` and `python3 scripts/dev.py supervisor` run the implemented development entry points. The browser-only frontend has no implicit owner credential or service connection; the native desktop bridge owns the authenticated product connection.

## M1 desktop and local service

M1 is implemented; see [verified results and limitations](M1_RESULTS.md). The supervisor command starts a private development profile, binds an ephemeral loopback port and writes its credential to the ignored profile descriptor. Do not copy that descriptor into source, screenshots or support output. Stop the foreground command when finished. The frontend command serves a disconnected visual preview; the real authenticated connection is available through the native desktop bridge.

Canonical contracts live in `packages/contracts/src/fyp_contracts/models.py`. After changing them:

```bash
.local/dev/venv/bin/python scripts/export_contracts.py
python3 - <<'PY'
import sys
sys.path.insert(0, 'scripts')
import dev
dev.npm('run', 'contracts')
PY
python3 scripts/dev.py check
```

`check` refuses stale JSON Schema/TypeScript projections, then runs foundation tests, the frontend build, and existing engineering regressions. Bootstrap uses the pinned compatible Python if installed, otherwise uv's managed acquisition is configured under `.local/dev/python`; virtual environments and package caches are private to the project. Initial dependency acquisition requires network access.

To build the unsigned Linux preview with the private SDK from [the packaging experiment](../../experiments/packaging/README.md):

```bash
python3 scripts/build_desktop.py
python3 scripts/smoke_desktop.py
```

The builder uses locked npm/uv/Cargo dependencies, freezes the real service, embeds the frontend and writes `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`. Extract that archive and launch `personal-assistant/bin/fyp-desktop` on the qualified Linux desktop. A normal launch stores state in the app's platform data directory. `--profile /absolute/private/directory` selects a separate test profile. Never open the same profile concurrently. No model is bundled or required for local checks.

The smoke command uses fresh extraction, a disposable profile, a network namespace and hidden source/development Python. It exercises the actual native bridge, restart/recovery and cancellation, preserves a private log, and writes public boolean evidence. It requires the compatible display/runtime environment and `bwrap`; it is not a portable clean-machine acceptance test.

## Managed local engine (B201)

See [B201 results](B201_RESULTS.md). The supervisor manages the pinned Ollama engine. It looks for a verified runtime at `<profile>/runtime/engine` and models at `<profile>/models` unless `--runtime-home`/`--models-dir` are given (absolute paths; the desktop forwards the same flags). Runtime provisioning into a profile is not implemented yet, so a fresh profile shows `not_installed`.

`python3 scripts/dev.py supervisor` automatically uses the verified private M0 runtime and model store under `.local/m0/` when present (read-through; nothing is pulled or pruned). `--no-runtime-autostart` disables the start-and-check at launch. Runtime logs and its private home live under `<profile>/runtime/`.

`tests/foundation/test_real_runtime.py` runs the real engine and model when `.local/m0/runtime` and the qwen3 model exist, and is skipped otherwise (for example in fresh-source copies). It needs a few GB of free memory for `qwen3:1.7b` on CPU. Set `FYP_WRITE_EVIDENCE=1` to refresh `docs/development/evidence/b201-real-runtime.json`.

`python3 scripts/smoke_desktop.py` supplies the private runtime/model store read-only to the packaged app when present and then requires a real offline answer and a clean stop; add `--no-runtime` to test the `not_installed` path.

## Local conversations (B203)

See [B203 results](B203_RESULTS.md). Chat is the default desktop screen. Sending needs the engine in `ready` state (a real answer check passed); otherwise the API returns `engine_not_ready` and stores nothing. B203 introduced schema v2; opening a v1 profile writes a `canonical.sqlite.before-v2-<id>` backup next to it first.

`tests/foundation/test_conversations.py` uses the shared engine test double in `tests/foundation/engine_stub.py` (fixtures in `conftest.py`). The real-model conversation test lives in `test_real_runtime.py`; `FYP_WRITE_EVIDENCE=1` refreshes `docs/development/evidence/b203-real-conversation.json`. With the runtime supplied, `scripts/smoke_desktop.py` also requires a chat reply, a stopped reply and four persisted messages through the native bridge.


## Current native backend (supersedes the stock-runtime development path)

Read [the source reuse policy](../product/SOURCE_REUSE_POLICY.md) and [current audit](SOURCE_REUSE_AUDIT.md). Run `python3 scripts/build_inference.py` to compile our private-pipe worker from the vendored, hash-pinned native components. CMake, Ninja and a C/C++ compiler are build prerequisites; no upstream application, downloaded source or inference server is needed. Current native build is CPU-only and requires GLIBC 2.43 on the qualified Fedora target. Rebuild/qualify on other target platforms.

`python3 scripts/build_desktop.py` builds/bundles the backend automatically. A normal extracted desktop uses the bundled backend and its own profile model store. Drop supported GGUF files into the profile's imports folder; the app validates and registers stable files automatically. The current Models screen also offers the small pinned official catalog, source checks, delete and Use/readiness. Broader discovered-version selection is still B202 work. No inference model weights are bundled in the preview.

For development, `python3 scripts/dev.py supervisor` may use only the prepared M0 **model weights** as a read-only override. It never starts the M0 Ollama executable. A normal profile has a writable independent model store. `--runtime-home` now points to a verified build of our native backend, not an Ollama installation. Foreign application paths are not fallback candidates.

`dev.py check` includes the application-boundary guard, foundation/integration tests, canonical contract drift, frontend typecheck/build, three frontend retry/draft checks and existing engineering regressions. Some historical transport tests explicitly use `experiments/legacy_ollama`; they are comparison tests, not current backend qualification. Prepared real-engine tests skip when private weights/build assets are absent in clean copies. See the audit for exact passing/skip counts and evidence.


## Native CUDA and model library

`python3 scripts/build_inference.py --cuda --cuda-architectures native --jobs 8` builds the CUDA worker plus our CPU fallback on a host with the NVIDIA toolkit. `python3 scripts/build_desktop.py --cuda --cuda-architectures native` bundles that target. Standard CPU builds remain available without CUDA. Do not copy the Fedora GLIBC 2.43 executable to Colab: build the same recorded source on that target.

`python3 scripts/native_colab.py --ttl 7200 --jobs 8` reproduces the bounded own-worker qualification using the existing authorized Colab CLI login. It uploads selected source/public pins, creates a unique owned G4 session, builds the native backend and locked Python 3.11 supervisor environment, validates pinned weights, runs GPU/hybrid/CPU fallback/tool probes and the real product library API workflow, downloads reports and stops its session. Private connection/control state remains in `.local/native-cloud/`; no Drive or unrelated files are used.

In Models, choose Auto/GPU/CPU, device, layer count and context; save, then check answers. Saving unloads the current model. Downloads/imports never depend on the selected compute backend. Review an official repository/tag to pin an immutable version before downloading, or place a stable GGUF file / supported `.fypmodel` folder into the displayed import directory. Source monitoring is optional and pauses in strict-local mode; checks never replace installed versions.

Details and measurements: [B202/CUDA results](B202_CUDA_RESULTS.md). General product tool execution, broader accelerator targets and full release acceptance remain later milestones.

## Canonical detailed history (B301)

See [B301 implementation, verification and limits](B301_RESULTS.md).

B301 introduced checked **schema v3**. Opening a v2 profile creates a private, never-overwritten `*.before-v3-<id>` SQLite backup, preserves existing identities/events, and advances the actual SQLite version. The interrupted draft that had already applied checked v3 tables while retaining version 2 is recovered without replacing records. New identities use UUIDv7; old UUIDv4 identities remain unchanged, including prefixed references. Nested transactions use savepoints so a caught nested failure cannot commit partial history.

`/v1/history/projects`, `/v1/history/folders` and `/v1/history/sessions` create logical history namespaces, relative folder labels and detailed sessions. These endpoints do **not** register disk roots, grant filesystem access, enumerate folders or create `.session` files. Workspace registration/projections are B302. `GET /v1/history/sessions/{id}` returns canonical events, messages, action reports, folder links, decisions, unresolved items and artifact references. Event pages use `after` (session sequence) and `limit` (1–256); `events_after` and `has_more_events` describe continuation. `GET /v1/history/sessions?project_id=<id>` selects one owner's project.

`POST /v1/history/actions` accepts an authenticated owner's **report**, not a tool command. `record_source=owner_report` and `execution_timing_verified=false` distinguish it from the real generation/job events captured directly from the supervisor. The report's timestamps are receipt times; modification/execution reports retain `side_effect_status=uncertain`. Reports require an idempotency key, cannot mint a grant, execute an operation, read an arbitrary file or attach another project's folders. Actual tool execution and its grant/result linkage remain B401/B402.

Each report can name several already-registered relative folder labels in its selected project. Direct work and ancestor rollups share one canonical session; a shared ancestor counts one attempt once. Ancestor summaries contain no child report text. Observing a file does not increment completed modification counts. Failure/success counters retain failed attempts, and an overall `succeeded` report cannot conceal a previous failed/cancelled/interrupted attempt (`mixed` is available). Optional text artifacts are stored through canonical source events with their actual UTF-8 byte size and SHA-256; fetching an artifact verifies that content again. Artifacts are data and are never executed or resolved as arbitrary local paths.

Real chat and synthetic job transitions create/update detailed history in the same transaction as their existing durable events. Conversation summaries expose `session_id` and `project_id`; new conversations may select an existing project/folder label. A conversation's project scope cannot be changed by a later message. Temporary-session, filesystem-target, extraction, embedding and retention options from the unfinished draft are explicitly refused until their implementing tasks land, rather than silently storing private content or claiming they work.

Native bridge operations are `history_project`, `history_folder`, `history_create`, `history_record`, `history_sessions`, `history_detail`, `history_finish` and `history_artifact`. B305 will add the user-facing history/memory screens. Run `pytest tests/foundation/test_history.py` inside the private environment for real SQLite/file-work/restart/API checks plus the prepared real-native-model case. The packaged offline smoke additionally exercises cross-folder reports, artifact verification and history lookup after a supervisor restart through the actual WebKit→Rust→frozen-service bridge.


## Enabled workspaces and folder projections (B302)

See [B302 implementation, verification and limits](B302_RESULTS.md). B302 introduced checked schema v4; upgrades preserve private pre-v4 backups. Workspace setup is available through the authenticated API/native bridge; its dedicated screen is B305 work.

An owner registers an absolute existing root using `POST /v1/workspaces` (`name`, `root_path`, optional logical `project_id`, optional exclusions and explicit `configure_vcs_exclude`). Registration returns pending scan state; it does not ingest file contents. `GET /v1/workspaces/{project_id}?offset=0&limit=200` reports whole-project coverage and a bounded folder page. `POST .../rescan`, `.../exclusions` and `.../control` (`paused`) steer coverage. `GET /v1/folders/{folder_id}/projection` inspects the central shadow and disk status.

A polling watcher scans incrementally while the supervisor is open. It preserves foreign `.session` files, rejects aliases/identity changes, respects nested roots and protected exclusions, and reports actual read-only/conflict/pending states. Do not register this repository merely to test the feature: its root `.session` is the owner's unrelated control file and must remain untouched. Use disposable fixture directories; the actual extracted desktop smoke does so automatically.

Projection requests commit with canonical folder/history writes. Durably named, inode-attested private staging, validation, fsync, ownership/hash checks and outbox reconciliation recover before/after-publication process exits. Stage or finish all owned native tests before rebuilding the preview (FLG-028); the builder still cannot replace an executable in use.


## Scoped retrieval and context (B303)

See [B303 results](B303_RESULTS.md). The current native worker supports count-only tokenization through its private pipe; chat reserves output, preserves the current request and stores an inspectable source/budget manifest in SQLite v5. Retrieval searches only authorized canonical candidates in an ephemeral FTS5 index. `POST /v1/memory/query` works without a loaded model; `GET /v1/messages/{message_id}/context` and conversation `latest_manifest` inspect saved contexts. Embeddings are explicitly disabled. Workspace files are not ingested; stored reports do not attest their current contents. Keep native tests serial and finish them before rebuilding the backend.


## Personal facts and extraction (B304)

See [B304 results](B304_RESULTS.md). Current canonical schema is **v6**, with private pre-upgrade backups and checked migration ledgers. `GET/POST /v1/memory/facts`, fact `confirm`/`correct`/`forget` mutations, and `/v1/memory/extractions` with explicit retry are authenticated owner operations. Mutations require idempotency keys; edits require expected revisions. Native bridge names and request contracts are listed in the result report and generated contracts.

`personal_fact_extraction` in `/v1/settings` controls local learning. Eligible new direct-user messages enqueue bounded, exact-quote inferred proposals; an owner must confirm them. The queue drains only with an already-ready local model, yields to chat, survives restart and preserves grant revocation. It does not wake an unloaded model or authorize external inference. Embeddings remain disabled. Correction/forgetting suppresses known source/derived context, while full raw-history and backup erasure remains B306. Ordinary management controls are B305 work.

Run `python3 scripts/dev.py check`, then `python3 scripts/build_desktop.py` after native tests finish. Verify the extracted archive serially with `python3 scripts/smoke_desktop.py --output docs/development/evidence/b304-desktop-smoke.json` and the same command with `--no-runtime --output docs/development/evidence/b304-desktop-smoke-no-model.json`. The weighted smoke exercises actual local extraction/confirmation/recall/forgetting; both verify lifecycle persistence through native bridge calls. `python3 scripts/check_fresh_source.py` checks a clean copy without private models/state.
