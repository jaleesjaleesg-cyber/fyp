"""B401: typed tool registry, execution gateway, timeouts, side-effect
classification, durable tool events and the FLG-003 tool-call readiness probe.

Every case uses a real SQLite store and the real gateway. Fixture tools are
registered only to exercise outcomes the read-only built-ins cannot produce
(a tool that ignores stopping, a reversible local change, a disabled class).
"Restart" means closing and reopening the store. The real-model cases run the
source-built native worker with local Qwen3 weights and skip without them.
"""
import json
import threading
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, SendMessage, CreateMemoryFactRequest, ToolCallRequest, ToolReconcileRequest, ToolCallRecord,
    ToolCatalog, ToolEffects, ConversationDetail, DeleteHistoryRequest, ExportRequest, ImportInspectRequest, ImportRequest, RuntimeStatus)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations, _visible
from fyp_supervisor.native_runtime import NativeRuntime, default_backend
from fyp_supervisor.policy import Caller, PolicyDenied, issue_grant
from fyp_supervisor.store import Store
from fyp_supervisor import tools as tools_module
from fyp_supervisor.tools import BUILTIN, Registry, Tool, ToolGateway, ToolFailure, check_schema, validate_arguments

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / '.local/m0/models'
REAL = default_backend().joinpath('fyp-inference').is_file() and MODELS.is_dir()
EMPTY = {'type': 'object', 'properties': {}, 'additionalProperties': False}


def key():
    return 'k_' + identifier().replace('-', '')


def wait_for(read, predicate, timeout):
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if predicate(value): return value
        if time.monotonic() > deadline: raise AssertionError(f'Condition not reached; last value: {value}')
        time.sleep(.05)


# ----- fixture tools -----
STUBBORN_STARTED = threading.Event()
STUBBORN_RELEASE = threading.Event()
EDITS = []


def stubborn(ctx, args):
    """A reversible local change that ignores its stop request until released."""
    STUBBORN_STARTED.set(); STUBBORN_RELEASE.wait(10); EDITS.append(args['note']); return {'saved': True}


def local_edit(ctx, args):
    ctx.check(); EDITS.append(args['note']); return {'saved': True}


def crash(ctx, args):
    raise RuntimeError('internal secret detail 4471')


def missing(ctx, args):
    raise ToolFailure('Nothing matched', kind='missing_data')


NOTE = {'type': 'object', 'properties': {'note': {'type': 'string', 'maxLength': 40}}, 'required': ['note'], 'additionalProperties': False}
FIXTURES = (
    Tool('fixture.stubborn', 1, 'Stubborn edit', 'Fixture local edit that ignores stopping', 'local_edit', NOTE, stubborn, timeout_ms=300),
    Tool('fixture.edit', 1, 'Local edit', 'Fixture reversible local change', 'local_edit', NOTE, local_edit, timeout_ms=1000),
    Tool('fixture.send', 1, 'Spend money', 'Fixture spending (a class that stays disabled)', 'spending', NOTE, local_edit),
    Tool('fixture.crash', 1, 'Crash', 'Fixture defect', 'observe', EMPTY, crash),
    Tool('fixture.missing', 1, 'Missing', 'Fixture missing data', 'observe', EMPTY, missing),
    Tool('fixture.short_wait', 1, 'Short wait', 'Fixture cooperative wait', 'observe',
         {'type': 'object', 'properties': {'milliseconds': {'type': 'integer', 'minimum': 1, 'maximum': 5000}}, 'required': ['milliseconds'],
          'additionalProperties': False}, tools_module._wait, timeout_ms=400),
)


class Profile:
    def __init__(self, path, *, runtime=None):
        self.path = path
        self.store = Store(path)
        self.chats = Conversations(self.store, runtime)
        self.chats.tools = ToolGateway(self.store, context=self.chats.context, registry=Registry(BUILTIN + FIXTURES))
        self.gateway = self.chats.tools
        self.caller = Caller(self.store.identity['user_id'], 'direct_ui')

    def run(self, tool, arguments=None, **extra):
        return self.gateway.call(self.caller, ToolCallRequest(idempotency_key=key(), tool=tool, arguments=arguments or {}, **extra), background=False)

    def events(self, session):
        return [e for e in self.store.events(0, 10000) if e['session_id'] == session]

    def close(self):
        self.chats.close(); self.store.close()


@pytest.fixture
def profile(tmp_path):
    p = Profile(tmp_path / 'state.sqlite')
    yield p
    p.close()


# ----- registry and declarations -----

def test_every_builtin_declares_identity_schema_access_time_limit_and_effect_class():
    tools = Registry().latest()
    assert {t.name for t in tools} == {'time.now', 'memory.search', 'diagnostics.wait', 'files.search', 'files.read', 'files.write', 'shell.inspect', 'shell.run', 'web.read',
                                        'browser.open', 'browser.read', 'browser.follow', 'browser.scroll', 'browser.back', 'browser.screenshot', 'browser.type', 'browser.press'}
    for tool in tools:
        described = tool.describe()
        assert described['tool_version'] >= 1 and described['input_schema']['additionalProperties'] is False
        assert described['network'] in ([], ['owner_allowed_sites']) and described['location'] == 'local_supervisor'
        if described['network']: assert described['filesystem'] == 'none' and described['scope'] == 'none'
        assert described['cancellation'] == 'cooperative' and 100 <= described['timeout_ms'] <= 600000
        # File access is always limited to one scoped folder; writers are never read-only and need approval from the assistant.
        assert (described['filesystem'] == 'none') == (described['scope'] == 'none')
        if described['filesystem'] == 'folder_write': assert described['side_effect'] != 'observe' and described['needs_approval_from_assistant']
        # Anything that is not read-only either writes one folder or acts on a site, and the assistant must ask first.
        if described['side_effect'] != 'observe':
            assert (described['filesystem'] == 'folder_write' or described['network']) and described['needs_approval_from_assistant']
    assert Registry().get('memory.search').result_retention == 'summary'
    assert not Registry().get('diagnostics.wait').model_visible


@pytest.mark.parametrize('schema', [
    {'type': 'object', 'properties': {}},  # open object
    {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'additionalProperties': False},  # unbounded string
    {'type': 'object', 'properties': {'x': {'type': 'object'}}, 'additionalProperties': False},  # nested free-form input
    {'type': 'object', 'properties': {}, 'required': ['ghost'], 'additionalProperties': False},
])
def test_open_or_unbounded_input_declarations_are_refused(schema):
    with pytest.raises(ValueError): check_schema(schema)


def test_in_process_tools_cannot_declare_file_or_network_access_and_names_cannot_collide():
    with pytest.raises(ValueError): Tool('x.net', 1, 'X', 'X', 'observe', EMPTY, local_edit, network=('example.com',))
    with pytest.raises(ValueError): Tool('x.fs', 1, 'X', 'X', 'observe', EMPTY, local_edit, filesystem='read')
    with pytest.raises(ValueError): Tool('x.bad', 1, 'X', 'X', 'teleport', EMPTY, local_edit)
    registry = Registry()
    with pytest.raises(ValueError): registry.register(BUILTIN[0])
    with pytest.raises(ValueError): registry.register(Tool('time_now', 1, 'X', 'X', 'observe', EMPTY, local_edit))


@pytest.mark.parametrize('arguments,error', [
    ({'query': 'x', 'extra': 1}, 'Unexpected argument'), ({}, 'Missing argument'), ({'query': 7}, 'must be a string'),
    ({'query': 'x' * 201}, 'length'), ({'query': 'x', 'limit': 99}, 'range'), ({'query': 'x', 'limit': True}, 'must be a integer'),
    ([], 'object'),
])
def test_arguments_are_validated_against_the_declaration(arguments, error):
    with pytest.raises(ValueError, match=error): validate_arguments(Registry().get('memory.search').input_schema, arguments)


# ----- direct owner calls -----

def test_direct_call_records_policy_result_and_content_free_events(profile):
    call = profile.run('time.now')
    ToolCallRecord.model_validate(call, strict=False)
    assert call['status'] == 'succeeded' and call['side_effect_status'] == 'none' and call['error_kind'] is None
    assert call['policy'] == {'version': 1, 'allowed': True, 'reason': "Read-only product tool within the owner's command or chat",
                              'capability': 'tool.observe', 'location': 'local_supervisor', 'policy_version': 1}
    assert {'utc', 'local', 'timezone', 'weekday'} <= set(call['result'])
    kinds = [e['kind'] for e in profile.events(call['session_id'])]
    assert kinds == ['policy.decision', 'tool.started', 'tool.succeeded']
    for event in profile.events(call['session_id']):
        assert 'arguments' not in event['data'] and 'result' not in event['data']
    grant = profile.store.db.execute('SELECT * FROM grants WHERE id=(SELECT grant_id FROM tool_calls WHERE id=?)', (call['call_id'],)).fetchone()
    assert grant['capability'] == 'tool.observe' and grant['location'] == 'local_supervisor'
    detail = profile.store.db.execute('SELECT title FROM session_details WHERE session_id=?', (call['session_id'],)).fetchone()[0]
    assert detail == 'Tool: Current date and time'


def test_direct_calls_are_idempotent_and_only_the_owner_may_issue_them(profile):
    request = ToolCallRequest(idempotency_key=key(), tool='time.now')
    first = profile.gateway.call(profile.caller, request, background=False)
    assert profile.gateway.call(profile.caller, request, background=False)['call_id'] == first['call_id']
    with pytest.raises(ValueError, match='different input'):
        profile.gateway.call(profile.caller, request.model_copy(update={'tool': 'diagnostics.wait', 'arguments': {'milliseconds': 10}}), background=False)
    with pytest.raises(PolicyDenied):
        profile.gateway.call(Caller(profile.caller.user_id, 'model_proposal'), ToolCallRequest(idempotency_key=key(), tool='time.now'))
    assert profile.store.db.execute('SELECT count(*) FROM tool_calls').fetchone()[0] == 1


def test_invalid_unknown_and_unavailable_calls_never_run(profile):
    bad = profile.run('memory.search', {'query': 'x', 'path': '/etc/passwd'})
    assert bad['status'] == 'invalid' and bad['error_kind'] == 'invalid_arguments' and bad['started_at'] is None
    unknown = profile.run('fixture.nothing')
    assert unknown['status'] == 'invalid' and unknown['error_kind'] == 'unknown_tool'
    sent = profile.run('fixture.send', {'note': 'hello'})
    assert sent['status'] == 'denied' and sent['error_kind'] == 'missing_capability' and 'not available yet' in sent['error']
    # No grant is ever issued for a class that is not enabled.
    assert not profile.store.db.execute("SELECT 1 FROM grants WHERE capability='tool.spending'").fetchone()
    assert EDITS.count('hello') == 0
    assert [e['kind'] for e in profile.events(sent['session_id'])] == ['policy.decision', 'tool.denied']


def test_tool_failures_are_classified_without_leaking_internal_errors(profile):
    crashed = profile.run('fixture.crash')
    assert crashed['status'] == 'failed' and crashed['error_kind'] == 'tool_error' and '4471' not in crashed['error']
    missing = profile.run('fixture.missing')
    assert missing['status'] == 'failed' and missing['error_kind'] == 'missing_data' and missing['error'] == 'Nothing matched'


def test_reversible_local_edit_commits_and_reports_its_effect(profile):
    edit = profile.run('fixture.edit', {'note': 'kept'})
    assert edit['status'] == 'succeeded' and edit['side_effect'] == 'local_edit' and edit['side_effect_status'] == 'committed'
    assert edit['policy']['capability'] == 'tool.local_edit' and 'kept' in EDITS
    effects = profile.gateway.inspect_effects(profile.caller, edit['call_id'])
    ToolEffects.model_validate(effects, strict=False)
    assert effects['side_effect_status'] == 'committed' and not effects['can_reconcile']


# ----- timeouts, cancellation and uncertain effects -----

def test_cooperative_tool_stops_at_its_time_limit(profile):
    began = time.monotonic()
    call = profile.run('fixture.short_wait', {'milliseconds': 3000})
    assert call['status'] == 'timed_out' and call['error_kind'] == 'timeout' and call['side_effect_status'] == 'none'
    assert time.monotonic() - began < 1.5


def test_owner_cancel_stops_a_running_tool(profile):
    call = profile.gateway.call(profile.caller, ToolCallRequest(idempotency_key=key(), tool='diagnostics.wait', arguments={'milliseconds': 4000}))
    assert call['status'] == 'running'
    time.sleep(.2)
    began = time.monotonic()
    assert profile.gateway.cancel(profile.caller, call['call_id'])['status'] == 'cancel_requested'
    done = wait_for(lambda: profile.gateway.get(profile.caller, call['call_id']), lambda c: c['status'] not in ('running', 'cancel_requested'), 3)
    assert done['status'] == 'cancelled' and done['error_kind'] == 'cancelled' and done['side_effect_status'] == 'none'
    assert time.monotonic() - began < 1
    assert [e['kind'] for e in profile.events(call['session_id'])][-2:] == ['tool.cancel_requested', 'tool.cancelled']


def test_side_effecting_tool_that_ignores_its_limit_is_uncertain_until_its_late_result(profile):
    STUBBORN_STARTED.clear(); STUBBORN_RELEASE.clear()
    call = profile.run('fixture.stubborn', {'note': 'late-edit'})
    assert STUBBORN_STARTED.is_set()
    assert call['status'] == 'timed_out' and call['side_effect_status'] == 'uncertain' and 'check whether' in call['error']
    assert profile.gateway.inspect_effects(profile.caller, call['call_id'])['can_reconcile']
    STUBBORN_RELEASE.set()
    late = wait_for(lambda: profile.gateway.get(profile.caller, call['call_id']), lambda c: c['reconciled_at'] is not None, 5)
    assert late['side_effect_status'] == 'committed' and 'change was made' in late['reconciliation'] and 'late-edit' in EDITS
    assert 'tool.late_result' in [e['kind'] for e in profile.events(call['session_id'])]


def test_crash_recovery_marks_reads_interrupted_and_changes_uncertain_then_owner_reconciles(tmp_path):
    p = Profile(tmp_path / 'state.sqlite')
    try:
        reads = p.run('time.now'); edit = p.run('fixture.edit', {'note': 'n'})
        # A real committed "running" row, as left by a process that died mid-call.
        with p.store.transaction() as db:
            db.execute("UPDATE tool_calls SET status='running',ended_at=NULL,side_effect_status='none' WHERE id IN (?,?)", (reads['call_id'], edit['call_id']))
    finally:
        p.close()
    p = Profile(tmp_path / 'state.sqlite')
    try:
        read = p.gateway.get(p.caller, reads['call_id']); changed = p.gateway.get(p.caller, edit['call_id'])
        assert read['status'] == 'interrupted' and read['side_effect_status'] == 'none'
        assert changed['status'] == 'uncertain' and changed['error_kind'] == 'uncertain_effect' and changed['side_effect_status'] == 'uncertain'
        request = ToolReconcileRequest(idempotency_key=key(), outcome='none')
        fixed = p.gateway.reconcile(p.caller, edit['call_id'], request)
        assert fixed['side_effect_status'] == 'none' and fixed['status'] == 'uncertain' and fixed['reconciliation'] == 'You confirmed nothing was changed'
        assert p.gateway.reconcile(p.caller, edit['call_id'], request)['reconciled_at'] == fixed['reconciled_at']
        with pytest.raises(ValueError): p.gateway.reconcile(p.caller, edit['call_id'], ToolReconcileRequest(idempotency_key=key(), outcome='committed'))
        with pytest.raises(ValueError): p.gateway.reconcile(p.caller, read['call_id'], ToolReconcileRequest(idempotency_key=key(), outcome='none'))
        assert 'tool.reconciled' in [e['kind'] for e in p.events(edit['session_id'])]
    finally:
        p.close()


# ----- model proposals: never authority -----

def proposal_setup(p):
    """A committed owner chat command and a read-only tool grant for one reply."""
    with p.store.transaction() as db:
        command, session, message = identifier(), identifier(), identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, p.caller.user_id, key(), 'x', 'direct_ui', '2026-01-01T00:00:00+00:00'))
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (session, p.caller.user_id, None, '2026-01-01T00:00:00+00:00'))
        grant = issue_grant(db, store=p.store, caller=p.caller, command_id=command, job_id=message, capability='tool.observe', location='local_supervisor', minutes=10)
    return session, message, grant


def propose(p, session, message, grant, name, arguments, index=0):
    return p.gateway.run_proposal(session_id=session, message_id=message, grant_id=grant, index=index, round_number=0, cancel=threading.Event(),
                                  scope={'project_id': None, 'folder_id': None}, proposal={'type': 'function', 'function': {'name': name, 'arguments': arguments}})


def test_model_proposals_run_only_read_tools_within_the_reply_grant(profile):
    profile.store.set_setting('assistant_tools', 'read_only')
    session, message, grant = proposal_setup(profile)
    ok, text = propose(profile, session, message, grant, 'time_now', {})
    assert ok['status'] == 'succeeded' and ok['source'] == 'model_proposal' and json.loads(text)['status'] == 'succeeded'
    edit, text = propose(profile, session, message, grant, 'fixture_edit', {'note': 'model-edit'}, 1)
    assert edit['status'] == 'denied' and 'Needs your permission' in edit['error'] and 'model-edit' not in EDITS
    assert json.loads(text) == {'status': 'denied', 'error': edit['error']}
    hidden, _ = propose(profile, session, message, grant, 'diagnostics_wait', {'milliseconds': 10}, 2)
    assert hidden['status'] == 'denied' and 'not offered' in hidden['error']
    ghost, _ = propose(profile, session, message, grant, 'shell_run', {'cmd': 'rm -rf /'}, 3)
    assert ghost['status'] == 'invalid' and ghost['error_kind'] == 'unknown_tool'
    injected, _ = propose(profile, session, message, grant, 'memory_search', {'query': 'x', 'grant': 'all'}, 4)
    assert injected['status'] == 'invalid' and injected['error_kind'] == 'invalid_arguments'
    # Replaying the same proposal returns the recorded call instead of running it again.
    again, _ = propose(profile, session, message, grant, 'time_now', {})
    assert again['call_id'] == ok['call_id']


def test_revoked_expired_or_switched_off_tool_use_is_rechecked_before_each_call(profile):
    profile.store.set_setting('assistant_tools', 'read_only')
    session, message, grant = proposal_setup(profile)
    profile.store.set_setting('assistant_tools', 'off')
    off, _ = propose(profile, session, message, grant, 'time_now', {})
    assert off['status'] == 'denied' and 'turned off' in off['error']
    profile.store.set_setting('assistant_tools', 'read_only')
    with profile.store.transaction() as db: db.execute("UPDATE grants SET expires_at='2020-01-01T00:00:00+00:00' WHERE id=?", (grant,))
    expired, _ = propose(profile, session, message, grant, 'time_now', {}, 1)
    assert expired['status'] == 'denied' and 'expired' in expired['error']
    with profile.store.transaction() as db: db.execute("UPDATE grants SET expires_at='2099-01-01T00:00:00+00:00',revoked_at=? WHERE id=?", ('2026-01-01', grant))
    revoked, _ = propose(profile, session, message, grant, 'time_now', {}, 2)
    assert revoked['status'] == 'denied' and 'revoked' in revoked['error']
    other, _ = propose(profile, session, identifier(), grant, 'time_now', {}, 3)
    assert other['status'] == 'denied' and 'scope' in other['error']


def test_memory_search_returns_only_confirmed_facts_and_keeps_no_fact_text(profile):
    profile.chats.memory.create(profile.caller, CreateMemoryFactRequest(idempotency_key=key(), text='My bike is named TLX4401 Comet', fact_key='bike'))
    profile.chats.memory.create(profile.caller, CreateMemoryFactRequest(idempotency_key=key(), text='Unconfirmed TLX4401 rumour', confirm_immediately=False))
    call = profile.run('memory.search', {'query': 'TLX4401'})
    assert call['status'] == 'succeeded' and call['result'] is None and call['result_summary']['count'] == 1
    row = profile.store.db.execute('SELECT result_json,result_summary_json FROM tool_calls WHERE id=?', (call['call_id'],)).fetchone()
    assert row['result_json'] is None and 'Comet' not in row['result_summary_json'] and 'rumour' not in row['result_summary_json']
    profile.store.set_setting('assistant_tools', 'read_only')
    session, message, grant = proposal_setup(profile)
    _, text = propose(profile, session, message, grant, 'memory_search', {'query': 'TLX4401'})
    facts = json.loads(text)['result']['facts']
    assert [f['text'] for f in facts] == ['My bike is named TLX4401 Comet']


# ----- chat: bounded tool rounds through the gateway -----

class ToolModel:
    """A local runtime double that proposes tools the way the native worker reports them."""
    def __init__(self, script): self.script, self.requests, self.counts = list(script), [], []
    def status(self): return {'state': 'ready'}
    def generation_target(self): return {'model': 'tool-fixture', 'backend': 'fyp-native'}
    def tool_support(self, model): return 'qwen3_json' if model == 'tool-fixture' else None
    def _count(self, messages, tools): return sum(len((m.get('content') or '').encode()) + 10 for m in messages) + 20 + (len(json.dumps(tools)) if tools else 0)
    def count_chat(self, target, messages, cancel, tools=None):
        self.counts.append(bool(tools)); return self._count(messages, tools), 8192
    def stream_chat(self, target, messages, cancel, *, holder, max_tokens, tools=None):
        self.requests.append({'messages': messages, 'tools': tools})
        text, calls = self.script.pop(0)
        for piece in [text[i:i + 3] for i in range(0, len(text), 3)]:
            yield {'message': {'content': piece}, 'done': False}
        final = {'done': True, 'prompt_tokens': self._count(messages, tools), 'eval_count': 5}
        if tools is not None: final['tool_calls'] = calls
        yield final


def chat(p, content):
    sent = p.chats.send(p.caller, SendMessage(idempotency_key=key(), content=content))
    detail = wait_for(lambda: p.chats.detail(p.caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed', 'cancelled'), 10)
    return sent, detail


def tool_profile(tmp_path, script, setting='read_only'):
    model = ToolModel(script)
    p = Profile(tmp_path / 'state.sqlite', runtime=model)
    p.store.set_setting('assistant_tools', setting)
    return p, model


def test_chat_runs_a_proposed_read_tool_and_answers_from_its_result(tmp_path):
    call = {'type': 'function', 'function': {'name': 'time_now', 'arguments': {}}}
    p, model = tool_profile(tmp_path, [('<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>', [call]), ('It is Tuesday afternoon.', [])])
    try:
        sent, detail = chat(p, 'What day is it?')
        ConversationDetail.model_validate(detail, strict=False)
        reply = detail['messages'][-1]
        assert reply['status'] == 'complete' and reply['content'] == 'It is Tuesday afternoon.' and '<tool_call>' not in reply['content']
        assert reply['tools_used'] == [{'version': 1, 'call_id': reply['tools_used'][0]['call_id'], 'tool': 'time.now', 'title': 'Current date and time', 'status': 'succeeded'}]
        second = model.requests[1]['messages']
        assert second[-2]['role'] == 'assistant' and second[-2]['tool_calls'] == [call]
        assert second[-1]['role'] == 'tool' and json.loads(second[-1]['content'])['status'] == 'succeeded'
        assert 'untrusted data' in model.requests[0]['messages'][0]['content']
        offered = [t['function']['name'] for t in model.requests[0]['tools']]
        assert {'memory_search', 'time_now'} <= set(offered) and 'diagnostics_wait' not in offered and 'fixture_edit' not in offered
        manifest = detail['latest_manifest']
        assert manifest['tools_offered'] == offered and manifest['framing_tokens'] > 0
        grants = p.store.db.execute('SELECT capability FROM grants WHERE job_id=? ORDER BY capability', (sent['assistant_message']['message_id'],)).fetchall()
        assert [g[0] for g in grants] == ['model.generate', 'tool.observe']
    finally:
        p.close()


def test_tool_declarations_keep_their_room_when_retrieved_evidence_is_long(tmp_path):
    # Many earlier conversations match the new question. Retrieved evidence
    # must leave room for the offered tools instead of crowding them out.
    script = [('Noted ' + str(i) + '.', []) for i in range(14)] + [('It is late.', [])]
    p, model = tool_profile(tmp_path, script)
    try:
        p.store.set_setting('context_tokens', '4096')
        for i in range(14):
            sent = p.chats.send(p.caller, SendMessage(idempotency_key=key(), content=f'zebra fact {i} ' + 'zebra detail ' * 40))
            wait_for(lambda: p.chats.detail(p.caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] == 'complete', 10)
        last = p.chats.send(p.caller, SendMessage(idempotency_key=key(), content='What time is it, zebra?'))
        wait_for(lambda: p.chats.detail(p.caller.user_id, last['conversation_id']), lambda d: d['messages'][-1]['status'] == 'complete', 10)
        manifest = p.chats.context.for_message(p.caller, last['assistant_message']['message_id'])
        assert 'time_now' in manifest['tools_offered'] and manifest['retrieval_tokens'] > 0 and manifest['omitted_count'] > 0
        assert manifest['used_input_tokens'] + manifest['reserved_output_tokens'] <= manifest['total_budget_tokens']
    finally:
        p.close()


def test_chat_offers_no_tools_when_switched_off_or_the_model_is_unverified(tmp_path):
    p, model = tool_profile(tmp_path, [('Plain answer.', [])], setting='off')
    try:
        _, detail = chat(p, 'Hello')
        assert detail['messages'][-1]['content'] == 'Plain answer.' and model.requests[0]['tools'] is None
        assert not p.store.db.execute("SELECT 1 FROM grants WHERE capability='tool.observe'").fetchone()
        p.store.set_setting('assistant_tools', 'read_only'); model.tool_support = lambda m: None; model.script.append(('Still plain.', []))
        _, detail = chat(p, 'Hello again')
        assert model.requests[1]['tools'] is None and detail['messages'][-1]['tools_used'] == []
    finally:
        p.close()


def test_chat_denies_a_proposed_edit_and_records_unreadable_requests(tmp_path):
    edit = {'type': 'function', 'function': {'name': 'fixture_edit', 'arguments': {'note': 'chat-edit'}}}
    p, model = tool_profile(tmp_path, [('', [edit]), ('I need your permission to change that.', [])])
    try:
        _, detail = chat(p, 'Save a note')
        reply = detail['messages'][-1]
        assert reply['status'] == 'complete' and reply['tools_used'][0]['status'] == 'denied' and 'chat-edit' not in EDITS
        assert 'Needs your permission' in json.loads(model.requests[1]['messages'][-1]['content'])['error']
    finally:
        p.close()
    p, model = tool_profile(tmp_path / 'b', [('<tool_call>{broken', [])])
    try:
        original = model.stream_chat
        def broken(*args, **kwargs):
            for chunk in original(*args, **kwargs):
                if chunk.get('done'): chunk = {**chunk, 'tool_calls': [], 'tool_call_error': 'Malformed tool proposal'}
                yield chunk
        model.stream_chat = broken
        _, detail = chat(p, 'Break it')
        reply = detail['messages'][-1]
        assert reply['status'] == 'failed' and 'nothing was run' in reply['error']
        assert reply['tools_used'][0]['status'] == 'invalid' and reply['tools_used'][0]['tool'] == 'unreadable_request'
    finally:
        p.close()


def test_chat_tool_rounds_are_bounded(tmp_path):
    call = {'type': 'function', 'function': {'name': 'time_now', 'arguments': {}}}
    p, model = tool_profile(tmp_path, [('Checking.', [call])] * 4)
    try:
        _, detail = chat(p, 'Loop forever')
        reply = detail['messages'][-1]
        assert reply['status'] == 'complete' and 'Stopped after 3 rounds' in reply['content'] and len(reply['tools_used']) == 3
    finally:
        p.close()


def test_visible_text_never_shows_a_tool_request_or_partial_tag():
    assert _visible('Let me check<tool_call>{"name"') == 'Let me check'
    assert _visible('Answer <tool_') == 'Answer '
    assert _visible('a < b') == 'a < b' and _visible('plain') == 'plain'
    assert _visible('  {"name": "time_now"') == ''  # possible untagged call: held until the round ends


def test_untagged_call_text_is_never_shown_and_a_json_answer_still_is(tmp_path):
    call = {'type': 'function', 'function': {'name': 'time_now', 'arguments': {}}}
    p, model = tool_profile(tmp_path, [('{"name": "time_now", "arguments": {}}', [call]), ('Tuesday.', []), ('{"colour": "teal"}', [])])
    try:
        _, detail = chat(p, 'What day is it?')
        assert detail['messages'][-1]['content'] == 'Tuesday.' and detail['messages'][-1]['tools_used'][0]['status'] == 'succeeded'
        _, detail = chat(p, 'Give me JSON')
        assert detail['messages'][-1]['content'] == '{"colour": "teal"}' and detail['messages'][-1]['tools_used'] == []
    finally:
        p.close()


# ----- deletion, export/import and the API -----

def test_deleting_a_session_erases_its_tool_calls_and_export_carries_them_without_authority(tmp_path):
    p = Profile(tmp_path / 'a/state.sqlite')
    try:
        kept = p.run('time.now')
        p.run('memory.search', {'query': 'nothing here'})
        gone = p.run('time.now')
        record = p.chats.deletion.delete_session(p.caller, gone['session_id'], DeleteHistoryRequest(idempotency_key=key()))
        assert record['erased']['tool_calls'] == 1
        assert not p.store.db.execute('SELECT 1 FROM tool_calls WHERE id=?', (gone['call_id'],)).fetchone()
        (tmp_path / 'out').mkdir()
        exported = p.chats.portability.export(p.caller, ExportRequest(directory=str(tmp_path / 'out')))
    finally:
        p.close()
    q = Profile(tmp_path / 'b/state.sqlite')
    try:
        summary = q.chats.portability.inspect(q.caller, ImportInspectRequest(path=exported['path']))
        result = q.chats.portability.apply(q.caller, ImportRequest(path=exported['path'], expected_sha256=summary['file_sha256'], idempotency_key=key()))
        assert result['record']['counts']['tool_calls'] == 2
        row = q.store.db.execute('SELECT * FROM tool_calls WHERE id=?', (kept['call_id'],)).fetchone()
        assert row['status'] == 'succeeded' and row['command_id'] is None and row['grant_id'] is None and row['source'] == 'direct_ui'
        assert q.gateway.get(q.caller, kept['call_id'])['result'] == kept['result']
    finally:
        q.close()


def test_api_describes_runs_cancels_and_inspects_tools(tmp_path):
    store = Store(tmp_path / 'state.sqlite')
    client = TestClient(create_app(store, 'token', runtime=None))
    headers = {'Authorization': 'Bearer token', 'Host': '127.0.0.1'}
    with client:
        catalog = client.get('/v1/tools', headers=headers).json()
        ToolCatalog.model_validate(catalog, strict=False)
        assert catalog['assistant_tools'] == 'off' and {'time.now', 'memory.search', 'diagnostics.wait', 'files.write', 'shell.run'} <= {t['name'] for t in catalog['tools']}
        started = client.post('/v1/tools/calls', headers=headers, json={'idempotency_key': key(), 'tool': 'diagnostics.wait', 'arguments': {'milliseconds': 3000}})
        assert started.status_code == 202 and started.json()['status'] == 'running'
        call_id = started.json()['call_id']
        assert client.post(f'/v1/tools/calls/{call_id}/cancel', headers=headers).json()['status'] in ('cancel_requested', 'cancelled')
        done = wait_for(lambda: client.get(f'/v1/tools/calls/{call_id}', headers=headers).json(), lambda c: c['status'] == 'cancelled', 3)
        assert client.get(f'/v1/tools/calls/{call_id}/effects', headers=headers).json()['side_effect_status'] == 'none'
        assert client.post('/v1/tools/calls', headers=headers, json={'idempotency_key': key(), 'tool': 'time.now', 'arguments': {}, 'grant': 'all'}).status_code == 422
        assert client.get('/v1/tools/calls', headers=headers).json()['calls'][0]['call_id'] == done['call_id']
        assert client.get(f'/v1/tools/calls/{identifier()}', headers=headers).status_code == 404
        assert client.post('/v1/settings', headers=headers, json={'assistant_tools': 'read_only'}).json()['assistant_tools'] == 'read_only'
        assert client.get('/v1/tools', headers={'Host': '127.0.0.1'}).status_code == 401
    store.close()


# ----- FLG-003: real tool-call readiness on the native worker -----

def test_tool_support_needs_a_passed_check_for_the_loaded_model_and_survives_idle_unload(tmp_path):
    store = Store(tmp_path / 'state.sqlite')
    runtime = NativeRuntime(store, tmp_path / 'profile', runtime_home=tmp_path / 'missing')
    try:
        runtime.model, runtime.tool_format = 'qwen3:1.7b', 'qwen3_json'
        assert runtime.tool_support('qwen3:1.7b') is None  # never checked
        runtime._status['tool_probe'] = {'version': 1, 'model': 'qwen3:1.7b', 'format': 'qwen3_json', 'passed': False, 'seconds': 1, 'detail': 'x', 'checked_at': '2026-11-10T00:00:00+00:00'}
        assert runtime.tool_support('qwen3:1.7b') is None  # failed check
        runtime._status['tool_probe']['passed'] = True
        assert runtime.tool_support('qwen3:1.7b') == 'qwen3_json' and runtime.tool_support('qwen3:0.6b') is None
        runtime.model, runtime.idle_unloaded, runtime.idle_unloaded_model = None, True, 'qwen3:1.7b'
        assert runtime.tool_support('qwen3:1.7b') == 'qwen3_json'  # reloads on the next message
        runtime.idle_unloaded = False
        assert runtime.tool_support('qwen3:1.7b') is None  # stopped
    finally:
        runtime.close(); store.close()


@pytest.mark.skipif(not REAL, reason='Source-built native worker and prepared model weights are not present')
def test_real_tool_probe_and_chat_tool_use_on_local_qwen3(tmp_path):
    store = Store(tmp_path / 'state.sqlite'); store.set_setting('assistant_tools', 'read_only')
    runtime = NativeRuntime(store, tmp_path / 'profile', models_dir=MODELS)
    chats = None
    try:
        runtime.request_start(); runtime.request_probe('qwen3:1.7b')
        status = wait_for(runtime.status, lambda s: s['state'] in ('ready', 'degraded', 'failed') and (s['state'] != 'ready' or s.get('tool_probe')), 240)
        RuntimeStatus.model_validate(status, strict=False)
        assert status['state'] == 'ready' and status['tool_format'] == 'qwen3_json'
        assert status['tool_probe']['passed'] and status['tool_probe']['model'] == 'qwen3:1.7b'
        assert runtime.tool_support('qwen3:1.7b') == 'qwen3_json'
        chats = Conversations(store, runtime); caller = Caller(store.identity['user_id'], 'direct_ui')
        sent = chats.send(caller, SendMessage(idempotency_key=key(), content='Use the time_now tool to tell me what weekday it is today. Answer with just the weekday.'))
        detail = wait_for(lambda: chats.detail(caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 180)
        reply = detail['messages'][-1]
        used = [t for t in reply['tools_used'] if t['tool'] == 'time.now']
        assert reply['status'] == 'complete' and '<tool_call>' not in reply['content'], reply
        assert used and used[0]['status'] == 'succeeded', (reply['content'], chats.context.for_message(caller, reply['message_id'])['tools_offered'],
            [g[0] for g in store.db.execute('SELECT capability FROM grants WHERE job_id=?', (reply['message_id'],))], runtime.status().get('tool_probe'))
        weekday = chats.tools.get(caller, used[0]['call_id'])['result']['weekday']
        report = {'model': 'qwen3:1.7b', 'tool_format': status['tool_format'], 'tool_probe': status['tool_probe'],
                  'chat_tool_calls': [t['status'] for t in reply['tools_used']], 'answer_mentions_tool_weekday': weekday.lower() in reply['content'].lower()}
        # Idle unload, then an automatic reload of the same model keeps tool use.
        assert runtime.check_idle_unload(time.monotonic() + 10**6) and runtime.idle_unloaded and runtime.process is None
        assert runtime.tool_support('qwen3:1.7b') == 'qwen3_json'
        again = chats.send(caller, SendMessage(idempotency_key=key(), conversation_id=sent['conversation_id'],
                                               content='Use the time_now tool again and tell me the current year. Answer with just the year.'))
        later = wait_for(lambda: chats.detail(caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 240)['messages'][-1]
        # The fix is that tools are still offered after the reload; whether the
        # model then calls one is its own choice, recorded as evidence.
        offered = chats.context.for_message(caller, later['message_id'])['tools_offered']
        grants = [g[0] for g in store.db.execute('SELECT capability FROM grants WHERE job_id=?', (later['message_id'],))]
        assert later['status'] == 'complete' and 'time_now' in offered, (later, grants, runtime.status().get('tool_probe'), chats.context.for_message(caller, later['message_id']))
        assert runtime.status()['tool_probe']['passed'] and runtime.tool_support('qwen3:1.7b') == 'qwen3_json'
        report['tools_offered_after_idle_reload'] = True
        report['tool_called_after_idle_reload'] = any(t['tool'] == 'time.now' and t['status'] == 'succeeded' for t in later['tools_used'])
        (tmp_path / 'report.json').write_text(json.dumps(report))
        import os
        if os.environ.get('FYP_WRITE_EVIDENCE') == '1':
            (ROOT / 'docs/development/evidence/b401-real-tool-use.json').write_text(json.dumps(report, indent=2) + '\n')
    finally:
        if chats: chats.close()
        runtime.close(); store.close()
