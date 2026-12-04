"""Explicit and retention-driven erasure of history and everything derived from it.

Deleting a conversation or history session removes its canonical records (messages,
events, reports, artifacts, decisions, open items and folder links), its extraction
work and cached context manifests, unapproved suggestions learned from it, and the
search-index entries for any fact erased with it. Assistant replies elsewhere that
used it as context are excluded from future context (their visible text is kept).
Folder `.session` projections are rebuilt without it and superseded projection
payloads are blanked. Only a content-free deletion record (identifiers and counts)
remains. Freed database space is overwritten (`secure_delete`) and the write-ahead
log is checkpointed so erased text does not linger in the profile's database files.
Backups made before an upgrade are separate files; the owner deletes them explicitly.
"""
import json
import os
import re
import sqlite3
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from fyp_contracts.models import identifier, now, DeletionRecord, BackupRecord
from fyp_supervisor.policy import require_owner
from fyp_supervisor.memory import invalidate, fact_chain, erase_facts, sha
from fyp_supervisor.projections import queue_folder

ACTIVE_MESSAGES = ('pending', 'streaming', 'cancel_requested')
ACTIVE_JOBS = ('queued', 'running', 'cancel_requested')
RETENTION_INTERVAL = 600  # seconds between automatic retention passes
RETENTION_BATCH = 200


def slots(items):
    """SQL placeholders for an IN list; an empty list matches nothing."""
    return ','.join('?' for _ in items) or "''"


def _zero_and_unlink(path: Path) -> None:
    try:
        if path.exists() and not path.is_symlink() and path.is_file():
            sz = path.stat().st_size
            if sz > 0:
                fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    chunk = b'\0' * min(sz, 1048576)
                    written = 0
                    while written < sz:
                        written += os.write(fd, chunk[:min(len(chunk), sz - written)])
                    os.fsync(fd)
                finally:
                    os.close(fd)
        path.unlink(missing_ok=True)
    except OSError:
        pass


class Deletion:
    def __init__(self, store, memory):
        self.store, self.memory = store, memory
        self.workers = None
        self.lock = threading.Lock()
        self.last_retention = None
        self.retention_error = None  # Shown to the owner; a failed pass is retried later.

    # ----- shared -----
    def _owner(self, caller):
        require_owner(caller, self.store.identity['user_id'])

    def _command(self, db, caller, request, operation, target):
        value = sha(json.dumps({'operation': operation, 'target': target,
                                'request': request.model_dump(mode='json', exclude={'idempotency_key'})}, sort_keys=True))
        old = db.execute('SELECT * FROM commands WHERE user_id=? AND idempotency_key=?', (caller.user_id, request.idempotency_key)).fetchone()
        if old:
            if old['request_sha256'] != value: raise ValueError('Idempotency key reused with different input')
            record = db.execute('SELECT * FROM deletion_records WHERE command_id=? ORDER BY rowid LIMIT 1', (old['id'],)).fetchone()
            if record is None: raise ValueError('Idempotency key belongs to another operation')
            return old['id'], record
        command = identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, caller.user_id, request.idempotency_key, value, 'direct_ui', now()))
        return command, None

    def view(self, db, row):
        data = json.loads(row['affected_derived_json'] or '{}')
        folders = data.get('folders', [])
        # Only registered-workspace folders have .session files; logical history
        # folders never project and must not read as "still updating".
        updating = sum(1 for f in folders if (r := db.execute('''SELECT f.projection_status FROM folders f JOIN workspace_projects w ON w.project_id=f.project_id
            WHERE f.id=? AND f.retired_at IS NULL''', (f,)).fetchone()) and r[0] == 'pending')
        return DeletionRecord.model_validate({
            'deletion_id': row['id'], 'target_type': row['target_type'], 'target_id': row['target_id'], 'reason': row['reason'],
            'created_at': row['created_at'], 'erased': {k: int(v) for k, v in data.get('erased', {}).items()},
            'derived_replies_excluded': data.get('derived_replies_excluded', 0), 'facts_forgotten': data.get('facts_forgotten', 0),
            'facts_kept': data.get('facts_kept', 0), 'folders_updating': updating,
            'folders_not_rewritable': data.get('folders_not_rewritable', 0), 'remote_sync_state': row['remote_sync_state']},
            strict=False).model_dump(mode='json')

    def _flush_remote_if_needed(self, user_id: str, record: dict) -> dict:
        if self.workers is not None and record.get('remote_sync_state') == 'pending_remote_ack':
            self.workers.flush_pending_deletions(user_id=user_id, deletion_id=record['deletion_id'])
            with self.store.lock:
                refreshed = self.store.db.execute('SELECT * FROM deletion_records WHERE id=?', (record['deletion_id'],)).fetchone()
                if refreshed is not None:
                    return self.view(self.store.db, refreshed)
        return record

    # ----- owner deletion -----
    def delete_conversation(self, caller, conversation_id, request):
        self._owner(caller)
        with self.memory.foreground(), self.store.transaction() as db:
            command, previous = self._command(db, caller, request, 'delete_conversation', conversation_id)
            if previous is not None: return self.view(db, previous)
            row = db.execute('SELECT session_id FROM conversations WHERE id=? AND user_id=?', (conversation_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Conversation not found')
            record = self.erase_session(db, row[0], reason='owner_request', keep_confirmed=request.keep_confirmed_facts, command=command)
        self.store.flush_erased()
        return self._flush_remote_if_needed(caller.user_id, record)

    def delete_session(self, caller, session_id, request):
        self._owner(caller)
        with self.memory.foreground(), self.store.transaction() as db:
            command, previous = self._command(db, caller, request, 'delete_session', session_id)
            if previous is not None: return self.view(db, previous)
            record = self.erase_session(db, session_id, reason='owner_request', keep_confirmed=request.keep_confirmed_facts, command=command)
        self.store.flush_erased()
        return self._flush_remote_if_needed(caller.user_id, record)

    def erase_session(self, db, session_id, *, reason, keep_confirmed, command=None):
        user = self.store.identity['user_id']
        session = db.execute('SELECT * FROM sessions WHERE id=? AND user_id=?', (session_id, user)).fetchone()
        if session is None: raise KeyError('Session not found')
        conversation = db.execute('SELECT id FROM conversations WHERE session_id=?', (session_id,)).fetchone()
        conversation = conversation[0] if conversation else None
        messages = [r['id'] for r in db.execute('SELECT id,status FROM messages WHERE conversation_id=?', (conversation,))]
        if db.execute(f"SELECT 1 FROM messages WHERE conversation_id=? AND status IN {ACTIVE_MESSAGES}", (conversation,)).fetchone():
            raise ValueError('Stop the current reply (or wait for it to finish) before deleting this conversation')
        if db.execute(f"SELECT 1 FROM jobs WHERE session_id=? AND status IN {ACTIVE_JOBS}", (session_id,)).fetchone():
            raise ValueError('This session still has running work; stop it before deleting')
        if db.execute("SELECT 1 FROM tool_calls WHERE session_id=? AND status IN ('running','cancel_requested')", (session_id,)).fetchone():
            raise ValueError('A tool is still running in this session; stop it before deleting')
        if db.execute(f"SELECT 1 FROM harness_runs WHERE session_id=? AND status IN {ACTIVE_JOBS}", (session_id,)).fetchone():
            raise ValueError('A delegated harness run is still active in this session; stop it before deleting')
        if db.execute("SELECT 1 FROM external_calls WHERE session_id=? AND status IN ('running','cancel_requested')", (session_id,)).fetchone():
            raise ValueError('An external model call is still running in this session; stop it before deleting')
        if db.execute("SELECT 1 FROM responsibilities WHERE session_id=? AND state IN ('active','waiting','needs_input','paused')", (session_id,)).fetchone():
            raise ValueError('This session belongs to an active or paused responsibility; stop it before deleting')
        if db.execute("SELECT 1 FROM agent_runs WHERE session_id=? AND status IN ('queued','leased','running')", (session_id,)).fetchone():
            raise ValueError('An agent run is still active in this session; stop it before deleting')
        ids = lambda sql: [r[0] for r in db.execute(sql, (session_id,))]
        events = ids('SELECT id FROM events WHERE session_id=?')
        actions = ids('SELECT id FROM session_actions WHERE session_id=?')
        artifacts = ids('SELECT id FROM session_artifacts WHERE session_id=?')
        folders = sorted(set(ids('SELECT folder_id FROM session_folder_links WHERE session_id=?'))
                         | {f for f in ids('SELECT folder_id FROM session_open_items WHERE session_id=?') if f})
        jobs = ids('SELECT id FROM jobs WHERE session_id=?')
        harness_runs = ids('SELECT id FROM harness_runs WHERE session_id=?')
        resp_ids = ids('SELECT id FROM responsibilities WHERE session_id=?')
        agent_runs = sorted(
            set(ids('SELECT id FROM agent_runs WHERE session_id=?'))
            | ({r[0] for r in db.execute(f"SELECT id FROM agent_runs WHERE responsibility_id IN ({slots(resp_ids)})", tuple(resp_ids))} if resp_ids else set())
        )
        stamp = now()

        # Facts learned from this session: unapproved suggestions are always
        # erased; approved facts are forgotten unless the owner keeps them.
        marks, event_marks, job_marks, harness_marks = slots(messages), slots(events), slots(jobs), slots(harness_runs)
        agent_run_marks, resp_marks = slots(agent_runs), slots(resp_ids)
        sourced = {r[0] for r in db.execute(f'''SELECT id FROM memory_items WHERE user_id=? AND (source_session_id=?
            OR source_message_id IN ({marks}) OR source_event_id IN ({event_marks}))''', (user, session_id, *messages, *events))}
        forgotten, kept, seen = set(), 0, set()
        for fact in sorted(sourced):
            if fact in seen: continue
            chain = fact_chain(db, user, fact); seen |= chain
            rows = {r['id']: r for r in db.execute(f"SELECT * FROM memory_items WHERE id IN ({slots(chain)})", tuple(chain))}
            approved = any(r['status'] == 'active' and r['trust_state'] == 'user_confirmed' for r in rows.values())
            if keep_confirmed and approved:
                for fid, r in rows.items():
                    if r['status'] == 'proposed':
                        forgotten.add(fid)
                    elif fid in sourced:
                        # Keep the approved wording; drop the link to erased history.
                        db.execute('''UPDATE memory_items SET source_session_id=NULL,source_message_id=NULL,source_event_id=NULL,
                                      source_excerpt=NULL,source_sha256=NULL,updated_at=? WHERE id=?''', (stamp, fid))
                kept += sum(1 for r in rows.values() if r['status'] == 'active')
            else:
                forgotten |= {fid for fid, r in rows.items() if r['status'] != 'deleted'}
        erased = ({('conversation_turn', m) for m in messages} | {('session_event', e) for e in events}
                  | {('artifact', a) for a in artifacts} | {('folder_summary', f) for f in folders})
        derived = invalidate(db, forgotten, (), reason='forgotten', erased=erased)
        erase_facts(db, forgotten, stamp=stamp)
        if forgotten:
            db.execute("INSERT INTO memory_fts(memory_fts) VALUES ('optimize')")

        # Collect remote worker copies (`A22`) and local staged bundle/artifact paths BEFORE deleting rows.
        rem_snap_rows = db.execute(
            'SELECT id, worker_id, bundle_path FROM remote_snapshots WHERE session_id=?',
            (session_id,),
        ).fetchall()
        rem_snap_ids = [s['id'] for s in rem_snap_rows]
        disp_clauses = ['session_id=?']
        disp_params: list = [session_id]
        if rem_snap_ids:
            disp_clauses.append(f'snapshot_id IN ({slots(rem_snap_ids)})')
            disp_params.extend(rem_snap_ids)
        if resp_ids:
            disp_clauses.append(f'responsibility_id IN ({resp_marks})')
            disp_params.extend(resp_ids)
        rem_disp_rows = db.execute(
            f"SELECT id, worker_id, snapshot_id, grant_id, logical_task_id, submission_state FROM remote_dispatches WHERE {' OR '.join(disp_clauses)}",
            tuple(disp_params),
        ).fetchall()
        rem_art_rows = db.execute(
            'SELECT id, storage_path FROM remote_artifacts WHERE session_id=?',
            (session_id,),
        ).fetchall()

        local_files_to_wipe: list[Path] = []
        for s_row in rem_snap_rows:
            if s_row['bundle_path']:
                local_files_to_wipe.append(Path(s_row['bundle_path']))
        for a_row in rem_art_rows:
            if a_row['storage_path']:
                local_files_to_wipe.append(Path(a_row['storage_path']))

        remote_workers_to_purge: dict[str, dict[str, set[str]]] = {}
        all_rem_disp_ids = [r['id'] for r in rem_disp_rows]
        all_rem_grant_ids = sorted({r['grant_id'] for r in rem_disp_rows if r['grant_id']})
        all_logical_ids = {r['logical_task_id'] for r in rem_disp_rows if r['logical_task_id']}
        for r in rem_disp_rows:
            if r['submission_state'] != 'intent_committed':
                bucket = remote_workers_to_purge.setdefault(r['worker_id'], {'dispatch_ids': set(), 'snapshot_ids': set()})
                bucket['dispatch_ids'].add(r['id'])
                if r['snapshot_id']:
                    bucket['snapshot_ids'].add(r['snapshot_id'])
        for s_row in rem_snap_rows:
            if s_row['worker_id'] in remote_workers_to_purge:
                remote_workers_to_purge[s_row['worker_id']]['snapshot_ids'].add(s_row['id'])

        counts = {
            'messages': len(messages), 'events': len(events), 'actions': len(actions), 'artifacts': len(artifacts),
            'decisions': db.execute('SELECT count(*) FROM session_decisions WHERE session_id=?', (session_id,)).fetchone()[0],
            'open_items': db.execute('SELECT count(*) FROM session_open_items WHERE session_id=?', (session_id,)).fetchone()[0],
            'folder_links': db.execute('SELECT count(*) FROM session_folder_links WHERE session_id=?', (session_id,)).fetchone()[0],
            'extraction_items': db.execute('SELECT count(*) FROM memory_extraction_queue WHERE session_id=?', (session_id,)).fetchone()[0],
            'tool_calls': db.execute('SELECT count(*) FROM tool_calls WHERE session_id=?', (session_id,)).fetchone()[0],
            'harness_runs': len(harness_runs),
            'responsibilities': len(resp_ids),
            'agent_runs': len(agent_runs),
            'external_calls': db.execute('SELECT count(*) FROM external_calls WHERE session_id=?', (session_id,)).fetchone()[0],
            'changesets': db.execute('SELECT count(*) FROM changesets WHERE session_id=?', (session_id,)).fetchone()[0],
            'tool_artifacts': db.execute('SELECT count(*) FROM tool_artifacts WHERE session_id=?', (session_id,)).fetchone()[0],
            'remote_dispatches': len(all_rem_disp_ids),
            'context_manifests': db.execute(f'SELECT count(*) FROM context_manifests WHERE session_id=? OR message_id IN ({marks})', (session_id, *messages)).fetchone()[0],
        }
        all_job_pins = [*jobs, *agent_runs]
        all_job_pin_marks = slots(all_job_pins)
        db.execute(
            f"DELETE FROM pinned_customizations WHERE (target_type='message' AND target_id IN ({marks}))"
            f" OR (target_type='job' AND target_id IN ({all_job_pin_marks}))"
            f" OR (target_type='harness_run' AND target_id IN ({harness_marks}))",
            (*messages, *all_job_pins, *harness_runs),
        )
        db.execute(f'DELETE FROM context_manifests WHERE session_id=? OR message_id IN ({marks})', (session_id, *messages))
        db.execute(f'DELETE FROM message_traces WHERE message_id IN ({marks})', tuple(messages))
        db.execute('DELETE FROM memory_extraction_queue WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM tool_artifacts WHERE session_id=?', (session_id,))  # Screenshots.
        db.execute('DELETE FROM changesets WHERE session_id=?', (session_id,))  # Diffs and kept previous file content.
        db.execute('DELETE FROM tool_calls WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM harness_runs WHERE session_id=?', (session_id,))
        if all_rem_disp_ids:
            rem_disp_marks = slots(all_rem_disp_ids)
            for ar in db.execute(
                f'SELECT storage_path FROM remote_artifacts WHERE dispatch_id IN ({rem_disp_marks})',
                tuple(all_rem_disp_ids),
            ).fetchall():
                if ar['storage_path']:
                    local_files_to_wipe.append(Path(ar['storage_path']))
            db.execute(f'DELETE FROM remote_sync_events WHERE dispatch_id IN ({rem_disp_marks})', tuple(all_rem_disp_ids))
            db.execute(f'DELETE FROM remote_changesets WHERE dispatch_id IN ({rem_disp_marks})', tuple(all_rem_disp_ids))
            db.execute(f'DELETE FROM remote_artifacts WHERE dispatch_id IN ({rem_disp_marks})', tuple(all_rem_disp_ids))
            db.execute(f'DELETE FROM remote_dispatches WHERE id IN ({rem_disp_marks})', tuple(all_rem_disp_ids))
        if all_logical_ids:
            log_list = sorted(all_logical_ids)
            db.execute(f'DELETE FROM remote_task_fences WHERE user_id=? AND logical_task_id IN ({slots(log_list)})', (user, *log_list))
        db.execute('DELETE FROM remote_changesets WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM remote_artifacts WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM remote_dispatches WHERE session_id=?', (session_id,))
        if resp_ids:
            db.execute(f'DELETE FROM remote_dispatches WHERE responsibility_id IN ({resp_marks})', tuple(resp_ids))
            db.execute(f"UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN (SELECT id FROM remote_grants WHERE scope_type='responsibility' AND scope_id IN ({resp_marks}))",
                       (stamp, *resp_ids))
            db.execute(f"DELETE FROM remote_grants WHERE scope_type='responsibility' AND scope_id IN ({resp_marks})", tuple(resp_ids))
        if all_rem_grant_ids:
            rg_marks = slots(all_rem_grant_ids)
            db.execute(f'UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN ({rg_marks})', (stamp, *all_rem_grant_ids))
            db.execute(f'DELETE FROM remote_grants WHERE id IN ({rg_marks})', tuple(all_rem_grant_ids))
        db.execute('DELETE FROM remote_snapshots WHERE session_id=?', (session_id,))
        db.execute('UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN (SELECT id FROM remote_grants WHERE session_id=?)', (stamp, session_id))
        db.execute('DELETE FROM remote_grants WHERE session_id=?', (session_id,))
        if resp_ids or agent_runs:
            db.execute(f'DELETE FROM agent_notifications WHERE session_id=? OR responsibility_id IN ({resp_marks}) OR run_id IN ({agent_run_marks})',
                       (session_id, *resp_ids, *agent_runs))
            db.execute(f'DELETE FROM agent_steerings WHERE responsibility_id IN ({resp_marks}) OR applied_run_id IN ({agent_run_marks})',
                       (*resp_ids, *agent_runs))
            db.execute(f'DELETE FROM agent_wakeups WHERE responsibility_id IN ({resp_marks}) OR dependent_run_id IN ({agent_run_marks}) OR resulting_run_id IN ({agent_run_marks})',
                       (*resp_ids, *agent_runs, *agent_runs))
            db.execute(f'UPDATE agent_runs SET parent_run_id=NULL WHERE parent_run_id IN ({agent_run_marks})', tuple(agent_runs))
            db.execute(f'DELETE FROM agent_runs WHERE id IN ({agent_run_marks})', tuple(agent_runs))
            db.execute(f"UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE job_id IN ({resp_marks}) OR job_id IN ({agent_run_marks})",
                       (stamp, *resp_ids, *agent_runs))
            db.execute(f"UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN (SELECT id FROM external_grants WHERE scope_type='responsibility' AND scope_id IN ({resp_marks}))",
                       (stamp, *resp_ids))
            db.execute(f"DELETE FROM external_grants WHERE scope_type='responsibility' AND scope_id IN ({resp_marks})", tuple(resp_ids))
            if resp_ids:
                watch_keys = [f'agent.watch.{rid}' for rid in resp_ids]
                db.execute(f"DELETE FROM metadata WHERE key IN ({slots(watch_keys)})", tuple(watch_keys))
            db.execute(f'DELETE FROM responsibilities WHERE id IN ({resp_marks})', tuple(resp_ids))
        else:
            db.execute('DELETE FROM agent_notifications WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM external_calls WHERE session_id=?', (session_id,))
        db.execute('UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN (SELECT id FROM external_grants WHERE session_id=?)', (stamp, session_id))
        db.execute('DELETE FROM external_grants WHERE session_id=?', (session_id,))
        db.execute(f"DELETE FROM memory_suppressions WHERE source_type='conversation_turn' AND source_id IN ({marks})", tuple(messages))
        db.execute('DELETE FROM session_fts WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM outbox WHERE event_seq IN (SELECT seq FROM events WHERE session_id=?)', (session_id,))
        db.execute('DELETE FROM events WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM messages WHERE conversation_id=?', (conversation,))
        db.execute('DELETE FROM conversations WHERE session_id=?', (session_id,))
        db.execute('UPDATE session_open_items SET resolved_by_session_id=NULL WHERE resolved_by_session_id=?', (session_id,))
        for table in ('session_actions', 'session_artifacts', 'session_decisions', 'session_open_items', 'session_folder_links'):
            db.execute(f'DELETE FROM {table} WHERE session_id=?', (session_id,))
        db.execute(f"DELETE FROM artifacts WHERE job_id IN ({job_marks})", tuple(jobs))
        db.execute('DELETE FROM jobs WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM session_details WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM imported_sessions WHERE session_id=?', (session_id,))
        db.execute('DELETE FROM sessions WHERE id=?', (session_id,))

        for fpath in local_files_to_wipe:
            _zero_and_unlink(fpath)

        # Rebuild every affected .session projection without this session and
        # blank superseded payloads (hashes are kept to recognise our own files).
        not_rewritable = 0
        for folder in folders:
            row = db.execute('SELECT * FROM folders WHERE id=?', (folder,)).fetchone()
            if row is None: continue
            queue_folder(db, folder)
            db.execute("UPDATE projection_outbox SET payload_json='{}' WHERE folder_id=? AND target_revision<(SELECT projection_revision FROM folders WHERE id=?)", (folder, folder))
            if row['last_projection_sha256'] and (row['status'] != 'eligible' or row['retired_at'] or row['projection_status'] in ('shadow_only', 'conflict')):
                not_rewritable += 1
        affected = {'erased': counts, 'derived_replies_excluded': derived, 'facts_forgotten': len(forgotten), 'facts_kept': kept,
                    'folders': folders, 'folders_not_rewritable': not_rewritable, 'conversation_id': conversation}
        record = identifier()
        target_type = 'conversation' if conversation else 'session'
        remote_sync_state = 'pending_remote_ack' if remote_workers_to_purge else 'not_applicable'
        db.execute('''INSERT INTO deletion_records(id,user_id,target_type,target_id,affected_derived_json,remote_sync_state,created_at,reason,command_id)
                      VALUES (?,?,?,?,?,?,?,?,?)''',
                   (record, user, target_type, session_id, json.dumps(affected), remote_sync_state, stamp, reason, command))
        for wid, payload in sorted(remote_workers_to_purge.items()):
            db.execute(
                '''INSERT INTO remote_deletion_queue(id, deletion_id, worker_id, target_type, target_id, dispatch_ids_json, state, created_at, acked_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL)''',
                (
                    identifier(),
                    record,
                    wid,
                    target_type,
                    session_id,
                    json.dumps({'dispatch_ids': sorted(payload['dispatch_ids']), 'snapshot_ids': sorted(payload['snapshot_ids'])}, sort_keys=True),
                    stamp,
                ),
            )
        return self.view(db, db.execute('SELECT * FROM deletion_records WHERE id=?', (record,)).fetchone())

    # ----- retention -----
    def apply_retention(self, *, force=False):
        """Delete conversations/other history not updated within the owner's limit.

        Facts the owner approved are kept (without their erased source link);
        unapproved suggestions are erased with their source."""
        if not self.lock.acquire(blocking=False): return 0
        try:
            if not force and self.last_retention is not None and time.monotonic() - self.last_retention < RETENTION_INTERVAL:
                return 0
            self.last_retention = time.monotonic()
            limits = {'conversation': int(self.store.setting('retention_days_messages')), 'other': int(self.store.setting('retention_days_events'))}
            if not any(limits.values()):
                self.retention_error = None; return 0
            try:
                return self._retention_pass(limits)
            except sqlite3.Error as exc:
                self.retention_error = 'Automatic deletion could not finish and will try again: ' + str(exc)[:200]
                return 0
        finally:
            self.lock.release()

    def _retention_pass(self, limits):
        with self.store.lock:
            rows = self.store.db.execute(f'''SELECT s.id, c.id IS NOT NULL AS chat FROM sessions s JOIN session_details d ON d.session_id=s.id
                LEFT JOIN conversations c ON c.session_id=s.id WHERE s.user_id=?
                AND ((c.id IS NOT NULL AND ?>0 AND julianday(d.updated_at)<julianday('now',?))
                  OR (c.id IS NULL AND ?>0 AND julianday(d.updated_at)<julianday('now',?)))
                AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.conversation_id=c.id AND m.status IN {ACTIVE_MESSAGES})
                AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.session_id=s.id AND j.status IN {ACTIVE_JOBS})
                AND NOT EXISTS(SELECT 1 FROM harness_runs h WHERE h.session_id=s.id AND h.status IN {ACTIVE_JOBS})
                AND NOT EXISTS(SELECT 1 FROM responsibilities r WHERE r.session_id=s.id AND r.state IN ('active','waiting','needs_input','paused'))
                AND NOT EXISTS(SELECT 1 FROM agent_runs ar WHERE ar.session_id=s.id AND ar.status IN ('queued','leased','running'))
                ORDER BY d.updated_at LIMIT ?''',
                (self.store.identity['user_id'], limits['conversation'], f"-{limits['conversation']} days",
                 limits['other'], f"-{limits['other']} days", RETENTION_BATCH)).fetchall()
        deleted = 0
        for row in rows:
            try:
                with self.store.transaction() as db:
                    self.erase_session(db, row['id'], reason='retention', keep_confirmed=True)
                deleted += 1
            except (KeyError, ValueError):
                continue  # Became active or vanished meanwhile; retried next pass.
        if deleted:
            self.store.flush_erased()
            if self.workers is not None:
                self.workers.flush_pending_deletions(user_id=self.store.identity['user_id'])
        self.retention_error = None
        return deleted

    # ----- backups made by the app -----
    def _backup_paths(self):
        folder = self.store.path.parent
        pattern = re.compile(re.escape(self.store.path.name) + r'\.before-v\d+-[0-9a-f-]{36}$')
        found = []
        for entry in os.scandir(folder):
            if not pattern.fullmatch(entry.name): continue
            st = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(st.st_mode): found.append((entry.name, st))
        return sorted(found, key=lambda item: item[1].st_mtime, reverse=True)

    def backups(self):
        return [BackupRecord.model_validate({'name': name, 'byte_size': st.st_size, 'kind': 'before_upgrade',
                    'created_at': datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()}, strict=False).model_dump(mode='json')
                for name, st in self._backup_paths()]

    def delete_backup(self, caller, request):
        self._owner(caller)
        if request.name not in {name for name, _ in self._backup_paths()}:
            raise KeyError('Backup not found')
        path = self.store.path.parent / request.name
        # Overwrite before unlinking so the private history is not left in free disk blocks
        # where the filesystem allows it (copy-on-write/SSD media may still retain old blocks).
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
        try:
            size = os.fstat(fd).st_size; chunk = b'\0' * 1048576; written = 0
            while written < size:
                written += os.write(fd, chunk[:min(len(chunk), size - written)])
            os.fsync(fd)
        finally:
            os.close(fd)
        path.unlink()
        with self.store.transaction() as db:
            record = identifier()
            db.execute('''INSERT INTO deletion_records(id,user_id,target_type,target_id,affected_derived_json,remote_sync_state,created_at,reason)
                          VALUES (?,?,'backup',?,?,'not_applicable',?,'owner_request')''',
                       (record, caller.user_id, request.name, json.dumps({'erased': {'backup_files': 1}}), now()))
            return self.view(db, db.execute('SELECT * FROM deletion_records WHERE id=?', (record,)).fetchone())

    def records(self, limit=50):
        with self.store.lock:
            rows = self.store.db.execute('SELECT * FROM deletion_records WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT ?',
                                         (self.store.identity['user_id'], limit)).fetchall()
            return [self.view(self.store.db, row) for row in rows]

    def database_bytes(self):
        total = 0
        for suffix in ('', '-wal', '-shm'):
            try: total += (Path(str(self.store.path) + suffix)).stat().st_size
            except FileNotFoundError: pass
        return total
