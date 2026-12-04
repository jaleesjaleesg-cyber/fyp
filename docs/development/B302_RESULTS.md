# B302 — Enabled workspaces and folder coverage

Implementation date: 10 November 2026, Asia/Karachi. See `.progress_tracker` for final verification state. B302 builds on the completed B301 canonical history; it does not complete personal memory or all of Milestone 3.

## Implemented behavior

An authenticated owner can register an existing absolute workspace directory, or attach that directory to an existing logical history project without changing its identities. The app inspects directory entries and folder metadata; it does not ingest ordinary file contents. Registration queues work and returns `scanning`, rather than claiming instant completion. Its durable queue/generation survives restart, while bounded scan batches and a polling watcher discover new folders. The watcher runs while the app's supervisor is open; it is not an installed background service.

Every eligible observed directory gets a schema-valid private UTF-8 `.session` projection, including an empty record for untouched folders. Current summaries and up to 20 session/open-item references are derived from committed canonical history. Ancestor rollups contain generic activity summaries and do not copy child open-item text. Direct reports retain their outcomes; reading and chatting do not become completed file modifications.

Directory eligibility has explicit boundaries:

- The selected root and every opened component are checked without following symlinks. Root and folder device/inode identities are checked before publication. A replaced root or changed folder identity requires reconciliation.
- The most specific registered root owns its subtree. After explicit nested-root registration, verified app-owned metadata at that exact physical location can transfer to the child project; the parent stops projecting there.
- Credential, VCS and reserved metadata directories are protected exclusions. Ordinary dependency/cache/build defaults can be disabled deliberately; owner glob exclusions can be added. The assistant's private state stays excluded regardless of ordinary overrides.
- Symlinks are visible exclusions. Unknown, copied, externally edited, future-format, hardlinked or special `.session` files are preserved as conflicts/shadows. Known copied/moved identities are reported as needing reconciliation; identity-reconciliation UI remains B305/B306.
- Read-only directories and actual read-only filesystem mounts retain central shadow projections without changing permissions. Read-only parents can still be enumerated, so writable children are not silently skipped.
- Directory names outside the portable metadata path format are reported as exclusions; an excessive path length becomes a visible scan error. Ordinary Linux colon names such as `notes:2026` work. Reserved `.session` directories are never recursively populated.

Coverage reports distinguish observed totals, current projections, pending projections, pending scan entries, excluded entries, read-only paths, conflicts, missing locations and identity reconciliation. Folder details are paginated (200 by default, maximum 500); counts cover the entire discovered project. Excluded counts represent observed exclusion boundaries, not invented counts of unvisited descendants. A scan error does not falsely mark all unvisited folders missing. Unchanged reconciliation does not fabricate activity, bump projection revisions or churn on-disk metadata timestamps.

Pause/resume controls suspend scans and publication for that workspace. Git exclusion is optional and requires explicit setup opt-in; the app preserves existing exclude lines and adds `.session` and its staging pattern. Unsafe/symlinked/shared exclude files or unsupported `.git` layouts are refused; a failed opt-in visibly pauses the registered workspace before publication. Linked Git-worktree metadata paths are not followed automatically.

## Durability and ownership

Schema v4 adds durable scan generations/queues and an explicit superseded outbox state, with a private pre-upgrade SQLite backup and migration checksums. Existing v3 history/projection rows and foreign-key relationships survive migration.

Session events, folder links and projection requests commit together. Newer revisions supersede pending older ones. The projector validates the bounded version-1 payload/hash, writes private durably named staging bytes, fsyncs, checks the existing metadata again, and publishes a complete file. Fresh files use no-clobber publication; existing files require a canonical ownership hash. Unknown staging files are preserved, including files introduced during exclusive staging creation. Cleanup checks the owned inode rather than unlinking a colliding name. The outbox records the staging inode before private bytes are written; an interrupted partial write can resume safely. A known staged revision can resume after process exit; obsolete staging bytes are cleaned up only when their canonical hash matches.

An actual process exit before publication leaves the durable outbox/staging data recoverable. An exit after publication but before database acknowledgement is reconciled from the canonical hash without inventing another revision. If a new history commit arrives while an older publication is being acknowledged, the folder stays pending until the newer revision reaches disk. The canonical database remains authoritative throughout.

The projection outbox is separate from the existing event delivery outbox. This does not add a second consumer to the single-consumer event acknowledgement mechanism (FLG-008 remains deferred to its original trigger).

## Interfaces

Authenticated routes are `GET/POST /v1/workspaces`, `GET /v1/workspaces/{project_id}`, `POST` actions `rescan`, `exclusions` and `control`, and `GET /v1/folders/{folder_id}/projection`. The registration request can include an existing `project_id`; exclusion changes use their dedicated action. Coverage includes scan and folder-pagination fields. Strict versioned contracts reject caller/grant injection and unsupported options.

Native operations are `workspaces`, `workspace_register`, `workspace_coverage`, `workspace_rescan`, `workspace_exclusions`, `workspace_control` and `workspace_projection`. Existing history operations continue to work. Guarded smoke-only operations create and inspect a disposable fixture beside the test profile; they cannot select arbitrary paths and are disabled for normal launches. Dedicated workspace/history/memory screens remain B305; these backend and bridge operations do not claim that UI is complete.

## Verification

Verified: **224 foundation tests, 3 frontend tests and 32 regressions passed**. The rebuilt native desktop passed extracted offline smoke runs with prepared read-only model weights and with no weights, including actual on-disk workspace projections after restart, untouched-folder history and foreign-file preservation. Both runs verified 42 manifest files, blocked external networking (`errno 101`), hid source/development Python and removed the service descriptor on shutdown.

Fresh-source bootstrap/check passed: **214 foundation passes and 10 expected native/model-asset skips**, plus frontend/legacy checks, with no M0/private state copied. No owned test/inference/supervisor processes remained. The documented folder example validates through the implemented projection contract.

Current unsigned preview: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, 29,367,273 bytes, SHA-256 `1373325c9de8e31d05a4f8fdb84f51fd3afbfaf308f735468bad8534c10c2733`. See [verification summary](evidence/b302-verification.json), [offline with weights](evidence/b302-desktop-smoke.json), [offline without weights](evidence/b302-desktop-smoke-no-model.json) and [fresh source](evidence/b302-fresh-source-check.json). Reproduce with:

```bash
.local/dev/venv/bin/python -m pytest tests/foundation/test_workspaces.py -q
.local/dev/venv/bin/python -m pytest tests/foundation/test_b204_resilience.py -q
python3 scripts/dev.py check
python3 scripts/build_desktop.py
python3 scripts/smoke_desktop.py --output docs/development/evidence/b302-desktop-smoke.json
python3 scripts/smoke_desktop.py --no-runtime --output docs/development/evidence/b302-desktop-smoke-no-model.json
python3 scripts/check_fresh_source.py
```

The 23 focused workspace cases use actual temporary directories, SQLite, a 241-directory incremental/restart fixture, real permission modes, a read-only `bwrap` mount, symlinks/hardlinks/FIFO files, root replacement, copied/moved metadata, periodic discovery and pause/resume. Subprocesses actually exit during partial staging and at both publication boundaries, and recovery verifies the actual staged/disk bytes and revision. A deterministic commit-during-ack test verifies truthful pending status. API tests verify authentication, schema, shadow and coverage behavior.

The first broad regression run passed 219 tests and failed the existing SIGKILL/OOM guidance case. EOF could arrive before nonblocking exit polling reported termination. The native worker now gets a bounded 250 ms reap on EOF before failure classification; a deterministic delayed-poll regression supplements the existing live-process cases (FLG-029). This is a runtime error-reporting fix, not a cloud fallback or new automatic retry.

No new dependency/upstream source, cloud allocation, Drive access or external AI review was used. Source snapshots and failed-attempt logs are under the run's ignored `.local/recovery/` directory; no Git repository exists in this workspace. Native tests finish before rebuilding, preserving the FLG-028 development workaround.

## Remaining work

Next is B303: authorized local retrieval, freshness/provenance, context budgets and manifests (including FLG-014). B304 personal facts, B305 user-facing memory/history/reconciliation UI, and B306 export/import/retention/deletion/full M3 acceptance remain open. Prepared offline package checks do not claim all A04–A07/A22 cases or a release candidate.
