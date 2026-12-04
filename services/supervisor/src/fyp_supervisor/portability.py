"""Portable export, inspection and owner-approved import/restore.

The export is one private JSON file with a content digest. It carries canonical
history, workspace/folder identities (including owner reconciliation decisions and
location history), memory with its correction lineage, deletion tombstones and
suppressions. It never carries commands, grants, running jobs, cached context or
filesystem identities, so nothing in it can act as fresh authorization.

Import is two steps: inspect (read-only summary of this exact file) and apply (the
owner approves that file's SHA-256). The file is untrusted input: every value is
validated and written through fixed column lists. Imported extraction work is
quarantined until an explicit owner retry; imported workspaces stay paused until the
owner confirms their location on this computer; approved facts are used again only
if the owner chose to keep them confirmed, otherwise they wait for review.
"""
import base64
import ctypes
import ctypes.util
import hashlib
import json
import os
import secrets
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from fyp_contracts.models import identifier, now, ExportResult, ImportSummary, ImportRecord, ImportResult
from fyp_supervisor.policy import require_owner
from fyp_supervisor.store import SCHEMA_VERSION
from fyp_supervisor.memory import sha, safe_text
from fyp_supervisor.projections import directory, known_hashes, queue_folder
from fyp_supervisor.history import relative_name

FORMAT = 'fyp-personal-assistant-export'
ENCRYPTED_FORMAT = 'fyp-personal-assistant-encrypted-export'
FORMAT_VERSION = 1
MAX_IMPORT_BYTES = 512 * 1024 * 1024
EXPORTED_SETTINGS = ('assistant_name', 'personal_fact_extraction', 'retention_days_messages', 'retention_days_events', 'tool_routing', 'reasoning_mode')
ACTIVE = ('pending', 'streaming', 'cancel_requested')
_LIBCRYPTO = None


def _libcrypto():
    global _LIBCRYPTO
    if _LIBCRYPTO is not None:
        return _LIBCRYPTO
    candidates = [ctypes.util.find_library('crypto'), 'libcrypto.so.3', 'libcrypto.so', 'libcrypto.dylib']
    lib = None
    for cand in candidates:
        if not cand:
            continue
        try:
            loaded = ctypes.CDLL(cand)
            if hasattr(loaded, 'EVP_aes_256_gcm') and hasattr(loaded, 'EVP_CIPHER_CTX_new'):
                lib = loaded
                break
        except OSError:
            continue
    if lib is None:
        raise RuntimeError('System OpenSSL libcrypto is unavailable for AES-256-GCM export encryption')
    lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
    lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
    lib.EVP_aes_256_gcm.restype = ctypes.c_void_p
    lib.EVP_EncryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.EVP_EncryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
    lib.EVP_EncryptFinal_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    lib.EVP_DecryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.EVP_DecryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
    lib.EVP_DecryptFinal_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    lib.EVP_CIPHER_CTX_ctrl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    _LIBCRYPTO = lib
    return lib


def _validate_passphrase(passphrase: str, *, for_export: bool) -> str:
    if not isinstance(passphrase, str):
        raise ValueError('Export passphrase must be text')
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in passphrase):
        raise ValueError('Export passphrase cannot contain control characters')
    if for_export and len(passphrase) < 8:
        raise ValueError('Use an export passphrase of at least 8 characters')
    if len(passphrase) < 1 or len(passphrase) > 256:
        raise ValueError('Export passphrase must be between 8 and 256 characters' if for_export else 'Enter the export passphrase')
    return passphrase


def _encrypt_export_envelope(inner_bytes: bytes, passphrase: str) -> dict:
    phrase = _validate_passphrase(passphrase, for_export=True)
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    n_cost, r_cost, p_cost = 16384, 8, 1
    key = hashlib.scrypt(phrase.encode('utf-8'), salt=salt, n=n_cost, r=r_cost, p=p_cost, maxmem=64 * 1024 * 1024, dklen=32)
    kdf_params = {'n': n_cost, 'r': r_cost, 'p': p_cost, 'salt_b64': base64.b64encode(salt).decode('ascii')}
    nonce_b64 = base64.b64encode(nonce).decode('ascii')
    aad = canonical({
        'format': ENCRYPTED_FORMAT,
        'format_version': FORMAT_VERSION,
        'kdf': 'scrypt',
        'kdf_params': kdf_params,
        'cipher': 'aes-256-gcm',
        'nonce_b64': nonce_b64,
    }).encode('utf-8')
    lib = _libcrypto()
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise RuntimeError('Could not allocate cipher context')
    try:
        if lib.EVP_EncryptInit_ex(ctx, lib.EVP_aes_256_gcm(), None, None, None) != 1:
            raise RuntimeError('AES-256-GCM initialization failed')
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x9, len(nonce), ctypes.c_char_p(nonce)) != 1:
            raise RuntimeError('AES-256-GCM nonce setup failed')
        if lib.EVP_EncryptInit_ex(ctx, None, None, key, nonce) != 1:
            raise RuntimeError('AES-256-GCM key setup failed')
        outlen = ctypes.c_int(0)
        if lib.EVP_EncryptUpdate(ctx, None, ctypes.byref(outlen), aad, len(aad)) != 1:
            raise RuntimeError('AES-256-GCM header binding failed')
        buf = ctypes.create_string_buffer(len(inner_bytes) + 16)
        if lib.EVP_EncryptUpdate(ctx, buf, ctypes.byref(outlen), inner_bytes, len(inner_bytes)) != 1:
            raise RuntimeError('AES-256-GCM encryption failed')
        finlen = ctypes.c_int(0)
        if lib.EVP_EncryptFinal_ex(ctx, ctypes.byref(buf, outlen.value), ctypes.byref(finlen)) != 1:
            raise RuntimeError('AES-256-GCM finalization failed')
        ciphertext = buf.raw[: outlen.value + finlen.value]
        tag = ctypes.create_string_buffer(16)
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x10, 16, tag) != 1:
            raise RuntimeError('AES-256-GCM authentication tag generation failed')
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)
    return {
        'format': ENCRYPTED_FORMAT,
        'format_version': FORMAT_VERSION,
        'kdf': 'scrypt',
        'kdf_params': kdf_params,
        'cipher': 'aes-256-gcm',
        'nonce_b64': nonce_b64,
        'tag_b64': base64.b64encode(tag.raw).decode('ascii'),
        'ciphertext_b64': base64.b64encode(ciphertext).decode('ascii'),
    }


def _decrypt_export_envelope(outer: dict, passphrase: str) -> dict:
    phrase = _validate_passphrase(passphrase, for_export=False)
    if outer.get('kdf') != 'scrypt' or outer.get('cipher') != 'aes-256-gcm':
        raise ValueError('Unsupported encrypted export cipher or key derivation parameters')
    kdf_params = outer.get('kdf_params')
    if not isinstance(kdf_params, dict):
        raise ValueError('The encrypted export file is incomplete')
    n_cost = integer(kdf_params.get('n'), 1024, 1_048_576)
    r_cost = integer(kdf_params.get('r'), 1, 32)
    p_cost = integer(kdf_params.get('p'), 1, 16)
    if (n_cost & (n_cost - 1)) != 0:
        raise ValueError('Invalid key derivation cost in encrypted export')
    try:
        salt = base64.b64decode(str(kdf_params.get('salt_b64', '')), validate=True)
        nonce = base64.b64decode(str(outer.get('nonce_b64', '')), validate=True)
        tag = base64.b64decode(str(outer.get('tag_b64', '')), validate=True)
        ciphertext = base64.b64decode(str(outer.get('ciphertext_b64', '')), validate=True)
    except Exception:
        raise ValueError('The encrypted export file is damaged or incomplete') from None
    if len(salt) != 16 or len(nonce) != 12 or len(tag) != 16 or not ciphertext or len(ciphertext) > MAX_IMPORT_BYTES:
        raise ValueError('The encrypted export file is damaged or incomplete')
    key = hashlib.scrypt(
        phrase.encode('utf-8'),
        salt=salt,
        n=n_cost,
        r=r_cost,
        p=p_cost,
        maxmem=128 * 1024 * 1024,
        dklen=32,
    )
    aad = canonical({
        'format': ENCRYPTED_FORMAT,
        'format_version': FORMAT_VERSION,
        'kdf': 'scrypt',
        'kdf_params': {'n': n_cost, 'r': r_cost, 'p': p_cost, 'salt_b64': kdf_params['salt_b64']},
        'cipher': 'aes-256-gcm',
        'nonce_b64': outer['nonce_b64'],
    }).encode('utf-8')
    lib = _libcrypto()
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise RuntimeError('Could not allocate cipher context')
    try:
        if lib.EVP_DecryptInit_ex(ctx, lib.EVP_aes_256_gcm(), None, None, None) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x9, len(nonce), ctypes.c_char_p(nonce)) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        if lib.EVP_DecryptInit_ex(ctx, None, None, key, nonce) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        outlen = ctypes.c_int(0)
        if lib.EVP_DecryptUpdate(ctx, None, ctypes.byref(outlen), aad, len(aad)) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        buf = ctypes.create_string_buffer(len(ciphertext) + 16)
        if lib.EVP_DecryptUpdate(ctx, buf, ctypes.byref(outlen), ciphertext, len(ciphertext)) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        tag_buf = ctypes.create_string_buffer(tag, 16)
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x11, 16, tag_buf) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        finlen = ctypes.c_int(0)
        if lib.EVP_DecryptFinal_ex(ctx, ctypes.byref(buf, outlen.value), ctypes.byref(finlen)) != 1:
            raise ValueError('Incorrect export passphrase or damaged encrypted export file')
        plaintext = buf.raw[: outlen.value + finlen.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)
    try:
        inner = json.loads(plaintext)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError('The encrypted export payload is damaged') from None
    if not isinstance(inner, dict):
        raise ValueError('The encrypted export payload is damaged')
    return inner


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def uid(value, *, optional=True):
    if value is None and optional: return None
    if not isinstance(value, str): raise ValueError('Invalid identifier in export')
    return str(UUID(value))


def text(value, *, limit=1_000_000, optional=False):
    if value is None and optional: return None
    if not isinstance(value, str) or len(value) > limit or '\x00' in value: raise ValueError('Invalid text field in export')
    return value


def stamp(value, *, optional=False):
    if value is None and optional: return None
    if not isinstance(value, str): raise ValueError('Invalid timestamp in export')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None: raise ValueError('Export timestamps must include a timezone')
    return parsed.isoformat()


def integer(value, low=0, high=2**31 - 1):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high: raise ValueError('Invalid number in export')
    return value


def json_list(value):
    data = json.loads(value) if isinstance(value, str) else value
    if not isinstance(data, list): raise ValueError('Invalid list in export')
    return canonical(data)


def digest(value):
    if value is None: return None
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value): raise ValueError('Invalid hash in export')
    return value


def checked_path(raw):
    path = Path(raw)
    if not path.is_absolute() or str(path) != raw or '..' in path.parts or path == Path('/'):
        raise ValueError('Use a full absolute path without “..”')
    return path


class Portability:
    def __init__(self, store, memory):
        self.store, self.memory = store, memory

    def _owner(self, caller):
        require_owner(caller, self.store.identity['user_id'])

    def suggested_directory(self):
        home = Path.home()
        documents = home / 'Documents'
        return str(documents if documents.is_dir() else home)

    # ----- export -----
    def _collect(self, db):
        user = self.store.identity['user_id']
        rows = lambda sql, args=(): [dict(r) for r in db.execute(sql, args)]
        if db.execute(f"SELECT 1 FROM messages WHERE status IN {ACTIVE}").fetchone():
            raise ValueError('Stop the current reply (or wait for it to finish) before exporting')
        if db.execute("SELECT 1 FROM tool_calls WHERE status IN ('running','cancel_requested')").fetchone():
            raise ValueError('Wait for running tools to finish (or stop them) before exporting')
        if db.execute("SELECT 1 FROM harness_runs WHERE status IN ('queued','running','cancel_requested')").fetchone():
            raise ValueError('Wait for running delegated harness tasks to finish (or stop them) before exporting')
        if db.execute("SELECT 1 FROM external_calls WHERE status IN ('running','cancel_requested')").fetchone():
            raise ValueError('Wait for running external model calls to finish (or stop them) before exporting')
        if db.execute("SELECT 1 FROM agent_runs WHERE status IN ('queued','leased','running')").fetchone():
            raise ValueError('Wait for running agent tasks to finish (or stop them) before exporting')
        folders = rows('''SELECT f.id,f.project_id,f.parent_id,f.relative_path,f.location_history_json,f.status,f.status_reason,
            f.projection_revision,f.projected_revision,f.last_projection_sha256,f.conflict_source_folder_id,f.owner_resolution,
            f.owner_resolution_sha256,f.retired_at,f.retired_reason,f.created_at,f.updated_at
            FROM folders f JOIN projects p ON p.id=f.project_id WHERE p.user_id=? ORDER BY length(f.relative_path),f.rowid''', (user,))
        for folder in folders:
            folder['known_projection_sha256'] = sorted(h for h in known_hashes(db, folder['id']) if h)
        sessions = []
        for session in rows('SELECT id,project_id,created_at FROM sessions WHERE user_id=? ORDER BY created_at,rowid', (user,)):
            sid = session['id']
            conversation = db.execute('SELECT id,title,created_at,updated_at FROM conversations WHERE session_id=?', (sid,)).fetchone()
            sessions.append({
                'session': session,
                'details': (rows('''SELECT title,outcome,summary,participants_json,execution_locations_json,temporary,extract_facts,folder_id,
                    started_at,updated_at,ended_at FROM session_details WHERE session_id=?''', (sid,)) or [None])[0],
                'conversation': dict(conversation) if conversation else None,
                'messages': rows('''SELECT id,role,content,status,model,created_at,updated_at,error FROM messages
                    WHERE conversation_id=? ORDER BY created_at,rowid''', (conversation['id'],)) if conversation else [],
                'events': rows('SELECT id,session_sequence,machine_id,created_at,kind,data FROM events WHERE session_id=? ORDER BY session_sequence', (sid,)),
                'actions': rows('''SELECT id,event_id,tool_identity,operation_kind,arguments_json,started_at,ended_at,status,target_paths_json,
                    result_summary,error,side_effect_status FROM session_actions WHERE session_id=? ORDER BY rowid''', (sid,)),
                'artifacts': rows('''SELECT id,event_id,folder_id,relative_name,sha256,byte_size,media_type,source_revision,storage_location,created_at
                    FROM session_artifacts WHERE session_id=? ORDER BY rowid''', (sid,)),
                'decisions': rows('''SELECT id,source_event_id,project_id,folder_id,statement,effective_scope,status,superseded_by,created_at,updated_at
                    FROM session_decisions WHERE session_id=? ORDER BY rowid''', (sid,)),
                'open_items': rows('''SELECT id,project_id,folder_id,text,status,resolved_by_session_id,created_at,updated_at
                    FROM session_open_items WHERE session_id=? ORDER BY rowid''', (sid,)),
                'folder_links': rows('''SELECT project_id,folder_id,relationship,activity_kind,first_event_id,last_event_id,first_activity_at,
                    last_activity_at,summary,outcome,attempt_count,failure_count,completed_count FROM session_folder_links WHERE session_id=?''', (sid,)),
                # Tool and harness history without commands or grants: a copy cannot act.
                'tool_calls': rows('''SELECT id,message_id,source,tool_name,tool_version,side_effect,arguments_json,status,error_kind,error,policy_json,
                    result_json,result_summary_json,side_effect_status,timeout_ms,created_at,started_at,ended_at,reconciliation,reconciled_at,configuration_sha256
                    FROM tool_calls WHERE session_id=? ORDER BY created_at,rowid''', (sid,)),
                'harness_runs': rows('''SELECT id,adapter,acp_session_id,prompt,response_text,thought_text,status,stop_reason,error_kind,error,
                    model,project_id,folder_id,skill_id,customization_revision,customization_sha256,configuration_sha256,
                    tool_calls_count,prompt_tokens,output_tokens,seconds,created_at,started_at,ended_at,updated_at
                    FROM harness_runs WHERE session_id=? ORDER BY created_at,rowid''', (sid,)),
                'message_traces': rows('''SELECT t.message_id,t.configuration_sha256,t.error_kind,t.reasoning_text FROM message_traces t JOIN messages m ON m.id=t.message_id
                    WHERE m.conversation_id=?''', (conversation['id'],)) if conversation else [],
            })
        return {
            'settings': {name: self.store.setting(name) for name in EXPORTED_SETTINGS},
            'skills': rows('''SELECT id,name,description,instructions,allowed_tools_json,restrict_to_allowed_tools,enabled,built_in,version,created_at,updated_at
                FROM skills WHERE user_id=? ORDER BY built_in DESC,id''', (user,)),
            'customization_revisions': rows('''SELECT revision_number,action,rolled_back_to_revision,summary,effective_sha256,body_json,created_at
                FROM customization_revisions WHERE user_id=? ORDER BY revision_number''', (user,)),
            'projects': rows('SELECT id,name FROM projects WHERE user_id=? ORDER BY rowid', (user,)),
            'workspaces': rows('''SELECT project_id,name,root_path,privacy_policy,custom_exclusions_json,disabled_defaults_json,summary,created_at,updated_at
                FROM workspace_projects WHERE user_id=? ORDER BY created_at''', (user,)),
            'folders': folders,
            'sessions': sessions,
            'responsibilities': rows('''SELECT id,session_id,name,objective,completion_condition,project_id,folder_id,skill_id,state,
                allowed_tools_json,limits_json,trigger_config_json,notification_policy_json,persistent_notes,checkpoint_json,
                unresolved_dependencies_json,last_observation,last_obs_sha256,next_action,next_action_reason,runs_completed,tokens_used,
                created_at,updated_at,stopped_at,last_error FROM responsibilities WHERE user_id=? ORDER BY created_at''', (user,)),
            'memory_items': rows('''SELECT id,fact_key,text,category,scope_type,scope_id,project_id,status,trust_state,sensitivity,source_type,
                source_session_id,source_message_id,source_event_id,source_excerpt,source_sha256,supersedes_id,superseded_by_id,revision,
                freshness_checked_at,created_at,updated_at,expires_at,deleted_at FROM memory_items WHERE user_id=? ORDER BY created_at,rowid''', (user,)),
            'suppressions': rows('SELECT source_type,source_id,reason,created_at FROM memory_suppressions ORDER BY created_at,rowid'),
            'extractions': rows('''SELECT q.id,q.session_id,q.message_id,q.project_id,q.folder_id,q.state,q.attempts,q.model,q.created_at,q.updated_at
                FROM memory_extraction_queue q JOIN sessions s ON s.id=q.session_id WHERE s.user_id=? ORDER BY q.created_at,q.rowid''', (user,)),
            # Configuration records hold no conversation content (model digest, engine, prompt template, tool versions).
            'configurations': rows('SELECT sha256,kind,body_json,created_at FROM configurations ORDER BY created_at'),
            'deletions': rows('''SELECT id,target_type,target_id,affected_derived_json,remote_sync_state,created_at,reason
                FROM deletion_records WHERE user_id=? AND target_type IN ('session','conversation') ORDER BY created_at''', (user,)),
        }

    def export(self, caller, request):
        self._owner(caller)
        folder = checked_path(request.directory)
        private = self.store.path.parent
        if folder == private or private in folder.parents:
            raise ValueError('Choose a folder outside the assistant’s private data')
        with self.store.lock:
            roots = [Path(r[0]) for r in self.store.db.execute('SELECT root_path FROM workspace_projects')]
        if any(folder == root or root in folder.parents for root in roots):
            raise ValueError('Choose a folder outside your registered workspaces, so the export is not copied or committed with project files')
        with self.memory.foreground(), self.store.lock:
            data = self._collect(self.store.db)
        envelope = {'format': FORMAT, 'format_version': FORMAT_VERSION, 'schema_version': SCHEMA_VERSION, 'exported_at': now(),
                    'source': {'user_id': self.store.identity['user_id'], 'machine_id': self.store.identity['machine_id']},
                    'data': data, 'data_sha256': hashlib.sha256(canonical(data).encode()).hexdigest()}
        inner_raw = (canonical(envelope) + '\n').encode()
        encrypted = bool(getattr(request, 'passphrase', None))
        if encrypted:
            outer = _encrypt_export_envelope(inner_raw, request.passphrase)
            raw = (canonical(outer) + '\n').encode()
            ext = '.enc.json'
        else:
            raw = inner_raw
            ext = '.json'
        name = 'personal-assistant-export-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + identifier()[-6:] + ext
        with directory(folder) as fd:
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
            try:
                view = memoryview(raw)
                while view: view = view[os.write(out, view):]
                os.fsync(out)
            finally:
                os.close(out)
            os.fsync(fd)
        return ExportResult.model_validate({'path': str(folder / name), 'file_sha256': hashlib.sha256(raw).hexdigest(),
            'byte_size': len(raw), 'encrypted': encrypted, 'counts': self._counts(data)}, strict=False).model_dump(mode='json')

    def _counts(self, data):
        sessions = data['sessions']
        return {'conversations': sum(1 for s in sessions if s.get('conversation')), 'sessions': len(sessions),
                'messages': sum(len(s.get('messages', [])) for s in sessions), 'projects': len(data['projects']),
                'workspaces': len(data['workspaces']), 'folders': len(data['folders']),
                'facts_active': sum(1 for m in data['memory_items'] if m.get('status') == 'active'),
                'facts_waiting': sum(1 for m in data['memory_items'] if m.get('status') == 'proposed'),
                'facts_forgotten': sum(1 for m in data['memory_items'] if m.get('status') == 'deleted'),
                'deletion_records': len(data['deletions'])}

    # ----- import -----
    def _read(self, raw_path, passphrase=None):
        path = checked_path(raw_path)
        with directory(path.parent) as fd:
            try:
                source = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
            except FileNotFoundError:
                raise ValueError('No file exists at that path') from None
            try:
                st = os.fstat(source)
                if not stat.S_ISREG(st.st_mode): raise ValueError('Choose an export file, not a directory or special file')
                if st.st_size > MAX_IMPORT_BYTES: raise ValueError('The file is larger than an export can be')
                chunks, total = [], 0
                while (chunk := os.read(source, 1048576)):
                    total += len(chunk)
                    if total > MAX_IMPORT_BYTES: raise ValueError('The file is larger than an export can be')
                    chunks.append(chunk)
            finally:
                os.close(source)
        raw = b''.join(chunks)
        try:
            envelope = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('This file is not an export made by this app') from None
        if not isinstance(envelope, dict):
            raise ValueError('This file is not an export made by this app')
        encrypted = False
        if envelope.get('format') == ENCRYPTED_FORMAT:
            if envelope.get('format_version') != FORMAT_VERSION:
                raise ValueError('This export was made by a different version of the app and cannot be read here')
            if not passphrase:
                raise ValueError('This export is passphrase-protected; enter its passphrase to unlock and review it')
            envelope = _decrypt_export_envelope(envelope, passphrase)
            encrypted = True
        if not isinstance(envelope, dict) or envelope.get('format') != FORMAT:
            raise ValueError('This file is not an export made by this app')
        if envelope.get('format_version') != FORMAT_VERSION:
            raise ValueError('This export was made by a different version of the app and cannot be read here')
        data = envelope.get('data')
        if not isinstance(data, dict) or hashlib.sha256(canonical(data).encode()).hexdigest() != envelope.get('data_sha256'):
            raise ValueError('The export file is damaged or was changed after it was made')
        for key in ('projects', 'workspaces', 'folders', 'sessions', 'memory_items', 'suppressions', 'extractions', 'deletions'):
            if not isinstance(data.get(key), list) or not all(isinstance(item, dict) for item in data[key]):
                raise ValueError('The export file is incomplete')
        if not isinstance(data.get('settings'), dict) or not isinstance(envelope.get('source'), dict):
            raise ValueError('The export file is incomplete')
        uid(envelope['source'].get('user_id'), optional=False); uid(envelope['source'].get('machine_id'), optional=False)
        stamp(envelope.get('exported_at'))
        return envelope, hashlib.sha256(raw).hexdigest(), str(path), encrypted

    def _empty(self, db):
        return not any(db.execute(sql).fetchone() for sql in ('SELECT 1 FROM sessions', 'SELECT 1 FROM memory_items', 'SELECT 1 FROM projects'))

    def _summary(self, db, envelope, file_sha, path, *, encrypted=False):
        data = envelope['data']
        tombstones = {r[0] for r in db.execute("SELECT target_id FROM deletion_records WHERE target_type IN ('session','conversation')")}
        existing = deleted = 0
        for item in data['sessions']:
            sid = (item.get('session') or {}).get('id')
            if sid in tombstones: deleted += 1
            elif db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone(): existing += 1
        existing += sum(1 for m in data['memory_items'] if db.execute('SELECT 1 FROM memory_items WHERE id=?', (m.get('id'),)).fetchone())
        locate = [w.get('name') for w in data['workspaces'] if isinstance(w.get('name'), str)
                  and not db.execute('SELECT 1 FROM projects WHERE id=?', (w.get('project_id'),)).fetchone()]
        return ImportSummary.model_validate({
            'path': path, 'file_sha256': file_sha, 'format_version': envelope['format_version'], 'exported_at': stamp(envelope['exported_at']),
            'source_machine_id': envelope['source']['machine_id'], 'same_profile': envelope['source']['user_id'] == self.store.identity['user_id'],
            'mode': 'restore' if self._empty(db) else 'merge', 'encrypted': bool(encrypted), 'counts': self._counts(data), 'skipped_existing': existing,
            'skipped_deleted_here': deleted, 'workspaces_to_locate': locate[:50],
            'confirmed_facts': sum(1 for m in data['memory_items'] if m.get('status') == 'active' and m.get('trust_state') == 'user_confirmed')},
            strict=False).model_dump(mode='json')

    def inspect(self, caller, request):
        self._owner(caller)
        envelope, file_sha, path, encrypted = self._read(request.path, passphrase=getattr(request, 'passphrase', None))
        with self.store.lock:
            return self._summary(self.store.db, envelope, file_sha, path, encrypted=encrypted)

    def _command(self, db, caller, request):
        value = sha(canonical({'operation': 'import', 'request': request.model_dump(mode='json', exclude={'idempotency_key', 'passphrase'})}))
        old = db.execute('SELECT * FROM commands WHERE user_id=? AND idempotency_key=?', (caller.user_id, request.idempotency_key)).fetchone()
        if old:
            if old['request_sha256'] != value: raise ValueError('Idempotency key reused with different input')
            record = db.execute('SELECT * FROM imports WHERE command_id=?', (old['id'],)).fetchone()
            if record is None: raise ValueError('Idempotency key belongs to another operation')
            return old['id'], record
        command = identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, caller.user_id, request.idempotency_key, value, 'direct_ui', now()))
        return command, None

    def _record(self, row):
        return ImportRecord.model_validate({'import_id': row['id'], 'mode': row['mode'], 'file_sha256': row['file_sha256'],
            'source_machine_id': row['source_machine_id'], 'exported_at': row['exported_at'], 'fact_policy': row['fact_policy'],
            'counts': json.loads(row['counts_json']), 'created_at': row['created_at']}, strict=False).model_dump(mode='json')

    def imports(self, limit=20):
        with self.store.lock:
            return [self._record(r) for r in self.store.db.execute('SELECT * FROM imports ORDER BY created_at DESC LIMIT ?', (limit,))]

    def apply(self, caller, request):
        self._owner(caller)
        envelope, file_sha, path, encrypted = self._read(request.path, passphrase=getattr(request, 'passphrase', None))
        if file_sha != request.expected_sha256:
            raise ValueError('The file changed since you reviewed it; inspect it again before importing')
        with self.memory.foreground(), self.store.transaction() as db:
            command, previous = self._command(db, caller, request)
            if previous is not None:
                return ImportResult.model_validate({'record': self._record(previous), 'summary': self._summary(db, envelope, file_sha, path, encrypted=encrypted)}, strict=False).model_dump(mode='json')
            if db.execute(f"SELECT 1 FROM messages WHERE status IN {ACTIVE}").fetchone():
                raise ValueError('Stop the current reply (or wait for it to finish) before importing')
            if db.execute("SELECT 1 FROM agent_runs WHERE status IN ('queued','leased','running')").fetchone():
                raise ValueError('Stop running agent tasks (or wait for them to finish) before importing')
            summary = self._summary(db, envelope, file_sha, path, encrypted=encrypted)
            importer = _Importer(self.store, db, envelope, file_sha, request.fact_policy, command, summary['mode'])
            counts = importer.run()
            db.execute('UPDATE imports SET counts_json=? WHERE id=?', (canonical(counts), importer.import_id))
            row = db.execute('SELECT * FROM imports WHERE id=?', (importer.import_id,)).fetchone()
            result = ImportResult.model_validate({'record': self._record(row), 'summary': summary}, strict=False).model_dump(mode='json')
        self.store.flush_erased()
        return result


class _Importer:
    """One import transaction. Untrusted values only reach SQL through fixed columns."""

    TOOL_STATUSES = {'denied', 'invalid', 'succeeded', 'failed', 'timed_out', 'cancelled', 'interrupted', 'uncertain'}
    TOOL_ERRORS = {None, 'denied', 'missing_capability', 'invalid_arguments', 'unknown_tool', 'missing_data', 'tool_error', 'timeout',
                   'cancelled', 'interrupted', 'uncertain_effect'}
    TOOL_EFFECTS = ('observe', 'local_edit', 'external_communication', 'publication', 'deletion', 'spending')

    def _configurations(self):
        """Content-addressed: a record is kept only if its hash matches its body."""
        from fyp_supervisor.traces import canonical
        self.configs = set()
        for item in self.data.get('configurations', []):
            try:
                body = json.loads(item['body_json']) if isinstance(item.get('body_json'), str) else None
                if not isinstance(body, dict) or item.get('kind') not in ('reply', 'tool'): raise ValueError
                text = canonical(body); sha = hashlib.sha256(text.encode()).hexdigest()
                if sha != item.get('sha256'): raise ValueError
                self.db.execute('INSERT OR IGNORE INTO configurations(sha256,kind,body_json,created_at) VALUES (?,?,?,?)', (sha, item['kind'], text, stamp(item.get('created_at'))))
                self.configs.add(sha)
            except (ValueError, TypeError, KeyError, AttributeError):
                self.counts['skipped_invalid'] += 1

    def _insert_tool_call(self, db, sid, call):
        """Fixed columns only; no command or grant. A call that was running when the
        export was made is recorded as interrupted (read-only) or uncertain."""
        def obj(value, *, optional=True):
            parsed = json.loads(value) if isinstance(value, str) else value
            if parsed is None and optional: return None
            if not isinstance(parsed, (dict, list)) and not (optional and parsed is None): raise ValueError('Invalid tool call record')
            return canonical(parsed)
        side_effect = call.get('side_effect')
        if side_effect not in self.TOOL_EFFECTS or call.get('source') not in ('direct_ui', 'model_proposal'): raise ValueError('Invalid tool call record')
        status, error_kind, error = call.get('status'), call.get('error_kind'), text(call.get('error'), limit=300, optional=True)
        effect = call.get('side_effect_status', 'none')
        if status == 'needs_approval':
            # An imported request carries no authority and can never be approved here.
            status, error_kind, error = 'denied', 'denied', 'Not approved before this export was made'
        if status in ('running', 'cancel_requested'):
            status, error_kind, error = ('interrupted', 'interrupted', 'Interrupted before this export was made') if side_effect == 'observe' \
                else ('uncertain', 'uncertain_effect', 'Running when this export was made; check whether its change was made')
            effect = 'none' if side_effect == 'observe' else 'uncertain'
        if status not in self.TOOL_STATUSES or error_kind not in self.TOOL_ERRORS or effect not in ('none', 'committed', 'reverted', 'uncertain'):
            raise ValueError('Invalid tool call record')
        message = uid(call.get('message_id'))
        arguments = obj(call.get('arguments_json', '{}'), optional=False)
        db.execute('''INSERT INTO tool_calls(id,user_id,session_id,message_id,command_id,grant_id,idempotency_key,source,tool_name,tool_version,side_effect,
                      arguments_json,arguments_sha256,status,error_kind,error,policy_json,result_json,result_summary_json,result_sha256,side_effect_status,
                      timeout_ms,created_at,started_at,ended_at,reconciliation,reconciled_at) VALUES (?,?,?,?,NULL,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?,?,?)''',
                   (cid := uid(call.get('id'), optional=False), self.user, sid, message if message in self.messages else None, 'imported:' + cid,
                    call['source'], text(call.get('tool_name'), limit=64), integer(call.get('tool_version', 0), 0, 1000), side_effect, arguments,
                    hashlib.sha256(arguments.encode()).hexdigest(), status, error_kind, error, obj(call.get('policy_json'), optional=False),
                    obj(call.get('result_json')), obj(call.get('result_summary_json')), effect, integer(call.get('timeout_ms', 0), 0, 600000),
                    stamp(call.get('created_at')), stamp(call.get('started_at'), optional=True), stamp(call.get('ended_at'), optional=True),
                    text(call.get('reconciliation'), limit=300, optional=True), stamp(call.get('reconciled_at'), optional=True)))
        if call.get('configuration_sha256') in getattr(self, 'configs', set()):
            db.execute('UPDATE tool_calls SET configuration_sha256=? WHERE id=?', (call['configuration_sha256'], cid))

    def _customizations(self):
        from fyp_supervisor.customization import Customizations, canonical_json, sha256_text
        mgr = Customizations(self.store)
        revs = self.data.get('customization_revisions')
        if not isinstance(revs, list) or not revs:
            return
        best_rev = -1
        best_skills = None
        for item in revs:
            try:
                if not isinstance(item, dict):
                    raise ValueError('Invalid customization revision')
                rev_num = integer(item.get('revision_number'), 1, 1_000_000)
                body = json.loads(item['body_json']) if isinstance(item.get('body_json'), str) else item.get('body_json')
                if not isinstance(body, dict):
                    raise ValueError('Invalid customization body')
                validated = mgr.validate_candidate(
                    custom_instructions=body.get('custom_instructions', ''),
                    tool_settings=body.get('tool_settings', {}),
                    skills=body.get('skills', []),
                )
                body_text = canonical_json(validated)
                eff_sha = sha256_text(body_text)
                expected_sha = digest(item.get('effective_sha256'))
                if not expected_sha or eff_sha != expected_sha:
                    raise ValueError('Customization hash mismatch')
                action = item.get('action', 'import')
                if action not in ('initial', 'update', 'rollback', 'import'):
                    action = 'import'
                rb_raw = item.get('rolled_back_to_revision')
                rb_rev = integer(rb_raw, 1, rev_num) if rb_raw is not None else None
                if rb_rev is not None and not self.db.execute('SELECT 1 FROM customization_revisions WHERE revision_number=?', (rb_rev,)).fetchone():
                    rb_rev = None
                summary = text(item.get('summary', 'Imported customization'), limit=240)
                created = stamp(item.get('created_at'))
                self.db.execute(
                    '''INSERT INTO customization_revisions(revision_number,user_id,command_id,action,rolled_back_to_revision,
                       summary,effective_sha256,body_json,created_at) VALUES (?,?,NULL,?,?,?,?,?,?)
                       ON CONFLICT(revision_number) DO UPDATE SET action=excluded.action,
                       rolled_back_to_revision=excluded.rolled_back_to_revision,summary=excluded.summary,
                       effective_sha256=excluded.effective_sha256,body_json=excluded.body_json,created_at=excluded.created_at''',
                    (rev_num, self.user, action, rb_rev, summary, eff_sha, body_text, created),
                )
                if rev_num >= best_rev:
                    best_rev = rev_num
                    best_skills = validated['skills']
            except (ValueError, TypeError, KeyError, json.JSONDecodeError, sqlite3.IntegrityError):
                self.counts['skipped_invalid'] += 1
        if best_skills is not None:
            mgr._apply_skills_table(self.db, best_skills, now())

    def _insert_harness_run(self, db, sid, project, run):
        from fyp_supervisor.traces import ERROR_KINDS
        rid = uid(run.get('id'), optional=False)
        status = run.get('status')
        stop_reason = text(run.get('stop_reason'), limit=120, optional=True)
        error_kind = run.get('error_kind') if run.get('error_kind') in ERROR_KINDS else None
        error = text(run.get('error'), limit=1000, optional=True)
        if status in ('queued', 'running', 'cancel_requested'):
            status, stop_reason, error_kind = 'failed', 'interrupted', 'interrupted'
            error = 'Interrupted before this export was made'
        if status not in ('cancelled', 'completed', 'failed'):
            raise ValueError('Invalid harness run status')
        folder_ref = uid(run.get('folder_id'))
        folder_val = folder_ref if self._folder_ok(folder_ref, project) else None
        proj_val = project if (project is not None and project in self.projects) else None
        cust_sha = digest(run.get('customization_sha256'))
        cust_rev_raw = run.get('customization_revision')
        cust_rev = None
        if cust_rev_raw is not None and cust_sha is not None:
            cand_rev = integer(cust_rev_raw, 1, 1_000_000)
            if db.execute('SELECT 1 FROM customization_revisions WHERE revision_number=? AND effective_sha256=?', (cand_rev, cust_sha)).fetchone():
                cust_rev = cand_rev
        cfg_sha = run.get('configuration_sha256') if run.get('configuration_sha256') in getattr(self, 'configs', set()) else None
        secs_raw = run.get('seconds')
        secs = float(secs_raw) if isinstance(secs_raw, (int, float)) and not isinstance(secs_raw, bool) and 0 <= secs_raw <= 86400 else None
        db.execute(
            '''INSERT INTO harness_runs(id,user_id,session_id,command_id,grant_id,tool_grant_id,adapter,acp_session_id,
               prompt,response_text,thought_text,status,stop_reason,error_kind,error,model,project_id,folder_id,skill_id,
               customization_revision,customization_sha256,configuration_sha256,tool_calls_count,prompt_tokens,output_tokens,
               seconds,created_at,started_at,ended_at,updated_at)
               VALUES (?,?,?,NULL,NULL,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (
                rid, self.user, sid,
                text(run.get('adapter', 'adapted_acp'), limit=64),
                text(run.get('acp_session_id'), limit=128, optional=True),
                text(run.get('prompt', ''), limit=200_000),
                text(run.get('response_text', ''), limit=2_000_000),
                text(run.get('thought_text', ''), limit=500_000),
                status, stop_reason, error_kind, error,
                text(run.get('model'), limit=200, optional=True),
                proj_val, folder_val,
                text(run.get('skill_id'), limit=80, optional=True),
                cust_rev,
                cust_sha,
                cfg_sha,
                integer(run.get('tool_calls_count', 0), 0, 10000),
                integer(run['prompt_tokens'], 0, 10_000_000) if run.get('prompt_tokens') is not None else None,
                integer(run['output_tokens'], 0, 10_000_000) if run.get('output_tokens') is not None else None,
                secs,
                stamp(run.get('created_at')),
                stamp(run.get('started_at'), optional=True),
                stamp(run.get('ended_at'), optional=True),
                stamp(run.get('updated_at') or run.get('created_at')),
            ),
        )

    def __init__(self, store, db, envelope, file_sha, policy, command, mode):
        self.store, self.db, self.data, self.policy, self.mode = store, db, envelope['data'], policy, mode
        self.user = store.identity['user_id']
        self.source_machine = uid(envelope['source']['machine_id'], optional=False)
        self.import_id = identifier()
        self.counts = {k: 0 for k in ('projects', 'workspaces', 'folders', 'sessions', 'conversations', 'messages', 'events', 'tool_calls',
                                      'facts_confirmed', 'facts_for_review', 'facts_history', 'suppressions', 'extractions_quarantined',
                                      'deletion_records', 'skipped_existing', 'skipped_deleted_here', 'skipped_invalid')}
        db.execute('''INSERT INTO imports(id,user_id,command_id,mode,file_sha256,format_version,source_user_id,source_machine_id,exported_at,fact_policy,counts_json,created_at)
                      VALUES (?,?,?,?,?,?,?,?,?,?,'{}',?)''', (self.import_id, self.user, command, mode, file_sha,
                      envelope['format_version'], uid(envelope['source']['user_id'], optional=False), self.source_machine, stamp(envelope['exported_at']), policy, now()))
        # file_sha is the hash of the exact bytes the owner approved.
        self.projects, self.folders, self.sessions, self.messages, self.events = set(), set(), set(), set(), set()

    def exists(self, table, value):
        return self.db.execute(f'SELECT 1 FROM {table} WHERE id=?', (value,)).fetchone() is not None

    def run(self):
        self.db.execute('INSERT OR IGNORE INTO machines VALUES (?,?)', (self.source_machine, self.user))
        self._configurations()
        if self.mode == 'restore':
            self._settings()
            self._customizations()
        self._tombstones()
        self._projects(); self._workspaces(); self._folders()
        seq_before = int(self.db.execute('SELECT COALESCE(MAX(seq), 0) FROM events').fetchone()[0] or 0)
        for item in self.data['sessions']: self._session(item)
        seq_after = int(self.db.execute('SELECT COALESCE(MAX(seq), 0) FROM events').fetchone()[0] or 0)
        if seq_after > seq_before:
            stamp_now = now()
            consumer_ids = {'desktop_ui', 'agent_scheduler'} | {
                r[0] for r in self.db.execute('SELECT consumer_id FROM event_consumers')
            }
            for cid in sorted(consumer_ids):
                cur_row = self.db.execute('SELECT cursor_seq FROM event_consumers WHERE consumer_id=?', (cid,)).fetchone()
                cur_val = int(cur_row[0]) if cur_row is not None else (
                    int(self.db.execute("SELECT COALESCE(MAX(event_seq), 0) FROM outbox WHERE state='delivered' AND event_seq<=?", (seq_before,)).fetchone()[0] or 0)
                    if cid == 'desktop_ui' else 0
                )
                if cur_val >= seq_before:
                    self.db.execute(
                        '''INSERT INTO event_consumers(consumer_id, cursor_seq, updated_at) VALUES (?,?,?)
                           ON CONFLICT(consumer_id) DO UPDATE SET
                               cursor_seq=MAX(event_consumers.cursor_seq, excluded.cursor_seq),
                               updated_at=excluded.updated_at''',
                        (cid, seq_after, stamp_now),
                    )
        self._responsibilities()
        self._memory(); self._suppressions(); self._extractions()
        for folder in self.folders: queue_folder(self.db, folder)
        return self.counts

    def _settings(self):
        values = self.data['settings']
        for name in EXPORTED_SETTINGS:
            value = values.get(name)
            if not isinstance(value, str): continue
            try: self.store.check_setting(name, value)
            except ValueError: continue
            self.db.execute('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('setting.' + name, value))

    def _tombstones(self):
        self.deleted_here = {r[0] for r in self.db.execute("SELECT target_id FROM deletion_records WHERE target_type IN ('session','conversation')")}
        for item in self.data['deletions']:
            try:
                target_type = item.get('target_type')
                if target_type not in ('session', 'conversation'): raise ValueError('Unsupported deletion record')
                affected = json.loads(item.get('affected_derived_json') or '{}')
                if not isinstance(affected, dict): raise ValueError('Invalid deletion record')
                values = (uid(item.get('id'), optional=False), self.user, target_type, uid(item.get('target_id'), optional=False),
                          canonical({'erased': affected.get('erased', {}) if isinstance(affected.get('erased'), dict) else {}}),
                          'not_applicable', stamp(item.get('created_at')), 'import_tombstone')
            except (ValueError, TypeError, json.JSONDecodeError):
                self.counts['skipped_invalid'] += 1; continue
            if self.db.execute('''INSERT OR IGNORE INTO deletion_records(id,user_id,target_type,target_id,affected_derived_json,remote_sync_state,created_at,reason)
                                  VALUES (?,?,?,?,?,?,?,?)''', values).rowcount:
                self.counts['deletion_records'] += 1
            self.deleted_here.add(values[3])

    def _projects(self):
        for item in self.data['projects']:
            try: project, name = uid(item.get('id'), optional=False), text(item.get('name'), limit=200)
            except (ValueError, TypeError): self.counts['skipped_invalid'] += 1; continue
            if self.exists('projects', project):
                owner = self.db.execute('SELECT user_id FROM projects WHERE id=?', (project,)).fetchone()[0]
                if owner == self.user: self.projects.add(project)  # Same project from this profile.
                self.counts['skipped_existing'] += 1; continue
            self.db.execute('INSERT INTO projects VALUES (?,?,?)', (project, self.user, name))
            self.projects.add(project); self.counts['projects'] += 1
        self.new_projects = {p for p in self.projects if not self.db.execute('SELECT 1 FROM workspace_projects WHERE project_id=?', (p,)).fetchone()}

    def _workspaces(self):
        registered = {r[0] for r in self.db.execute('SELECT root_path FROM workspace_projects')}
        for item in self.data['workspaces']:
            try:
                project = uid(item.get('project_id'), optional=False); root = text(item.get('root_path'), limit=4096)
                if not Path(root).is_absolute() or '..' in Path(root).parts: raise ValueError('Invalid workspace root')
                custom = json_list(item.get('custom_exclusions_json', '[]')); disabled = json_list(item.get('disabled_defaults_json', '[]'))
                values = (project, self.user, text(item.get('name'), limit=200), root, 'local_only', custom, disabled,
                          text(item.get('summary', ''), limit=4000), stamp(item.get('created_at')), now())
            except (ValueError, TypeError, json.JSONDecodeError):
                self.counts['skipped_invalid'] += 1; continue
            if project not in self.new_projects or root in registered:
                self.counts['skipped_existing'] += 1; continue
            # Restored roots stay paused until the owner confirms the location
            # on this computer ("Locate workspace"); no directory is trusted yet.
            self.db.execute('''INSERT INTO workspace_projects(project_id,user_id,name,root_path,privacy_policy,custom_exclusions_json,disabled_defaults_json,
                summary,registration_state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,'paused',?,?)''', values)
            self.db.execute('''INSERT INTO workspace_scans(project_id,root_identity,generation,completed,last_error,updated_at) VALUES (?,?,0,0,?,?)''',
                            (project, 'restored:unverified', 'Restored from an export. Confirm where this workspace is on this computer to resume.', now()))
            registered.add(root); self.counts['workspaces'] += 1

    def _folders(self):
        items = []
        for item in self.data['folders']:
            try: items.append((uid(item.get('id'), optional=False), item))
            except (ValueError, TypeError): self.counts['skipped_invalid'] += 1
        ids = {i for i, _ in items}
        for folder, item in items:
            try:
                project = uid(item.get('project_id'), optional=False)
                if project not in self.new_projects or self.exists('folders', folder):
                    self.counts['skipped_existing'] += 1; continue
                path = text(item.get('relative_path'), limit=4096)
                if path != '.': relative_name(path)
                parent = uid(item.get('parent_id'))
                parent = parent if parent in self.folders else None
                retired = stamp(item.get('retired_at'), optional=True)
                status = item.get('status') if retired is None else 'retired'
                if status not in ('eligible', 'excluded', 'read_only', 'foreign_conflict', 'missing', 'reconcile_needed', 'retired'): raise ValueError('Invalid folder status')
                resolution = item.get('owner_resolution')
                if resolution not in (None, 'keep_shadow'): raise ValueError('Invalid owner resolution')
                source = uid(item.get('conflict_source_folder_id'))
                values = (folder, project, parent, path, json_list(item.get('location_history_json', '[]')), status,
                          text(item.get('status_reason'), limit=1000, optional=True),
                          integer(item.get('projection_revision', 0)), integer(item.get('projected_revision', 0)),
                          digest(item.get('last_projection_sha256')), source if source in ids else None, resolution,
                          digest(item.get('owner_resolution_sha256')), retired, 'replaced_directory' if retired else None,
                          stamp(item.get('created_at')), stamp(item.get('updated_at')))
                hashes = [digest(h) for h in item.get('known_projection_sha256', [])]
                with self.store.transaction() as db:
                    db.execute('''INSERT INTO folders(id,project_id,parent_id,relative_path,location_history_json,status,status_reason,
                        projection_revision,projected_revision,last_projection_sha256,conflict_source_folder_id,owner_resolution,
                        owner_resolution_sha256,retired_at,retired_reason,created_at,updated_at,projection_status)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'shadow_only')''', values)
                    for value in hashes:
                        db.execute('INSERT OR IGNORE INTO projection_known_hashes VALUES (?,?,?,?)', (folder, value, 'import:' + self.import_id, now()))
            except (ValueError, TypeError, json.JSONDecodeError, sqlite3.IntegrityError):
                self.counts['skipped_invalid'] += 1; continue
            self.folders.add(folder); self.counts['folders'] += 1
        # Conflict references may point at folders inserted later in the list.
        for folder, item in items:
            if folder in self.folders and uid(item.get('conflict_source_folder_id')) not in self.folders:
                self.db.execute('UPDATE folders SET conflict_source_folder_id=NULL WHERE id=?', (folder,))

    def _folder_ok(self, folder, project):
        if folder is None: return True
        row = self.db.execute('SELECT project_id FROM folders WHERE id=?', (folder,)).fetchone()
        return row is not None and row[0] == project

    def _session(self, item):
        try:
            head = item.get('session') or {}
            sid = uid(head.get('id'), optional=False); project = uid(head.get('project_id'))
        except (ValueError, TypeError, AttributeError):
            self.counts['skipped_invalid'] += 1; return
        if sid in self.deleted_here:
            self.counts['skipped_deleted_here'] += 1; return
        if self.exists('sessions', sid):
            self.counts['skipped_existing'] += 1; return
        # A project-scoped session whose project is not available is skipped,
        # never widened into the owner's general (user-scope) history.
        if project is not None and project not in self.projects:
            self.counts['skipped_invalid'] += 1; return
        try:
            with self.store.transaction() as db:
                counts = self._insert_session(db, sid, project, item)
        except (ValueError, TypeError, AttributeError, KeyError, json.JSONDecodeError, sqlite3.IntegrityError):
            self.counts['skipped_invalid'] += 1; return
        self.sessions.add(sid)
        for key, value in counts.items(): self.counts[key] += value

    def _insert_session(self, db, sid, project, item):
        details = item.get('details') or {}
        folder = uid(details.get('folder_id'))
        if not self._folder_ok(folder, project): raise ValueError('Session folder is not available')
        db.execute('INSERT INTO sessions(id,user_id,project_id,created_at) VALUES (?,?,?,?)',
                   (sid, self.user, project, stamp(item['session'].get('created_at'))))
        db.execute('INSERT INTO imported_sessions VALUES (?,?)', (sid, self.import_id))
        temporary = integer(details.get('temporary', 0), 0, 1)
        if temporary: raise ValueError('Temporary sessions are never imported')
        db.execute('''INSERT INTO session_details(session_id,title,outcome,summary,participants_json,execution_locations_json,temporary,extract_facts,folder_id,started_at,updated_at,ended_at)
                      VALUES (?,?,?,?,?,?,0,?,?,?,?,?)''',
                   (sid, text(details.get('title', ''), limit=400), details.get('outcome', 'in_progress'), text(details.get('summary', ''), limit=8000),
                    json_list(details.get('participants_json', '["user"]')), json_list(details.get('execution_locations_json', '[]')),
                    integer(details.get('extract_facts', 1), 0, 1), folder, stamp(details.get('started_at')), stamp(details.get('updated_at')),
                    stamp(details.get('ended_at'), optional=True)))
        counts = {'sessions': 1, 'conversations': 0, 'messages': 0, 'events': 0}
        conversation = item.get('conversation')
        if conversation is not None:
            cid = uid(conversation.get('id'), optional=False)
            db.execute('INSERT INTO conversations VALUES (?,?,?,?,?,?)', (cid, self.user, sid, text(conversation.get('title'), limit=400),
                       stamp(conversation.get('created_at')), stamp(conversation.get('updated_at'))))
            counts['conversations'] = 1
            for message in item.get('messages', []):
                status = message.get('status'); error = text(message.get('error'), limit=2000, optional=True)
                if status in ACTIVE:
                    status, error = 'failed', 'Interrupted before this export was made; the partial reply was kept'
                mid = uid(message.get('id'), optional=False)
                # No command or grant is imported: this history authorizes nothing.
                db.execute('INSERT INTO messages VALUES (?,?,NULL,NULL,?,?,?,?,?,?,?)', (mid, cid, message.get('role'), text(message.get('content'), limit=2_000_000),
                           status, text(message.get('model'), limit=200, optional=True), stamp(message.get('created_at')), stamp(message.get('updated_at')), error))
                self.messages.add(mid); counts['messages'] += 1
        events = set()
        for event in item.get('events', []):
            machine = uid(event.get('machine_id'), optional=False)
            db.execute('INSERT OR IGNORE INTO machines VALUES (?,?)', (machine, self.user))
            data = event.get('data')
            parsed = json.loads(data) if isinstance(data, str) else data
            if not isinstance(parsed, dict): raise ValueError('Invalid event data')
            eid = uid(event.get('id'), optional=False)
            cursor = db.execute('INSERT INTO events(id,session_id,session_sequence,job_id,user_id,machine_id,created_at,kind,data) VALUES (?,?,?,NULL,?,?,?,?,?)',
                (eid, sid, integer(event.get('session_sequence'), 1), self.user, machine, stamp(event.get('created_at')), text(event.get('kind'), limit=120), canonical(parsed)))
            # Imported history is not new activity; it is never replayed as pending.
            db.execute("INSERT INTO outbox(event_seq,state) VALUES (?,'delivered')", (cursor.lastrowid,))
            events.add(eid); self.events.add(eid); counts['events'] += 1
        for action in item.get('actions', []):
            event = uid(action.get('event_id'))
            arguments = action.get('arguments_json', '{}')
            if not isinstance(json.loads(arguments) if isinstance(arguments, str) else arguments, dict): raise ValueError('Invalid action arguments')
            db.execute('''INSERT INTO session_actions(id,session_id,event_id,tool_identity,operation_kind,arguments_json,started_at,ended_at,status,
                target_paths_json,result_summary,error,side_effect_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (uid(action.get('id'), optional=False), sid, event if event in events else None, text(action.get('tool_identity'), limit=200),
                 action.get('operation_kind'), canonical(json.loads(arguments) if isinstance(arguments, str) else arguments), stamp(action.get('started_at')),
                 stamp(action.get('ended_at')), action.get('status'), json_list(action.get('target_paths_json', '[]')),
                 text(action.get('result_summary', ''), limit=4000), text(action.get('error'), limit=4000, optional=True), action.get('side_effect_status', 'none')))
        for artifact in item.get('artifacts', []):
            event = uid(artifact.get('event_id'))
            if event not in events: raise ValueError('Artifact content is missing from the export')
            folder_ref = uid(artifact.get('folder_id'))
            db.execute('''INSERT INTO session_artifacts(id,session_id,event_id,folder_id,relative_name,sha256,byte_size,media_type,source_revision,storage_location,created_at)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (uid(artifact.get('id'), optional=False), sid, event, folder_ref if self._folder_ok(folder_ref, project) else None,
                          relative_name(text(artifact.get('relative_name'), limit=4096)), digest(artifact.get('sha256')), integer(artifact.get('byte_size')),
                          text(artifact.get('media_type'), limit=200), text(artifact.get('source_revision'), limit=200, optional=True), 'event:' + event, stamp(artifact.get('created_at'))))
        for decision in item.get('decisions', []):
            folder_ref = uid(decision.get('folder_id')); source = uid(decision.get('source_event_id'))
            db.execute('''INSERT INTO session_decisions(id,session_id,source_event_id,project_id,folder_id,statement,effective_scope,status,superseded_by,created_at,updated_at)
                          VALUES (?,?,?,?,?,?,?,?,NULL,?,?)''', (uid(decision.get('id'), optional=False), sid, source if source in events else None, project,
                          folder_ref if self._folder_ok(folder_ref, project) else None, text(decision.get('statement'), limit=4000),
                          text(decision.get('effective_scope', 'project'), limit=40), decision.get('status', 'active'), stamp(decision.get('created_at')), stamp(decision.get('updated_at'))))
        for open_item in item.get('open_items', []):
            folder_ref = uid(open_item.get('folder_id'))
            db.execute('''INSERT INTO session_open_items(id,session_id,project_id,folder_id,text,status,resolved_by_session_id,created_at,updated_at)
                          VALUES (?,?,?,?,?,?,NULL,?,?)''', (uid(open_item.get('id'), optional=False), sid, project,
                          folder_ref if self._folder_ok(folder_ref, project) else None, text(open_item.get('text'), limit=4000),
                          open_item.get('status', 'open'), stamp(open_item.get('created_at')), stamp(open_item.get('updated_at'))))
        from fyp_supervisor.traces import ERROR_KINDS
        for trace in item.get('message_traces', []):
            mid = uid(trace.get('message_id'), optional=False)
            if mid not in self.messages: continue
            kind = trace.get('error_kind') if trace.get('error_kind') in ERROR_KINDS else None
            sha = trace.get('configuration_sha256') if trace.get('configuration_sha256') in getattr(self, 'configs', set()) else None
            reasoning = text(trace.get('reasoning_text'), limit=200_000, optional=True)
            db.execute('INSERT INTO message_traces(message_id,configuration_sha256,error_kind,reasoning_text,updated_at) VALUES (?,?,?,?,?)',
                       (mid, sha, kind, reasoning, now()))
        for call in item.get('tool_calls', []):
            self._insert_tool_call(db, sid, call); counts['tool_calls'] = counts.get('tool_calls', 0) + 1
        for run in item.get('harness_runs', []):
            self._insert_harness_run(db, sid, project, run)
        for link in item.get('folder_links', []):
            folder_ref = uid(link.get('folder_id'), optional=False)
            if not self._folder_ok(folder_ref, project) or project is None: continue
            db.execute('''INSERT INTO session_folder_links(session_id,project_id,folder_id,relationship,activity_kind,first_event_id,last_event_id,
                first_activity_at,last_activity_at,summary,outcome,attempt_count,failure_count,completed_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (sid, project, folder_ref, link.get('relationship'), link.get('activity_kind'),
                 e if (e := uid(link.get('first_event_id'))) in events else None, e2 if (e2 := uid(link.get('last_event_id'))) in events else None,
                 stamp(link.get('first_activity_at')), stamp(link.get('last_activity_at')), text(link.get('summary', ''), limit=400), link.get('outcome'),
                 integer(link.get('attempt_count', 0)), integer(link.get('failure_count', 0)), integer(link.get('completed_count', 0))))
        return counts

    def _memory(self):
        items = []
        for item in self.data['memory_items']:
            try: items.append((uid(item.get('id'), optional=False), item))
            except (ValueError, TypeError): self.counts['skipped_invalid'] += 1
        ids = {i for i, _ in items}
        inserted = set()
        for fact, item in items:
            if self.exists('memory_items', fact):
                self.counts['skipped_existing'] += 1; continue
            try:
                values, outcome = self._fact_values(fact, item, ids)
            except (ValueError, TypeError, json.JSONDecodeError):
                self.counts['skipped_invalid'] += 1; continue
            if values is None:
                self.counts['skipped_invalid'] += 1; continue
            try:
                with self.store.transaction() as db:
                    db.execute('INSERT INTO memory_items(' + ','.join(values) + ') VALUES (' + ','.join('?' for _ in values) + ')', list(values.values()))
            except sqlite3.IntegrityError:
                self.counts['skipped_invalid'] += 1; continue
            inserted.add(fact); self.counts[outcome] += 1
        for fact in inserted:
            row = self.db.execute('SELECT * FROM memory_items WHERE id=?', (fact,)).fetchone()
            # Lineage links only to facts that came across too.
            for column in ('supersedes_id', 'superseded_by_id'):
                if row[column] and row[column] not in inserted and not self.exists('memory_items', row[column]):
                    self.db.execute(f'UPDATE memory_items SET {column}=NULL WHERE id=?', (fact,))
            if row['status'] == 'active' and row['trust_state'] == 'user_confirmed':
                fields = ['id', 'user_id', 'scope_type', 'scope_id', 'project_id', 'fact_key', 'text', 'category']
                self.db.execute('INSERT INTO memory_fts VALUES (?,?,?,?,?,?,?,?)', [row[k] for k in fields])

    def _fact_values(self, fact, item, ids):
        scope_type, scope, project = item.get('scope_type'), uid(item.get('scope_id')), uid(item.get('project_id'))
        if scope_type == 'user':
            if scope or project: return None, None
        elif scope_type == 'project':
            if project not in self.projects or scope != project: return None, None
        elif scope_type == 'folder':
            if project not in self.projects or not self._folder_ok(scope, project) or scope is None: return None, None
        else:
            return None, None
        status, trust = item.get('status'), item.get('trust_state')
        source_type = item.get('source_type')
        if source_type not in ('direct_owner', 'user_message', 'imported_untrusted'): return None, None
        key, body = text(item.get('fact_key'), limit=200), text(item.get('text', ''), limit=4000)
        excerpt = text(item.get('source_excerpt'), limit=4000, optional=True); source_sha = digest(item.get('source_sha256'))
        outcome = 'facts_history'
        if status == 'deleted':
            key, body, excerpt, source_sha = 'deleted:' + fact, '', None, None
        elif status in ('active', 'proposed'):
            safe_text(body)
            current = self.db.execute("SELECT 1 FROM memory_items WHERE user_id=? AND scope_type=? AND scope_id IS ? AND fact_key=? AND status IN ('active','proposed')",
                                      (self.user, scope_type, scope, key)).fetchone()
            if current: return None, None
            if status == 'active' and trust == 'user_confirmed' and self.policy == 'keep_confirmed':
                outcome = 'facts_confirmed'
            else:
                # Waits for the owner's review; never used as context until confirmed.
                status, trust, outcome = 'proposed', ('inferred' if status == 'proposed' and trust == 'inferred' else 'imported_untrusted'), 'facts_for_review'
        elif status in ('superseded', 'expired'):
            if trust not in ('user_confirmed', 'observed', 'inferred', 'imported_untrusted'): return None, None
        else:
            return None, None
        if trust not in ('user_confirmed', 'observed', 'inferred', 'imported_untrusted'): return None, None
        session, message, event = uid(item.get('source_session_id')), uid(item.get('source_message_id')), uid(item.get('source_event_id'))
        supersedes, superseded_by = uid(item.get('supersedes_id')), uid(item.get('superseded_by_id'))
        return {'id': fact, 'user_id': self.user, 'fact_key': key, 'text': body, 'category': item.get('category'),
                'scope_type': scope_type, 'scope_id': scope, 'project_id': project, 'status': status, 'trust_state': trust,
                'sensitivity': item.get('sensitivity', 'user_private'), 'source_type': source_type,
                'source_session_id': session if session in self.sessions or (session and self.exists('sessions', session)) else None,
                'source_message_id': message if message in self.messages or (message and self.exists('messages', message)) else None,
                'source_event_id': event if event in self.events else None, 'source_excerpt': excerpt, 'source_sha256': source_sha,
                'supersedes_id': supersedes if supersedes in ids else None, 'superseded_by_id': superseded_by if superseded_by in ids else None,
                'revision': integer(item.get('revision', 1), 1), 'freshness_checked_at': stamp(item.get('freshness_checked_at')),
                'created_at': stamp(item.get('created_at')), 'updated_at': stamp(item.get('updated_at')),
                'expires_at': stamp(item.get('expires_at'), optional=True), 'deleted_at': stamp(item.get('deleted_at'), optional=True),
                'import_id': self.import_id}, outcome

    def _suppressions(self):
        for item in self.data['suppressions']:
            kind, reason = item.get('source_type'), item.get('reason')
            if kind not in ('conversation_turn', 'personal_fact') or reason not in ('corrected', 'forgotten', 'expired', 'derived'):
                self.counts['skipped_invalid'] += 1; continue
            try: values = (kind, uid(item.get('source_id'), optional=False), reason, stamp(item.get('created_at')))
            except (ValueError, TypeError): self.counts['skipped_invalid'] += 1; continue
            # Suppression only ever restricts what can be used; it is always kept.
            if self.db.execute('INSERT OR IGNORE INTO memory_suppressions VALUES (?,?,?,?)', values).rowcount:
                self.counts['suppressions'] += 1

    def _extractions(self):
        for item in self.data['extractions']:
            try:
                eid, session, message = uid(item.get('id'), optional=False), uid(item.get('session_id'), optional=False), uid(item.get('message_id'))
            except (ValueError, TypeError):
                self.counts['skipped_invalid'] += 1; continue
            if session not in self.sessions or (message and message not in self.messages) or self.exists('memory_extraction_queue', eid): continue
            done = item.get('state') == 'completed'
            # Imported learning work is quarantined: no command/grant/content is
            # carried, the worker skips it, and only an explicit owner retry
            # (a new direct command) can make it run again.
            row = self.db.execute('SELECT project_id FROM sessions WHERE id=?', (session,)).fetchone()
            folder = self.db.execute('SELECT folder_id FROM session_details WHERE session_id=?', (session,)).fetchone()
            self.db.execute('''INSERT INTO memory_extraction_queue(id,session_id,message_id,project_id,folder_id,content,role,state,attempts,error,
                created_at,updated_at,command_id,source_sha256,model,grant_id,available_at) VALUES (?,?,?,?,?,'','user',?,0,?,?,?,NULL,NULL,?,NULL,NULL)''',
                (eid, session, message, row[0], folder[0] if folder else None, 'completed' if done else 'skipped',
                 None if done else 'Imported from an export; choose Retry to learn from this message again',
                 stamp(item.get('created_at')), now(), text(item.get('model'), limit=200, optional=True)))
            if not done: self.counts['extractions_quarantined'] += 1

    def _responsibilities(self):
        """Imported responsibilities carry zero authority: active/waiting/paused ones
        land in 'draft' with local-only target and no grants or wakeups until the
        owner explicitly starts them again."""
        items = self.data.get('responsibilities')
        if not isinstance(items, list):
            return
        for item in items:
            try:
                if not isinstance(item, dict):
                    raise ValueError('Invalid responsibility item')
                rid = uid(item.get('id'), optional=False)
                sid = uid(item.get('session_id'), optional=False)
                if sid not in self.sessions or self.exists('responsibilities', rid):
                    continue
                name = text(item.get('name'), limit=120)
                objective = text(item.get('objective'), limit=4000)
                comp = text(item.get('completion_condition', ''), limit=1000, optional=True) or ''
                raw_state = item.get('state', 'draft')
                quarantined_state = raw_state if raw_state in ('completed', 'stopped', 'failed') else 'draft'
                project = uid(item.get('project_id'))
                proj_val = project if (project is not None and project in self.projects) else None
                folder_ref = uid(item.get('folder_id'))
                folder_val = folder_ref if self._folder_ok(folder_ref, proj_val) else None
                raw_tools = json.loads(item['allowed_tools_json']) if isinstance(item.get('allowed_tools_json'), str) else (item.get('allowed_tools_json') or [])
                if not isinstance(raw_tools, list) or not all(isinstance(x, str) and len(x) <= 64 for x in raw_tools):
                    raw_tools = []
                from fyp_contracts.models import AgentLimits, AgentTriggerConfig, AgentNotificationPolicy
                limits_raw = json.loads(item['limits_json']) if isinstance(item.get('limits_json'), str) else (item.get('limits_json') or {})
                trig_raw = json.loads(item['trigger_config_json']) if isinstance(item.get('trigger_config_json'), str) else (item.get('trigger_config_json') or {})
                notif_raw = json.loads(item['notification_policy_json']) if isinstance(item.get('notification_policy_json'), str) else (item.get('notification_policy_json') or {})
                limits_doc = AgentLimits.model_validate({**(limits_raw if isinstance(limits_raw, dict) else {}), 'version': 1}).model_dump(mode='json')
                trig_doc = AgentTriggerConfig.model_validate({**(trig_raw if isinstance(trig_raw, dict) else {}), 'version': 1}).model_dump(mode='json')
                notif_doc = AgentNotificationPolicy.model_validate({**(notif_raw if isinstance(notif_raw, dict) else {}), 'version': 1}).model_dump(mode='json')
                created = stamp(item.get('created_at'))
                updated = stamp(item.get('updated_at'))
                stopped = stamp(item.get('stopped_at'), optional=True)
                self.db.execute(
                    '''INSERT INTO responsibilities(
                        id,user_id,session_id,name,objective,completion_condition,project_id,folder_id,skill_id,
                        state,execution_target,external_provider_id,external_model,external_grant_id,
                        allowed_tools_json,limits_json,trigger_config_json,notification_policy_json,saved_permissions_json,
                        persistent_notes,checkpoint_json,unresolved_dependencies_json,last_observation,last_obs_sha256,
                        next_action,next_action_reason,runs_completed,tokens_used,created_at,updated_at,stopped_at,last_error
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,'local',NULL,NULL,NULL,?,?,?,?,'{}',?,'{}','[]','','',?,?,0,0,?,?,?,?)''',
                    (
                        rid, self.user, sid, name, objective, comp, proj_val, folder_val,
                        text(item.get('skill_id'), limit=64, optional=True),
                        quarantined_state,
                        canonical(raw_tools[:32]), canonical(limits_doc), canonical(trig_doc), canonical(notif_doc),
                        text(item.get('persistent_notes', ''), limit=4000, optional=True) or '',
                        'Quarantined after import' if quarantined_state == 'draft' else '',
                        'Imported responsibility requires explicit owner Start before running' if quarantined_state == 'draft' else '',
                        created, updated, stopped,
                        text(item.get('last_error'), limit=400, optional=True),
                    ),
                )
            except (ValueError, TypeError, KeyError, json.JSONDecodeError, sqlite3.IntegrityError):
                self.counts['skipped_invalid'] += 1

