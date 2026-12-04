"""Traces (B403): tie each visible output and actual action to its session, job
and configuration version.

A configuration is stored once per distinct content (SHA-256 of canonical
JSON) and referenced by every reply and tool call it produced. It contains no
conversation content: the model file digest, engine revision and measured
placement, context budget, the exact system prompt (template plus assistant
name), offered tool versions with schema hashes, the policy version and the
settings that shape behaviour. Traces are read-only views over canonical
records; they never execute or authorize anything.
"""
import hashlib
import json
from urllib.parse import urlparse
from fyp_contracts.models import now
from fyp_supervisor.policy import require_owner

POLICY_VERSION = 1
ERROR_KINDS = ('permission', 'engine_not_ready', 'engine_stopped', 'engine_error', 'out_of_memory', 'timeout', 'context_budget',
               'empty_answer', 'tool_request_unreadable', 'interrupted', 'missing_capability')


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def record_configuration(db, kind, body):
    text = canonical(body)
    sha = hashlib.sha256(text.encode()).hexdigest()
    db.execute('INSERT OR IGNORE INTO configurations(sha256,kind,body_json,created_at) VALUES (?,?,?,?)', (sha, kind, text, now()))
    return sha


def schema_sha(schema):
    return hashlib.sha256(canonical(schema).encode()).hexdigest()


def reply_configuration(store, runtime, target, system, tools, manifest, *, customization=None, routing=None, think=None):
    if hasattr(runtime, 'configuration'):
        try:
            runtime_part = runtime.configuration(think=think)
        except TypeError:
            runtime_part = runtime.configuration()
    else:
        runtime_part = {'engine': target.get('backend'), 'location': 'local_runtime', 'model': {'name': target.get('model')}}
    if runtime_part.get('model', {}).get('name') != target.get('model'):
        runtime_part = {**runtime_part, 'model': {'name': target.get('model'), 'sha256': None, 'bytes': None}}
    offered = [{'name': t['function']['name'], 'schema_sha256': schema_sha(t['function'].get('parameters', {}))} for t in (tools or [])]
    body = {
        'kind': 'reply',
        'runtime': runtime_part,
        'system_prompt': system,
        'system_prompt_sha256': hashlib.sha256(system.encode()).hexdigest(),
        'context': {
            'total_budget_tokens': manifest['total_budget_tokens'],
            'reserved_output_tokens': manifest['reserved_output_tokens'],
            'accounting_method': manifest['accounting_method'],
            'retrieval': 'scoped_fts5',
            'embeddings': False,
        },
        'tools_offered': offered,
        'policy_version': POLICY_VERSION,
        'settings': {
            name: store.setting(name)
            for name in ('assistant_tools', 'personal_fact_extraction', 'source_access', 'context_tokens', 'tool_routing', 'reasoning_mode')
        },
    }
    if customization is not None:
        body['customization'] = customization
    if routing is not None:
        body['routing'] = routing
    return body


def external_reply_configuration(store, provider_view: dict, model: str, system: str, tools, manifest: dict, *, customization=None):
    offered = [
        {"name": (t.get("function", {}).get("name") or t.get("name")), "schema_sha256": schema_sha((t.get("function") or t).get("parameters", {}))}
        for t in (tools or [])
    ]
    body = {
        "kind": "reply",
        "runtime": {
            "engine": "external_provider",
            "location": "external_provider",
            "provider_id": provider_view["provider_id"],
            "provider_kind": provider_view["provider_kind"],
            "display_name": provider_view["display_name"],
            "endpoint_host": provider_view["endpoint_host"],
            "residency_region": provider_view["residency_region"],
            "store_remote": bool(provider_view["store_remote"]),
            "billing_tier": provider_view["billing_tier"],
            "model": {"name": model, "sha256": None, "bytes": None},
        },
        "system_prompt": system,
        "system_prompt_sha256": hashlib.sha256(system.encode()).hexdigest(),
        "context": {
            "total_budget_tokens": manifest["total_budget_tokens"],
            "reserved_output_tokens": manifest["reserved_output_tokens"],
            "accounting_method": manifest["accounting_method"],
            "retrieval": "scoped_fts5",
            "embeddings": False,
            "destination": "external_provider",
            "outbound_manifest_sha256": manifest.get("outbound_manifest_sha256"),
        },
        "tools_offered": offered,
        "policy_version": POLICY_VERSION,
        "settings": {
            name: store.setting(name)
            for name in ("assistant_tools", "personal_fact_extraction", "source_access", "context_tokens", "tool_routing", "reasoning_mode")
        },
    }
    if customization is not None:
        body["customization"] = customization
    return body


def tool_configuration(tool, sandbox, extra=None):
    return {**(extra or {}), 'kind': 'tool', 'tool': tool.name, 'tool_version': tool.version, 'schema_sha256': schema_sha(tool.input_schema),
            'side_effect': tool.side_effect, 'filesystem': tool.filesystem, 'network': list(tool.network), 'timeout_ms': tool.timeout_ms,
            'cancellation': tool.cancellation, 'result_retention': tool.result_retention, 'location': 'local_supervisor',
            'sandbox': sandbox, 'approval_required_for_assistant': tool.approval, 'policy_version': POLICY_VERSION}


def classify(error):
    """A stable kind for a reply's error, from the product's own messages."""
    text = (error or '').lower()
    if not text: return None
    if 'out of memory' in text: return 'out_of_memory'
    if (
        'supports text only' in text
        or 'vision-capable model' in text
        or 'audio-capable model' in text
        or 'video-capable model' in text
        or 'requires vision' in text
        or 'requires audio' in text
        or 'requires video' in text
        or 'requires multimodal' in text
    ):
        return 'missing_capability'
    if (
        'not permitted' in text
        or 'grant' in text
        or 'revoked' in text
        or 'expired' in text
        or 'strict local' in text
        or 'secret or credential' in text
        or 'credential or secret' in text
        or 'local-only' in text
        or 'local_only' in text
        or 'outbound context changed' in text
        or 'preview manifest' in text
        or 'allowlist' in text
        or 'quota' in text
    ):
        return 'permission'
    if 'not ready' in text or 'selected model changed' in text or 'stopped before it could answer' in text: return 'engine_not_ready'
    if 'did not respond in time' in text or 'timed out' in text: return 'timeout'
    if 'context budget' in text or 'input budget' in text or 'context' in text and 'exceed' in text or 'prompt count changed' in text: return 'context_budget'
    if 'empty answer' in text: return 'empty_answer'
    if 'tool request' in text and 'could not be read' in text: return 'tool_request_unreadable'
    if 'interrupted' in text: return 'interrupted'
    if 'stopped while answering' in text or 'stopped before finishing' in text or 'native worker stopped' in text: return 'engine_stopped'
    return 'engine_error'


def grant_view(row, at):
    state = 'revoked' if row['revoked_at'] else ('expired' if row['expires_at'] <= at else 'active')
    return {'version': 1, 'grant_id': row['id'], 'capability': row['capability'], 'location': row['location'], 'created_at': row['created_at'],
            'expires_at': row['expires_at'], 'revoked_at': row['revoked_at'], 'state': state, 'policy_version': row['policy_version']}


def event_view(row):
    return {'version': 1, 'seq': row['seq'], 'event_id': row['id'], 'kind': row['kind'], 'created_at': row['created_at'],
            'data': json.loads(row['data'])}


class Traces:
    def __init__(self, store, conversations):
        self.store, self.chats = store, conversations

    def configuration(self, caller, sha):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            row = self.store.db.execute('SELECT * FROM configurations WHERE sha256=?', (sha,)).fetchone()
        if row is None: raise KeyError('Configuration not found')
        return self._configuration(row)

    def _configuration(self, row):
        return {'version': 1, 'sha256': row['sha256'], 'kind': row['kind'], 'created_at': row['created_at'], 'body': json.loads(row['body_json'])}

    def _config_by_sha(self, db, sha):
        if not sha: return None
        row = db.execute('SELECT * FROM configurations WHERE sha256=?', (sha,)).fetchone()
        return self._configuration(row) if row else None

    def message(self, caller, message_id):
        """How one reply was made: request, permission, context, configuration, tools, timing, outcome."""
        require_owner(caller, self.store.identity['user_id'])
        at = now()
        with self.store.lock:
            db = self.store.db
            reply = db.execute('''SELECT m.*,c.session_id,c.title FROM messages m JOIN conversations c ON c.id=m.conversation_id
                                  WHERE m.id=? AND c.user_id=? AND m.role='assistant' ''', (message_id, caller.user_id)).fetchone()
            if reply is None: raise KeyError('Reply not found')
            request = db.execute("SELECT id,content,created_at FROM messages WHERE command_id=? AND role='user'", (reply['command_id'],)).fetchone() if reply['command_id'] else None
            trace = db.execute('SELECT * FROM message_traces WHERE message_id=?', (message_id,)).fetchone()
            scope = db.execute('SELECT s.project_id,d.folder_id FROM sessions s JOIN session_details d ON d.session_id=s.id WHERE s.id=?', (reply['session_id'],)).fetchone()
            ext_rows = db.execute('SELECT * FROM external_calls WHERE message_id=? ORDER BY created_at,rowid', (message_id,)).fetchall()
            grant_rows = db.execute(
                '''SELECT * FROM grants WHERE job_id=? OR id=?
                   OR id IN (SELECT grant_id FROM external_calls WHERE message_id=? AND grant_id IS NOT NULL)
                   ORDER BY created_at''',
                (message_id, reply['grant_id'], message_id),
            ).fetchall()
            grants = [grant_view(r, at) for r in grant_rows]
            calls = db.execute('SELECT * FROM tool_calls WHERE message_id=? ORDER BY created_at,rowid', (message_id,)).fetchall()
            call_ids = {c['id'] for c in calls}
            events = [event_view(e) for e in db.execute('SELECT * FROM events WHERE session_id=? ORDER BY seq LIMIT 5000', (reply['session_id'],))]
            configuration = self._config_by_sha(db, trace['configuration_sha256'] if trace else None)
            tool_configs = {c['configuration_sha256']: self._config_by_sha(db, c['configuration_sha256']) for c in calls if c['configuration_sha256']}
        external_calls = [self.chats.providers.view_call(r) for r in ext_rows]
        events = [e for e in events if e['data'].get('message_id') == message_id or e['data'].get('call_id') in call_ids]
        def when(*kinds):
            return next((e for e in events if e['kind'] in kinds and e['data'].get('message_id') == message_id), None)
        started, finished = when('message.started'), when('message.completed', 'message.failed', 'message.cancelled')
        stats = finished['data'] if finished else {}
        try:
            manifest = self.chats.context.for_message(caller, message_id)
        except KeyError:
            manifest = None
        cfg_loc = ((configuration or {}).get('body') or {}).get('runtime', {}).get('location')
        location = (
            'external_provider'
            if (cfg_loc == 'external_provider' or external_calls or (manifest and manifest.get('destination') == 'external_provider'))
            else 'local_runtime'
        )
        reasoning_text = trace['reasoning_text'] if (trace is not None and 'reasoning_text' in trace.keys()) else None
        return {'version': 1, 'message_id': reply['id'], 'conversation_id': reply['conversation_id'], 'conversation_title': reply['title'],
                'session_id': reply['session_id'], 'project_id': scope['project_id'] if scope else None, 'folder_id': scope['folder_id'] if scope else None,
                'status': reply['status'], 'model': reply['model'], 'request_message_id': request['id'] if request else None,
                'request_excerpt': request['content'][:280] if request else None, 'output_characters': len(reply['content']),
                'reasoning_text': reasoning_text,
                'error': {'version': 1, 'kind': (trace['error_kind'] if trace and trace['error_kind'] else classify(reply['error'])), 'message': reply['error']} if reply['error'] else None,
                'timings': {'version': 1, 'queued_at': reply['created_at'], 'started_at': started['created_at'] if started else None,
                            'finished_at': finished['created_at'] if finished else None, 'seconds': stats.get('seconds'),
                            'prompt_tokens': stats.get('prompt_tokens'), 'output_tokens': stats.get('eval_count')},
                'location': location, 'configuration': configuration, 'grants': grants, 'context': manifest,
                'tool_calls': [{**self.chats.tools.view(c), 'configuration': tool_configs.get(c['configuration_sha256'])} for c in calls],
                'external_calls': external_calls,
                'events': events}

    def harness(self, caller, run_id):
        """Full trace for one delegated ACP harness run."""
        require_owner(caller, self.store.identity['user_id'])
        at = now()
        with self.store.lock:
            db = self.store.db
            row = db.execute('SELECT * FROM harness_runs WHERE id=? AND user_id=?', (run_id, caller.user_id)).fetchone()
            if row is None:
                raise KeyError('Delegated harness run not found')
            run_view = self.chats.harness.view(row)
            grants = [grant_view(r, at) for r in db.execute('SELECT * FROM grants WHERE job_id=? ORDER BY created_at', (run_id,))]
            all_events = [event_view(e) for e in db.execute('SELECT * FROM events WHERE session_id=? ORDER BY seq LIMIT 5000', (row['session_id'],))]
            event_call_ids = {e['data'].get('call_id') for e in all_events if e['data'].get('run_id') == run_id and e['data'].get('call_id')}
            calls = [
                c for c in db.execute('SELECT * FROM tool_calls WHERE session_id=? AND message_id IS NULL ORDER BY created_at,rowid', (row['session_id'],)).fetchall()
                if c['idempotency_key'].startswith(f'{run_id}:') or c['id'] in event_call_ids
            ]
            call_ids = {c['id'] for c in calls}
            configuration = self._config_by_sha(db, row['configuration_sha256'])
            tool_configs = {c['configuration_sha256']: self._config_by_sha(db, c['configuration_sha256']) for c in calls if c['configuration_sha256']}
            manifest = self.chats.context.for_session_request(db, row['session_id'], run_id)
        events = [e for e in all_events if e['data'].get('run_id') == run_id or e['data'].get('call_id') in call_ids]
        return {
            'version': 1,
            'run': run_view,
            'location': 'local_runtime',
            'configuration': configuration,
            'grants': grants,
            'context': manifest,
            'tool_calls': [{**self.chats.tools.view(c), 'configuration': tool_configs.get(c['configuration_sha256'])} for c in calls],
            'events': events,
        }

    def session(self, caller, session_id):
        """Everything recorded for one session, in time order, with the configurations used."""
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            db = self.store.db
            session = db.execute('SELECT * FROM sessions WHERE id=? AND user_id=?', (session_id, caller.user_id)).fetchone()
            if session is None: raise KeyError('Session not found')
            details = db.execute('SELECT * FROM session_details WHERE session_id=?', (session_id,)).fetchone()
            conversation = db.execute('SELECT * FROM conversations WHERE session_id=?', (session_id,)).fetchone()
            items, configs = [], set()
            if conversation:
                for m in db.execute('''SELECT m.*,t.configuration_sha256,t.error_kind FROM messages m LEFT JOIN message_traces t ON t.message_id=m.id
                                       WHERE m.conversation_id=? ORDER BY m.created_at,m.rowid''', (conversation['id'],)):
                    if m['configuration_sha256']: configs.add(m['configuration_sha256'])
                    items.append({'version': 1, 'kind': 'message', 'id': m['id'], 'at': m['created_at'], 'title': 'You' if m['role'] == 'user' else 'Assistant reply',
                                  'status': m['status'], 'excerpt': m['content'][:280], 'error_kind': m['error_kind'] or classify(m['error']) if m['role'] == 'assistant' else None,
                                  'configuration_sha256': m['configuration_sha256'], 'detail': m['error']})
            harness_ids = set()
            for h in db.execute('SELECT * FROM harness_runs WHERE session_id=? ORDER BY created_at,rowid', (session_id,)):
                harness_ids.add(h['id'])
                if h['configuration_sha256']: configs.add(h['configuration_sha256'])
                items.append({
                    'version': 1, 'kind': 'harness_run', 'id': h['id'], 'at': h['created_at'],
                    'title': f"Delegated ACP run ({h['adapter']})", 'status': h['status'],
                    'excerpt': (h['response_text'] or h['prompt'])[:280],
                    'error_kind': h['error_kind'] or classify(h['error']),
                    'configuration_sha256': h['configuration_sha256'], 'detail': h['error'],
                })
            agent_run_ids = set()
            for ar in db.execute('SELECT * FROM agent_runs WHERE session_id=? ORDER BY created_at,rowid', (session_id,)):
                agent_run_ids.add(ar['id'])
                if ar['configuration_sha256']: configs.add(ar['configuration_sha256'])
                role_lbl = 'Child agent run' if ar['parent_run_id'] else f"Agent run (attempt {ar['attempt_number']}, {ar['trigger_kind']})"
                items.append({
                    'version': 1, 'kind': 'agent_run', 'id': ar['id'], 'at': ar['created_at'],
                    'title': f"{role_lbl} · {ar['steps_completed']}/{ar['max_steps']} steps",
                    'status': ar['status'],
                    'excerpt': (ar['output_summary'] or ar['objective'])[:280],
                    'error_kind': ar['error_kind'],
                    'configuration_sha256': ar['configuration_sha256'],
                    'detail': ar['error'],
                    'parent_id': ar['parent_run_id'],
                })
            call_parent_run = {}
            if harness_ids:
                for erow in db.execute("SELECT data FROM events WHERE session_id=? AND kind IN ('policy.decision','tool.started','tool.denied','tool.invalid','tool.needs_approval')", (session_id,)):
                    edata = json.loads(erow['data'])
                    if edata.get('run_id') in harness_ids and edata.get('call_id'):
                        call_parent_run[edata['call_id']] = edata['run_id']
            for c in db.execute('SELECT * FROM tool_calls WHERE session_id=? ORDER BY created_at,rowid', (session_id,)):
                if c['configuration_sha256']: configs.add(c['configuration_sha256'])
                view = self.chats.tools.view(c)
                key_prefix = c['idempotency_key'].split(':', 1)[0] if c['idempotency_key'] else ''
                parent_id = c['message_id'] or (key_prefix if (key_prefix in harness_ids or key_prefix in agent_run_ids) else call_parent_run.get(c['id']))
                items.append({'version': 1, 'kind': 'tool_call', 'id': c['id'], 'at': c['created_at'], 'title': view['title'], 'status': c['status'],
                              'excerpt': (view['changeset'] or {}).get('path') or str(view['arguments'].get('command') or view['arguments'].get('path') or '')[:280],
                              'error_kind': c['error_kind'], 'configuration_sha256': c['configuration_sha256'], 'detail': c['error'], 'parent_id': parent_id})
            for ec in db.execute('SELECT * FROM external_calls WHERE session_id=? ORDER BY created_at,rowid', (session_id,)):
                ec_host = urlparse(ec['endpoint_url']).hostname or ec['provider_kind']
                tok_summary = f"{ec['input_tokens']} in / {ec['output_tokens']} out" + (f" (+{ec['thought_tokens']} thought)" if ec['thought_tokens'] else "")
                items.append({
                    'version': 1,
                    'kind': 'external_call',
                    'id': ec['id'],
                    'at': ec['created_at'],
                    'title': f"External {ec['call_kind'].replace('_', ' ')} ({ec['model']} @ {ec_host})",
                    'status': ec['status'],
                    'excerpt': f"{tok_summary} tokens" + (f" · {ec['latency_ms']} ms" if ec['latency_ms'] is not None else ""),
                    'error_kind': ec['error_kind'],
                    'configuration_sha256': None,
                    'detail': ec['error'],
                    'parent_id': ec['message_id'] or ec['run_id'],
                })
            for j in db.execute('SELECT * FROM jobs WHERE session_id=? ORDER BY created_at', (session_id,)):
                pinned = db.execute("SELECT revision_number,effective_sha256 FROM pinned_customizations WHERE target_type='job' AND target_id=?", (j['id'],)).fetchone()
                pin_note = f" · customization v{pinned['revision_number']}" if pinned else ''
                items.append({'version': 1, 'kind': 'job', 'id': j['id'], 'at': j['created_at'], 'title': 'Local check' + pin_note, 'status': j['status'],
                              'excerpt': f"{j['progress']} of {j['steps']} steps", 'error_kind': None, 'configuration_sha256': None, 'detail': j['error']})
            for a in db.execute('SELECT * FROM session_actions WHERE session_id=? ORDER BY started_at', (session_id,)):
                items.append({'version': 1, 'kind': 'report', 'id': a['id'], 'at': a['started_at'], 'title': 'Reported: ' + a['tool_identity'], 'status': a['status'],
                              'excerpt': a['result_summary'][:280], 'error_kind': None, 'configuration_sha256': None, 'detail': a['error']})
            for a in db.execute('SELECT * FROM session_artifacts WHERE session_id=? ORDER BY created_at', (session_id,)):
                items.append({'version': 1, 'kind': 'artifact', 'id': a['id'], 'at': a['created_at'], 'title': 'Artifact: ' + a['relative_name'], 'status': 'stored',
                              'excerpt': f"{a['byte_size']} bytes · {a['media_type']} · sha256 {a['sha256'][:12]}", 'error_kind': None, 'configuration_sha256': None, 'detail': None})
            for ch in db.execute('SELECT * FROM changesets WHERE session_id=? ORDER BY created_at', (session_id,)):
                items.append({'version': 1, 'kind': 'artifact', 'id': ch['id'], 'at': ch['applied_at'] or ch['created_at'], 'title': 'File change: ' + ch['relative_path'],
                              'status': ch['state'], 'excerpt': f"{ch['after_bytes']} bytes · sha256 {ch['after_sha256'][:12]}", 'error_kind': None,
                              'configuration_sha256': None, 'detail': None, 'parent_id': ch['call_id']})
            for rd in db.execute('SELECT * FROM remote_dispatches WHERE session_id=? ORDER BY created_at', (session_id,)):
                rd_status = rd['cancel_state'] if rd['cancel_state'] in ('cancel_requested_pending_ack', 'confirmed_cancelled') else rd['remote_status']
                items.append({
                    'version': 1,
                    'kind': 'job',
                    'id': rd['id'],
                    'at': rd['created_at'],
                    'title': f"Remote {rd['kind'].replace('_', ' ')} (fence #{rd['fencing_token']})",
                    'status': str(rd_status)[:40],
                    'excerpt': (rd['output_summary'] or rd['objective'])[:280],
                    'error_kind': str(rd['error_kind'])[:40] if rd['error_kind'] else None,
                    'configuration_sha256': None,
                    'detail': (rd['missing_dependency'] or rd['error'] or '')[:4000] or None,
                    'parent_id': rd['responsibility_id'],
                })
            for rc in db.execute('SELECT * FROM remote_changesets WHERE session_id=? ORDER BY created_at', (session_id,)):
                rc_status = rc['conflict_status'] if rc['resolution_state'] == 'pending_review' else rc['resolution_state']
                items.append({
                    'version': 1,
                    'kind': 'artifact',
                    'id': rc['id'],
                    'at': rc['resolved_at'] or rc['created_at'],
                    'title': 'Remote file change: ' + rc['relative_path'],
                    'status': str(rc_status)[:40],
                    'excerpt': f"sha256 {rc['remote_after_sha256'][:12]} · {rc['conflict_status']}",
                    'error_kind': 'conflict' if rc['conflict_status'] == 'conflict_local_modified' and rc['resolution_state'] == 'pending_review' else None,
                    'configuration_sha256': None,
                    'detail': rc['diff'][:4000] if rc['diff'] else None,
                    'parent_id': rc['dispatch_id'],
                })
            configurations = [self._config_by_sha(db, sha) for sha in sorted(configs)]
            event_count = db.execute('SELECT count(*) FROM events WHERE session_id=?', (session_id,)).fetchone()[0]
            events = [event_view(e) for e in db.execute('SELECT * FROM (SELECT * FROM events WHERE session_id=? ORDER BY seq DESC LIMIT 200) ORDER BY seq', (session_id,))]
            folder = db.execute('SELECT f.relative_path,w.name FROM folders f JOIN workspace_projects w ON w.project_id=f.project_id WHERE f.id=?',
                                (details['folder_id'],)).fetchone() if details and details['folder_id'] else None
        items.sort(key=lambda i: (i['at'], i['kind'] not in ('message', 'harness_run', 'agent_run')))
        return {'version': 1, 'session_id': session_id, 'title': details['title'] if details else 'Session', 'outcome': details['outcome'] if details else None,
                'project_id': session['project_id'], 'folder_id': details['folder_id'] if details else None,
                'folder_label': (folder['name'] + ('' if folder['relative_path'] == '.' else '/' + folder['relative_path'])) if folder else None,
                'conversation_id': conversation['id'] if conversation else None, 'created_at': session['created_at'],
                'execution_locations': json.loads(details['execution_locations_json']) if details else [],
                'items': items, 'configurations': configurations, 'event_count': event_count, 'events': events}
