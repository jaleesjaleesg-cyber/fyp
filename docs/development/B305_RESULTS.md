# B305 — Memory, projects/history and identity reconciliation UI

Implementation date: 10 November 2026, Asia/Karachi. Run `run_20261110T005000Z_claude_b305_4c9a` (Claude Code, Claude Opus 5.5). Final checks and preview identity are in [the verification summary](evidence/b305-verification.json) and `.progress_tracker`. B306 still owns export/import/restore, retention, conversation/history/backup deletion and full M3 acceptance.

## What the owner can now do in the desktop app

**Memory screen** (sidebar → Memory; the sidebar shows how many suggestions are waiting, across every scope):

- Turn learning from their own messages on or off, with a plain description of what it reads (new user messages only, local model only, only while already loaded and idle) and that nothing is used until approved. Learning was already on by default (B304), so this screen and the sidebar count are how the owner finds out about it (FLG-036). The owner later decided to keep it on by default; B902 first-run guidance must say so.
- Approve a suggestion, edit and then approve it, or reject it. Rejecting erases the proposed text but does not hide the source message from future context, because a proposal was never in context.
- Correct or forget a remembered fact. Forgetting needs a second confirmation, which explains that the fact, its earlier versions and its source message stop being used, and that the conversation itself and backups are not deleted.
- See each fact's kind, scope, trust (suggested/approved/added/imported), date and source, open the source conversation, and expand its correction history (earlier versions).
- Choose a scope: about you, a registered project, or **Everything**. The "Everything" listing is for the owner's view only; context selection still uses exact scopes.
- Add a fact directly, in the selected scope.
- Follow learning activity: waiting, reading, done, failed (with the recorded error and attempt count, at most 3) and skipped items. A failed or skipped item can be retried with the bounded owner action; retry stays unavailable while learning is off.
- Read a short "Forgetting and your history" section, which says that forgetting memory is different from deleting conversations and backups, and that deletion isn't available yet (B306).

**Projects screen** (sidebar → Projects):

- Add a workspace folder (name, absolute path, optional Git exclusion), check it for changes, and pause or resume it. Coverage counts are shown in plain language.
- A folder table with plain states (up to date, updating, excluded with its reason, read-only, someone else's `.session`, missing, needs a decision), session and open-item counts, and the latest summary. It pages 200 folders at a time.
- Open a folder to see its `.session` summary and **every session linked to it**, then open one session to see its exact record. The record shows title, outcome, folders (worked here or in a subfolder), owner-reported actions (labelled as not run or verified by the app), decisions, open items, artifacts and messages, plus "Open in Chat".
- **Find a session** by pasting a `session_…` reference from a `.session` file, a `folder_…` reference, or the path of a folder or `.session` file.
- A **Needs your decision** panel for each folder whose identity is uncertain. Nothing is applied until the owner picks a choice; the suggested choice comes first:
  - *It was moved or renamed from "X"*: keeps X's identity and history and moves its whole subtree to the new path.
  - *It's a copy — keep it separate*: the copy keeps its own new identity and empty history, and only that exact copied `.session` content is replaced.
  - *It's the same folder*: for a directory replaced at the same path.
  - *Leave the file as it is*: a durable decision tied to that exact file content. If the file changes or is removed, the app takes over again.
  - *Try again*: for a failed write.
- A **workspace relocation** form, shown when the root was renamed or moved. It accepts the new path when it is the same directory (same device/inode), or a replaced directory only after an explicit confirmation. It refuses the move while the original is still at its registered location, and refuses roots inside or around another workspace.

**Chat**: a conversation can be renamed from the thread header (FLG-013 rename). The new title also becomes the history session's title. The rename records a `conversation.renamed` event without copying the title into the event. Renaming never deletes anything; deletion stays with B306.

## Backend and bridge additions

- `POST /v1/memory/facts/{id}/reject`: proposals only, idempotent, owner only. An active fact must be forgotten instead.
- `GET /v1/memory/facts?all_scopes=true` and `proposals_waiting_total` on fact pages.
- `POST /v1/conversations/{id}/rename`: the title is validated and stripped of control characters.
- `POST /v1/history/resolve`: exactly one session reference, folder reference or `.session` path. Files are read only under a registered root, through the existing non-following open checks and exclusions. The result tells the owner when a file was copied from or describes another folder, or differs from what the app wrote. The `.session` file is never treated as authority: history always comes from canonical SQLite.
- `POST /v1/workspaces/{id}/reconcile` (`confirm_rename`, `assign_new_identity`, `accept_identity`, `keep_shadow`, `rebuild_projection`) and `POST /v1/workspaces/{id}/relocate`. Folder records now include the conflict source's path and status, a suggested resolution and the owner's resolution.
- Suggestions prefer the claimant with the same directory identity. A folder that is renamed *and* copied therefore offers "moved" only for the real directory, and "copy" for the duplicate.
- Native bridge operations: `memory_reject`, `conversation_rename`, `history_resolve`, `workspace_reconcile`, `workspace_relocate`, plus `all_scopes` on `memory_facts`. Smoke-only `smoke_workspace_mutate`/`smoke_workspace_read` work only on the fixed fixture names and stay disabled outside smoke mode.
- SQLite **schema v7** adds `folders.owner_resolution` (checked to `keep_shadow`) and `owner_resolution_sha256`, with a checked migration ledger and a private pre-v7 backup.

A confirmed move refuses when:
- the original folder is still present at its old location (that is a copy);
- the target already has its own history;
- the move crosses workspaces;
- it would move a folder inside itself;
- the moved `.session` content is not one the app wrote for the source.

Location history records the old path, the new path and the reason.

## Verification

- **New backend cases:** 10 in `tests/foundation/test_b305_management.py`. They use actual temporary directory trees, real SQLite and the real projection writer. Reopening the store and workspace manager serves as the restart check. Covered:
  - reject vs forget semantics and idempotent replay;
  - rename persistence and the no-op case;
  - folder `.session` → exact sessions after restart, plus invalid, outside-workspace and traversal references;
  - copy kept separate, and the original untouched;
  - rename with a subfolder, keeping identity, history and on-disk projection;
  - rename plus copy;
  - a replaced directory accepted, and keep-shadow persisting across restart and rescans until the file is removed;
  - root relocation, with refusals;
  - strict authenticated API routes;
  - a genuine v6 → v7 upgrade with a private backup.
- **New frontend cases:** 4 in `tests/frontend/management.test.ts` (choices, states, reference parsing, trust and retry labels).
- **Full source check:** 263 foundation passes, 7 frontend passes, 32 regression passes. Contract projections are current; the reuse-boundary check passed. The Rust bridge unit tests (2) also passed.
- **Extracted, offline, unsigned desktop:** both packaged runs pass on the same archive (`b305-desktop-smoke-no-model.json` and `b305-desktop-smoke.json`). The smoke test **drives the rendered screens**: it clicks navigation, the scope selector, Approve, Reject, Forget and its confirmation, the learning checkbox, "Check for changes", the suggested decision buttons, the session lookup and the Chat rename. It then checks the canonical result through the bridge. After a supervisor restart it:
  - renames one fixture folder on disk and copies another;
  - resolves both in the Projects screen;
  - checks that the renamed folder keeps its original folder ID on disk while the copy gets a new one;
  - traces `one/.session` to its exact session.
  The weighted run also renamed a real Qwen3-1.7B conversation through the Chat controls and repeated the B304 extraction/confirmation/recall/forgetting check. Both runs blocked networking (errno 101), hid source and development Python, verified the manifest files and removed the service descriptor.
- **Fresh source:** a clean copy with no private or M0 state passed bootstrap and check: 251 foundation passes and 12 expected native/model-asset skips, plus 7 frontend and 32 regression passes.
- **Preview:** `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, SHA-256 `e41d17f402e9b87e596b4434104a447d1cb42b1bb0af9cc9e41b2bfbe7a15cec` (29,452,040 bytes, 42 verified files). Unsigned; tested Linux target only.

A development-only in-memory fixture (`src/dev_fixture.ts`, `?fixture=1` under `npm run dev`) was used to review layout in a browser. Production builds exclude it, which was checked by searching the built bundle. Fixture rendering is not evidence that the backend works.

## Limits and follow-ups

- Deleting conversations, history, backups and derived data, plus export/import/restore and retention, are B306. The UI says so instead of presenting "forget" as erasure.
- "It's the same folder" is the only choice for a directory replaced at the same path. Splitting its history into a new identity, and moves across workspaces, are not offered (FLG-037 → B306 identity reconciliation).
- A `.session` file outside a registered workspace is not read; register the workspace first.
- Screens poll; push updates remain FLG-012. No keyboard/screen-reader audit was performed (B902). The visual review used the development fixture at one desktop width only.
- No new dependency or upstream source, cloud allocation, Drive access or external AI review was used. The source/preview snapshot taken before the edits and the private logs are under `.local/recovery/run_20261110T005000Z_claude_b305_4c9a/`.
