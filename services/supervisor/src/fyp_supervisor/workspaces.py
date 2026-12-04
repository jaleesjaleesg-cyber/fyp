"""Enabled local workspaces, incremental coverage and recoverable projections.

Only directory entries/owned metadata are inspected; ordinary file contents are
not ingested. Periodic reconciliation is a bounded polling watcher, not a
filesystem event subscription or a background service when the app is closed.
"""
import errno
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import threading
import time
from fyp_contracts.models import (identifier, now, prefixed_id, strip_prefix, WorkspaceCoverage,
                                 FolderProjection, FolderRecord, ResolvedSessionView, SessionFolderLinkRecord)
from fyp_supervisor.history import History, relative_name
from fyp_supervisor.policy import Caller, require_owner
from fyp_supervisor.projections import directory, identity, read_metadata, queue_folder, known_hashes, FLAGS, write_projection

HARD_EXCLUSIONS = {'.session', '.git', '.hg', '.svn', '.ssh', '.gnupg', 'credentials', 'secrets', 'vps_never_to_commit'}
DEFAULT_EXCLUSIONS = {'node_modules', '.venv', 'venv', '.env', '__pycache__', '.cache', '.local', '.tox', 'target', 'dist', 'build', 'vendor'}


class ReconcileNeeded(ValueError):
    pass


def excluded_reason(store, db, project, path):
    """Why a workspace-relative path is off limits, or None (also used by file tools)."""
    root = Path(project['root_path']); absolute = root / path
    if store.path.parent == absolute or store.path.parent in absolute.parents:
        return 'Assistant internal state is excluded'
    if path != '.':
        parts = PurePosixPath(path).parts
        if any(p.lower() in HARD_EXCLUSIONS for p in parts): return 'Protected credential or version-control directory'
        defaults = DEFAULT_EXCLUSIONS - set(json.loads(project['disabled_defaults_json']))
        if any(p in defaults for p in parts): return 'Default dependency/cache/build exclusion'
        if any(fnmatch.fnmatchcase(path, p) or any(fnmatch.fnmatchcase(part, p) for part in parts) for p in json.loads(project['custom_exclusions_json'])):
            return 'Owner workspace exclusion'
    for other in db.execute('SELECT root_path FROM workspace_projects WHERE project_id!=?', (project['project_id'],)):
        other_root = Path(other[0])
        if root in other_root.parents and (absolute == other_root or other_root in absolute.parents):
            return 'Owned by a more specific registered workspace'
    return None


class Workspaces:
    def __init__(self, store, *, poll_interval=.25, reconcile_interval=15, batch_size=128, after_publish=None, before_publish=None):
        self.store = store; self.history = History(store)
        self.owner = Caller(store.identity['user_id'], 'direct_ui')
        self.lock = threading.RLock(); self.stopping = threading.Event(); self.wakeup = threading.Event()
        self.thread = None; self.iterators = {}; self.next_scan = {}
        self.poll_interval = poll_interval; self.reconcile_interval = reconcile_interval; self.batch_size = batch_size
        self.before_publish = before_publish
        self.after_publish = after_publish  # Fault injection after actual publication, before DB acknowledgement.
        with store.transaction() as db:
            db.execute("UPDATE projection_outbox SET state='pending' WHERE state='writing'")

    def _owner(self, caller):
        require_owner(caller, self.store.identity['user_id'])

    def _project(self, db, project):
        row = db.execute('SELECT * FROM workspace_projects WHERE project_id=? AND user_id=?', (str(project), self.owner.user_id)).fetchone()
        if row is None: raise KeyError('Workspace not found')
        return row

    def _rules(self, custom, disabled):
        if set(disabled) - DEFAULT_EXCLUSIONS:
            raise ValueError('Only ordinary default exclusions may be disabled')
        for pattern in custom:
            if not pattern or len(pattern) > 200 or pattern.startswith('/') or '\\' in pattern or '..' in PurePosixPath(pattern).parts:
                raise ValueError('Exclusions must be relative glob patterns')

    def _excluded(self, db, project, path):
        return excluded_reason(self.store, db, project, path)

    def _open(self, project, relative):
        relative_name(relative)
        root_context = directory(project['root_path'])
        root = root_context.__enter__()
        try:
            with self.store.lock:
                scan = self.store.db.execute('SELECT root_identity FROM workspace_scans WHERE project_id=?', (project['project_id'],)).fetchone()
                if identity(os.fstat(root)) != scan[0]: raise ReconcileNeeded('Workspace root identity changed; explicit reconciliation required')
                reason = self._excluded(self.store.db, project, relative)
            if reason: raise ValueError(reason)
            fd = os.dup(root)
            try:
                for part in (() if relative == '.' else PurePosixPath(relative).parts):
                    child = os.open(part, FLAGS, dir_fd=fd); os.close(fd); fd = child
                return fd
            except BaseException:
                os.close(fd); raise
        finally:
            root_context.__exit__(None, None, None)

    def register(self, caller, request):
        self._owner(caller); self._rules(request.custom_exclusions, request.disabled_default_exclusions)
        if not request.name.strip(): raise ValueError("Workspace name is empty")
        path = Path(request.root_path)
        if not path.is_absolute() or str(path) != request.root_path or '..' in path.parts or path == Path('/'):
            raise ValueError('Choose a normalized absolute workspace directory, not the filesystem root')
        if path.parts[1] in {'proc', 'sys', 'dev'}:
            raise ValueError('Operating system virtual filesystems cannot be workspaces')
        if path == self.store.path.parent or self.store.path.parent in path.parents:
            raise ValueError('Assistant private state cannot be registered as a workspace')
        with self.lock, directory(path) as fd:
            st = os.fstat(fd)
            with self.store.transaction() as db:
                existing = db.execute('SELECT project_id FROM workspace_projects WHERE root_path=?', (str(path),)).fetchone()
                if existing:
                    project = existing[0]
                    if request.project_id is not None and str(request.project_id) != project: raise ValueError('Root belongs to another project')
                    current = db.execute('SELECT root_identity FROM workspace_scans WHERE project_id=?', (project,)).fetchone()[0]
                    if current != identity(st): raise ValueError('Registered root identity changed')
                else:
                    project = str(request.project_id) if request.project_id else identifier(); stamp = now()
                    if request.project_id:
                        self.history._project(db,project)
                        if db.execute('SELECT 1 FROM workspace_projects WHERE project_id=?',(project,)).fetchone(): raise ValueError('Project already has a registered root')
                    else:
                        db.execute('INSERT INTO projects VALUES (?,?,?)', (project, caller.user_id, request.name.strip()))
                    db.execute('''INSERT INTO workspace_projects(project_id,user_id,name,root_path,custom_exclusions_json,
                       disabled_defaults_json,registration_state,created_at,updated_at) VALUES (?,?,?,?,?,?,'scanning',?,?)''',
                       (project, caller.user_id, request.name.strip(), str(path), json.dumps(request.custom_exclusions), json.dumps(request.disabled_default_exclusions), stamp, stamp))
                    db.execute('INSERT INTO workspace_scans(project_id,root_identity,updated_at) VALUES (?,?,?)', (project, identity(st), stamp))
                    self._begin(db, project)
                    for folder in db.execute('SELECT id FROM folders WHERE project_id=? AND retired_at IS NULL',(project,)).fetchall(): queue_folder(db,folder[0])
                # Parent roots must cease projecting this subtree immediately.
                for parent in db.execute('SELECT * FROM workspace_projects WHERE project_id!=?', (project,)).fetchall():
                    if Path(parent['root_path']) in path.parents:
                        for folder in db.execute('SELECT * FROM folders WHERE project_id=? AND retired_at IS NULL', (parent['project_id'],)).fetchall():
                            if self._excluded(db, parent, folder['relative_path']):
                                db.execute("UPDATE folders SET status='excluded',status_reason=?,projection_status='shadow_only' WHERE id=?", ('Owned by a more specific registered workspace', folder['id']))
            if request.configure_vcs_exclude: self._vcs_or_pause(project)
            self.wakeup.set()
            return self.coverage(caller, project)

    def _begin(self, db, project):
        self._close_iterators(project)
        db.execute('UPDATE workspace_scans SET generation=generation+1,completed=0,last_error=NULL,updated_at=? WHERE project_id=?', (now(), project))
        generation = db.execute('SELECT generation FROM workspace_scans WHERE project_id=?', (project,)).fetchone()[0]
        db.execute("UPDATE workspace_projects SET registration_state='scanning',updated_at=? WHERE project_id=?", (now(), project))
        db.execute("INSERT INTO workspace_scan_queue VALUES (?,'.',NULL,?,'pending') ON CONFLICT(project_id,relative_path) DO UPDATE SET generation=excluded.generation,state='pending'", (project, generation))

    def rescan(self, caller, project):
        self._owner(caller)
        with self.lock, self.store.transaction() as db:
            self._project(db, project); self._begin(db, str(project))
        self.wakeup.set(); return self.coverage(caller, project)

    def exclusions(self, caller, project, request):
        self._owner(caller); self._rules(request.custom_exclusions, request.disabled_default_exclusions)
        with self.lock:
            with self.store.transaction() as db:
                self._project(db, project)
                db.execute('UPDATE workspace_projects SET custom_exclusions_json=?,disabled_defaults_json=? WHERE project_id=?', (json.dumps(request.custom_exclusions), json.dumps(request.disabled_default_exclusions), str(project)))
                self._begin(db, str(project))
            if request.configure_vcs_exclude: self._vcs_or_pause(str(project))
            self.wakeup.set(); return self.coverage(caller, project)

    def _vcs_or_pause(self, project):
        try: self._vcs_exclude(project)
        except (OSError,ValueError) as exc:
            with self.store.transaction() as db:
                db.execute("UPDATE workspace_projects SET registration_state='paused' WHERE project_id=?",(project,))
                db.execute('UPDATE workspace_scans SET last_error=? WHERE project_id=?',('VCS exclusion not configured; workspace paused: '+str(exc)[:250],project))
            raise ValueError('VCS exclusion not configured; workspace was registered but paused. Inspect coverage before resuming.') from exc

    def pause(self, caller, project, paused):
        self._owner(caller)
        with self.lock, self.store.transaction() as db:
            self._project(db, project)
            if paused:
                self._close_iterators(str(project)); db.execute("UPDATE workspace_projects SET registration_state='paused' WHERE project_id=?", (str(project),))
            else: self._begin(db, str(project))
        self.wakeup.set(); return self.coverage(caller, project)

    def _vcs_exclude(self, project):
        # Explicit setup opt-in only. A worktree .git file, symlink, missing git
        # tree or unknown special exclude file is refused, never redirected.
        with self.store.lock: row = self._project(self.store.db, project)
        fd = self._open(row, '.')
        try:
            git = os.open('.git', FLAGS, dir_fd=fd)
            try:
                info = os.open('info', FLAGS, dir_fd=git)
                try:
                    out = os.open('exclude', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=info)
                    try:
                        st = os.fstat(out)
                        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 65536: raise ValueError('Git exclude file is not safe to update')
                        old = os.read(out, 65537)
                        lines = old.decode('utf-8').splitlines()
                        if '.session' not in lines:
                            os.lseek(out, 0, os.SEEK_END)
                            os.write(out, (b'\n' if old and not old.endswith(b'\n') else b'') + b'# Local assistant folder history\n.session\n.fyp-session-*.tmp\n')
                            os.fsync(out)
                    finally: os.close(out)
                finally: os.close(info)
            finally: os.close(git)
        finally: os.close(fd)
        with self.store.transaction() as db: db.execute('UPDATE workspace_projects SET vcs_exclusion_configured=1 WHERE project_id=?', (project,))

    def _observe(self, db, project, path, parent, st, generation, reason=None):
        row = db.execute('SELECT * FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL', (project['project_id'], path)).fetchone()
        folder = row['id'] if row else identifier(); stamp = now()
        status = 'excluded' if reason else 'eligible'
        if not reason and not st.st_mode & 0o222:
            status, reason = 'read_only', 'Directory has no write permission; central shadow retained'
        if row and row['device_inode'] and row['device_inode'] != identity(st) and not reason:
            status, reason = 'reconcile_needed', 'Directory identity differs from the registered location'
        if row:
            db.execute('''UPDATE folders SET parent_id=?,status=?,status_reason=?,scan_generation=?,
                        device_inode=COALESCE(device_inode,?),updated_at=? WHERE id=?''', (parent, status, reason, generation, identity(st), stamp, folder))
        else:
            db.execute('''INSERT INTO folders(id,project_id,parent_id,relative_path,device_inode,status,status_reason,scan_generation,created_at,updated_at)
                          VALUES (?,?,?,?,?,?,?,?,?,?)''', (folder, project['project_id'], parent, path, identity(st), status, reason, generation, stamp, stamp))
        portable = '\\' not in path and not (len(path)>1 and path[0].isalpha() and path[1]==':')
        if portable: queue_folder(db, folder)
        if status in {'eligible','read_only'}:
            db.execute("UPDATE projection_outbox SET state='pending' WHERE folder_id=? AND target_revision=(SELECT projection_revision FROM folders WHERE id=?) AND state NOT IN ('pending','writing')", (folder, folder))
            db.execute("UPDATE folders SET projection_status='pending' WHERE id=?", (folder,))
        if status != 'eligible': db.execute("UPDATE folders SET projection_status='shadow_only' WHERE id=?", (folder,))
        return folder, status

    def _close_iterators(self, project=None):
        for key in list(self.iterators):
            if project is None or key[0] == project:
                fd, iterator = self.iterators.pop(key); iterator.close(); os.close(fd)

    def _scan(self, project, generation, budget):
        with self.store.lock:
            queue = self.store.db.execute("SELECT * FROM workspace_scan_queue WHERE project_id=? AND generation=? AND state='pending' ORDER BY length(relative_path),relative_path LIMIT 1", (project['project_id'], generation)).fetchone()
        if queue is None: return 0
        key = (project['project_id'], queue['relative_path'])
        try:
            if key not in self.iterators:
                fd = self._open(project, queue['relative_path'])
                try:
                    st = os.fstat(fd)
                    with self.store.transaction() as db:
                        folder, status = self._observe(db, project, queue['relative_path'], queue['parent_id'], st, generation)
                    if status not in {'eligible','read_only'}:
                        os.close(fd)
                        with self.store.transaction() as db: db.execute("UPDATE workspace_scan_queue SET state='done' WHERE project_id=? AND relative_path=?", key)
                        return 1
                    self.iterators[key] = (fd, os.scandir(fd))
                except BaseException:
                    try: os.close(fd)
                    except OSError: pass
                    raise
            fd, iterator = self.iterators[key]
            with self.store.lock: parent = self.store.db.execute('SELECT id FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL', key).fetchone()[0]
            consumed = 0
            while consumed < budget:
                try: entry = next(iterator)
                except StopIteration:
                    iterator.close(); os.close(fd); self.iterators.pop(key)
                    with self.store.transaction() as db: db.execute("UPDATE workspace_scan_queue SET state='done' WHERE project_id=? AND relative_path=?", key)
                    return max(consumed, 1)
                consumed += 1
                if not entry.is_dir(follow_symlinks=False) and not entry.is_symlink(): continue
                path = entry.name if queue['relative_path'] == '.' else queue['relative_path'] + '/' + entry.name
                if len(path) > 4096: raise ValueError('Directory exceeds the metadata relative-path length limit')
                st = entry.stat(follow_symlinks=False)
                with self.store.transaction() as db:
                    reason = 'Symbolic links are never followed' if entry.is_symlink() else self._excluded(db, project, path)
                    if '\\' in path or (len(path)>1 and path[0].isalpha() and path[1]==':'):
                        reason = 'Directory name is outside the portable metadata path format'
                    folder, status = self._observe(db, project, path, parent, st, generation, reason)
                    if status in {'eligible','read_only'}:
                        db.execute("INSERT INTO workspace_scan_queue VALUES (?,?,?,?,'pending') ON CONFLICT(project_id,relative_path) DO UPDATE SET generation=excluded.generation,parent_id=excluded.parent_id,state=CASE WHEN generation=excluded.generation THEN state ELSE 'pending' END", (project['project_id'], path, parent, generation))
            return consumed
        except (OSError, ValueError) as exc:
            if key in self.iterators:
                fd, iterator = self.iterators.pop(key); iterator.close(); os.close(fd)
            with self.store.transaction() as db:
                db.execute("UPDATE workspace_scan_queue SET state='done' WHERE project_id=? AND relative_path=?", key)
                db.execute('UPDATE workspace_scans SET last_error=? WHERE project_id=?', (str(exc)[:400], project['project_id']))
            return 1

    def _project_one(self, project, outbox):
        with self.store.lock:
            folder = self.store.db.execute('SELECT * FROM folders WHERE id=?', (outbox['folder_id'],)).fetchone()
        fd = None
        try:
            if outbox['target_revision'] != folder['projection_revision']:
                with self.store.transaction() as db: db.execute("UPDATE projection_outbox SET state='superseded',error='A newer canonical revision exists' WHERE id=?",(outbox['id'],))
                return
            if folder['status'] != 'eligible' or folder['retired_at'] is not None:
                self._projection_state(outbox, 'shadow_only', folder['status_reason'] or 'Folder not eligible'); return
            fd = self._open(project, folder['relative_path'])
            if identity(os.fstat(fd)) != folder['device_inode']: raise ReconcileNeeded('Folder identity changed; reconcile before projection')
            if not os.fstat(fd).st_mode & 0o222: raise PermissionError('Directory is read-only')
            current = read_metadata(fd)
            digest = hashlib.sha256(current).hexdigest() if current is not None else None
            with self.store.lock:
                hashes = known_hashes(self.store.db, folder['id'])
            if current is not None and digest not in hashes and folder['owner_resolution'] == 'keep_shadow' and folder['owner_resolution_sha256'] == digest:
                self._projection_state(outbox, 'shadow_only', 'You kept the existing .session file unchanged; this folder\'s history stays in the app'); return
            if current is not None and digest not in hashes:
                # A known parent projection at exactly this physical location
                # can transfer ownership after explicit nested-root registration.
                transferred = False
                try:
                    old = FolderProjection.model_validate_json(current)
                    with self.store.lock:
                        previous = self.store.db.execute('SELECT f.*,w.root_path FROM folders f JOIN workspace_projects w ON w.project_id=f.project_id WHERE f.id=?', (strip_prefix(old.folder_id, 'folder'),)).fetchone()
                    transferred = bool(previous and previous['status']=='excluded' and previous['last_projection_sha256']==digest and Path(previous['root_path']) / previous['relative_path'] == Path(project['root_path']) / folder['relative_path'])
                    if transferred: hashes.add(digest)
                    elif previous is not None:
                        with self.store.transaction() as db:
                            db.execute('UPDATE folders SET conflict_source_folder_id=? WHERE id=?', (previous['id'],folder['id']))
                        raise ReconcileNeeded('Known folder metadata was copied or moved; explicit reconciliation required')
                except ReconcileNeeded: raise
                except (ValueError, KeyError): pass
                if not transferred: raise ValueError('Existing .session is foreign, copied, or externally edited')
            payload = outbox['payload_json'].encode()
            FolderProjection.model_validate_json(payload)
            if hashlib.sha256(payload).hexdigest() != outbox['payload_sha256']: raise ValueError('Queued projection hash mismatch')
            with self.store.transaction() as db: db.execute("UPDATE projection_outbox SET state='writing' WHERE id=?", (outbox['id'],))
            # A crashed writer's deterministic staging name can be recovered
            # using the canonical bytes; unknown staging files remain untouched.
            with self.store.lock:
                older=self.store.db.execute('SELECT staging_name,staging_identity FROM projection_outbox WHERE folder_id=? AND target_revision<?',(folder['id'],outbox['target_revision'])).fetchall()
            for old in older:
                stale=old['staging_name']
                if not stale or Path(stale).name!=stale or not stale.startswith('.fyp-session-'+folder['id']+'-'): continue
                try:
                    st=os.stat(stale,dir_fd=fd,follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode) and st.st_nlink==1 and identity(st)==old['staging_identity']: os.unlink(stale,dir_fd=fd)
                except OSError: pass
            if digest != outbox['payload_sha256']:
                stage=outbox['staging_name']; stage_identity=outbox['staging_identity']
                if stage and (Path(stage).name!=stage or not stage.startswith('.fyp-session-'+folder['id']+'-')): raise ValueError('Invalid recorded staging name')
                # Before the inode is recorded, no private payload is written.
                # A crash in that small creation gap can leave an unattested
                # empty file; preserve it and choose a fresh exclusive name.
                if not stage or (stage_identity is None and os.path.lexists(f'/proc/self/fd/{fd}/{stage}')):
                    stage=f".fyp-session-{folder['id']}-{outbox['target_revision']}-{identifier()}.tmp"
                    stage_identity=None
                    with self.store.transaction() as db: db.execute('UPDATE projection_outbox SET staging_name=?,staging_identity=NULL WHERE id=?',(stage,outbox['id']))
                def attest(handle):
                    with self.store.transaction() as db:
                        db.execute('UPDATE projection_outbox SET staging_identity=? WHERE id=?',(identity(os.fstat(handle)),outbox['id']))
                write_projection(fd,payload,accepted_hashes=hashes,before_publish=self.before_publish,
                                 staging_name=stage,staging_identity=stage_identity,on_stage_open=attest)
            if self.after_publish: self.after_publish(folder['id'])
            self._projection_state(outbox, 'completed', None)
        except PermissionError:
            self._projection_state(outbox, 'shadow_only', 'Read-only directory or metadata; central shadow retained', folder_status='read_only')
        except (ValueError, OSError) as exc:
            if getattr(exc,'errno',None) == errno.EROFS:
                self._projection_state(outbox,'shadow_only','Read-only filesystem; central shadow retained',folder_status='read_only'); return
            conflict = isinstance(exc, ValueError) or getattr(exc, 'errno', None) in {errno.ELOOP, errno.EEXIST}
            self._projection_state(outbox, 'conflict' if conflict else 'failed', str(exc)[:400], folder_status='reconcile_needed' if isinstance(exc,ReconcileNeeded) else ('foreign_conflict' if conflict else None))
        finally:
            if fd is not None: os.close(fd)

    def _projection_state(self, outbox, state, reason, folder_status=None):
        with self.store.transaction() as db:
            db.execute('UPDATE projection_outbox SET state=?,error=?,updated_at=? WHERE id=?', (state, reason, now(), outbox['id']))
            if state == 'completed':
                db.execute("UPDATE folders SET projected_revision=?,last_projection_sha256=?,projection_status=CASE WHEN projection_revision=? THEN 'current' ELSE 'pending' END,status_reason=NULL WHERE id=?", (outbox['target_revision'], outbox['payload_sha256'], outbox['target_revision'], outbox['folder_id']))
            else:
                db.execute('UPDATE folders SET projection_status=?,status_reason=? WHERE id=?', ('shadow_only' if state=='shadow_only' else ('conflict' if state=='conflict' else 'failed'), reason, outbox['folder_id']))
            if folder_status: db.execute('UPDATE folders SET status=? WHERE id=?', (folder_status, outbox['folder_id']))

    def step(self):
        with self.lock:
            with self.store.lock: projects = self.store.db.execute("SELECT * FROM workspace_projects WHERE registration_state!='paused'").fetchall()
            for project in projects:
                with self.store.lock: scan = self.store.db.execute('SELECT * FROM workspace_scans WHERE project_id=?', (project['project_id'],)).fetchone()
                if scan['completed'] and time.monotonic() >= self.next_scan.get(project['project_id'], 0):
                    with self.store.transaction() as db: self._begin(db, project['project_id'])
                    with self.store.lock: scan = self.store.db.execute('SELECT * FROM workspace_scans WHERE project_id=?', (project['project_id'],)).fetchone()
                budget = self.batch_size
                while budget > 0:
                    used = self._scan(project, scan['generation'], budget)
                    if used == 0: break
                    budget -= used
                with self.store.transaction() as db:
                    pending = db.execute("SELECT count(*) FROM workspace_scan_queue WHERE project_id=? AND generation=? AND state='pending'", (project['project_id'], scan['generation'])).fetchone()[0]
                    current = db.execute('SELECT * FROM workspace_scans WHERE project_id=?', (project['project_id'],)).fetchone()
                    if not pending and not current['completed']:
                        if not current['last_error']:
                            for stale in db.execute('SELECT * FROM folders WHERE project_id=? AND scan_generation!=? AND retired_at IS NULL', (project['project_id'], scan['generation'])).fetchall():
                                reason = self._excluded(db, project, stale['relative_path'])
                                db.execute("UPDATE folders SET status=?,status_reason=?,projection_status='shadow_only' WHERE id=?", ('excluded' if reason else 'missing', reason or 'Directory was not observed at its registered location', stale['id']))
                        db.execute('UPDATE workspace_scans SET completed=1,updated_at=? WHERE project_id=?', (now(), project['project_id']))
                        db.execute('UPDATE workspace_projects SET registration_state=?,updated_at=? WHERE project_id=?', ('error' if current['last_error'] else 'ready', now(), project['project_id']))
                        self.next_scan[project['project_id']] = time.monotonic() + self.reconcile_interval
                with self.store.lock:
                    pending_projections = self.store.db.execute("SELECT o.* FROM projection_outbox o JOIN folders f ON f.id=o.folder_id WHERE o.project_id=? AND o.state='pending' AND o.target_revision=f.projection_revision ORDER BY o.id LIMIT ?", (project['project_id'], self.batch_size)).fetchall()
                for outbox in pending_projections: self._project_one(project, outbox)

    def _suggestion(self, db, row):
        source = db.execute('SELECT * FROM folders WHERE id=?', (row['conflict_source_folder_id'],)).fetchone() if row['conflict_source_folder_id'] else None
        if source is not None:
            same_identity = bool(source['device_inode']) and source['device_inode'] == row['device_inode']
            # A missing original suggests a move only when no other claimant is
            # the same directory (a rename keeps it); the rest look like copies.
            other = source['device_inode'] and db.execute('SELECT 1 FROM folders WHERE conflict_source_folder_id=? AND id!=? AND device_inode=?',
                                                         (source['id'], row['id'], source['device_inode'])).fetchone()
            moved = source['project_id'] == row['project_id'] and (same_identity or (source['status'] == 'missing' and not other))
            return source, 'confirm_rename' if moved else 'assign_new_identity'
        if row['status'] == 'reconcile_needed' and row['status_reason'] == 'Directory identity differs from the registered location':
            return None, 'accept_identity'
        return None, None

    def _folder_view(self, db, row):
        source, suggestion = self._suggestion(db, row)
        return FolderRecord.model_validate({'version':1,'folder_id':row['id'],'prefixed_folder_id':prefixed_id('folder',row['id']),
            'project_id':row['project_id'],'prefixed_project_id':prefixed_id('project',row['project_id']), 'parent_id':row['parent_id'],
            'relative_path':row['relative_path'],'status':row['status'],'status_reason':row['status_reason'],
            'projection_revision':row['projection_revision'],'projected_revision':row['projected_revision'],'projection_status':row['projection_status'],
            'summary':row['summary'],'recent_session_count':db.execute('SELECT count(*) FROM session_folder_links WHERE folder_id=?',(row['id'],)).fetchone()[0],
            'open_item_count':db.execute("SELECT count(*) FROM session_open_items WHERE folder_id=? AND status='open'",(row['id'],)).fetchone()[0],
            'location_history':json.loads(row['location_history_json']),'conflict_source_folder_id':row['conflict_source_folder_id'],
            'conflict_source_relative_path':source['relative_path'] if source is not None else None,'conflict_source_status':source['status'] if source is not None else None,
            'suggested_resolution':suggestion,'owner_resolution':row['owner_resolution'],'retired_at':row['retired_at'],'retired_reason':row['retired_reason'],
            'conflict_source_workspace':self._workspace_name(db,source) if source is not None and source['project_id']!=row['project_id'] else None,
            'updated_at':row['updated_at']},strict=False).model_dump(mode='json')

    def _workspace_name(self, db, folder):
        found = db.execute('SELECT name FROM workspace_projects WHERE project_id=?', (folder['project_id'],)).fetchone()
        return found[0] if found else 'another workspace'

    def coverage(self, caller, project, *, offset=0, limit=200):
        self._owner(caller)
        if not 0 <= offset <= 2**31-1 or not 1 <= limit <= 500: raise ValueError("Invalid folder page")
        with self.lock, self.store.lock:
            db = self.store.db; row = self._project(db, project)
            scan = db.execute('SELECT * FROM workspace_scans WHERE project_id=?',(str(project),)).fetchone()
            folders = [self._folder_view(db, f) for f in db.execute('SELECT * FROM folders WHERE project_id=? ORDER BY relative_path,retired_at IS NOT NULL,retired_at LIMIT ? OFFSET ?',(str(project),limit,offset))]
            listed = db.execute('SELECT count(*) FROM folders WHERE project_id=?',(str(project),)).fetchone()[0]
            groups = db.execute('SELECT status,projection_status,count(*) AS n FROM folders WHERE project_id=? GROUP BY status,projection_status',(str(project),)).fetchall()
            counts = {status:sum(g['n'] for g in groups if g['status']==status) for status in ['eligible','excluded','read_only','foreign_conflict','missing','reconcile_needed','retired']}
            total = sum(g['n'] for g in groups if g['status']!='retired')
            result = {'version':1,'project_id':row['project_id'],'prefixed_project_id':prefixed_id('project',row['project_id']),'name':row['name'],
                'root_path':row['root_path'],'registration_state':row['registration_state'],'vcs_exclusion_configured':bool(row['vcs_exclusion_configured']),
                'custom_exclusions':json.loads(row['custom_exclusions_json']),'disabled_default_exclusions':json.loads(row['disabled_defaults_json']),
                'total_discovered':total,'eligible_count':counts['eligible'],'projected_current_count':sum(g['n'] for g in groups if g['status']=='eligible' and g['projection_status']=='current'),
                'folder_offset':offset,'folder_limit':limit,'has_more_folders':offset+len(folders)<listed,
                'pending_count':sum(g['n'] for g in groups if g['projection_status']=='pending'),'excluded_count':counts['excluded'],'read_only_count':counts['read_only'],
                'conflict_or_foreign_count':counts['foreign_conflict'],'reconcile_needed_count':counts['reconcile_needed'],'missing_count':counts['missing'],'retired_count':counts['retired'],
                'scan_pending_count':db.execute("SELECT count(*) FROM workspace_scan_queue WHERE project_id=? AND generation=? AND state='pending'",(str(project),scan['generation'])).fetchone()[0],
                'last_error':scan['last_error'],'folders':folders,'updated_at':row['updated_at']}
            return WorkspaceCoverage.model_validate(result,strict=False).model_dump(mode='json')

    def list(self, caller):
        self._owner(caller)
        with self.store.lock: ids = [r[0] for r in self.store.db.execute('SELECT project_id FROM workspace_projects WHERE user_id=? ORDER BY created_at',(caller.user_id,))]
        return {'version':1,'workspaces':[self.coverage(caller,p) for p in ids]}

    def projection(self, caller, folder_id):
        self._owner(caller)
        with self.store.lock:
            folder = self.store.db.execute('SELECT * FROM folders WHERE id=?',(str(folder_id),)).fetchone()
            if folder is None: raise KeyError('Folder not found')
            self._project(self.store.db,folder['project_id'])
            if folder['shadow_projection_json'] is None: raise ValueError('Folder projection has not been prepared; rescan the workspace')
            return {'version':1,'folder_id':folder['id'],'projection':json.loads(folder['shadow_projection_json']),'projection_status':folder['projection_status']}

    # ----- B305 owner reconciliation, relocation and session resolution -----
    def _history(self, db, location, reason, **extra):
        return {'relative_path': location, 'changed_at': now(), 'reason': reason, **extra}

    def _append_history(self, db, folder_id, entry):
        row = db.execute('SELECT location_history_json FROM folders WHERE id=?', (folder_id,)).fetchone()
        history = json.loads(row[0])[-49:] + [entry]
        db.execute('UPDATE folders SET location_history_json=? WHERE id=?', (json.dumps(history), folder_id))

    def _references(self, db, folder_id):
        checks = ['SELECT 1 FROM session_folder_links WHERE folder_id=?', 'SELECT 1 FROM session_open_items WHERE folder_id=?',
                  'SELECT 1 FROM session_details WHERE folder_id=?', "SELECT 1 FROM memory_items WHERE scope_type='folder' AND scope_id=?",
                  'SELECT 1 FROM memory_extraction_queue WHERE folder_id=?', 'SELECT 1 FROM context_manifests WHERE folder_id=?',
                  'SELECT 1 FROM session_artifacts WHERE folder_id=?', 'SELECT 1 FROM session_decisions WHERE folder_id=?']
        return any(db.execute(sql, (folder_id,)).fetchone() for sql in checks)

    def _current_metadata(self, project, relative):
        fd = self._open(project, relative)
        try:
            st = os.fstat(fd); data = read_metadata(fd)
            return identity(st), data
        finally:
            os.close(fd)

    def reconcile(self, caller, project, request):
        """Apply one explicit owner decision; nothing here is inferred automatically."""
        self._owner(caller)
        folder_id = str(request.folder_id)
        with self.lock:
            with self.store.lock:
                workspace = self._project(self.store.db, project)
                folder = self.store.db.execute('SELECT * FROM folders WHERE id=? AND project_id=?', (folder_id, workspace['project_id'])).fetchone()
            if folder is None: raise KeyError('Folder not found')
            action = request.action
            if action == 'confirm_rename':
                self._confirm_rename(workspace, folder, request)
            elif action in {'assign_new_identity', 'keep_shadow'}:
                if folder['status'] not in {'eligible', 'reconcile_needed', 'foreign_conflict'}:
                    raise ValueError('This folder is not currently eligible for a .session file')
                if action == 'assign_new_identity' and not folder['conflict_source_folder_id']:
                    raise ValueError('Only a folder whose .session was copied from another folder can be kept as a separate copy')
                _, data = self._current_metadata(workspace, folder['relative_path'])
                if data is None: raise ValueError('The .session file is no longer present; rescan instead')
                digest = hashlib.sha256(data).hexdigest()
                if action == 'assign_new_identity':
                    try: copied = FolderProjection.model_validate_json(data)
                    except ValueError: raise ValueError('The existing .session is not a recognised copy; keep it or move it aside')
                    if strip_prefix(copied.folder_id, 'folder') != folder['conflict_source_folder_id']:
                        raise ValueError('The .session file changed since it was reviewed; reload and decide again')
                with self.store.transaction() as db:
                    if action == 'assign_new_identity':
                        # Owner approved replacing exactly this copied content.
                        db.execute("""UPDATE folders SET status='eligible',status_reason=NULL,conflict_source_folder_id=NULL,last_projection_sha256=?,
                                      owner_resolution=NULL,owner_resolution_sha256=NULL,updated_at=? WHERE id=?""", (digest, now(), folder_id))
                        self._append_history(db, folder_id, self._history(db, folder['relative_path'], 'owner_confirmed_copy', copied_from_folder_id=folder['conflict_source_folder_id']))
                    else:
                        db.execute("""UPDATE folders SET status='eligible',status_reason=NULL,conflict_source_folder_id=NULL,owner_resolution='keep_shadow',
                                      owner_resolution_sha256=?,projection_status='shadow_only',updated_at=? WHERE id=?""", (digest, now(), folder_id))
                    queue_folder(db, folder_id)
                    db.execute("UPDATE projection_outbox SET state='pending',error=NULL WHERE folder_id=? AND target_revision=(SELECT projection_revision FROM folders WHERE id=?) AND state NOT IN ('pending','writing')", (folder_id, folder_id))
            elif action == 'split_history':
                if folder['status'] != 'reconcile_needed' or folder['conflict_source_folder_id'] or folder['retired_at']:
                    raise ValueError('Only a folder whose directory was replaced can start a separate history')
                current, _ = self._current_metadata(workspace, folder['relative_path'])
                with self.store.transaction() as db:
                    folder_id = self._split(db, folder, current)
            elif action == 'accept_identity':
                if folder['status'] != 'reconcile_needed' or folder['conflict_source_folder_id']:
                    raise ValueError('Only a folder whose directory identity changed can be accepted as the same folder')
                current, _ = self._current_metadata(workspace, folder['relative_path'])
                with self.store.transaction() as db:
                    db.execute("UPDATE folders SET device_inode=?,status='eligible',status_reason=NULL,updated_at=? WHERE id=?", (current, now(), folder_id))
                    self._append_history(db, folder_id, self._history(db, folder['relative_path'], 'owner_accepted_replaced_directory'))
                    queue_folder(db, folder_id)
                    db.execute("UPDATE projection_outbox SET state='pending',error=NULL WHERE folder_id=? AND target_revision=(SELECT projection_revision FROM folders WHERE id=?) AND state NOT IN ('pending','writing')", (folder_id, folder_id))
                    db.execute("UPDATE folders SET projection_status='pending' WHERE id=?", (folder_id,))
            else:  # rebuild_projection
                if folder['projection_status'] not in {'failed', 'conflict'} and folder['status'] != 'reconcile_needed':
                    raise ValueError('Nothing to retry for this folder')
                with self.store.transaction() as db:
                    db.execute("UPDATE projection_outbox SET state='pending',error=NULL WHERE folder_id=? AND target_revision=? AND state IN ('failed','conflict')", (folder_id, folder['projection_revision']))
                    db.execute("UPDATE folders SET projection_status='pending' WHERE id=?", (folder_id,))
            with self.store.transaction() as db: self._begin(db, workspace['project_id'])
            self.wakeup.set()
            # A confirmed move keeps the original identity; the duplicate record is gone.
            # A split returns the new identity now current at this location.
            result = str(request.source_folder_id) if action == 'confirm_rename' else folder_id
            with self.store.lock:
                return self._folder_view(self.store.db, self.store.db.execute('SELECT * FROM folders WHERE id=?', (result,)).fetchone())

    def _split(self, db, folder, current):
        """Retire the old identity with all of its history; start a new one here.

        Sessions, folder memory and links stay attached to the retired record, so
        nothing from the earlier directory is inherited by the replacement."""
        stamp = now(); new = identifier()
        self._append_history(db, folder['id'], self._history(db, folder['relative_path'], 'owner_split_replaced_directory', new_folder_id=new))
        db.execute("""UPDATE folders SET status='retired',status_reason='An earlier folder at this location; its history is kept in the app',
                      retired_at=?,retired_reason='replaced_directory',projection_status='shadow_only',conflict_source_folder_id=NULL,updated_at=? WHERE id=?""",
                   (stamp, stamp, folder['id']))
        db.execute("UPDATE projection_outbox SET state='superseded',error='Folder identity retired by the owner' WHERE folder_id=? AND state IN ('pending','writing','failed','conflict')", (folder['id'],))
        history = json.dumps([self._history(db, folder['relative_path'], 'owner_started_new_identity', previous_folder_id=folder['id'])])
        db.execute("""INSERT INTO folders(id,project_id,parent_id,relative_path,device_inode,location_history_json,status,scan_generation,created_at,updated_at)
                      VALUES (?,?,?,?,?,?,'eligible',?,?,?)""", (new, folder['project_id'], folder['parent_id'], folder['relative_path'], current, history, folder['scan_generation'], stamp, stamp))
        # The old identity's own .session (if it is still here) may be replaced
        # by the new one; anything else on disk is still treated as foreign.
        for digest in known_hashes(db, folder['id']):
            db.execute('INSERT OR IGNORE INTO projection_known_hashes VALUES (?,?,?,?)', (new, digest, 'split_from:' + folder['id'], stamp))
        db.execute('UPDATE folders SET parent_id=? WHERE parent_id=? AND retired_at IS NULL', (new, folder['id']))
        db.execute('UPDATE workspace_scan_queue SET parent_id=? WHERE parent_id=?', (new, folder['id']))
        queue_folder(db, new)
        return new

    def _confirm_rename(self, workspace, folder, request):
        source_id = str(request.source_folder_id) if request.source_folder_id else None
        if not source_id or folder['conflict_source_folder_id'] != source_id:
            raise ValueError('Choose the original folder that this .session file came from')
        with self.store.lock:
            source = self.store.db.execute('SELECT * FROM folders WHERE id=?', (source_id,)).fetchone()
        if source is None or source['project_id'] != workspace['project_id']:
            raise ValueError('History cannot move between workspaces: its sessions and memory belong to the other workspace. Keep this folder as a separate copy instead')
        if source['relative_path'] == '.' or folder['relative_path'] == '.':
            raise ValueError('The workspace root is relocated with "Locate workspace", not as a folder move')
        old_prefix, new_prefix = source['relative_path'], folder['relative_path']
        if new_prefix.startswith(old_prefix + '/') or old_prefix.startswith(new_prefix + '/'):
            raise ValueError('A folder cannot be moved inside itself')
        # A folder still present at its original location is a copy, not a move.
        try:
            original, _ = self._current_metadata(workspace, old_prefix)
            if source['device_inode'] and original == source['device_inode']:
                raise ValueError('The original folder is still at its old location, so this is a copy; keep it as a separate copy')
        except (FileNotFoundError, NotADirectoryError):
            pass
        current, data = self._current_metadata(workspace, new_prefix)
        with self.store.lock:
            written = known_hashes(self.store.db, source_id)
        if data is None or hashlib.sha256(data).hexdigest() not in written:
            raise ValueError('The moved .session file changed since it was written; keep it or move it aside')
        with self.store.transaction() as db:
            olds = db.execute("SELECT * FROM folders WHERE project_id=? AND retired_at IS NULL AND (relative_path=? OR substr(relative_path,1,?)=?) ORDER BY length(relative_path)",
                              (workspace['project_id'], old_prefix, len(old_prefix) + 1, old_prefix + '/')).fetchall()
            plan = []
            for old in olds:
                target = new_prefix + old['relative_path'][len(old_prefix):]
                if len(target) > 4096: raise ValueError('Moved folder path exceeds the metadata path limit')
                new = db.execute('SELECT * FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL', (workspace['project_id'], target)).fetchone()
                if new is not None and new['id'] != old['id'] and self._references(db, new['id']):
                    raise ValueError(f'"{target}" already has its own history; keep it as a separate copy instead')
                plan.append((old, target, new))
            stamp = now(); moved = []
            for old, target, new in plan:
                if new is not None and new['id'] != old['id']:
                    db.execute('UPDATE folders SET parent_id=? WHERE parent_id=?', (old['id'], new['id']))
                    db.execute('UPDATE workspace_scan_queue SET parent_id=? WHERE parent_id=?', (old['id'], new['id']))
                    db.execute('UPDATE folders SET conflict_source_folder_id=NULL WHERE conflict_source_folder_id=?', (new['id'],))
                    db.execute('DELETE FROM projection_outbox WHERE folder_id=?', (new['id'],))
                    db.execute('DELETE FROM folders WHERE id=?', (new['id'],))
                inode = (new['device_inode'] if new is not None and new['id'] != old['id'] else None) or (current if old['id'] == source['id'] else None)
                db.execute("""UPDATE folders SET relative_path=?,device_inode=?,status='eligible',status_reason=NULL,conflict_source_folder_id=NULL,
                              owner_resolution=NULL,owner_resolution_sha256=NULL,updated_at=? WHERE id=?""", (target, inode, stamp, old['id']))
                self._append_history(db, old['id'], self._history(db, old['relative_path'], 'owner_confirmed_move', moved_to=target))
                moved.append((old['id'], target))
            for folder_id, target in moved:
                parent_path = str(PurePosixPath(target).parent)
                parent = db.execute('SELECT id FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL', (workspace['project_id'], parent_path)).fetchone()
                db.execute('UPDATE folders SET parent_id=? WHERE id=?', (parent[0] if parent else None, folder_id))
                queue_folder(db, folder_id)
                db.execute("UPDATE projection_outbox SET state='pending',error=NULL WHERE folder_id=? AND target_revision=(SELECT projection_revision FROM folders WHERE id=?) AND state NOT IN ('pending','writing')", (folder_id, folder_id))
                db.execute("UPDATE folders SET projection_status='pending' WHERE id=?", (folder_id,))

    def relocate(self, caller, project, request):
        """The owner points a workspace at its moved/renamed root directory."""
        self._owner(caller)
        path = Path(request.root_path)
        if not path.is_absolute() or str(path) != request.root_path or '..' in path.parts or path == Path('/'):
            raise ValueError('Choose a normalized absolute workspace directory, not the filesystem root')
        if path.parts[1] in {'proc', 'sys', 'dev'} or path == self.store.path.parent or self.store.path.parent in path.parents:
            raise ValueError('That directory cannot be a workspace')
        with self.lock, directory(path) as fd:
            st = os.fstat(fd)
            with self.store.transaction() as db:
                workspace = self._project(db, project)
                other = db.execute('SELECT project_id FROM workspace_projects WHERE root_path=? AND project_id!=?', (str(path), workspace['project_id'])).fetchone()
                if other: raise ValueError('That directory is already another registered workspace')
                for row in db.execute('SELECT root_path FROM workspace_projects WHERE project_id!=?', (workspace['project_id'],)):
                    if Path(row[0]) in path.parents or path in Path(row[0]).parents:
                        raise ValueError('Relocating into or around another registered workspace is not supported; register it separately')
                recorded = db.execute('SELECT root_identity FROM workspace_scans WHERE project_id=?', (workspace['project_id'],)).fetchone()[0]
                same = identity(st) == recorded
                if not same and not request.accept_new_identity:
                    raise ValueError('This directory is not the one originally registered; confirm that it is the same workspace to continue')
                if str(path) != workspace['root_path']:
                    try:
                        with directory(workspace['root_path']) as old_fd:
                            if identity(os.fstat(old_fd)) == recorded:
                                raise ValueError('The workspace is still at its registered location')
                    except (FileNotFoundError, NotADirectoryError):
                        pass
                elif same:
                    raise ValueError('The workspace is already at this location')
                db.execute('UPDATE workspace_projects SET root_path=?,updated_at=? WHERE project_id=?', (str(path), now(), workspace['project_id']))
                db.execute('UPDATE workspace_scans SET root_identity=?,last_error=NULL WHERE project_id=?', (identity(st), workspace['project_id']))
                root = db.execute("SELECT id FROM folders WHERE project_id=? AND relative_path='.' AND retired_at IS NULL", (workspace['project_id'],)).fetchone()
                if root:
                    self._append_history(db, root[0], self._history(db, '.', 'owner_relocated_workspace', previous_root=workspace['root_path'], new_root=str(path), identity_changed=not same))
                    if not same: db.execute('UPDATE folders SET device_inode=NULL WHERE id=?', (root[0],))
                self._begin(db, workspace['project_id'])
            self.wakeup.set()
            return self.coverage(caller, workspace['project_id'])

    def _owned_folder(self, db, folder_id):
        row = db.execute('SELECT f.* FROM folders f JOIN projects p ON p.id=f.project_id WHERE f.id=? AND p.user_id=?', (folder_id, self.owner.user_id)).fetchone()
        if row is None: raise KeyError('Folder not found')
        return row

    def _resolved_folder(self, db, caller, folder, *, projection=None, matches=None, message=None):
        links, sessions = [], []
        for row in db.execute("""SELECT l.*,f.relative_path FROM session_folder_links l JOIN folders f ON f.id=l.folder_id
                                 WHERE l.folder_id=? ORDER BY l.last_activity_at DESC,l.session_id DESC LIMIT 200""", (folder['id'],)):
            keys = ('session_id','project_id','folder_id','relative_path','relationship','activity_kind','summary','outcome','attempt_count','failure_count','completed_count','first_activity_at','last_activity_at')
            link = {k: row[k] for k in keys}; link.update(prefixed_session_id=prefixed_id('session', row['session_id']), prefixed_folder_id=prefixed_id('folder', row['folder_id']))
            links.append(SessionFolderLinkRecord.model_validate(link, strict=False).model_dump(mode='json'))
            session = db.execute('SELECT * FROM sessions WHERE id=?', (row['session_id'],)).fetchone()
            summary = self.history._summary(db, session)
            conversation = db.execute('SELECT id FROM conversations WHERE session_id=?', (row['session_id'],)).fetchone()
            sessions.append({**summary, 'prefixed_session_id': prefixed_id('session', row['session_id']), 'conversation_id': conversation[0] if conversation else None,
                             'relationship': row['relationship'], 'folder_summary': row['summary']})
        if projection is None and folder['shadow_projection_json']: projection = json.loads(folder['shadow_projection_json'])
        return ResolvedSessionView.model_validate({'version': 1, 'status': 'resolved', 'kind': 'folder', 'detail_message': message,
            'project_id': folder['project_id'], 'folder_id': folder['id'], 'folder': self._folder_view(db, folder), 'projection': projection,
            'projection_matches_canonical': matches, 'sessions': sessions, 'folder_links': links}, strict=False).model_dump(mode='json')

    def resolve(self, caller, request):
        """Trace a session reference, folder or `.session` file to canonical history."""
        self._owner(caller)
        def unavailable(status, message):
            return ResolvedSessionView.model_validate({'version': 1, 'status': status, 'detail_message': message}, strict=False).model_dump(mode='json')
        if request.session_id:
            try: session_id = strip_prefix(request.session_id, 'session')
            except ValueError: return unavailable('invalid_schema', 'That is not a session reference (expected session_…)')
            try: detail = self.history.detail(caller, session_id)
            except KeyError: return unavailable('detail_unavailable', 'No session with that reference exists in this app')
            with self.store.lock:
                conversation = self.store.db.execute('SELECT id FROM conversations WHERE session_id=?', (session_id,)).fetchone()
            return ResolvedSessionView.model_validate({'version': 1, 'status': 'resolved', 'kind': 'session', 'session_id': session_id,
                'project_id': detail['session']['project_id'], 'conversation_id': conversation[0] if conversation else None, 'session': detail['session'],
                **{k: detail[k] for k in ('folder_links', 'actions', 'artifacts', 'decisions', 'open_items', 'events', 'messages')}}, strict=False).model_dump(mode='json')
        if request.folder_id:
            try: folder_id = strip_prefix(request.folder_id, 'folder')
            except ValueError: return unavailable('invalid_schema', 'That is not a folder reference (expected folder_…)')
            with self.store.lock:
                try: folder = self._owned_folder(self.store.db, folder_id)
                except KeyError: return unavailable('detail_unavailable', 'No folder with that reference exists in this app')
                return self._resolved_folder(self.store.db, caller, folder)
        path = Path(request.session_file_path.strip())
        if not path.is_absolute() or path.name != '.session' or '..' in path.parts or str(path) != request.session_file_path.strip():
            return unavailable('invalid_schema', 'Enter the full path of a .session file')
        with self.store.lock:
            roots = [r for r in self.store.db.execute('SELECT * FROM workspace_projects WHERE user_id=?', (caller.user_id,)).fetchall()
                     if Path(r['root_path']) == path.parent or Path(r['root_path']) in path.parent.parents]
        if not roots: return unavailable('detail_unavailable', 'That file is not inside a registered workspace')
        workspace = max(roots, key=lambda r: len(r['root_path']))
        relative = str(path.parent.relative_to(workspace['root_path'])) or '.'
        try: _, data = self._current_metadata(workspace, relative)
        except (OSError, ValueError) as exc: return unavailable('detail_unavailable', f'The file could not be opened safely: {str(exc)[:200]}')
        if data is None: return unavailable('detail_unavailable', 'No .session file exists at that location')
        try: projection = FolderProjection.model_validate_json(data)
        except ValueError: return unavailable('invalid_schema', 'This .session file is not in a format this app wrote')
        digest = hashlib.sha256(data).hexdigest()
        with self.store.lock:
            db = self.store.db
            try: folder = self._owned_folder(db, strip_prefix(projection.folder_id, 'folder'))
            except KeyError: return unavailable('detail_unavailable', 'The .session file refers to a folder this app does not know (it may belong to another profile)')
            here = db.execute('SELECT * FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL', (workspace['project_id'], relative)).fetchone()
            known = known_hashes(db, folder['id'])
            message = None
            if here is None or here['id'] != folder['id']:
                message = f'This file was copied or moved from "{folder["relative_path"]}"; it describes that folder\'s history. Review it under "Needs your decision".'
            elif digest not in known:
                message = 'This file differs from what the app wrote; the history shown is the app\'s own record.'
            return self._resolved_folder(db, caller, folder, projection=projection.model_dump(), matches=digest in known and here is not None and here['id'] == folder['id'], message=message)

    def start(self):
        if self.thread is not None: return
        self.thread = threading.Thread(target=self._run,name='fyp-workspace-coverage',daemon=False); self.thread.start()

    def _run(self):
        while not self.stopping.is_set():
            try: self.step()
            except Exception:
                # Keep coverage truthful if a programming/DB failure stops a pass.
                with self.store.transaction() as db: db.execute("UPDATE workspace_scans SET last_error='Workspace reconciliation failed; retry pending'")
            self.wakeup.wait(self.poll_interval); self.wakeup.clear()

    def close(self):
        self.stopping.set(); self.wakeup.set()
        if self.thread is not None:
            self.thread.join(timeout=10)
            if self.thread.is_alive(): raise RuntimeError('Workspace coverage worker did not stop')
        with self.lock: self._close_iterators()
