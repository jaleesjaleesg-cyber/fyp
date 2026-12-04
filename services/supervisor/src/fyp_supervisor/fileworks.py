"""File and command tools for a registered workspace folder (B402).

Confinement. Commands run under the host's root-owned bubblewrap with every
namespace unshared: no network (a private, empty network namespace), a private
process tree that dies with its parent, no capabilities, a cleared environment,
and a filesystem holding only the system's read-only program directories, a
private /tmp and the one scoped folder (read-only unless the tool may change
it). Credential-like folders inside it are hidden. If confinement cannot be
verified on this computer, command tools are unavailable (fail closed).

Files. Reads and writes stay in this process and resolve every path component
from an opened directory without following symbolic links, so a path can never
leave the folder. A write is one atomic replacement recorded as a changeset with
the previous content, its diff and both hashes; the owner can undo it while the
file is still exactly as written.
"""
import difflib
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import signal
import stat
import subprocess
import threading
import time
from fyp_contracts.models import identifier, now
from fyp_supervisor.projections import directory, identity, FLAGS
from fyp_supervisor.workspaces import HARD_EXCLUSIONS, DEFAULT_EXCLUSIONS, excluded_reason

BWRAP = Path('/usr/bin/bwrap')
OUTPUT_BYTES = 16384
MODEL_OUTPUT_BYTES = 4096
READ_BYTES = 262144
WRITE_LIMIT = 1048576  # Largest existing file a write may replace (its backup is kept).
SECRET_NAMES = {'.ssh', '.gnupg', 'credentials', 'secrets', 'vps_never_to_commit', '.aws', '.azure', '.kube', '.docker', '.password-store'}
MASK_SCAN_LIMIT = 20000
ETC = ('ld.so.cache', 'ld.so.conf', 'ld.so.conf.d', 'alternatives', 'localtime', 'passwd', 'group', 'nsswitch.conf', 'bashrc', 'profile', 'inputrc', 'gitconfig')
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


class ScopeError(ValueError):
    pass


# ----- confinement -----
_status = {'checked': 0.0, 'available': False, 'reason': 'Not checked yet'}
_status_lock = threading.Lock()


def _userns_restriction_hint(probe_stderr: bytes = b'') -> str:
    """Inspect kernel/AppArmor sysctls to explain unprivileged user-namespace blocks (FLG-048)."""
    try:
        apparmor = Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')
        if apparmor.is_file() and apparmor.read_text(errors='ignore').strip() == '1':
            return (
                'The system sandbox could not start (Ubuntu/AppArmor restricts unprivileged user namespaces; '
                'install an AppArmor profile for /usr/bin/bwrap or enable unprivileged userns)'
            )
    except OSError:
        pass
    try:
        unpriv = Path('/proc/sys/kernel/unprivileged_userns_clone')
        if unpriv.is_file() and unpriv.read_text(errors='ignore').strip() == '0':
            return 'The system sandbox could not start (user namespaces are disabled via kernel.unprivileged_userns_clone=0)'
    except OSError:
        pass
    return 'The system sandbox could not start (user namespaces may be disabled)'


def sandbox_status(force=False):
    """(available, reason): a root-owned bubblewrap that actually confines here."""
    with _status_lock:
        if not force and time.monotonic() - _status['checked'] < 300 and _status['checked']:
            return _status['available'], _status['reason']
        available, reason = False, None
        try:
            st = BWRAP.stat()
            # It must be a system file this user cannot replace. Inside another
            # sandbox, root-owned files appear as the overflow user, so the check
            # is "not ours and not writable by us", not literally uid 0.
            if (not stat.S_ISREG(st.st_mode) or st.st_uid == os.getuid() or st.st_mode & 0o022
                    or os.access(BWRAP, os.W_OK) or os.access(BWRAP.parent, os.W_OK)):
                reason = 'The system sandbox tool is not a protected system file'
            else:
                probe = subprocess.run(base_command(None, writable=False) + ['/usr/bin/sh', '-c', 'test ! -e /home && test ! -e /run && echo confined'],
                                       stdin=subprocess.DEVNULL, capture_output=True, timeout=20, env={})
                available = probe.returncode == 0 and probe.stdout.strip() == b'confined'
                reason = None if available else _userns_restriction_hint(probe.stderr)
        except FileNotFoundError:
            reason = 'Command tools need bubblewrap (/usr/bin/bwrap), which is not installed'
        except (OSError, subprocess.SubprocessError) as exc:
            reason = 'The system sandbox could not start: ' + type(exc).__name__
        _status.update(checked=time.monotonic(), available=available, reason=reason)
        return available, reason


NETWORK_ETC = ('pki', 'ssl', 'crypto-policies', 'ca-certificates')  # certificate stores for HTTPS only


def base_command(folder, *, writable, masks=(), readonly_files=(), extra_ro_binds=(), network=False):
    """network=True keeps the host network but still sees no user files at all."""
    if network and folder is not None: raise ValueError('A networked sandbox never sees a folder')
    cmd = [str(BWRAP), '--unshare-all', *(['--share-net'] if network else []), '--die-with-parent', '--new-session', '--cap-drop', 'ALL', '--clearenv',
           '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp', '--setenv', 'LANG', 'C.UTF-8',
           '--ro-bind', '/usr', '/usr']
    for name in ('bin', 'sbin', 'lib', 'lib64'):
        host = Path('/') / name
        if host.is_symlink():
            cmd += ['--symlink', os.readlink(host), str(host)]
        elif host.is_dir():
            cmd += ['--ro-bind', str(host), str(host)]
    for name in ETC + (NETWORK_ETC if network else ()):
        cmd += ['--ro-bind-try', '/etc/' + name, '/etc/' + name]
    cmd += ['--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp']
    for src, dst in extra_ro_binds:
        cmd += ['--ro-bind', str(src), str(dst)]
    if folder is not None:
        cmd += ['--bind' if writable else '--ro-bind', str(folder), str(folder)]
        for hidden in masks:
            cmd += ['--tmpfs', str(hidden)]
        for ro_file in readonly_files:
            cmd += ['--ro-bind', str(ro_file), str(ro_file)]
        cmd += ['--chdir', str(folder)]
    return cmd + ['--']


def readonly_session_overlays(folder, masks=()):
    """Existing regular .session files inside a writable command scope are overlaid read-only (FLG-051)."""
    masked = {Path(m) for m in masks}
    protected, seen = [], 0
    stack = [Path(folder)]
    while stack:
        current = stack.pop()
        if current in masked:
            continue
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > MASK_SCAN_LIMIT:
                break
            if entry.name == '.session' and entry.is_file(follow_symlinks=False):
                protected.append(Path(entry.path))
            elif entry.is_dir(follow_symlinks=False):
                path = Path(entry.path)
                if path not in masked and entry.name.lower() not in SECRET_NAMES and entry.name not in DEFAULT_EXCLUSIONS and entry.name != '.git':
                    stack.append(path)
    return sorted(protected)


def secret_masks(folder, private_state):
    """Credential-like folders (and the app's own data) inside the scope are hidden."""
    found, seen = [], 0
    stack = [Path(folder)]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > MASK_SCAN_LIMIT:
                raise ScopeError('This folder is too large to check for credential folders; use a smaller folder')
            if not entry.is_dir(follow_symlinks=False):
                continue
            path = Path(entry.path)
            if entry.name.lower() in SECRET_NAMES or path == private_state:
                found.append(path)
            elif entry.name not in DEFAULT_EXCLUSIONS and entry.name != '.git':
                stack.append(path)
    if private_state in Path(folder).parents or private_state == Path(folder):
        raise ScopeError('The assistant\'s own data folder cannot be a tool scope')
    return found


def run_confined(ctx, argv, *, writable, effect_on_stop='none', limit=OUTPUT_BYTES, network=False, raw=False):
    """Run argv confined to the scoped folder (or, for network tools, to no files at
    all); kill its whole process tree on stop."""
    folder = None if network else ctx.scope['folder_path']
    masks = secret_masks(folder, ctx.store.path.parent) if folder else []
    ro_files = readonly_session_overlays(folder, masks) if (folder and writable) else []
    cpu = max(1, int(ctx.deadline - time.monotonic()) + 1)
    wrapped = ['/usr/bin/sh', '-c', f'ulimit -t {cpu} -f 1048576 2>/dev/null; exec "$@"', 'sh', *argv]
    started = time.monotonic()
    process = subprocess.Popen(base_command(folder, writable=writable, masks=masks, readonly_files=ro_files, network=network) + wrapped, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, env={}, cwd='/')
    buffers = {'stdout': bytearray(), 'stderr': bytearray()}
    truncated = {'stdout': False, 'stderr': False}
    def drain(name, pipe):
        for chunk in iter(lambda: pipe.read(4096), b''):
            room = limit - len(buffers[name])
            if room > 0: buffers[name] += chunk[:room]
            if len(chunk) > room: truncated[name] = True
    readers = [threading.Thread(target=drain, args=(n, getattr(process, n)), daemon=True) for n in buffers]
    for reader in readers: reader.start()
    from fyp_supervisor.tools import ToolCancelled
    try:
        while process.poll() is None:
            try:
                ctx.check()
            except ToolCancelled:
                stop(process)
                raise ToolCancelled(effect=effect_on_stop)
            time.sleep(.02)
    finally:
        if process.poll() is None: stop(process)
        for reader in readers: reader.join(2)
    text = lambda name: bytes(buffers[name]).decode('utf-8', errors='replace')
    return {'exit_code': process.returncode, 'stdout': bytes(buffers['stdout']) if raw else text('stdout'), 'stderr': text('stderr'), 'stdout_truncated': truncated['stdout'],
            'stderr_truncated': truncated['stderr'], 'seconds': round(time.monotonic() - started, 3),
            'confinement': {'network': 'site connection only' if network else 'none', 'visible_folder': str(folder) if folder else None,
                            'folder_access': 'none' if folder is None else ('read and write' if writable else 'read only'),
                            'hidden_folders': [os.path.relpath(m, folder) for m in masks] if folder else [],
                            'protected_files': [os.path.relpath(p, folder) for p in ro_files] if ro_files else [],
                            'system_directories': 'read only'}}


def stop(process):
    """The sandbox leads its own session; killing the group ends every descendant."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


# ----- folder scope -----
def folder_scope(db, store, folder_id):
    """Resolve a tool scope to one current, eligible registered folder."""
    row = db.execute('''SELECT f.*,w.root_path,w.registration_state,w.disabled_defaults_json,w.custom_exclusions_json,w.name AS workspace_name
                        FROM folders f JOIN workspace_projects w ON w.project_id=f.project_id WHERE f.id=? AND w.user_id=?''',
                     (str(folder_id), store.identity['user_id'])).fetchone()
    if row is None: raise ScopeError('That folder is not part of a registered project')
    if row['retired_at'] is not None: raise ScopeError('That folder was replaced; choose the folder now at that location')
    # A routine re-scan ('scanning') keeps current folder records usable.
    if row['registration_state'] == 'paused': raise ScopeError('This project is paused; resume it in Projects first')
    if row['registration_state'] == 'error': raise ScopeError('This project could not be read; check it in Projects first')
    if row['status'] in ('excluded', 'missing', 'reconcile_needed', 'foreign_conflict'):
        raise ScopeError('Tools cannot use this folder right now: ' + row['status'].replace('_', ' '))
    project = db.execute('SELECT * FROM workspace_projects WHERE project_id=?', (row['project_id'],)).fetchone()
    reason = excluded_reason(store, db, project, row['relative_path'])
    if reason: raise ScopeError(reason)
    scan = db.execute('SELECT root_identity FROM workspace_scans WHERE project_id=?', (row['project_id'],)).fetchone()
    folder_path = Path(row['root_path']) if row['relative_path'] == '.' else Path(row['root_path']) / row['relative_path']
    return {'project_id': row['project_id'], 'folder_id': row['id'], 'root_path': row['root_path'], 'relative_path': row['relative_path'],
            'folder_path': str(folder_path), 'root_identity': scan[0] if scan else None, 'label': row['workspace_name'] + ('' if row['relative_path'] == '.' else '/' + row['relative_path'])}


def session_scope(db, store, session_id):
    """The folder a conversation is scoped to (its project's root if only a project)."""
    row = db.execute('SELECT s.project_id,d.folder_id FROM sessions s JOIN session_details d ON d.session_id=s.id WHERE s.id=?', (session_id,)).fetchone()
    if row is None or row['project_id'] is None: return {}
    folder = row['folder_id'] or (db.execute("SELECT id FROM folders WHERE project_id=? AND relative_path='.' AND retired_at IS NULL", (row['project_id'],)).fetchone() or [None])[0]
    if folder is None: return {'project_id': row['project_id']}
    try:
        return folder_scope(db, store, folder)
    except ScopeError:
        return {'project_id': row['project_id']}


def clean_path(raw):
    """A folder-relative file path: no absolute paths, traversal, NUL or backslash."""
    if not isinstance(raw, str) or not raw or len(raw) > 1000 or '\x00' in raw or '\\' in raw or raw.startswith('/'):
        raise ScopeError('Use a path relative to the folder')
    parts = PurePosixPath(raw).parts
    if not parts or any(p in ('..', '.') for p in parts) or str(PurePosixPath(*parts)) != raw.rstrip('/'):
        raise ScopeError('Use a plain path inside the folder (no "..")')
    return parts


def _check_path(ctx, parts):
    if parts[-1] == '.session': raise ScopeError('Folder .session files are managed by the app')
    with ctx.store.lock:
        project = ctx.store.db.execute('SELECT * FROM workspace_projects WHERE project_id=?', (ctx.scope['project_id'],)).fetchone()
        base = ctx.scope['relative_path']
        relative = '/'.join(parts) if base == '.' else base + '/' + '/'.join(parts)
        reason = excluded_reason(ctx.store, ctx.store.db, project, relative)
    if reason: raise ScopeError(reason)


def _open_parent(ctx, parts):
    """Descriptor of the file's directory, opened component by component without links."""
    with directory(ctx.scope['root_path']) as root:
        if ctx.scope.get('root_identity') and identity(os.fstat(root)) != ctx.scope['root_identity']:
            raise ScopeError('The project folder was replaced; reconcile it in Projects first')
        fd = os.dup(root)
    try:
        base = () if ctx.scope['relative_path'] == '.' else PurePosixPath(ctx.scope['relative_path']).parts
        for part in (*base, *parts[:-1]):
            try:
                child = os.open(part, FLAGS, dir_fd=fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP or exc.errno == errno.ENOTDIR:
                    raise ScopeError('Symbolic links and non-folders are not followed')
                if exc.errno == errno.ENOENT: raise ScopeError('That folder does not exist')
                raise
            os.close(fd); fd = child
        return fd
    except BaseException:
        os.close(fd); raise


def _read_existing(dir_fd, name, limit):
    try:
        fd = os.open(name, FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ENOENT: return None, None
        if exc.errno == errno.ELOOP: raise ScopeError('Symbolic links are not followed')
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode): raise ScopeError('Only ordinary files can be used')
        if st.st_size > limit: raise ScopeError(f'That file is larger than {limit // 1024} KB')
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk: break
            chunks.append(chunk)
        return b''.join(chunks), st
    finally:
        os.close(fd)


def sha(data):
    return hashlib.sha256(data).hexdigest()


# ----- tools -----
def files_read(ctx, args):
    parts = clean_path(args['path']); _check_path(ctx, parts); ctx.check()
    fd = _open_parent(ctx, parts)
    try:
        data, _ = _read_existing(fd, parts[-1], 4 * READ_BYTES)
    finally:
        os.close(fd)
    from fyp_supervisor.tools import ToolFailure
    if data is None: raise ToolFailure('That file does not exist', kind='missing_data')
    if b'\x00' in data[:8192]: raise ToolFailure('That file is not text', kind='missing_data')
    text = data.decode('utf-8', errors='replace')
    lines = text.splitlines()
    start = args.get('start_line', 1); count = args.get('max_lines', 200)
    chosen = lines[start - 1:start - 1 + count]
    body = '\n'.join(chosen)
    clipped = len(body.encode()) > 12000
    if clipped: body = body.encode()[:12000].decode('utf-8', errors='ignore')
    return {'path': args['path'], 'sha256': sha(data), 'total_lines': len(lines), 'start_line': start, 'line_count': len(chosen),
            'text': body, 'truncated': clipped or start - 1 + count < len(lines)}


def files_read_summary(result):
    # File contents stay in the file; tool history keeps only what was read.
    return {k: result[k] for k in ('path', 'sha256', 'total_lines', 'start_line', 'line_count', 'truncated')}


def files_search(ctx, args):
    if not args.get('name') and not args.get('text'):
        from fyp_supervisor.tools import ToolFailure
        raise ToolFailure('Give a file name pattern, text to find, or both', kind='missing_data')
    with ctx.store.lock:
        project = ctx.store.db.execute('SELECT * FROM workspace_projects WHERE project_id=?', (ctx.scope['project_id'],)).fetchone()
    skip = sorted({*HARD_EXCLUSIONS, *(DEFAULT_EXCLUSIONS - set(json.loads(project['disabled_defaults_json'])))})
    if args.get('text'):
        argv = ['/usr/bin/grep', '-rIlZ', '-F', *(f'--exclude-dir={d}' for d in skip), '--exclude=.session', '-e', args['text'], '--', '.']
    else:
        prune = []
        for d in skip: prune += ['-name', d, '-o']
        argv = ['/usr/bin/find', '.', '-mindepth', '1', '(', *prune[:-1], ')', '-prune', '-o', '-type', 'f', '-print0']
    run = run_confined(ctx, argv, writable=False, limit=262144)
    if run['exit_code'] not in (0, 1):
        from fyp_supervisor.tools import ToolFailure
        raise ToolFailure('The search could not run: ' + run['stderr'][:200])
    import fnmatch
    limit = args.get('limit', 50); matches = []
    base = ctx.scope['relative_path']
    for raw in run['stdout'].split('\x00'):
        path = raw[2:] if raw.startswith('./') else raw
        if not path or path.endswith('.session'): continue
        if args.get('name') and not fnmatch.fnmatch(PurePosixPath(path).name, args['name']): continue
        relative = path if base == '.' else base + '/' + path
        with ctx.store.lock:
            if excluded_reason(ctx.store, ctx.store.db, project, relative): continue
        matches.append(path)
        if len(matches) >= limit: break
    return {'matches': matches, 'count': len(matches), 'truncated': len(matches) >= limit or run['stdout_truncated'], 'folder': ctx.scope['label']}


def _shell(writable, effect_on_stop):
    def run(ctx, args):
        result = run_confined(ctx, ['/usr/bin/sh', '-c', args['command']], writable=writable, effect_on_stop=effect_on_stop)
        result['command'] = args['command']
        return result
    return run


def shell_for_model(result):
    out = dict(result)
    for name in ('stdout', 'stderr'):
        if len(out[name].encode()) > MODEL_OUTPUT_BYTES:
            out[name] = out[name].encode()[:MODEL_OUTPUT_BYTES].decode('utf-8', errors='ignore'); out[name + '_truncated'] = True
    out.pop('confinement', None)
    return out


# ----- writes and changesets -----
def _diff(before, after, path):
    lines = list(difflib.unified_diff((before or b'').decode('utf-8', errors='replace').splitlines(keepends=True),
                                      after.decode('utf-8', errors='replace').splitlines(keepends=True),
                                      fromfile='a/' + path if before is not None else '/dev/null', tofile='b/' + path))
    text = ''.join(lines)
    return (text[:65536], len(text) > 65536)


def plan_write(ctx, args):
    """Compute the change a write would make (no file is touched)."""
    from fyp_supervisor.tools import ToolFailure
    parts = clean_path(args['path']); _check_path(ctx, parts)
    fd = _open_parent(ctx, parts)
    try:
        before, st = _read_existing(fd, parts[-1], WRITE_LIMIT)
    finally:
        os.close(fd)
    mode = args.get('mode', 'replace')
    if mode == 'create' and before is not None: raise ToolFailure('That file already exists; use replace', kind='tool_error')
    after = args['content'].encode()
    diff, clipped = _diff(before, after, args['path'])
    return {'path': args['path'], 'before': before, 'after': after, 'before_sha256': sha(before) if before is not None else None,
            'after_sha256': sha(after), 'diff': diff, 'diff_truncated': clipped, 'mode': st.st_mode & 0o7777 if st else 0o644}


def record_changeset(db, ctx_scope, session_id, call_id, plan, state):
    changeset = identifier()
    db.execute('''INSERT INTO changesets(id,call_id,session_id,project_id,folder_id,relative_path,before_sha256,after_sha256,before_bytes,after_bytes,
                  before_content,after_content,diff,diff_truncated,state,created_at,applied_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
               (changeset, call_id, session_id, ctx_scope['project_id'], ctx_scope['folder_id'], plan['path'], plan['before_sha256'], plan['after_sha256'],
                len(plan['before']) if plan['before'] is not None else None, len(plan['after']), plan['before'], plan['after'], plan['diff'],
                int(plan['diff_truncated']), state, now(), now() if state == 'applied' else None))
    return changeset


def _replace(ctx, parts, data, expected_sha, mode):
    """Atomically replace one file if it still has the expected content."""
    fd = _open_parent(ctx, parts)
    try:
        current, st = _read_existing(fd, parts[-1], WRITE_LIMIT)
        if st is not None: mode = st.st_mode  # Keep the file's own permissions.
        if (sha(current) if current is not None else None) != expected_sha:
            raise ScopeError('The file changed since this change was prepared; nothing was written')
        if data is None:
            os.unlink(parts[-1], dir_fd=fd)
        else:
            temp = '.fyp-write-' + identifier() + '.tmp'
            out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode & 0o777, dir_fd=fd)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(out, view):]
                os.fsync(out)
            except BaseException:
                os.close(out); os.unlink(temp, dir_fd=fd); raise
            os.close(out)
            os.rename(temp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def files_write(ctx, args):
    """Apply a proposed changeset (approved) or plan-and-apply a direct write."""
    parts = clean_path(args['path']); _check_path(ctx, parts)
    with ctx.store.lock:
        proposed = ctx.store.db.execute("SELECT * FROM changesets WHERE call_id=?", (ctx.call_id,)).fetchone()
    if proposed is None:
        plan = plan_write(ctx, args)
        with ctx.store.transaction() as db:
            changeset = record_changeset(db, ctx.scope, ctx.session_id, ctx.call_id, plan, 'proposed')
        expected, after, mode = plan['before_sha256'], plan['after'], plan['mode']
    else:
        changeset, expected, after, mode = proposed['id'], proposed['before_sha256'], bytes(proposed['after_content']), 0o644
        if proposed['state'] != 'proposed': raise ScopeError('This change was already handled')
    ctx.check()
    try:
        _replace(ctx, parts, after, expected, mode)
    except ScopeError:
        with ctx.store.transaction() as db:
            db.execute("UPDATE changesets SET state='stale' WHERE id=?", (changeset,))
        raise
    with ctx.store.transaction() as db:
        db.execute("UPDATE changesets SET state='applied',applied_at=? WHERE id=?", (now(), changeset))
        row = db.execute('SELECT * FROM changesets WHERE id=?', (changeset,)).fetchone()
    return {'path': args['path'], 'changeset_id': changeset, 'created': row['before_sha256'] is None, 'before_sha256': row['before_sha256'],
            'after_sha256': row['after_sha256'], 'bytes': row['after_bytes']}


def inspect_write(store, scope, row):
    """Compare the file now with the recorded before/after content."""
    change = store.db.execute('SELECT * FROM changesets WHERE call_id=?', (row['id'],)).fetchone()
    if change is None: return 'No change was recorded for this call, so the file was not written by it.'
    class C: pass
    ctx = C(); ctx.store, ctx.scope = store, scope
    parts = clean_path(change['relative_path'])
    fd = _open_parent(ctx, parts)
    try:
        current, _ = _read_existing(fd, parts[-1], WRITE_LIMIT)
    finally:
        os.close(fd)
    now_sha = sha(current) if current is not None else None
    if now_sha == change['after_sha256']: return 'The file now contains exactly this change: it was made.'
    if now_sha == change['before_sha256']: return 'The file is unchanged from before: the change was not made.'
    return 'The file has different content from both before and after this change; check it yourself.'


def revert_changeset(store, scope, change):
    class C: pass
    ctx = C(); ctx.store, ctx.scope = store, scope
    parts = clean_path(change['relative_path'])
    before = bytes(change['before_content']) if change['before_content'] is not None else None
    _replace(ctx, parts, before, change['after_sha256'], 0o644)
