# B402 — File and command tools with confinement, changesets and approval

Implementation date: 11 November 2026, Asia/Karachi. Run `run_20261111T004716Z_claude_b402_59cf` (Claude Code, Claude Opus 5.5). Final checks and the preview identity are in [the verification summary](evidence/b402-verification.json) and `.progress_tracker`.

## What the owner can now do in the desktop app

**Tools screen**, for any registered project folder:
- **Find files** by name pattern or by text they contain.
- **Read a file** (lines of a text file).
- **Write a file**: create or replace a text file. Every write is shown as a diff and can be undone with **Undo this change** while the file is still exactly as written.
- **Run a read-only command**: a shell command that can read the folder but cannot change it or use the network.
- **Run a command**: a shell command that can change files in that folder only, never the network or other folders.
- Command results show the exit code, output and errors, plus what the command could reach (no network, folder read-only or read-write, hidden folders).
- **Waiting for your approval**: writes and changing commands the assistant asked for, with the exact diff or command, and **Approve** / **Decline**. Approving runs exactly what is shown, once.

**Chat** about a project folder (with "Let the assistant use tools" on): the assistant can find, read and inspect files in that folder by itself. A write or a changing command is only saved for approval, and the reply shows "Waiting for your approval: Write a file" with a **Review** link. Chats without a folder get no file tools.

**Projects**: tool work in a folder now appears in that folder's history and `.session` file (observed, modified or failed).

## Behaviour and guarantees

### Tools

| Tool | Class | Runs | Assistant |
| --- | --- | --- | --- |
| `files.search` v1 | read | confined `find`/`grep`, folder read-only | runs by itself |
| `files.read` v1 | read | in-process, link-free path resolution; only a summary is kept in history | runs by itself |
| `shell.inspect` v1 | read | confined `sh -c`, folder read-only, 30 s limit | runs by itself |
| `files.write` v1 | reversible local change | in-process atomic replace, recorded as a changeset | needs approval |
| `shell.run` v1 | can change or delete files | confined `sh -c`, folder read-write, 120 s limit | needs approval |

All of them work only inside one registered workspace folder that is current, not retired, excluded, missing or awaiting reconciliation, and whose project is not paused. The folder is checked again right before each run, including after approval.

### Confinement of commands

Commands run under the host's bubblewrap (`/usr/bin/bwrap`). A startup probe must confirm that it really confines, and that it is a system file the app's own user cannot replace. Each command gets:
- every namespace unshared, so there is no network (a private, empty network namespace; loopback services on the host are unreachable too);
- a private process tree that dies with the app and leads its own session;
- no capabilities and a cleared environment (no inherited secrets);
- a CPU-time limit and a 1 GB file-size limit;
- a filesystem with only read-only system directories, a private `/tmp`, selected `/etc` files, and the scoped folder (read-only for read tools);
- credential-like folders inside the scope hidden (`.ssh`, `.gnupg`, `credentials`, `secrets`, `.aws`, `.kube`, …), and the app's own data folder never visible.

On stop or time limit the gateway kills the whole process group, so background children die too. A stopped command that could change files is recorded as **uncertain** until the owner checks it ("Check what happened").

If bubblewrap or user namespaces are unavailable, command tools show as unavailable and are refused (`missing_capability`). File read and write still work (FLG-048).

### Files

- Paths must be relative to the folder, with no `..`, absolute paths, backslashes or NUL.
- Every directory component is opened without following symbolic links, so a link to outside the folder is refused, never followed.
- The workspace's exclusions apply (credentials, version control, dependency and build folders, owner patterns), and `.session` files are refused because the app manages them.
- A write replaces the file atomically (temporary file, fsync, rename) and keeps the file's permissions. It refuses to replace a file larger than 1 MB, and "create" refuses an existing file.
- Each write becomes a **changeset**: path, before/after hashes, the diff, and the previous content. Undo works only while the file still matches the written content; otherwise it is refused ("changed since"). History never undoes files: deleting a session erases its changesets and tool records but leaves files as they are.
- An approved write applies only if the file still matches the content the owner reviewed; otherwise nothing is written and the changeset is marked stale.

### Assistant requests and approval

- Under the reply's read-only grant, the assistant runs the three read tools.
- A write or changing command becomes `needs_approval`. Nothing runs; for writes the exact diff is recorded. The model is told the request "has not run; do not say it is done".
- Approve or decline are owner commands with idempotency keys. Approval issues a 10-minute grant for exactly that call and re-authorizes it. Requests older than 24 hours expire.
- Declined requests and expired or stale changes never write.
- Exports carry tool history without authority. A pending request in an imported copy becomes "Not approved before this export was made" and can never be approved.

### Schema v10

`tool_calls` is rebuilt (checked, with foreign keys verified) to allow `needs_approval` and to carry `project_id`, `folder_id` and `approved_at`. A new `changesets` table holds path, hashes, sizes, previous/new content, diff, state, timestamps and the undo command. Previous content stays in the database only, and is erased with its session.

## Interfaces

| Operation | Route | Bridge |
| --- | --- | --- |
| Run a folder tool | `POST /v1/tools/calls` with `folder_id` | `tool_call` |
| Approve / decline an assistant request | `POST /v1/tools/calls/{id}/approve` (202), `/decline` | `tool_approve`, `tool_decline` |
| Undo a write | `POST /v1/tools/changesets/{id}/revert` | `tool_revert` |

New contracts: `ToolChangeset` and `ToolOwnerAction`. `ToolCallRequest` gains `folder_id`. `ToolCallRecord` gains `project_id`, `folder_id`, `approved_at`, `changeset` and the `needs_approval` status. `ToolDescription` gains `scope`, `needs_approval_from_assistant` and `filesystem: folder_read | folder_write`. Health advertises `tool.files`, `tool.commands` and `tool.approvals`.

## Verification

All on the development host (Fedora 44, CPU, bubblewrap 0.12.0), offline; see [evidence/b402-verification.json](evidence/b402-verification.json).

- **Focused tests**: `tests/foundation/test_b402_files.py` (29 cases), using a real registered workspace, real symbolic links to an outside folder, a real loopback listener, real background processes and a real child process that crashes after its write. They cover:
  - write/diff/folder link/undo, undo refused after a manual edit, and a summary-only read;
  - eight path-escape and managed-file refusals, and excluded and credential paths;
  - search that never lists excluded, credential, linked or outside files;
  - read-only commands:
    - they see only the folder: an outside file is "No such file", writes fail with "Read-only file system";
    - no loopback or internet connection is possible; the host listener received nothing;
    - no inherited secret environment;
    - credential folders are hidden;
  - a changing command that writes only inside the folder;
  - stop kills background children (the delayed marker file is never written); the time limit kills the whole tree;
  - command tools unavailable without a working sandbox;
  - approvals: apply exactly the reviewed change, replays, declined, stale, and changing commands waiting;
  - the crash-after-write uncertain path (FLG-044);
  - folder-scoped chat tool offering;
  - deletion that leaves files intact, the v9→v10 migration, export/import of a pending request, and the API routes.
- **Full check**: 359 foundation, 11 frontend and 32 regression tests pass, plus 2 Rust bridge tests. A clean source copy passes 346 with 13 skipped (they need model or native assets) ([evidence](evidence/b402-fresh-source-check.json)).
- **Packaged preview**, offline in bwrap, with the command sandbox running nested inside the smoke sandbox:
  - [without model weights](evidence/b402-desktop-smoke-no-model.json): through the Tools screen, write a file (diff shown, content verified by hash) and undo it; a read-only command whose output proves no write and no network; stop a changing command and confirm "Nothing changed"; all B401 and earlier checks.
  - [with the model](evidence/b402-desktop-smoke.json): additionally, in a folder-scoped chat the assistant's `files.write` was held for approval, approved on the Tools screen, and the file was written.
- **Browser preview** of the approvals, changeset, command-output and form layouts: no console errors and no horizontal overflow at 375 px.

### Found and fixed during this run

- FLG-049: file tools refused work during the routine re-scan at every startup.
- FLG-050: importing a pending request would have skipped its whole session.
- The sandbox integrity check rejected the real system bubblewrap when the app itself ran inside a sandbox (root shows as the overflow user there). It now checks that the file is not owned by, or writable by, the app's user.
- The path field rendered as a multi-line box. The smoke helpers waited too briefly for background owner calls. The weighted smoke's overall time limit was raised from 5 to 8 minutes for the extra chat step.

## Limits and follow-ups

- Command confinement needs bubblewrap and unprivileged user namespaces (FLG-048 → B903/B905).
- An approved writable command can edit `.session` and dependency folders inside its scope. Changed `.session` files are detected as foreign content (FLG-051, deferred).
- Tool calls are not yet in the Projects session detail view (FLG-043 → B403).
- Writes create files only in existing folders and replace whole files (no patch hunks).
- The 1.7B model sometimes words a pending request ambiguously ("has been created and is pending review") despite the instruction. The UI shows the true status.
- No GPU run; no keyboard or screen-reader review beyond labelled controls.
