# B306 — Portability, retention, erasure and identity reconciliation

Implementation date: 11 November 2026, Asia/Karachi. Run `run_20261110T210148Z_claude_b306_e3a1` (Claude Code, Claude Opus 5.5). Final checks and preview identity are in [the verification summary](evidence/b306-verification.json) and `.progress_tracker`. This completes Milestone 3 (see "M3 exit gate" below).

## What the owner can now do in the desktop app

**Chat**: delete a conversation. The confirmation says what is erased and offers to keep facts the owner approved from it, without their link to the erased conversation. A reply that is still being written must be stopped first.

**Projects**:
- Delete a history session from its detail view. Its folders' `.session` files are rewritten without it.
- For a directory replaced at the same path, choose either "It's the same folder" (B305) or the new "It's a different folder". The second retires the old identity, which keeps its sessions, links and folder memory, and starts a new, empty identity at that location. Retired identities stay listed as "Earlier folder at this location".
- A `.session` copied from a folder in another workspace is explained in the UI: history cannot move between workspaces, so only "keep it separate" or "leave the file" is offered. The API refusal says the same.
- A workspace restored from an export stays paused until the owner confirms its location ("This is the same workspace that was exported").

**Your data** (new screen):
- **Export a copy** into an owner-chosen folder. Folders inside the app's private data or inside a registered workspace are refused.
- **Restore or import**: review a file first (counts, restore vs. merge, items already present, items deleted here, workspaces that will need locating, approved facts), choose whether approved facts are used right away or reviewed first, then import exactly that reviewed file.
- **Delete automatically**: separate limits for conversations and for other history (checks and owner reports), with options Never, 30, 90, 180 or 365 days.
- **Backups kept by the app**: list the private pre-upgrade copies and delete them, after a confirmation.
- **Deleted**: a log of erasures with counts only, never content. It also says that no remote copies exist yet.

The Memory screen's "Forgetting and your history" text now points to these controls instead of saying deletion is unavailable.

## Behaviour and guarantees

### Erasure reaches derived data

Deleting a conversation or history session removes, in one transaction:
- its canonical records: messages, events and their outbox rows, reported actions, artifacts and their event-held content, decisions, open items, folder links, jobs and session details;
- its extraction work and cached context manifests;
- unapproved suggestions learned from it. Approved facts are forgotten as a whole correction chain unless the owner chooses to keep them; kept facts lose their source link.

Other effects:
- Manifests elsewhere that quoted any erased record, including the affected folder summaries, are deleted. Their assistant replies stay visible but are suppressed from future context (`derived_replies_excluded`).
- Folder projections are re-queued without the session, and superseded projection payloads are blanked. Only their hashes are kept, so the app can still recognise its own files.
- A content-free deletion record keeps identifiers and counts. Its remote state is `not_applicable` because nothing is synchronised yet.

The database runs with `PRAGMA secure_delete=ON`, and both FTS5 indexes use `secure-delete`. After each erasure the WAL is checkpointed (`TRUNCATE`). Tests and the packaged smoke check confirm that erased text is absent from the raw `canonical.sqlite*` files.

Deletion is idempotent per owner command. A different input with the same key is refused, and every route is owner-only.

### Retention

`retention_days_messages` (conversations) and `retention_days_events` (other history) are now accepted (0–3650; 0 means keep). A shorter limit is applied immediately. After that, the background maintenance pass runs at most every 10 minutes, deleting up to 200 sessions per pass. Each deletion uses the same erasure path with reason `retention`. Approved facts are kept without their source link, and sessions with an active reply or job are skipped until a later pass.

### Export and import

The export is one owner-private file (mode 0600, created exclusively, fsynced) with a SHA-256 digest of its data. It contains:
- projects, workspaces, folders (location history, owner `keep_shadow` decisions and their content hash, retired identities, known projection hashes) and sessions with full detail;
- memory items, including tombstones and correction lineage, and memory suppressions;
- extraction state without content, and deletion tombstones.

It never contains commands, grants, jobs, cached context manifests or filesystem device/inode identities. Text erased by forgetting or deletion is absent.

Import is inspect-then-apply. Apply re-reads the file and refuses it unless its SHA-256 matches the reviewed value; a changed or damaged file is refused. Values from the file are untrusted: they are validated and written only through fixed column lists, inside per-session savepoints.

| Concern | Behaviour |
| --- | --- |
| Authority (FLG-035) | No command or grant is imported. Messages carry no command, so they cannot be re-extracted automatically. Imported extraction items are quarantined (`skipped`, no command), and the worker never runs them. Only an explicit owner Retry, a new direct command, can authorise learning from an imported message; confirming an imported proposal uses the owner's confirm command. |
| Suppression and lineage (FLG-032) | Suppressions are always imported, so a forgotten fact's source message never feeds context again. Deleted-fact tombstones keep empty text, and superseded/superseded-by links are kept. |
| Approved facts | The owner chooses "review first" (default: imported as waiting suggestions marked "Restored from an export") or "use right away" (restored as approved). A fact whose key collides with a current local fact is skipped. |
| Deleted history | Tombstones travel with the export. Any session already deleted on the importing profile, or deleted before the export was made, is skipped, so an older export cannot bring it back. |
| Scope | A project-scoped session whose project is unavailable is skipped, never widened into general history. A folder-scoped session needs its folder. Temporary sessions are never imported. |
| Workspaces (FLG-037) | Restored workspaces are paused with an unverified root identity until the owner confirms the location. Folder identities, location history, `keep_shadow` decisions and retired identities are preserved; device identities are adopted only after that confirmation. Known projection hashes let the app replace its own earlier `.session` files without treating them as foreign. |

"Restore" (empty profile) also restores the owner's learning and retention settings and assistant name; "merge" never changes settings. The importing profile keeps its own user and machine identity. Records keep their IDs, and imported events keep their original machine ID.

### Identity reconciliation (FLG-037)

- `split_history` retires the old identity and creates a new one at the same path. Path uniqueness now applies only to current identities (schema v8 partial unique index).
- Nothing from the earlier directory is inherited: sessions, folder memory and links stay on the retired record, retired records never project, and new conversations cannot be scoped to a retired folder.
- Moving history across workspaces is refused with an explicit reason, and the UI shows which workspace the copied file came from.
- Owner decisions survive export/import/restore (see above).

### Schema v8

A checked migration:
- rebuilds `folders` (adds the `retired` status, `retired_at` and `retired_reason`, and a partial unique path index), with foreign keys deferred and `foreign_key_check` run before commit;
- adds `projection_known_hashes`, `imports` and `imported_sessions`, plus deletion-record reason/command fields.

A private pre-upgrade backup is kept, as for earlier versions. The genuine v7→v8 upgrade test checks data, foreign keys and the backup.

### Projection crash recovery

The B302 recovery paths (staging attestation; exits before and after publication) are unchanged. B306 adds a real child process that exits during publication of a deletion-driven rewrite. After restart, the projection is repaired without the deleted session, no staging file is left behind, and old payloads remain blanked.

## Interfaces

New authenticated routes:
- `POST /v1/conversations/{id}/delete`
- `POST /v1/history/sessions/{id}/delete`
- `GET /v1/data`
- `POST /v1/data/export`
- `POST /v1/data/import/inspect`
- `POST /v1/data/import`
- `POST /v1/data/backups/delete`

`/v1/settings` accepts and returns the retention fields. New health capabilities: `history.delete`, `data.export`, `data.import` and `data.retention`.

New native bridge operations: `conversation_delete`, `history_delete`, `data_overview`, `data_export`, `data_inspect`, `data_import` and `backup_delete`. The smoke-only `smoke_data_dir` returns a fixed folder beside the test profile.

New contracts: `DeleteHistoryRequest`, `DeletionRecord`, `BackupRecord`, `DeleteBackupRequest`, `DataOverview`, `ExportRequest`, `ExportResult`, `ImportInspectRequest`, `ImportSummary`, `ImportRequest`, `ImportResult` and `ImportRecord`. The unused draft contracts `MemoryExportRequest`, `MemoryImportRequest` and `RetentionRequest` were removed. `FolderRecord` gains `retired_at`, `retired_reason` and `conflict_source_workspace`, and `WorkspaceCoverage` gains `retired_count`.

## Verification

Final source check: **276 foundation, 9 frontend and 32 regression tests passed**, plus 2 Rust bridge tests. Fresh-source bootstrap/check: **264 passed, 12 expected native/model-asset skips**, plus frontend and regressions, with no private or M0 state copied.

The 13 focused cases in `tests/foundation/test_b306_portability.py` use real SQLite files, directory trees and the projection writer. One case runs a real child process that exits during publication. They cover:
- conversation and session erasure, including the raw-database-byte check after restart;
- keeping approved facts, and retention;
- the genuine v7→v8 upgrade, plus listing and deleting backups;
- the split and cross-workspace refusal;
- export contents;
- portable restore with forgotten source text, corrected lineage, and pending and revoked learning;
- old exports never reviving deleted history;
- crafted import values that try to widen scope or inject authority;
- strict owner-only routes.

Unpacked offline desktop runs of the same archive pass both with read-only model weights and without them. Through the rendered UI, each run:
- deletes a history session in Projects and watches its folder `.session` file lose the deleted report;
- exports to a folder, reviews and imports that file (a merge where everything is skipped), and sees the deletion in the log;
- sets automatic deletion to 365 days and back to Never.

The weighted run also deletes a real conversation that the native model answered, through Chat. After each app exited, the harness found the deleted marker in none of the profile database files, `.session` files or the export. The export had owner-only permissions. All B305 UI checks still pass.

Current unsigned preview: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, 29,526,762 bytes, SHA-256 `b7f43a425f2e87ae2fd6390c8c5f6909b9cb1ccbd5afd8d7dbd703fc45f2ec14`, 42 verified files. See [verification summary](evidence/b306-verification.json), [offline with weights](evidence/b306-desktop-smoke.json), [offline without weights](evidence/b306-desktop-smoke-no-model.json) and [fresh source](evidence/b306-fresh-source-check.json). Reproduce with:

```bash
.local/dev/venv/bin/python -m pytest tests/foundation/test_b306_portability.py -q
python3 scripts/dev.py check
python3 scripts/build_desktop.py
python3 scripts/smoke_desktop.py --output docs/development/evidence/b306-desktop-smoke.json
python3 scripts/smoke_desktop.py --no-runtime --output docs/development/evidence/b306-desktop-smoke-no-model.json
python3 scripts/check_fresh_source.py
```

Storage measurement, one run on the development host with synthetic text: 1,000 conversations (2,000 messages, 1,000 context manifests) occupy a 9.1 MB database. Exporting that profile takes 0.14 s and produces a 2.9 MB file; inspecting it takes 0.06 s and restoring it into an empty profile 0.36 s (4.1 MB, without cached manifests). Deletion averages 11 ms per conversation.

Visual review used the dev fixture (`?fixture=1`) at one window width for Your data, the Projects decision card and retired row, and the Chat delete confirmation. It found and fixed radio-button, backup-row spacing, select-width and plural-wording problems. No keyboard or screen-reader audit was done (B902).

During the turn, two small truthfulness problems were found and fixed:
- logical history folders (no workspace) would have shown as "still being updated" forever in the deletion log (regression test added);
- a failed automatic retention pass was silently ignored; it is now reported in Your data.

No new dependency or upstream component, cloud allocation, Drive access or external AI review was used. A source snapshot and logs are under `.local/recovery/` for this run. No owned test, inference, supervisor or browser process remains.

## M3 exit gate

M3 exit gate: **passed** for the local single-device scope.

| Criterion | Evidence |
| --- | --- |
| A04 correct a remembered preference | B304 correction/suppression tests and packaged `memory_lifecycle`; B306 restore keeps lineage and offers only the current revision. |
| A05 large nested workspace | B302 241-directory incremental/restart fixture and coverage counts (excluded, pending, read-only, conflicting); packaged `workspace_coverage`. |
| A06 several folders in one session | B301 cross-folder history and rollups; packaged `cross_folder_history` and `ui_session_trace` (direct access by stable ID). |
| A07 projection crash, rename/copy | B302 real exits during staging and before/after publication; B306 real exit during a deletion-driven rewrite; B305/B306 rename, copy, split and cross-workspace cases; packaged `ui_reconcile`. |
| A22 export, restore, forget selected history | B306 focused tests and both packaged runs. Remote pending state is shown truthfully as "no remote copies" (`not_applicable`); real remote deletion propagation is B704. |
| No cross-project leak | B303 scoped retrieval tests, packaged `scoped_retrieval`, B306 import refusing to widen a project session's scope. |
| No invented work in untouched folders | Packaged `untouched_empty` projection check (B302 onward). |
| Repair after a database-committed, projection-interrupted crash | B302 and B306 real child-process exits with restart. |

**Re-estimate.** M3 was forecast for weeks 6–9 after M1 and is complete. The measurements above show export, restore and deletion are not a bottleneck at personal scale. Retrieval remains scoped FTS5 with a 500-candidate cap per source type; local embeddings are still unneeded and disabled. The overall forecast is unchanged (29 working weeks from M1 start, plus 4–6 weeks contingency): early milestones went faster than forecast, but the riskiest remaining work (M4 tool gateway, M6 background agents, M7 remote continuity) has not been measured yet. Re-estimate again at M7 as planned.

## Limits and follow-ups

- **Export files are readable JSON.** They are not encrypted; the UI says to keep them private and refuses to save them in app data or a workspace. Optional passphrase protection is an open decision (FLG-038 → B902).
- **Erasure covers what the app holds.** SQLite pages are zeroed and the WAL truncated, `.session` files are rewritten, and backups are overwritten before unlinking. Filesystem or SSD remnants, copy-on-write snapshots, and exports or copies made earlier are outside the app's control; the UI says exports and backups already made are unchanged (FLG-039 → B905 known limitations).
- **Replies elsewhere stay visible.** Replies in other conversations that used deleted content are only excluded from future context. This follows the B304 forgetting model and is stated in the delete confirmation (FLG-041).
- **Deletion cost grows with total context manifests.** Each deletion scans every manifest: about 11 ms per conversation at 1,000 manifests (FLG-040 → deferred to B904 resource measurements).
- **Restore keeps this profile's identity.** Restore uses the new install's own user and machine identity and does not adopt the exported one. Imported jobs, grants and commands do not exist, cached context manifests are rebuilt as new replies are generated, and an imported message can be learned from only if the owner retries its quarantined extraction item.
- **History cannot move between workspaces.** Cross-workspace moves are refused by design and explained; a copied folder can be kept as a separate copy.
- **Other limits.** Retention deletes at most 200 sessions per pass. There is no remote sync yet (B704). No keyboard or screen-reader review was done (B902).
