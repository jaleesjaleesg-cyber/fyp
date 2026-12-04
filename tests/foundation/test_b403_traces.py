"""B403: traces tie each visible reply and actual action to its session, the
permission that allowed it, the context it used and the configuration version
that produced it; errors are classified. Real SQLite, real gateway; the
real-model case uses the source-built worker and local Qwen3 weights.
"""
import json
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, SendMessage, MessageTrace, SessionTrace, Configuration, ToolCallRequest, DeleteHistoryRequest,
    ExportRequest, ImportInspectRequest, ImportRequest)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.native_runtime import NativeRuntime, default_backend
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from fyp_supervisor.traces import Traces, classify
from test_b401_tools import ToolModel, wait_for

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / '.local/m0/models'
REAL = default_backend().joinpath('fyp-inference').is_file() and MODELS.is_dir()
TIME = {'type': 'function', 'function': {'name': 'time_now', 'arguments': {}}}


def key():
    return 'k_' + identifier().replace('-', '')


class Profile:
    def __init__(self, path, runtime):
        self.store = Store(path); self.runtime = runtime
        self.chats = Conversations(self.store, runtime); self.traces = Traces(self.store, self.chats)
        self.caller = Caller(self.store.identity['user_id'], 'direct_ui')

    def chat(self, content, conversation=None):
        sent = self.chats.send(self.caller, SendMessage(idempotency_key=key(), content=content, conversation_id=conversation))
        detail = wait_for(lambda: self.chats.detail(self.caller.user_id, sent['conversation_id']),
                          lambda d: d['messages'][-1]['status'] in ('complete', 'failed', 'cancelled'), 10)
        return sent, detail

    def close(self):
        self.chats.close(); self.store.close()


def test_a_reply_traces_to_its_request_permission_context_configuration_and_tools(tmp_path):
    p = Profile(tmp_path / 's.sqlite', ToolModel([('', [TIME]), ('It is Tuesday.', [])]))
    try:
        p.store.set_setting('assistant_tools', 'read_only'); p.store.set_setting('assistant_name', 'Aria')
        sent, detail = p.chat('What day is it?')
        trace = p.traces.message(p.caller, sent['assistant_message']['message_id'])
        MessageTrace.model_validate(trace, strict=False)
        assert trace['status'] == 'complete' and trace['request_excerpt'] == 'What day is it?' and trace['location'] == 'local_runtime'
        config = trace['configuration']['body']
        assert config['kind'] == 'reply' and config['system_prompt'].startswith('Your name is Aria.') and config['policy_version'] == 1
        assert {t['name'] for t in config['tools_offered']} >= {'time_now', 'memory_search'} and all(len(t['schema_sha256']) == 64 for t in config['tools_offered'])
        assert config['settings']['assistant_tools'] == 'read_only' and config['context']['total_budget_tokens'] > 0
        assert [g['capability'] for g in trace['grants']] == ['model.generate', 'tool.observe'] and all(g['state'] == 'active' for g in trace['grants'])
        assert trace['context']['message_id'] == sent['assistant_message']['message_id'] and trace['context']['tools_offered']
        [call] = trace['tool_calls']
        assert call['tool'] == 'time.now' and call['status'] == 'succeeded' and call['configuration']['body']['tool_version'] == 1
        assert call['configuration']['body']['schema_sha256'] in {t['schema_sha256'] for t in config['tools_offered']}
        assert trace['timings']['started_at'] and trace['timings']['finished_at'] and trace['timings']['prompt_tokens'] > 0
        kinds = [e['kind'] for e in trace['events']]
        assert 'message.started' in kinds and 'tool.succeeded' in kinds and 'message.completed' in kinds
        started = next(e for e in trace['events'] if e['kind'] == 'message.started')
        assert started['data']['configuration_sha256'] == trace['configuration']['sha256']
        # Configurations hold no conversation content.
        assert 'What day' not in json.dumps(config) and 'Tuesday' not in json.dumps(config)
    finally:
        p.close()


def test_configuration_versions_are_shared_until_something_that_shapes_output_changes(tmp_path):
    p = Profile(tmp_path / 's.sqlite', ToolModel([('One.', []), ('Two.', []), ('Three.', [])]))
    try:
        first, _ = p.chat('a'); second, _ = p.chat('b')
        p.store.set_setting('assistant_name', 'Nova')
        third, _ = p.chat('c')
        shas = [p.traces.message(p.caller, s['assistant_message']['message_id'])['configuration']['sha256'] for s in (first, second, third)]
        assert shas[0] == shas[1] != shas[2]
        assert p.store.db.execute('SELECT count(*) FROM configurations WHERE kind=?', ('reply',)).fetchone()[0] == 2
    finally:
        p.close()


@pytest.mark.parametrize('error,kind', [
    ('The native worker ran out of memory while answering — Reduce Context tokens', 'out_of_memory'),
    ('The local engine is not ready to answer yet', 'engine_not_ready'),
    ('The local engine did not respond in time', 'timeout'),
    ('Your message and reply reserve exceed the model context budget.', 'context_budget'),
    ('The model returned an empty answer', 'empty_answer'),
    ('The model made a tool request that could not be read; nothing was run', 'tool_request_unreadable'),
    ('Grant revoked', 'permission'),
    ('Interrupted when the app stopped; the partial reply was kept', 'interrupted'),
    ('The native worker stopped while answering', 'engine_stopped'),
    ('Something else', 'engine_error'),
])
def test_errors_are_classified(error, kind):
    assert classify(error) == kind


class Failing(ToolModel):
    def stream_chat(self, *args, **kwargs):
        raise RuntimeError('The native worker ran out of memory while answering')
        yield


def test_failed_and_interrupted_replies_carry_a_kind_in_chat_and_trace(tmp_path):
    p = Profile(tmp_path / 's.sqlite', Failing([]))
    try:
        sent, detail = p.chat('Hi')
        assert detail['messages'][-1]['status'] == 'failed' and detail['messages'][-1]['error_kind'] == 'out_of_memory'
        assert p.traces.message(p.caller, sent['assistant_message']['message_id'])['error']['kind'] == 'out_of_memory'
        with p.store.transaction() as db:
            db.execute("UPDATE messages SET status='streaming' WHERE id=?", (sent['assistant_message']['message_id'],))
    finally:
        p.close()
    p = Profile(tmp_path / 's.sqlite', ToolModel([]))
    try:
        trace = p.traces.message(p.caller, sent['assistant_message']['message_id'])
        assert trace['status'] == 'failed' and trace['error']['kind'] == 'interrupted'
    finally:
        p.close()


def test_session_trace_orders_messages_tools_and_artifacts_with_their_configurations(tmp_path):
    p = Profile(tmp_path / 's.sqlite', ToolModel([('', [TIME]), ('Done.', [])]))
    try:
        p.store.set_setting('assistant_tools', 'read_only')
        sent, detail = p.chat('Time please')
        trace = p.traces.session(p.caller, detail['conversation']['session_id'])
        SessionTrace.model_validate(trace, strict=False)
        assert [i['kind'] for i in trace['items']] == ['message', 'message', 'tool_call']
        tool = trace['items'][2]
        assert tool['parent_id'] == sent['assistant_message']['message_id'] and tool['configuration_sha256']
        assert {c['kind'] for c in trace['configurations']} == {'reply', 'tool'} and trace['event_count'] >= 6
        direct = p.chats.tools.call(p.caller, ToolCallRequest(idempotency_key=key(), tool='time.now'), background=False)
        tool_trace = p.traces.session(p.caller, direct['session_id'])
        assert tool_trace['title'] == 'Tool: Current date and time' and tool_trace['items'][0]['kind'] == 'tool_call'
        assert tool_trace['execution_locations'] == ['local_supervisor']
    finally:
        p.close()


def test_deletion_removes_traces_and_export_keeps_verified_configurations(tmp_path):
    p = Profile(tmp_path / 'a/s.sqlite', ToolModel([('Kept.', []), ('Gone.', [])]))
    try:
        kept, _ = p.chat('keep this'); gone, gdetail = p.chat('delete this')
        p.chats.deletion.delete_conversation(p.caller, gone['conversation_id'], DeleteHistoryRequest(idempotency_key=key()))
        assert not p.store.db.execute('SELECT 1 FROM message_traces WHERE message_id=?', (gone['assistant_message']['message_id'],)).fetchone()
        sha = p.traces.message(p.caller, kept['assistant_message']['message_id'])['configuration']['sha256']
        (tmp_path / 'out').mkdir()
        exported = p.chats.portability.export(p.caller, ExportRequest(directory=str(tmp_path / 'out')))
    finally:
        p.close()
    data = json.loads(Path(exported['path']).read_text())
    assert any(c['sha256'] == sha for c in data['data']['configurations'])
    q = Profile(tmp_path / 'b/s.sqlite', ToolModel([]))
    try:
        summary = q.chats.portability.inspect(q.caller, ImportInspectRequest(path=exported['path']))
        q.chats.portability.apply(q.caller, ImportRequest(path=exported['path'], expected_sha256=summary['file_sha256'], idempotency_key=key()))
        restored = q.traces.message(q.caller, kept['assistant_message']['message_id'])
        assert restored['configuration']['sha256'] == sha
    finally:
        q.close()


def test_tampered_configuration_records_are_not_imported(tmp_path):
    p = Profile(tmp_path / 'a/s.sqlite', ToolModel([('Kept.', [])]))
    try:
        kept, _ = p.chat('keep this')
        (tmp_path / 'out').mkdir()
        exported = p.chats.portability.export(p.caller, ExportRequest(directory=str(tmp_path / 'out')))
    finally:
        p.close()
    import hashlib
    envelope = json.loads(Path(exported['path']).read_text())
    for c in envelope['data']['configurations']:
        c['body_json'] = c['body_json'].replace('local_runtime', 'some_cloud')
    envelope['data_sha256'] = hashlib.sha256(json.dumps(envelope['data'], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    tampered = tmp_path / 'out/tampered.json'; tampered.write_text(json.dumps(envelope))
    q = Profile(tmp_path / 'b/s.sqlite', ToolModel([]))
    try:
        summary = q.chats.portability.inspect(q.caller, ImportInspectRequest(path=str(tampered)))
        q.chats.portability.apply(q.caller, ImportRequest(path=str(tampered), expected_sha256=summary['file_sha256'], idempotency_key=key()))
        assert q.store.db.execute('SELECT count(*) FROM configurations').fetchone()[0] == 0
        assert q.traces.message(q.caller, kept['assistant_message']['message_id'])['configuration'] is None
    finally:
        q.close()


def test_trace_api_routes(tmp_path):
    store = Store(tmp_path / 's.sqlite')
    client = TestClient(create_app(store, 'token', runtime=None))
    headers = {'Authorization': 'Bearer token', 'Host': '127.0.0.1'}
    with client:
        call = client.post('/v1/tools/calls', headers=headers, json={'idempotency_key': key(), 'tool': 'time.now', 'arguments': {}}).json()
        wait_for(lambda: client.get(f"/v1/tools/calls/{call['call_id']}", headers=headers).json(), lambda c: c['status'] == 'succeeded', 5)
        session = client.get(f"/v1/traces/sessions/{call['session_id']}", headers=headers)
        assert session.status_code == 200 and session.json()['items'][0]['kind'] == 'tool_call'
        sha = session.json()['configurations'][0]['sha256']
        Configuration.model_validate(client.get(f'/v1/traces/configurations/{sha}', headers=headers).json(), strict=False)
        assert client.get('/v1/traces/configurations/not-a-hash', headers=headers).status_code == 400
        assert client.get(f'/v1/traces/messages/{identifier()}', headers=headers).status_code == 404
        assert client.get(f"/v1/traces/sessions/{call['session_id']}", headers={'Host': '127.0.0.1'}).status_code == 401
    store.close()


@pytest.mark.skipif(not REAL, reason='Source-built native worker and prepared model weights are not present')
def test_real_reply_records_the_model_file_digest_and_measured_placement(tmp_path):
    store = Store(tmp_path / 's.sqlite')
    runtime = NativeRuntime(store, tmp_path / 'profile', models_dir=MODELS)
    chats = None
    try:
        runtime.request_start(); runtime.request_probe('qwen3:1.7b')
        wait_for(runtime.status, lambda s: s['state'] in ('ready', 'degraded', 'failed'), 240)
        chats = Conversations(store, runtime); caller = Caller(store.identity['user_id'], 'direct_ui')
        sent = chats.send(caller, SendMessage(idempotency_key=key(), content='Say hello in three words.'))
        wait_for(lambda: chats.detail(caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 120)
        trace = Traces(store, chats).message(caller, sent['assistant_message']['message_id'])
        runtime_part = trace['configuration']['body']['runtime']
        from fyp_supervisor.model_files import installed_records
        assert runtime_part['model']['name'] == 'qwen3:1.7b' and runtime_part['model']['sha256'] == installed_records(MODELS)['qwen3:1.7b']['sha256']
        assert runtime_part['engine'] == 'fyp-native' and runtime_part['compute'] in ('cpu', 'gpu') and runtime_part['context_tokens'] > 0
        assert runtime_part['backend_revision'] and runtime_part['architecture'] == 'qwen3'
        assert trace['context']['accounting_method'] == 'native_tokenizer' and trace['timings']['prompt_tokens'] == trace['context']['used_input_tokens']
    finally:
        if chats: chats.close()
        runtime.close(); store.close()
