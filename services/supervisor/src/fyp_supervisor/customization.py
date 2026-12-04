"""Versioned prompts, tool settings, and skills with validation, pinning, and rollback (B405).

Customizations shape assistant wording, active skills, and tightened per-tool
settings (disabling tools, lowering timeouts, or requiring owner approval on a
read-only tool). Validation fails closed: a customization or skill can never
widen permissions, disable mandatory owner approval, raise safety timeouts,
expose internal tools, or inject chat/tool protocol control markers.

Every change or rollback creates an immutable, monotonically numbered revision
with a SHA-256 over canonical JSON. Running replies, jobs, and delegated harness
runs pin the revision active when they were admitted so concurrent edits or
rollbacks affect new work without mutating work in flight (A09, A21).
"""
import hashlib
import json
import re
from fyp_contracts.models import identifier, now
from fyp_supervisor.policy import require_owner

SKILL_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{1,47}$')
FORBIDDEN_MARKERS = (
    '<|im_start|>',
    '<|im_end|>',
    '<tool_call>',
    '</tool_call>',
    '<tool_response>',
    '</tool_response>',
    '<tools>',
    '</tools>',
    '<function=',
    '</function>',
    '<parameter=',
    '</parameter>',
    '<think>',
    '</think>',
    '<script',
    '</script>',
)

BUILTIN_SKILLS = (
    {
        'id': 'structured_brief',
        'name': 'Structured brief',
        'description': 'Format answers and delegated findings with Summary, Evidence, and Next step headings.',
        'instructions': (
            'If a tool call is needed for files, time, memory, or web data, call the tool first before writing sections. '
            'Format your final answer in three Markdown sections:\n'
            '## Summary\n'
            'Direct answer.\n'
            '## Evidence\n'
            'Verified tool outputs or facts.\n'
            '## Next step\n'
            'Next step, or None.'
        ),
        'allowed_tools': ['time.now', 'memory.search', 'files.search', 'files.read', 'shell.inspect'],
        'restrict_to_allowed_tools': False,
        'enabled': False,
        'built_in': True,
        'version': 1,
    },
)
BUILTIN_BY_ID = {s['id']: s for s in BUILTIN_SKILLS}


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _check_clean_text(text, *, label, min_len=0, max_len=2000, single_line=False):
    if not isinstance(text, str):
        raise ValueError(f'{label} must be text')
    if len(text) < min_len or len(text) > max_len:
        raise ValueError(f'{label} must be {min_len}..{max_len} characters')
    for ch in text:
        code = ord(ch)
        if code == 0 or code == 0x7F or (code < 32 and ch not in ('\n', '\t')):
            raise ValueError(f'{label} contains unsupported control characters')
        if single_line and ch in ('\n', '\r'):
            raise ValueError(f'{label} must be a single line')
    lowered = text.lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise ValueError(f'{label} cannot contain model protocol marker {marker}')
    return text


class Customizations:
    def __init__(self, store, registry=None):
        self.store = store
        if registry is None:
            from fyp_supervisor.tools import Registry
            registry = Registry()
        self.registry = registry
        with self.store.transaction() as db:
            self.ensure_initialized(db)

    def ensure_initialized(self, db):
        user_id = self.store.identity['user_id']
        stamp = now()
        for seed in BUILTIN_SKILLS:
            existing = db.execute('SELECT 1 FROM skills WHERE id=?', (seed['id'],)).fetchone()
            if existing is None:
                db.execute(
                    '''INSERT INTO skills(id,user_id,name,description,instructions,allowed_tools_json,
                       restrict_to_allowed_tools,enabled,built_in,version,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        seed['id'], user_id, seed['name'], seed['description'], seed['instructions'],
                        canonical_json(seed['allowed_tools']), int(seed['restrict_to_allowed_tools']),
                        int(seed['enabled']), 1, seed['version'], stamp, stamp,
                    ),
                )
        latest = db.execute('SELECT revision_number FROM customization_revisions ORDER BY revision_number DESC LIMIT 1').fetchone()
        if latest is None:
            skills = self._read_skills_rows(db)
            body = self._canonical_body('', {}, skills)
            body_text = canonical_json(body)
            db.execute(
                '''INSERT INTO customization_revisions(revision_number,user_id,command_id,action,rolled_back_to_revision,
                   summary,effective_sha256,body_json,created_at) VALUES (1,?,NULL,'initial',NULL,?,?,?,?)''',
                (user_id, 'Default prompts, tool settings, and skills', sha256_text(body_text), body_text, stamp),
            )

    def _read_skills_rows(self, db):
        rows = db.execute('SELECT * FROM skills WHERE user_id=? ORDER BY built_in DESC, id ASC', (self.store.identity['user_id'],)).fetchall()
        return [
            {
                'id': r['id'],
                'name': r['name'],
                'description': r['description'],
                'instructions': r['instructions'],
                'allowed_tools': json.loads(r['allowed_tools_json']),
                'restrict_to_allowed_tools': bool(r['restrict_to_allowed_tools']),
                'enabled': bool(r['enabled']),
                'built_in': bool(r['built_in']),
                'version': int(r['version']),
            }
            for r in rows
        ]

    def _canonical_body(self, custom_instructions, tool_settings, skills):
        normalized_tools = {}
        for name in sorted(tool_settings):
            cfg = tool_settings[name]
            entry = {
                'enabled': bool(cfg.get('enabled', True)),
                'timeout_ms': cfg.get('timeout_ms'),
                'require_approval': cfg.get('require_approval'),
            }
            tool = self.registry.get(name)
            default_approval = bool(tool.approval) if tool else False
            default_timeout = tool.timeout_ms if tool else None
            if (
                entry['enabled'] is True
                and (entry['timeout_ms'] is None or entry['timeout_ms'] == default_timeout)
                and (entry['require_approval'] is None or entry['require_approval'] == default_approval)
            ):
                continue
            normalized_tools[name] = {
                'enabled': entry['enabled'],
                'timeout_ms': int(entry['timeout_ms']) if entry['timeout_ms'] is not None else default_timeout,
                'require_approval': bool(entry['require_approval']) if entry['require_approval'] is not None else default_approval,
            }
        ordered_skills = [
            {
                'id': s['id'],
                'name': s['name'],
                'description': s['description'],
                'instructions': s['instructions'],
                'allowed_tools': sorted(dict.fromkeys(s['allowed_tools'])),
                'restrict_to_allowed_tools': bool(s['restrict_to_allowed_tools']),
                'enabled': bool(s['enabled']),
                'built_in': bool(s['built_in']),
                'version': int(s['version']),
            }
            for s in sorted(skills, key=lambda item: item['id'])
        ]
        return {
            'custom_instructions': custom_instructions,
            'tool_settings': normalized_tools,
            'skills': ordered_skills,
        }

    def validate_candidate(self, *, custom_instructions, tool_settings, skills):
        clean_instructions = _check_clean_text(custom_instructions, label='Custom instructions', min_len=0, max_len=2000).strip()
        if not isinstance(tool_settings, dict):
            raise ValueError('Tool settings must be a mapping')
        if len(tool_settings) > 64:
            raise ValueError('Too many tool settings overrides')
        validated_tools = {}
        for name, raw in tool_settings.items():
            if not isinstance(name, str) or not isinstance(raw, dict):
                raise ValueError('Invalid tool setting entry')
            allowed_keys = {'enabled', 'timeout_ms', 'require_approval'}
            extra_keys = set(raw) - allowed_keys
            if extra_keys:
                raise ValueError(f'Unsupported tool setting keys for {name}: {", ".join(sorted(extra_keys))}')
            tool = self.registry.get(name)
            if tool is None or not tool.model_visible:
                raise ValueError(f'Tool {name!r} is not an assistant-configurable tool')
            enabled = raw.get('enabled', True)
            if not isinstance(enabled, bool):
                raise ValueError(f'enabled for {name} must be true or false')
            timeout_ms = raw.get('timeout_ms')
            if timeout_ms is not None:
                if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
                    raise ValueError(f'timeout_ms for {name} must be an integer')
                if timeout_ms < 500 or timeout_ms > tool.timeout_ms:
                    raise ValueError(f'timeout_ms for {name} must stay between 500 and its {tool.timeout_ms} ms safety ceiling')
            require_approval = raw.get('require_approval')
            if require_approval is not None:
                if not isinstance(require_approval, bool):
                    raise ValueError(f'require_approval for {name} must be true or false')
                if tool.approval and require_approval is False:
                    raise ValueError(f'Cannot disable required owner approval for {name}')
            validated_tools[name] = {
                'enabled': enabled,
                'timeout_ms': timeout_ms,
                'require_approval': require_approval,
            }

        if not isinstance(skills, list) or len(skills) > 32:
            raise ValueError('Skills must be a list of at most 32 entries')
        seen_ids = set()
        validated_skills = []
        for item in skills:
            if not isinstance(item, dict):
                raise ValueError('Each skill must be an object')
            allowed_skill_keys = {
                'id', 'name', 'description', 'instructions', 'allowed_tools',
                'restrict_to_allowed_tools', 'enabled', 'built_in', 'version',
            }
            extra = set(item) - allowed_skill_keys
            if extra:
                raise ValueError(f'Unsupported skill fields: {", ".join(sorted(extra))}')
            sid = item.get('id', '')
            if not isinstance(sid, str) or not SKILL_ID_RE.fullmatch(sid):
                raise ValueError(f'Skill id {sid!r} must match [a-z0-9][a-z0-9_-]{{1,47}}')
            if sid in seen_ids:
                raise ValueError(f'Duplicate skill id: {sid}')
            seen_ids.add(sid)
            sname = _check_clean_text(item.get('name', ''), label=f'Skill {sid} name', min_len=1, max_len=80, single_line=True).strip()
            if not sname:
                raise ValueError(f'Skill {sid} name cannot be blank')
            sdesc = _check_clean_text(item.get('description', ''), label=f'Skill {sid} description', min_len=1, max_len=240, single_line=True).strip()
            sinstr = _check_clean_text(item.get('instructions', ''), label=f'Skill {sid} instructions', min_len=1, max_len=2000).strip()
            if not sinstr:
                raise ValueError(f'Skill {sid} instructions cannot be blank')
            allowed_tools = item.get('allowed_tools', [])
            if not isinstance(allowed_tools, list) or len(allowed_tools) > 32:
                raise ValueError(f'Skill {sid} allowed_tools must be a list')
            clean_allowed = []
            for tname in allowed_tools:
                if not isinstance(tname, str):
                    raise ValueError(f'Skill {sid} allowed_tools entries must be tool names')
                tool = self.registry.get(tname)
                if tool is None or not tool.model_visible:
                    raise ValueError(f'Skill {sid} cannot request unavailable or internal tool {tname!r}')
                if tool.side_effect != 'observe' or tool.approval or tool.network:
                    raise ValueError(f'Skill {sid} cannot pre-authorize write or external tool {tname!r}; only local read-only tools may be listed')
                clean_allowed.append(tname)
            restrict = item.get('restrict_to_allowed_tools', False)
            enabled = item.get('enabled', False)
            raw_built_in = item.get('built_in', False)
            raw_version = item.get('version', 1)
            if not isinstance(restrict, bool) or not isinstance(enabled, bool) or not isinstance(raw_built_in, bool):
                raise ValueError(f'Skill {sid} flags must be booleans')
            if isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version < 1:
                raise ValueError(f'Skill {sid} version must be a positive integer')
            dedup_allowed = sorted(dict.fromkeys(clean_allowed))
            if sid in BUILTIN_BY_ID:
                seed = BUILTIN_BY_ID[sid]
                if not raw_built_in:
                    raise ValueError(f'Built-in skill {sid!r} must retain built_in=true')
                if (
                    sname != seed['name']
                    or sdesc != seed['description']
                    or sinstr != seed['instructions']
                    or dedup_allowed != sorted(seed['allowed_tools'])
                    or restrict != seed['restrict_to_allowed_tools']
                    or raw_version != seed['version']
                ):
                    raise ValueError(f'Built-in skill {sid!r} definition cannot be modified; only enabled may be changed')
            elif raw_built_in:
                raise ValueError(f'Custom skill {sid!r} cannot be marked built_in')
            validated_skills.append({
                'id': sid,
                'name': sname,
                'description': sdesc,
                'instructions': sinstr,
                'allowed_tools': dedup_allowed,
                'restrict_to_allowed_tools': restrict,
                'enabled': enabled,
                'built_in': raw_built_in,
                'version': raw_version,
            })
        missing_builtins = sorted(set(BUILTIN_BY_ID) - seen_ids)
        if missing_builtins:
            raise ValueError(f'Missing required built-in skills: {", ".join(missing_builtins)}')
        return self._canonical_body(clean_instructions, validated_tools, validated_skills)

    def _audit_session(self, db):
        key = 'customization.audit_session_id'
        row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        if row and db.execute('SELECT 1 FROM sessions WHERE id=?', (row[0],)).fetchone():
            return row[0]
        sid = identifier()
        stamp = now()
        user_id = self.store.identity['user_id']
        db.execute('INSERT INTO sessions(id,user_id,project_id,created_at) VALUES (?,?,NULL,?)', (sid, user_id, stamp))
        db.execute(
            '''INSERT INTO session_details(session_id,title,outcome,summary,participants_json,execution_locations_json,
               temporary,extract_facts,folder_id,started_at,updated_at,ended_at)
               VALUES (?,'Assistant customization history','succeeded','Owner prompt, tool setting, and skill revisions',
               '["user"]','["local_supervisor"]',0,0,NULL,?,?,NULL)''',
            (sid, stamp, stamp),
        )
        db.execute('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, sid))
        return sid

    def _revision_view(self, row):
        body = json.loads(row['body_json'])
        active_skills = [
            {'id': s['id'], 'name': s['name'], 'version': s['version'], 'restrict_to_allowed_tools': s['restrict_to_allowed_tools'], 'allowed_tools': s['allowed_tools']}
            for s in body.get('skills', [])
            if s.get('enabled')
        ]
        return {
            'version': 1,
            'revision_number': int(row['revision_number']),
            'action': row['action'],
            'rolled_back_to_revision': int(row['rolled_back_to_revision']) if row['rolled_back_to_revision'] is not None else None,
            'summary': row['summary'],
            'effective_sha256': row['effective_sha256'],
            'created_at': row['created_at'],
            'custom_instructions': body.get('custom_instructions', ''),
            'tool_settings': body.get('tool_settings', {}),
            'skills': body.get('skills', []),
            'active_skills': active_skills,
        }

    def snapshot_from_row(self, row, *, explicit_skill_id=None):
        view = self._revision_view(row)
        skills_by_id = {s['id']: s for s in view['skills']}
        selected_skills = [s for s in view['skills'] if s['enabled']]
        if explicit_skill_id:
            chosen = skills_by_id.get(explicit_skill_id)
            if chosen is None:
                raise ValueError(f'Unknown skill: {explicit_skill_id}')
            if all(s['id'] != chosen['id'] for s in selected_skills):
                selected_skills.append(chosen)
        parts = []
        if view['custom_instructions']:
            parts.append('Owner custom instructions:\n' + view['custom_instructions'])
        for skill in selected_skills:
            parts.append(f"Active skill ({skill['name']} v{skill['version']}):\n{skill['instructions']}")
        restricted_sets = [set(s['allowed_tools']) for s in selected_skills if s.get('restrict_to_allowed_tools')]
        allowed_filter = set.intersection(*restricted_sets) if restricted_sets else None
        return {
            'revision_number': view['revision_number'],
            'action': view['action'],
            'rolled_back_to_revision': view['rolled_back_to_revision'],
            'effective_sha256': view['effective_sha256'],
            'custom_instructions': view['custom_instructions'],
            'tool_settings': view['tool_settings'],
            'active_skills': [
                {
                    'id': s['id'],
                    'name': s['name'],
                    'version': s['version'],
                    'restrict_to_allowed_tools': s['restrict_to_allowed_tools'],
                    'allowed_tools': s['allowed_tools'],
                }
                for s in selected_skills
            ],
            'prompt_suffix': ('\n\n' + '\n\n'.join(parts)) if parts else '',
            'allowed_tool_filter': sorted(allowed_filter) if allowed_filter is not None else None,
        }

    def latest_row(self, db):
        self.ensure_initialized(db)
        return db.execute('SELECT * FROM customization_revisions ORDER BY revision_number DESC LIMIT 1').fetchone()

    def pin_current(self, db, target_type, target_id):
        row = self.latest_row(db)
        db.execute(
            '''INSERT INTO pinned_customizations(target_type,target_id,revision_number,effective_sha256,pinned_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(target_type,target_id) DO NOTHING''',
            (target_type, target_id, row['revision_number'], row['effective_sha256'], now()),
        )
        pinned = db.execute(
            '''SELECT r.* FROM pinned_customizations p
               JOIN customization_revisions r ON r.revision_number=p.revision_number
               WHERE p.target_type=? AND p.target_id=?''',
            (target_type, target_id),
        ).fetchone()
        return self.snapshot_from_row(pinned)

    def snapshot_for(self, db, target_type=None, target_id=None, *, explicit_skill_id=None):
        if target_type and target_id:
            row = db.execute(
                '''SELECT r.* FROM pinned_customizations p
                   JOIN customization_revisions r ON r.revision_number=p.revision_number
                   WHERE p.target_type=? AND p.target_id=?''',
                (target_type, target_id),
            ).fetchone()
            if row is not None:
                return self.snapshot_from_row(row, explicit_skill_id=explicit_skill_id)
        return self.snapshot_from_row(self.latest_row(db), explicit_skill_id=explicit_skill_id)

    def trace_summary(self, snapshot):
        return {
            'revision_number': snapshot['revision_number'],
            'action': snapshot['action'],
            'rolled_back_to_revision': snapshot['rolled_back_to_revision'],
            'effective_sha256': snapshot['effective_sha256'],
            'active_skills': [
                {'id': s['id'], 'version': s['version'], 'restrict_to_allowed_tools': s['restrict_to_allowed_tools']}
                for s in snapshot['active_skills']
            ],
            'tool_settings': snapshot['tool_settings'],
        }

    def state(self, caller, *, history_limit=25):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            db = self.store.db
            current = self.latest_row(db)
            revisions = db.execute(
                'SELECT * FROM customization_revisions ORDER BY revision_number DESC LIMIT ?',
                (history_limit,),
            ).fetchall()
            configurable_tools = [
                {
                    'name': t.name,
                    'title': t.title,
                    'side_effect': t.side_effect,
                    'default_timeout_ms': t.timeout_ms,
                    'mandatory_approval': bool(t.approval),
                }
                for t in self.registry.latest()
                if t.model_visible
            ]
        current_view = self._revision_view(current)
        return {
            'version': 1,
            'current': current_view,
            'revisions': [
                {
                    'version': 1,
                    'revision_number': int(r['revision_number']),
                    'action': r['action'],
                    'rolled_back_to_revision': int(r['rolled_back_to_revision']) if r['rolled_back_to_revision'] is not None else None,
                    'summary': r['summary'],
                    'effective_sha256': r['effective_sha256'],
                    'created_at': r['created_at'],
                }
                for r in revisions
            ],
            'configurable_tools': configurable_tools,
        }

    def revision(self, caller, revision_number):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            row = self.store.db.execute(
                'SELECT * FROM customization_revisions WHERE revision_number=?',
                (int(revision_number),),
            ).fetchone()
        if row is None:
            raise KeyError('Customization revision not found')
        return self._revision_view(row)

    def _apply_skills_table(self, db, skills_list, stamp):
        user_id = self.store.identity['user_id']
        existing = {
            r['id']: dict(r)
            for r in db.execute('SELECT * FROM skills WHERE user_id=?', (user_id,)).fetchall()
        }
        incoming_ids = {s['id'] for s in skills_list}
        for sid, old in existing.items():
            if sid not in incoming_ids:
                if old['built_in']:
                    raise ValueError(f'Built-in skill {sid!r} cannot be deleted; disable it instead')
                db.execute('DELETE FROM skills WHERE id=? AND user_id=?', (sid, user_id))
        for s in skills_list:
            old = existing.get(s['id'])
            if old is None:
                db.execute(
                    '''INSERT INTO skills(id,user_id,name,description,instructions,allowed_tools_json,
                       restrict_to_allowed_tools,enabled,built_in,version,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        s['id'], user_id, s['name'], s['description'], s['instructions'],
                        canonical_json(s['allowed_tools']), int(s['restrict_to_allowed_tools']),
                        int(s['enabled']), int(s['built_in']), int(s['version']), stamp, stamp,
                    ),
                )
            else:
                db.execute(
                    '''UPDATE skills SET name=?,description=?,instructions=?,allowed_tools_json=?,
                       restrict_to_allowed_tools=?,enabled=?,version=?,updated_at=?
                       WHERE id=? AND user_id=?''',
                    (
                        s['name'], s['description'], s['instructions'], canonical_json(s['allowed_tools']),
                        int(s['restrict_to_allowed_tools']), int(s['enabled']), int(s['version']), stamp,
                        s['id'], user_id,
                    ),
                )

    def update(self, caller, request):
        require_owner(caller, self.store.identity['user_id'])
        payload = request.model_dump(mode='json', exclude={'idempotency_key'})
        req_sha = sha256_text(canonical_json({'op': 'customization.update', 'payload': payload}))
        with self.store.transaction() as db:
            old_cmd = db.execute(
                'SELECT * FROM commands WHERE user_id=? AND idempotency_key=?',
                (caller.user_id, request.idempotency_key),
            ).fetchone()
            if old_cmd is not None:
                if old_cmd['request_sha256'] != req_sha:
                    raise ValueError('Idempotency key reused with different input')
                rev = db.execute('SELECT * FROM customization_revisions WHERE command_id=?', (old_cmd['id'],)).fetchone()
                if rev is None:
                    raise ValueError('Idempotency key belongs to another operation')
                return self.state(caller)

            current_row = self.latest_row(db)
            current = self._revision_view(current_row)
            custom_instructions = current['custom_instructions'] if request.custom_instructions is None else request.custom_instructions
            tool_settings = dict(current['tool_settings']) if request.tool_settings is None else {
                k: v.model_dump(mode='json') if hasattr(v, 'model_dump') else dict(v)
                for k, v in request.tool_settings.items()
            }
            existing_skills = {s['id']: dict(s) for s in current['skills']}
            if request.skills is None:
                merged_skills = list(existing_skills.values())
            else:
                hist_versions = {}
                for rrow in db.execute('SELECT body_json FROM customization_revisions').fetchall():
                    try:
                        rbody = json.loads(rrow['body_json']) or {}
                    except ValueError:
                        continue
                    for hs in rbody.get('skills') or []:
                        if isinstance(hs, dict) and hs.get('id'):
                            hv = int(hs.get('version') or 1)
                            if hv > hist_versions.get(hs['id'], 0):
                                hist_versions[hs['id']] = hv
                merged_skills = []
                seen = set()
                for item in request.skills:
                    if not isinstance(item, dict) and not hasattr(item, 'model_dump'):
                        raise ValueError('Each skill must be an object')
                    raw = item.model_dump(mode='json') if hasattr(item, 'model_dump') else dict(item)
                    sid = raw.get('id')
                    if not isinstance(sid, str) or not sid:
                        raise ValueError('Each skill must specify an id')
                    seen.add(sid)
                    prior = existing_skills.get(sid)
                    is_builtin = sid in BUILTIN_BY_ID
                    if 'built_in' in raw:
                        if not isinstance(raw['built_in'], bool) or raw['built_in'] != is_builtin:
                            raise ValueError(f'Skill {sid!r} cannot change its built_in status')
                    if is_builtin:
                        seed = BUILTIN_BY_ID[sid]
                        raw_allowed = raw.get('allowed_tools', seed['allowed_tools'])
                        if not isinstance(raw_allowed, list):
                            raise ValueError(f'Skill {sid} allowed_tools must be a list')
                        if (
                            raw.get('name', seed['name']) != seed['name']
                            or raw.get('description', seed['description']) != seed['description']
                            or raw.get('instructions', seed['instructions']) != seed['instructions']
                            or sorted(dict.fromkeys(raw_allowed)) != sorted(seed['allowed_tools'])
                            or raw.get('restrict_to_allowed_tools', seed['restrict_to_allowed_tools']) != seed['restrict_to_allowed_tools']
                            or raw.get('version', seed['version']) != seed['version']
                        ):
                            raise ValueError(f'Built-in skill {sid!r} definition cannot be modified; only enabled may be changed')
                        merged_skills.append({
                            **seed,
                            'allowed_tools': list(seed['allowed_tools']),
                            'enabled': raw.get('enabled', prior['enabled'] if prior else seed['enabled']),
                        })
                        continue
                    max_seen = hist_versions.get(sid, 0)
                    if prior:
                        raw_allowed = raw.get('allowed_tools', prior['allowed_tools'])
                        changed_content = (
                            raw.get('name', prior['name']) != prior['name']
                            or raw.get('description', prior['description']) != prior['description']
                            or raw.get('instructions', prior['instructions']) != prior['instructions']
                            or (isinstance(raw_allowed, list) and all(isinstance(x, str) for x in raw_allowed) and sorted(dict.fromkeys(raw_allowed)) != prior['allowed_tools'])
                            or bool(raw.get('restrict_to_allowed_tools', prior['restrict_to_allowed_tools'])) != prior['restrict_to_allowed_tools']
                        )
                        next_version = (max(int(prior['version']), max_seen) + 1) if changed_content else int(prior['version'])
                    else:
                        next_version = max_seen + 1 if max_seen > 0 else 1
                    merged_skills.append({
                        'id': sid,
                        'name': raw.get('name', prior['name'] if prior else ''),
                        'description': raw.get('description', prior['description'] if prior else ''),
                        'instructions': raw.get('instructions', prior['instructions'] if prior else ''),
                        'allowed_tools': raw.get('allowed_tools', prior['allowed_tools'] if prior else []),
                        'restrict_to_allowed_tools': raw.get('restrict_to_allowed_tools', prior['restrict_to_allowed_tools'] if prior else False),
                        'enabled': raw.get('enabled', prior['enabled'] if prior else False),
                        'built_in': False,
                        'version': next_version,
                    })
                for sid, prior in existing_skills.items():
                    if sid not in seen and prior['built_in']:
                        merged_skills.append(prior)

            summary = _check_clean_text(request.summary or 'Updated assistant customization', label='Summary', min_len=1, max_len=240, single_line=True).strip()
            body = self.validate_candidate(custom_instructions=custom_instructions, tool_settings=tool_settings, skills=merged_skills)
            body_text = canonical_json(body)
            eff_sha = sha256_text(body_text)
            stamp = now()
            cmd_id = identifier()
            db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (cmd_id, caller.user_id, request.idempotency_key, req_sha, 'direct_ui', stamp))
            self._apply_skills_table(db, body['skills'], stamp)
            next_rev = int(current_row['revision_number']) + 1
            db.execute(
                '''INSERT INTO customization_revisions(revision_number,user_id,command_id,action,rolled_back_to_revision,
                   summary,effective_sha256,body_json,created_at) VALUES (?,?,?,'update',NULL,?,?,?,?)''',
                (next_rev, caller.user_id, cmd_id, summary, eff_sha, body_text, stamp),
            )
            audit_sid = self._audit_session(db)
            self.store.event(
                db,
                session_id=audit_sid,
                job_id=None,
                kind='customization.updated',
                data={
                    'revision_number': next_rev,
                    'previous_revision': int(current_row['revision_number']),
                    'effective_sha256': eff_sha,
                    'summary': summary,
                    'active_skills': [s['id'] for s in body['skills'] if s['enabled']],
                },
            )
        return self.state(caller)

    def rollback(self, caller, request):
        require_owner(caller, self.store.identity['user_id'])
        target_num = int(request.target_revision)
        req_sha = sha256_text(canonical_json({'op': 'customization.rollback', 'target_revision': target_num}))
        with self.store.transaction() as db:
            old_cmd = db.execute(
                'SELECT * FROM commands WHERE user_id=? AND idempotency_key=?',
                (caller.user_id, request.idempotency_key),
            ).fetchone()
            if old_cmd is not None:
                if old_cmd['request_sha256'] != req_sha:
                    raise ValueError('Idempotency key reused with different input')
                rev = db.execute('SELECT * FROM customization_revisions WHERE command_id=?', (old_cmd['id'],)).fetchone()
                if rev is None:
                    raise ValueError('Idempotency key belongs to another operation')
                return self.state(caller)

            current_row = self.latest_row(db)
            target_row = db.execute('SELECT * FROM customization_revisions WHERE revision_number=?', (target_num,)).fetchone()
            if target_row is None:
                raise KeyError(f'Customization revision {target_num} not found')
            if target_num == int(current_row['revision_number']):
                raise ValueError('Already at that customization revision')

            target_body = json.loads(target_row['body_json'])
            validated = self.validate_candidate(
                custom_instructions=target_body.get('custom_instructions', ''),
                tool_settings=target_body.get('tool_settings', {}),
                skills=target_body.get('skills', []),
            )
            body_text = canonical_json(validated)
            eff_sha = sha256_text(body_text)
            stamp = now()
            cmd_id = identifier()
            summary = f'Rolled back to revision {target_num}'
            db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (cmd_id, caller.user_id, request.idempotency_key, req_sha, 'direct_ui', stamp))
            self._apply_skills_table(db, validated['skills'], stamp)
            next_rev = int(current_row['revision_number']) + 1
            db.execute(
                '''INSERT INTO customization_revisions(revision_number,user_id,command_id,action,rolled_back_to_revision,
                   summary,effective_sha256,body_json,created_at) VALUES (?,?,?,'rollback',?,?,?,?,?)''',
                (next_rev, caller.user_id, cmd_id, target_num, summary, eff_sha, body_text, stamp),
            )
            audit_sid = self._audit_session(db)
            self.store.event(
                db,
                session_id=audit_sid,
                job_id=None,
                kind='customization.rolled_back',
                data={
                    'revision_number': next_rev,
                    'previous_revision': int(current_row['revision_number']),
                    'rolled_back_to_revision': target_num,
                    'effective_sha256': eff_sha,
                    'summary': summary,
                },
            )
        return self.state(caller)
