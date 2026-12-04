# B301 — Detailed sessions and cross-folder history

Implementation date: 10 November 2026, Asia/Karachi. See the live `.progress_tracker` for verification/closeout state. This continues the unfinished Antigravity M3 run; draft contracts and additive tables were recovered, not treated as an implemented milestone.

## Result

One canonical session now holds ordered events, messages, action reports, decisions, unresolved items and content-verified artifact references. A task can link several logical folders to that same record. Direct links preserve observations, attempts, failures and completed modifications separately. Authorized ancestor links contain compact rollups without copying child report text; a multi-folder attempt reaching the same ancestor is counted once. Untouched folder labels have no invented activity.

The authenticated local history API is connected through allowlisted Rust bridge operations. Real conversation and synthetic-job transitions update detailed history inside the same SQLite transaction as their existing events/outbox. Conversation summaries expose stable session/project identities; a conversation cannot change its project scope on a later turn. The existing chat screens continue to work.

Action-report endpoints are data recording, not tool execution. Responses/events explicitly say `record_source=owner_report`; the detail view marks execution timing unverified, and modification/execution reports preserve uncertain side-effect status. Report timestamps are receipt times. The endpoint cannot mint grants, run commands or read arbitrary files. Actual generation/job events come directly from product execution. General tool execution and its full argument/grant/result trace are B401/B402.

Optional small text artifacts are stored as canonical source-event content, with actual UTF-8 byte sizes and SHA-256 hashes. Artifact lookup checks the recorded source and hash again. Action idempotency keys prevent response-loss retries from duplicating attempts, artifacts or counters. Invalid requests roll back all related writes. Cross-project folders, non-owner/model callers, injected grant/source fields, relative-path traversal and credential-bearing argument keys are refused.

## Recovery and storage

The partial M3 implementation had applied additive tables while reporting SQLite schema version 2. The store now uses checked version 3, handles both an actual v2 store and that partial state, verifies every migration checksum, and creates private never-overwritten pre-upgrade backups. Existing users, events and identities survive. New identities use UUIDv7; legacy UUIDv4 identities remain verbatim, including their prefixed forms. The projection schema accepts both rather than fabricating new version bits for old IDs.

Nested transactions now use savepoints. A failed nested history operation cannot leave partial changes behind if its outer caller catches the exception. Old session backfills preserve their actual stored event timestamps and emit no invented historical events.

The original source files and previous packaged preview were preserved under the run's ignored `.local/recovery/` directory before implementation/rebuild. No Git repository was present, so there is no commit or worktree claim. No new runtime, upstream source or dependency was adopted; no external account, cloud allocation, Drive access or external AI review was used.

## Verification

Verified: **200 foundation tests, 3 frontend tests and 32 regressions passed**. The rebuilt unsigned preview passed extracted offline smoke runs both with read-only model weights and without weights. Both runs verified 42 manifest files, blocked external networking (`errno 101`), hid source/development Python, restored detailed/cross-folder history after restart, verified artifact content and removed the service descriptor on shutdown. Fresh-source bootstrap/check passed independently: **190 foundation tests passed, 10 expected native/model-asset skips**, plus the frontend/regression checks; no M0/private state was copied.

The archive is `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, 29,298,604 bytes, SHA-256 `fe9a1e4d684735eab0e3287c3d50e8bcba633552a99c7fdfb9a3612ef20b4aed`. No owned inference, supervisor or test process remained after verification. See [verification summary](evidence/b301-verification.json), [offline with weights](evidence/b301-desktop-smoke.json), [offline without weights](evidence/b301-desktop-smoke-no-model.json) and [fresh source](evidence/b301-fresh-source-check.json). Reproducible commands:

```bash
.local/dev/venv/bin/python -m pytest tests/foundation/test_history.py -q
.local/dev/venv/bin/python -m pytest tests/foundation/test_compute.py tests/foundation/test_b205_acceptance.py -q
python3 scripts/dev.py check
python3 scripts/build_desktop.py
python3 scripts/smoke_desktop.py --output docs/development/evidence/b301-desktop-smoke.json
python3 scripts/smoke_desktop.py --no-runtime --output docs/development/evidence/b301-desktop-smoke-no-model.json
python3 scripts/check_fresh_source.py
```

The history tests include actual file-work fixtures with a failed read followed by two writes, real SQLite backup/reopen checks, UTF-8 artifact verification/tamper detection, owner/project boundaries, idempotent replay, rollback, event pagination, actual v2/draft migration recovery and a real prepared native-model conversation with scoped history restoration. Test doubles are supplemental; the prepared native-model and extracted desktop checks provide runtime evidence.

Broader verification exposed an existing model-switching race: `hardware()` could dereference `self.execution` after another thread cleared it, returning HTTP 500. It now takes a local allocation/process snapshot under the runtime lock; a deterministic unload-at-poll regression and the A01–A03 acceptance suite verify the fix (FLG-027). The first broad run's failure and a concurrent diagnostic run's CPU generation timeout are preserved; final real-model suites are run serially.

A first package build also refused to copy over a worker still running in tests (`ETXTBSY`); it did not overwrite or kill that worker. Development rebuilds wait for owned workers to finish. Atomic whole-backend publication remains mapped to B903 (FLG-028).

## Remaining scope

B301 is a backend/history slice. Logical folder labels grant no filesystem access, perform no directory enumeration and create no `.session` projections. Actual workspace registration, exclusions, coverage, watchers and projection outbox/recovery are next in B302. Authorized retrieval/context budgets are B303; personal-fact extraction/trust/correction is B304; user-facing history/memory screens are B305; export/restore/retention/forgetting is B306. Those tasks are not marked complete by the presence of their draft contracts/tables.

Unsupported temporary-session, filesystem-target, extraction, embedding and retention controls from the draft explicitly refuse requests until implemented. The existing unsigned preview remains qualified only for its tested Linux target; this is not a release candidate, a general tool-execution proof or complete M3 acceptance (A04–A07/A22).
