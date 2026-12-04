"""Transactional folder projections. The database is the history authority."""
import hashlib
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from fyp_contracts.models import FolderProjection, identifier, now, now_z, prefixed_id

FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_PROJECTION_BYTES = 65536


@contextmanager
def directory(path):
    """Open each absolute component without following a symlink."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('An absolute directory without traversal is required')
    fd = os.open('/', FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, FLAGS, dir_fd=fd)
            os.close(fd); fd = child
        yield fd
    finally:
        os.close(fd)


def identity(st):
    return f'{st.st_dev}:{st.st_ino}'


def read_metadata(fd, name=".session"):
    try:
        source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(source)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_PROJECTION_BYTES:
            raise ValueError('Metadata must be a bounded regular file with one link')
        data = os.read(source, MAX_PROJECTION_BYTES + 1)
        if len(data) > MAX_PROJECTION_BYTES:
            raise ValueError('Metadata exceeds the format limit')
        return data
    finally:
        os.close(source)


def known_hashes(db, folder_id):
    """Every .session content hash this app wrote (or verifiably restored) for a folder."""
    hashes = {r[0] for r in db.execute('SELECT payload_sha256 FROM projection_outbox WHERE folder_id=?', (folder_id,))}
    hashes |= {r[0] for r in db.execute('SELECT sha256 FROM projection_known_hashes WHERE folder_id=?', (folder_id,))}
    row = db.execute('SELECT last_projection_sha256 FROM folders WHERE id=?', (folder_id,)).fetchone()
    if row and row[0]: hashes.add(row[0])
    return hashes


def queue_folder(db, folder_id):
    folder = db.execute('SELECT * FROM folders WHERE id=?', (folder_id,)).fetchone()
    # A retired identity keeps its history in the app; it never projects again.
    if folder is None or folder['retired_at'] is not None or not db.execute('SELECT 1 FROM workspace_projects WHERE project_id=?', (folder['project_id'],)).fetchone():
        return
    links = db.execute('''SELECT * FROM session_folder_links WHERE folder_id=? ORDER BY last_activity_at DESC,session_id DESC LIMIT 20''', (folder_id,)).fetchall()
    # Only direct links may expose their compact report text. Ancestors have a
    # deliberately generic summary; no child open-item content is copied up.
    recent = [{'session_id': prefixed_id('session', r['session_id']), 'last_activity_at': now_z(r['last_activity_at']),
               'summary': r['summary'][:400], 'outcome': r['outcome']} for r in links]
    items = db.execute('''SELECT o.* FROM session_open_items o WHERE o.status='open' AND
        (o.folder_id=? OR (o.folder_id IS NULL AND EXISTS(SELECT 1 FROM session_folder_links l
         WHERE l.session_id=o.session_id AND l.folder_id=? AND l.relationship='direct')))
        ORDER BY o.created_at DESC,o.id DESC LIMIT 20''', (folder_id, folder_id)).fetchall()
    summary = (recent[0]['summary'] if recent else '')[:1000]
    revision = folder['projection_revision'] + 1
    project, target = prefixed_id('project', folder['project_id']), prefixed_id('folder', folder_id)
    payload = FolderProjection.model_validate({'schema_version': 1, 'project_id': project, 'folder_id': target,
        'relative_path': folder['relative_path'], 'created_at': now_z(folder['created_at']), 'updated_at': now_z(),
        'revision': revision, 'summary': summary, 'recent_sessions': recent,
        'open_items': [{'text': r['text'][:400], 'source_session_id': prefixed_id('session', r['session_id'])} for r in items],
        'details': {'resolver': 'local-history-v1', 'project_id': project, 'folder_id': target}}).model_dump()
    # No-op reconciliations must not churn revisions or activity timestamps.
    if folder['shadow_projection_json']:
        previous = json.loads(folder['shadow_projection_json'])
        ignored = {'revision', 'updated_at'}
        if {k:v for k,v in previous.items() if k not in ignored} == {k:v for k,v in payload.items() if k not in ignored}:
            return
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
    digest = hashlib.sha256(raw.encode()).hexdigest(); stamp = now()
    db.execute('''UPDATE folders SET projection_revision=?,shadow_projection_json=?,summary=?,
                  projection_status='pending' WHERE id=?''', (revision, raw, summary, folder_id))
    db.execute("UPDATE projection_outbox SET state='superseded',error='A newer canonical revision is pending' WHERE folder_id=? AND state IN ('pending','writing')", (folder_id,))
    db.execute('''INSERT INTO projection_outbox(project_id,folder_id,target_revision,payload_json,payload_sha256,created_at,updated_at)
                  VALUES (?,?,?,?,?,?,?)''', (folder['project_id'], folder_id, revision, raw, digest, stamp, stamp))


def queue_session(db, session_id):
    for row in db.execute('SELECT folder_id FROM session_folder_links WHERE session_id=?', (session_id,)).fetchall():
        queue_folder(db, row[0])


def write_projection(fd, payload, *, accepted_hashes, before_publish=None, staging_name=None, staging_identity=None, on_stage_open=None):
    """Write complete private UTF-8 bytes, fsync, then publish the owned file.

    Fresh paths use no-clobber publication. Existing paths require a matching
    canonical hash and are rechecked immediately before atomic replacement.
    Symlinks, special files and shared hardlinks are never followed or written.
    """
    original = read_metadata(fd)
    if original is not None and hashlib.sha256(original).hexdigest() not in accepted_hashes:
        raise ValueError('Existing .session is foreign or has external edits')
    if original is not None and not os.stat('.session', dir_fd=fd, follow_symlinks=False).st_mode & 0o222:
        raise PermissionError('Owned metadata has no write permission')
    temp = staging_name or '.fyp-session-' + identifier() + '.tmp'
    existing_stage = read_metadata(fd, temp)
    owned_partial = False
    if existing_stage is not None and existing_stage != payload:
        owned_partial = staging_identity is not None and identity(os.stat(temp,dir_fd=fd,follow_symlinks=False)) == staging_identity
        if not owned_partial: raise ValueError('Staging file has unknown content; preserved for inspection')
    cleanup_identity = identity(os.stat(temp,dir_fd=fd,follow_symlinks=False)) if existing_stage is not None else None
    try:
        if existing_stage is None or owned_partial:
            flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            if not owned_partial: flags |= os.O_CREAT | os.O_EXCL
            out = os.open(temp, flags, 0o600, dir_fd=fd)
            try:
                if owned_partial and identity(os.fstat(out)) != staging_identity: raise ValueError('Staging inode changed')
                cleanup_identity = identity(os.fstat(out))
                if on_stage_open is not None: on_stage_open(out)
                if owned_partial: os.ftruncate(out,0)
            except BaseException:
                os.close(out); raise
            with os.fdopen(out, 'wb') as stream:
                stream.write(payload); stream.flush(); os.fsync(stream.fileno())
        if before_publish is not None:
            before_publish(fd)
        current = read_metadata(fd)
        if read_metadata(fd,temp) != payload: raise ValueError('Staging bytes changed before publication')
        if current != original:
            raise ValueError('Metadata changed while preparing the projection')
        if original is None:
            # link() refuses an unexpected file introduced after the recheck.
            os.link(temp, '.session', src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(temp, dir_fd=fd)
        else:
            os.replace(temp, '.session', src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            st=os.stat(temp,dir_fd=fd,follow_symlinks=False)
            if cleanup_identity is not None and identity(st)==cleanup_identity and stat.S_ISREG(st.st_mode) and st.st_nlink==1:
                os.unlink(temp,dir_fd=fd)
        except FileNotFoundError: pass
