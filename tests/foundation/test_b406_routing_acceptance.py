"""B406: capability-aware local model routing (FLG-003, FLG-045), Qwen3
reasoning control (FLG-015), relevant per-request tool subset selection
(FLG-055), missing-capability / strict-local / hosted-env refusal without
fabrication or external fallback (A03, A10), and interactive-first resource
arbitration with <1s control responsiveness (A16), closing M4 acceptance.
"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import pytest
from fastapi.testclient import TestClient

from pydantic import ValidationError

from fyp_contracts.models import (
    AttachmentHint,
    CustomizationUpdateRequest,
    HarnessRunRequest,
    MessageTrace,
    RoutingOverview,
    RuntimeStatus,
    SendMessage,
    StartCheck,
    ToolOwnerAction,
    WorkspaceRegisterRequest,
    identifier,
    strip_prefix,
)
from fyp_supervisor import fileworks
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations, NotReady
from fyp_supervisor.jobs import Jobs
from fyp_supervisor.native_runtime import NativeRuntime, default_backend
from fyp_supervisor.policy import Caller
from fyp_supervisor.routing import model_qualification, resolve_thinking, route_tools, routing_overview
from fyp_supervisor.store import Store
from fyp_supervisor.traces import Traces
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import wait_for
from test_b405_customization_harness import ApiToolModel, SlowGateModel

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / '.local/m0/models'
REAL = default_backend().joinpath('fyp-inference').is_file() and MODELS.is_dir()
CONFINED, WHY = fileworks.sandbox_status(force=True)
needs_sandbox = pytest.mark.skipif(not CONFINED, reason=f'System sandbox unavailable: {WHY}')


def key():
    return 'k_' + identifier().replace('-', '')


class FakeQualifiedRuntime(ApiToolModel):
    def __init__(self, script, *, active='qwen3:0.6b', installed=('qwen3:0.6b', 'qwen3:1.7b'), probe_passed=True, profile=None):
        super().__init__(script, profile=profile)
        self.model = active
        self._installed = list(installed)
        self._probe_passed = probe_passed
        self.supports_thinking = True

    def status(self):
        return {
            'state': 'ready' if self.model else 'stopped',
            'installed_models': list(self._installed),
            'tool_format': 'qwen3_json' if self.model else None,
            'tool_probe': {'model': self.model, 'passed': self._probe_passed, 'seconds': 0.2} if self.model else None,
        }

    def generation_target(self):
        return {'model': self.model, 'backend': 'fyp-native'} if self.model else None

    def tool_support(self, model):
        return 'qwen3_json' if (model and self._probe_passed) else None

    def configuration(self):
        return {'architecture': 'qwen3'}


def test_flg003_and_flg045_qualification_separates_format_probe_from_task_qualification(tmp_path):
    store = Store(tmp_path / 's.sqlite')
    store.set_setting('assistant_tools', 'read_only')
    rt = FakeQualifiedRuntime([], active='qwen3:0.6b', installed=('qwen3:0.6b', 'qwen3:1.7b', 'qwen3:4b', 'custom-import:q4'))
    chats = Conversations(store, rt)
    try:
        ov = routing_overview(store, rt, chats.tools, arbitrator=chats.arbitrator)
        RoutingOverview.model_validate(ov, strict=False)

        active = ov['active']
        assert active['model'] == 'qwen3:0.6b'
        assert active['tool_format_ready'] is True
        assert active['task_qualified'] is False
        assert active['tier'] == 'format_only_unqualified'
        assert active['recommended_alternatives'] == ['qwen3:1.7b']
        assert active['warning'] and 'qwen3:1.7b' in active['warning']

        by_name = {q['model']: q for q in ov['installed_qualifications']}
        assert by_name['qwen3:1.7b']['task_qualified'] is True and by_name['qwen3:1.7b']['tier'] == 'qualified'
        assert by_name['qwen3:1.7b']['warning'] is None
        assert by_name['qwen3:4b']['task_qualified'] is False and by_name['qwen3:4b']['tier'] == 'unverified'
        assert by_name['custom-import:q4']['task_qualified'] is False and by_name['custom-import:q4']['tier'] == 'imported_unverified'
    finally:
        chats.close()
        store.close()


@needs_sandbox
def test_flg055_tool_subset_routing_cuts_irrelevant_families_while_honoring_explicit_and_skill_constraints(tmp_path):
    store = Store(tmp_path / 'profile/s.sqlite')
    store.set_setting('assistant_tools', 'read_only')
    store.set_setting('assistant_browser', 'on')
    rt = FakeQualifiedRuntime([], active='qwen3:1.7b', profile=tmp_path / 'profile')
    chats = Conversations(store, rt)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    work_root = tmp_path / 'workspace'
    (work_root / 'notes').mkdir(parents=True)
    (work_root / 'notes/plan.md').write_text('hello\n')
    work = Workspaces(store, batch_size=64, reconcile_interval=3600)
    try:
        reg = work.register(caller, WorkspaceRegisterRequest(name='W406', root_path=str(work_root)))
        for _ in range(300):
            work.step()
            cov = work.coverage(caller, reg['project_id'])
            if cov['registration_state'] == 'ready' and cov['scan_pending_count'] == 0:
                break
        folder_id = next(strip_prefix(f['folder_id'], 'folder') for f in cov['folders'] if f['relative_path'] == 'notes')
        scope = {'project_id': reg['project_id'], 'folder_id': folder_id}

        # 1. Plain conversational prompts -> only core lightweight tools (time.now, memory.search) selected out of all eligible tools!
        for plain_prompt in ('Explain photosynthesis in two short sentences.', 'What day of the week is it today?'):
            selected_chat, meta_chat = route_tools(store, chats.tools, scope, plain_prompt)
            assert meta_chat['mode'] == 'auto'
            assert selected_chat == {'time.now', 'memory.search'}
            assert meta_chat['eligible_count'] >= 8 and meta_chat['omitted_count'] == meta_chat['eligible_count'] - 2

        # 2. Read-only workspace question -> core + files.read/files.search, omitting files.write, shell.*, web.read, browser.*
        selected_read, _ = route_tools(store, chats.tools, scope, 'Read notes/plan.md and summarize its contents')
        assert selected_read == {'time.now', 'memory.search', 'files.read', 'files.search'}

        # 3. Write intent -> adds files.write
        selected_write, _ = route_tools(store, chats.tools, scope, 'Create a new file summary.md in this folder')
        assert 'files.write' in selected_write and 'files.read' in selected_write
        assert not any(n.startswith('browser.') for n in selected_write)

        # 4. Explicit wire name in prompt -> honors explicit tool mention
        selected_explicit, _ = route_tools(store, chats.tools, scope, 'Please call web_read on https://example.com')
        assert 'web.read' in selected_explicit

        # 5. mode='all' -> offers every eligible tool without filtering
        store.set_setting('tool_routing', 'all')
        selected_all, meta_all = route_tools(store, chats.tools, scope, 'What day is it?')
        assert selected_all is None and meta_all['mode'] == 'all' and meta_all['omitted_count'] == 0

        # 6. Skill tool restriction -> route_tools offers the active restricted skill's allowed_tools (even without workspace keywords) and never offers tools outside it
        store.set_setting('tool_routing', 'auto')
        builtin = chats.customizations.state(caller)['current']['skills'][0]
        chats.customizations.update(
            caller,
            CustomizationUpdateRequest(
                idempotency_key=key(),
                skills=[
                    builtin,
                    {
                        'id': 'strict_read',
                        'name': 'Strict read',
                        'description': 'Only files.read allowed.',
                        'instructions': 'Read files only.',
                        'allowed_tools': ['files.read'],
                        'restrict_to_allowed_tools': True,
                        'enabled': True,
                    },
                ],
            ),
        )
        snap = chats.customizations.snapshot_for(store.db)
        selected_skill, meta_skill = route_tools(store, chats.tools, scope, 'Read plan.md and write out.md', custom_snapshot=snap)
        assert selected_skill == {'files.read'} and meta_skill['eligible_count'] == 1
        selected_skill_plain, _ = route_tools(store, chats.tools, scope, 'Follow the active skill.', custom_snapshot=snap)
        assert selected_skill_plain == {'files.read'}
    finally:
        work.close()
        chats.close()
        store.close()


def test_a03_and_a10_missing_capabilities_context_overflow_and_hosted_env_never_fabricate_or_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-hosted-secret-must-be-ignored')
    monkeypatch.setenv('GEMINI_API_KEY', 'AIza-hosted-secret-must-be-ignored')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-ant-hosted-secret-must-be-ignored')

    rt = FakeQualifiedRuntime([('Should never be called for missing capabilities.', [])], active='qwen3:1.7b', profile=tmp_path / 'profile')
    store = Store(tmp_path / 'profile/s.sqlite')
    chats = Conversations(store, rt)
    traces = Traces(store, chats)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        ov = routing_overview(store, rt, chats.tools, arbitrator=chats.arbitrator)
        assert set(ov['ignored_external_env']) >= {'OPENAI_API_KEY', 'GEMINI_API_KEY', 'ANTHROPIC_API_KEY'}

        # 1. Image attachment, inline base64 image URI, and visual inspection prompt all fail closed with missing_capability,
        # zero fabricated content, and zero model or network invocations!
        cases = [
            SendMessage(idempotency_key=key(), content='What does this receipt say?', attachments=[{'kind': 'image', 'media_type': 'image/png', 'name': 'receipt.png'}]),
            SendMessage(idempotency_key=key(), content='Inspect data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA'),
            SendMessage(idempotency_key=key(), content='Please OCR and describe screenshot.png in detail.'),
        ]
        for req in cases:
            sent = chats.send(caller, req)
            detail = wait_for(
                lambda: chats.detail(caller.user_id, sent['conversation_id']),
                lambda d: d['messages'][-1]['status'] in ('complete', 'failed'),
                10,
            )
            msg = detail['messages'][-1]
            assert msg['status'] == 'failed'
            assert msg['content'] == ''
            assert msg['error_kind'] == 'missing_capability'
            assert 'text' in msg['error'].lower() and 'external' in msg['error'].lower()
            tr = traces.message(caller, sent['assistant_message']['message_id'])
            assert tr['error']['kind'] == 'missing_capability'
            assert any(e['kind'] == 'capability.missing' for e in tr['events'])
        assert rt.requests == []

        # 2. Context budget overflow fails cleanly with error_kind == 'context_budget' and actionable local guidance.
        store.set_setting('context_tokens', '512')
        big = chats.send(caller, SendMessage(idempotency_key=key(), content='word ' * 400))
        big_detail = wait_for(
            lambda: chats.detail(caller.user_id, big['conversation_id']),
            lambda d: d['messages'][-1]['status'] in ('complete', 'failed'),
            10,
        )
        assert big_detail['messages'][-1]['status'] == 'failed'
        assert big_detail['messages'][-1]['error_kind'] == 'context_budget'

        # 3. Unavailable local engine refuses cleanly with local model guidance and explicit hosted-env ignore notice.
        rt.model = None
        with pytest.raises(NotReady) as exc_info:
            chats.send(caller, SendMessage(idempotency_key=key(), content='Hello while offline'))
        err_text = str(exc_info.value)
        assert 'qwen3:1.7b' in err_text
        assert 'OPENAI_API_KEY' in err_text or 'GEMINI_API_KEY' in err_text
        assert 'never falls back to hosted APIs' in err_text
    finally:
        chats.close()
        store.close()


def test_multi_round_tool_continuation_survives_dense_retrieved_evidence(tmp_path):
    """Regression: when many prior sessions match FTS5 retrieval, Round 1 tool
    continuation (assistant tool_calls + tool result) must still fit count + max_tokens <= n_ctx.
    """
    class StrictCtxRuntime(FakeQualifiedRuntime):
        def stream_chat(self, target, messages, cancel, *, max_tokens=512, holder=None, tools=None, think=False):
            prompt_n, actual_ctx = self.count_chat(target, messages, cancel, tools=tools, think=think)
            if prompt_n + max_tokens > actual_ctx:
                raise RuntimeError('Conversation exceeds the configured token context budget')
            yield from super().stream_chat(target, messages, cancel, max_tokens=max_tokens, holder=holder, tools=tools, think=think)

    script = [('Noted ' + str(i) + '.', []) for i in range(14)] + [
        ('', [{'type': 'function', 'function': {'name': 'time_now', 'arguments': {}}}]),
        ('It is Wednesday.', []),
    ]
    rt = StrictCtxRuntime(script, active='qwen3:1.7b', profile=tmp_path / 'profile')
    store = Store(tmp_path / 'profile/s.sqlite')
    store.set_setting('context_tokens', '4096')
    store.set_setting('assistant_tools', 'read_only')
    chats = Conversations(store, rt)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        for i in range(14):
            sent = chats.send(caller, SendMessage(idempotency_key=key(), content=f'weekday note {i} ' + 'weekday detail ' * 35))
            wait_for(lambda: chats.detail(caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] == 'complete', 10)
        asked = chats.send(caller, SendMessage(idempotency_key=key(), content='Use the time_now tool to tell me what weekday it is today.'))
        detail = wait_for(
            lambda: chats.detail(caller.user_id, asked['conversation_id']),
            lambda d: d['messages'][-1]['status'] in ('complete', 'failed'),
            10,
        )
        reply = detail['messages'][-1]
        assert reply['status'] == 'complete', reply
        assert reply['content'] == 'It is Wednesday.'
        assert any(t['tool'] == 'time.now' and t['status'] == 'succeeded' for t in reply['tools_used'])
    finally:
        chats.close()
        store.close()


def test_traces_classify_avoids_false_positive_missing_capability_while_catching_multimodal_refusals(tmp_path):
    from fyp_supervisor.routing import MissingCapabilityError, check_missing_capabilities
    from fyp_supervisor.traces import classify

    # Ordinary engine/file errors mentioning 'audio', 'video', or 'image' must NOT be misclassified as missing_capability.
    assert classify('Engine failed while decoding audio buffer') == 'engine_error'
    assert classify('Corrupt disk image encountered during read') == 'engine_error'
    assert classify('Video memory driver error') == 'engine_error'

    # Genuine multimodal refusals from check_missing_capabilities (vision, audio, video) must classify as missing_capability.
    rt = FakeQualifiedRuntime([], active='qwen3:1.7b', profile=tmp_path / 'profile')
    store = Store(tmp_path / 'profile/s.sqlite')
    try:
        for prompt in (
            'Please inspect diagram.png and summarize it.',
            'Please transcribe recording.mp3 into bullet points.',
            'Please summarize clip.mp4 timestamps.',
        ):
            with pytest.raises(MissingCapabilityError) as exc_info:
                check_missing_capabilities(store, rt, prompt, model_name='qwen3:1.7b')
            assert classify(str(exc_info.value)) == 'missing_capability', str(exc_info.value)
    finally:
        store.close()


def test_chat_cancellation_and_midstream_failure_persist_partial_streamed_reasoning(tmp_path):
    class StreamingReasoningRuntime(FakeQualifiedRuntime):
        def __init__(self, profile: Path):
            super().__init__([], active='qwen3:1.7b', profile=profile)
            self.call_index = 0
            self.entered = threading.Event()

        def stream_chat(self, target, messages, cancel, *, max_tokens=512, holder=None, tools=None, think=False):
            idx = self.call_index
            self.call_index += 1
            if idx == 0:
                yield {'message': {'content': '', 'reasoning': 'Checking invariant A; '}, 'done': False}
                yield {'message': {'content': '', 'reasoning': 'checking invariant B before stop'}, 'done': False}
                self.entered.set()
                deadline = time.monotonic() + 10.0
                while not cancel.is_set() and time.monotonic() < deadline:
                    time.sleep(0.02)
                yield {'done': True, 'cancelled': True, 'eval_count': 8, 'prompt_tokens': 20}
            else:
                yield {'message': {'content': '', 'reasoning': 'Partial thought before worker crash'}, 'done': False}
                yield {'error': 'Local worker crashed mid-turn', 'done': True}

    rt = StreamingReasoningRuntime(tmp_path / 'profile')
    store = Store(tmp_path / 'profile/s.sqlite')
    store.set_setting('reasoning_mode', 'on')
    chats = Conversations(store, rt)
    traces = Traces(store, chats)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        # 1. Cancelled mid-thinking: visible content stays empty, partial reasoning_text is saved in message_traces
        sent1 = chats.send(caller, SendMessage(idempotency_key=key(), content='Prove this step by step.'))
        assert rt.entered.wait(timeout=10.0)
        chats.cancel(caller, sent1['assistant_message']['message_id'])
        d1 = wait_for(
            lambda: chats.detail(caller.user_id, sent1['conversation_id']),
            lambda d: d['messages'][-1]['status'] == 'cancelled',
            10,
        )
        assert d1['messages'][-1]['content'] == ''
        tr1 = traces.message(caller, sent1['assistant_message']['message_id'])
        assert tr1['reasoning_text'] == 'Checking invariant A; checking invariant B before stop'

        # 2. Failed mid-thinking: error recorded, partial reasoning_text still saved in message_traces
        sent2 = chats.send(caller, SendMessage(idempotency_key=key(), content='Second proof attempt.'))
        d2 = wait_for(
            lambda: chats.detail(caller.user_id, sent2['conversation_id']),
            lambda d: d['messages'][-1]['status'] == 'failed',
            10,
        )
        tr2 = traces.message(caller, sent2['assistant_message']['message_id'])
        assert tr2['reasoning_text'] == 'Partial thought before worker crash'
    finally:
        chats.close()
        store.close()


@needs_sandbox
def test_a16_interactive_arbitration_defers_background_work_and_keeps_controls_subsecond(tmp_path):
    gate_model = SlowGateModel(
        [('Interactive priority reply.', []), ('Deferred background delegated reply.', [])],
        profile=tmp_path / 'profile',
    )
    store = Store(tmp_path / 'profile/s.sqlite')
    token = 'tok_b406_arb'
    headers = {'Authorization': f'Bearer {token}'}
    with TestClient(create_app(store, token, runtime=gate_model), base_url='http://127.0.0.1') as client:
        # 1. Start an interactive chat turn that holds the priority slot.
        send_res = client.post('/v1/messages', headers=headers, json={'idempotency_key': key(), 'content': 'Interactive question'})
        assert send_res.status_code == 202
        msg_id = send_res.json()['assistant_message']['message_id']
        conv_id = send_res.json()['conversation_id']
        assert gate_model.entered.wait(timeout=5.0)

        # 2. Submit two background local checks and a background delegated harness run while interactive chat is active.
        job_res = client.post('/v1/commands/check', headers=headers, json={'idempotency_key': key(), 'steps': 3, 'delay_ms': 50})
        assert job_res.status_code == 202
        job_id = job_res.json()['job_id']

        cancel_job_res = client.post('/v1/commands/check', headers=headers, json={'idempotency_key': key(), 'steps': 3, 'delay_ms': 50})
        assert cancel_job_res.status_code == 202
        cancel_job_id = cancel_job_res.json()['job_id']

        harn_res = client.post(
            '/v1/harness/runs',
            headers=headers,
            json={'idempotency_key': key(), 'prompt': 'Background delegated work', 'allow_tools': False, 'background': True},
        )
        assert harn_res.status_code == 202
        run_id = harn_res.json()['run_id']

        # Wait until Arbitrator records background deferral while interactive chat is running.
        arb = wait_for(
            lambda: client.get('/v1/routing', headers=headers).json()['arbitration'],
            lambda a: a['interactive_active'] == 1 and a['deferrals_count'] >= 1,
            5.0,
        )
        assert arb['priority_policy'] == 'interactive_first'
        assert arb['state'] == 'interactive_preempting'
        assert len(arb['background_deferred']) >= 1

        # Verify /v1/health, /v1/routing, and job cancellation stay sub-second while interactive generation is busy, and job progress stays 0!
        t0 = time.monotonic()
        h = client.get('/v1/health', headers=headers)
        t_health = time.monotonic() - t0
        assert h.status_code == 200 and t_health < 1.0
        job_now = next(j for j in client.get('/v1/jobs', headers=headers).json()['jobs'] if j['job_id'] == job_id)
        assert job_now['progress'] == 0

        t_c0 = time.monotonic()
        c_res = client.post(f'/v1/jobs/{cancel_job_id}/cancel', headers=headers)
        t_c = time.monotonic() - t_c0
        assert c_res.status_code == 200 and t_c < 1.0 and c_res.json()['status'] in ('cancelled', 'cancel_requested')

        # 3. Release interactive generation; once interactive chat settles, deferred background work automatically completes!
        gate_model.release.set()
        wait_for(
            lambda: client.get(f'/v1/conversations/{conv_id}', headers=headers).json(),
            lambda d: d['messages'][-1]['status'] == 'complete',
            10.0,
        )
        settled_job = wait_for(
            lambda: next(j for j in client.get('/v1/jobs', headers=headers).json()['jobs'] if j['job_id'] == job_id),
            lambda j: j['status'] == 'completed',
            10.0,
        )
        assert settled_job['progress'] == 3
        settled_harn = wait_for(
            lambda: client.get(f'/v1/harness/runs/{run_id}', headers=headers).json(),
            lambda r: r['status'] == 'completed',
            20.0,
        )
        assert settled_harn['status'] == 'completed'
        final_arb = client.get('/v1/routing', headers=headers).json()['arbitration']
        assert final_arb['state'] == 'idle' and final_arb['deferrals_count'] >= 1
    store.close()


def test_attachment_hint_contract_and_truncated_utf8_stream_safety(tmp_path):
    import io
    import queue

    # 1. AttachmentHint enforces strict typed metadata and rejects untyped extra keys or negative sizes.
    valid_msg = SendMessage(
        idempotency_key=key(),
        content='Inspect this receipt.',
        attachments=[{'kind': 'image', 'name': 'receipt.png', 'media_type': 'image/png', 'byte_size': 2048}],
    )
    assert isinstance(valid_msg.attachments[0], AttachmentHint)
    assert valid_msg.attachments[0].kind == 'image' and valid_msg.attachments[0].byte_size == 2048

    with pytest.raises(ValidationError):
        SendMessage(
            idempotency_key=key(),
            content='Untyped attachment payload must fail closed.',
            attachments=[{'arbitrary_untyped_key': [1, 2, 3]}],
        )
    with pytest.raises(ValidationError):
        AttachmentHint(kind='image', name='bad.png', byte_size=-1)

    # 2. NativeRuntime.stream_chat handles incomplete trailing multi-byte UTF-8 sequences (e.g. truncated em-dash \xe2\x80)
    # on max_tokens or cancellation without raising UnicodeDecodeError.
    store = Store(tmp_path / 'utf8_profile/canonical.sqlite')
    rt = NativeRuntime(store, tmp_path / 'utf8_profile', models_dir=tmp_path / 'empty_models')
    try:
        class _FakeProc:
            pid = 424242
            stdin = io.BytesIO()
            def poll(self):
                return None

        q = queue.Queue()
        # 'Step —' where '—' (\xe2\x80\x94) is truncated mid-codepoint to \xe2\x80
        q.put(json.dumps({'reasoning_hex': (b'Step ' + b'\xe2\x80').hex()}))
        q.put(json.dumps({'piece_hex': (b'Answer ' + b'\xe2\x80').hex()}))
        q.put(json.dumps({'done': True, 'cancelled': True, 'eval_count': 4, 'prompt_tokens': 10, 'reasoning': 'Step \ufffd'}))
        with rt.lock:
            rt.process = _FakeProc()
            rt.lines = q
            rt.model = 'qwen3:1.7b'
        chunks = list(
            rt.stream_chat(
                {'model': 'qwen3:1.7b', 'worker_pid': 424242},
                [{'role': 'user', 'content': 'Hi'}],
                threading.Event(),
                max_tokens=4,
                think=True,
            )
        )
        streamed_r = ''.join((c.get('message') or {}).get('reasoning', '') for c in chunks)
        streamed_c = ''.join((c.get('message') or {}).get('content', '') for c in chunks)
        assert streamed_r == 'Step \ufffd'
        assert streamed_c == 'Answer \ufffd'
        assert chunks[-1].get('done') is True
    finally:
        with rt.lock:
            rt.process = None
            rt.lines = None
        rt.close()
        store.close()


@pytest.mark.skipif(not REAL or not CONFINED, reason='Built native worker, local Qwen3 weights, or bubblewrap not present')
def test_real_qwen3_routing_thinking_tool_subsets_arbitration_and_m4_acceptance(tmp_path):
    store = Store(tmp_path / 'profile/canonical.sqlite')
    store.set_setting('assistant_tools', 'read_only')
    store.set_setting('assistant_browser', 'on')
    runtime = NativeRuntime(store, tmp_path / 'profile', models_dir=MODELS)
    chats = Conversations(store, runtime)
    jobs = Jobs(store, customizations=chats.customizations, arbitrator=chats.arbitrator)
    jobs.start()
    traces = Traces(store, chats)
    work = Workspaces(store, batch_size=64, reconcile_interval=3600)
    caller = Caller(store.identity['user_id'], 'direct_ui')

    work_root_notools = tmp_path / 'workspace_notools'
    (work_root_notools / 'notes').mkdir(parents=True)
    (work_root_notools / 'notes/plan.md').write_text('Release milestone token: ORBIT406\nOwner: local\n')

    work_root_all = tmp_path / 'workspace_all'
    (work_root_all / 'notes').mkdir(parents=True)
    (work_root_all / 'notes/plan.md').write_text('Release milestone token: ORBIT406\nOwner: local\n')

    work_root_auto = tmp_path / 'workspace_auto'
    (work_root_auto / 'notes').mkdir(parents=True)
    (work_root_auto / 'notes/plan.md').write_text('Release milestone token: ORBIT406\nOwner: local\n')

    try:
        reg_notools = work.register(caller, WorkspaceRegisterRequest(name='M4AcceptanceNoTools', root_path=str(work_root_notools)))
        project_notools = reg_notools['project_id']
        reg_all = work.register(caller, WorkspaceRegisterRequest(name='M4AcceptanceAll', root_path=str(work_root_all)))
        project_all = reg_all['project_id']
        reg_auto = work.register(caller, WorkspaceRegisterRequest(name='M4AcceptanceAuto', root_path=str(work_root_auto)))
        project_auto = reg_auto['project_id']
        for _ in range(500):
            work.step()
            cov_notools = work.coverage(caller, project_notools)
            cov_all = work.coverage(caller, project_all)
            cov_auto = work.coverage(caller, project_auto)
            if (
                cov_notools['registration_state'] == 'ready'
                and cov_notools['scan_pending_count'] == 0
                and cov_all['registration_state'] == 'ready'
                and cov_all['scan_pending_count'] == 0
                and cov_auto['registration_state'] == 'ready'
                and cov_auto['scan_pending_count'] == 0
            ):
                break
        notes_notools = next(strip_prefix(f['folder_id'], 'folder') for f in cov_notools['folders'] if f['relative_path'] == 'notes')
        notes_all = next(strip_prefix(f['folder_id'], 'folder') for f in cov_all['folders'] if f['relative_path'] == 'notes')
        notes_auto = next(strip_prefix(f['folder_id'], 'folder') for f in cov_auto['folders'] if f['relative_path'] == 'notes')

        # ----- Step A: FLG-003 & FLG-045 on real qwen3:0.6b vs qwen3:1.7b -----
        runtime.request_start()
        runtime.request_probe('qwen3:0.6b')
        st_06 = wait_for(
            runtime.status,
            lambda s: s['state'] in ('ready', 'degraded', 'failed') and (s.get('probe') or {}).get('model') == 'qwen3:0.6b' and s.get('tool_probe'),
            240,
        )
        RuntimeStatus.model_validate(st_06, strict=False)
        assert st_06['state'] == 'ready' and st_06['tool_probe']['passed'] is True
        ov_06 = routing_overview(store, runtime, chats.tools, arbitrator=chats.arbitrator)
        RoutingOverview.model_validate(ov_06, strict=False)
        assert ov_06['active']['model'] == 'qwen3:0.6b'
        assert ov_06['active']['tool_format_ready'] is True
        assert ov_06['active']['task_qualified'] is False
        assert ov_06['active']['tier'] == 'format_only_unqualified'
        assert 'qwen3:1.7b' in ov_06['active']['recommended_alternatives']
        assert ov_06['active']['warning']

        # Switch to task-qualified qwen3:1.7b
        runtime.request_probe('qwen3:1.7b')
        st_17 = wait_for(
            runtime.status,
            lambda s: s['state'] == 'ready' and (s.get('probe') or {}).get('model') == 'qwen3:1.7b' and (s.get('tool_probe') or {}).get('model') == 'qwen3:1.7b',
            240,
        )
        assert st_17['tool_probe']['passed'] is True
        ov_17 = routing_overview(store, runtime, chats.tools, arbitrator=chats.arbitrator)
        assert ov_17['active']['model'] == 'qwen3:1.7b'
        assert ov_17['active']['tool_format_ready'] is True
        assert ov_17['active']['task_qualified'] is True
        assert ov_17['active']['tier'] == 'qualified'
        assert ov_17['active']['warning'] is None

        # ----- Step B: FLG-015 Qwen3 reasoning control (off vs on vs auto) -----
        store.set_setting('assistant_tools', 'off')
        store.set_setting('reasoning_mode', 'off')
        s_off = chats.send(caller, SendMessage(idempotency_key=key(), content='What is the capital of France? Reply with one word.'))
        d_off = wait_for(lambda: chats.detail(caller.user_id, s_off['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 120)
        r_off = d_off['messages'][-1]
        assert r_off['status'] == 'complete' and 'paris' in r_off['content'].lower(), r_off
        assert '<think>' not in r_off['content'] and '</think>' not in r_off['content']
        tr_off = traces.message(caller, s_off['assistant_message']['message_id'])
        MessageTrace.model_validate(tr_off, strict=False)
        assert tr_off['timings']['prompt_tokens'] == tr_off['context']['used_input_tokens']
        assert not tr_off['reasoning_text']
        assert tr_off['configuration']['body']['routing']['thinking']['enabled'] is False
        assert tr_off['configuration']['body']['runtime']['reasoning'] == 'off'

        store.set_setting('reasoning_mode', 'on')
        s_on = chats.send(caller, SendMessage(idempotency_key=key(), content='If x + 5 = 12, what is 3 * x? Keep your reasoning brief and state the final number.'))
        d_on = wait_for(lambda: chats.detail(caller.user_id, s_on['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 180)
        r_on = d_on['messages'][-1]
        assert r_on['status'] == 'complete' and '21' in r_on['content'], r_on
        assert '<think>' not in r_on['content'] and '</think>' not in r_on['content']
        tr_on = traces.message(caller, s_on['assistant_message']['message_id'])
        MessageTrace.model_validate(tr_on, strict=False)
        assert tr_on['timings']['prompt_tokens'] == tr_on['context']['used_input_tokens']
        assert tr_on['reasoning_text'] and len(tr_on['reasoning_text'].strip()) > 0
        assert tr_on['configuration']['body']['routing']['thinking']['enabled'] is True
        assert tr_on['configuration']['body']['runtime']['reasoning'] == 'on'
        assert tr_on['configuration']['sha256'] != tr_off['configuration']['sha256']

        store.set_setting('reasoning_mode', 'auto')
        en_simple, meta_simple = resolve_thinking(store, runtime, 'qwen3:1.7b', 'Say hello.')
        en_complex, meta_complex = resolve_thinking(store, runtime, 'qwen3:1.7b', 'Prove step by step why the sum of two even integers is even.')
        assert en_simple is False and meta_simple['reason'] == 'direct_response_preferred'
        assert en_complex is True and meta_complex['reason'] == 'complex_reasoning_detected'

        # Verify native worker.cpp incremental reasoning_hex streaming and clean unclosed-<think> handling under tight max_tokens=16.
        trunc_cancel = threading.Event()
        trunc_target = runtime.generation_target()
        streamed_reasoning = []
        streamed_visible = []
        trunc_done = {}
        for chunk in runtime.stream_chat(
            trunc_target,
            [{'role': 'system', 'content': 'Think carefully.'}, {'role': 'user', 'content': 'Prove step by step that sqrt(2) is irrational.'}],
            trunc_cancel,
            holder={},
            max_tokens=16,
            think=True,
        ):
            msg_part = chunk.get('message') or {}
            if msg_part.get('reasoning'):
                streamed_reasoning.append(msg_part['reasoning'])
            if msg_part.get('content'):
                streamed_visible.append(msg_part['content'])
            if chunk.get('done'):
                trunc_done = chunk
        assert len(streamed_reasoning) >= 1 and ''.join(streamed_reasoning).strip()
        assert '<think' not in ''.join(streamed_visible)
        assert (trunc_done.get('reasoning') or '').strip() == ''.join(streamed_reasoning).strip()

        # ----- Step C: FLG-055 tool subset routing (without tools vs all vs auto) measurements on real qwen3:1.7b -----
        store.set_setting('reasoning_mode', 'off')
        store.set_setting('assistant_tools', 'off')
        t0_notools = time.monotonic()
        s_notools = chats.send(
            caller,
            SendMessage(
                idempotency_key=key(),
                project_id=project_notools,
                folder_id=notes_notools,
                content='Read plan.md and state the exact release milestone token.',
            ),
        )
        d_notools = wait_for(lambda: chats.detail(caller.user_id, s_notools['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 120)
        sec_notools = round(time.monotonic() - t0_notools, 3)
        r_notools = d_notools['messages'][-1]
        assert r_notools['status'] == 'complete' and 'ORBIT406' not in r_notools['content'], r_notools
        tr_notools = traces.message(caller, s_notools['assistant_message']['message_id'])
        assert len(tr_notools['tool_calls']) == 0 and tr_notools['context']['framing_tokens'] == 0

        store.set_setting('assistant_tools', 'read_only')

        store.set_setting('tool_routing', 'all')
        t0_all = time.monotonic()
        s_all = chats.send(
            caller,
            SendMessage(
                idempotency_key=key(),
                project_id=project_all,
                folder_id=notes_all,
                content='Read plan.md and state the exact release milestone token.',
            ),
        )
        d_all = wait_for(lambda: chats.detail(caller.user_id, s_all['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 180)
        sec_all = round(time.monotonic() - t0_all, 3)
        r_all = d_all['messages'][-1]
        assert r_all['status'] == 'complete' and 'ORBIT406' in r_all['content'], r_all
        tr_all = traces.message(caller, s_all['assistant_message']['message_id'])
        assert len(tr_all['tool_calls']) >= 1

        store.set_setting('tool_routing', 'auto')
        t0_auto = time.monotonic()
        s_auto = chats.send(
            caller,
            SendMessage(
                idempotency_key=key(),
                project_id=project_auto,
                folder_id=notes_auto,
                content='Read plan.md and state the exact release milestone token.',
            ),
        )
        d_auto = wait_for(lambda: chats.detail(caller.user_id, s_auto['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 180)
        sec_auto = round(time.monotonic() - t0_auto, 3)
        r_auto = d_auto['messages'][-1]
        assert r_auto['status'] == 'complete' and 'ORBIT406' in r_auto['content'], r_auto
        tr_auto = traces.message(caller, s_auto['assistant_message']['message_id'])
        assert len(tr_auto['tool_calls']) >= 1

        tokens_all = tr_all['timings']['prompt_tokens']
        tokens_auto = tr_auto['timings']['prompt_tokens']
        framing_all = tr_all['context']['framing_tokens']
        framing_auto = tr_auto['context']['framing_tokens']
        saved_tokens = tokens_all - tokens_auto
        saved_framing = framing_all - framing_auto
        assert saved_framing >= 800 and saved_tokens >= 800, (tokens_all, tokens_auto, framing_all, framing_auto)

        # ----- Step D: A16 sub-second status & cancel while real qwen3:1.7b is streaming + background preemption -----
        store.set_setting('personal_fact_extraction', 'on')
        chats.memory.start()
        s_busy = chats.send(
            caller,
            SendMessage(
                idempotency_key=key(),
                content='I live in Lahore. Write a detailed 200-word explanation of how binary search works.',
            ),
        )
        # Wait until streaming begins or worker is actively generating
        wait_for(
            lambda: chats.detail(caller.user_id, s_busy['conversation_id']),
            lambda d: d['messages'][-1]['status'] in ('streaming', 'complete'),
            60,
        )
        # Queue a background synthetic check while inference is busy
        bg_job = jobs.create(caller, StartCheck(idempotency_key=key(), steps=3, delay_ms=50))

        t_status0 = time.monotonic()
        live_status = runtime.status()
        status_latency = round(time.monotonic() - t_status0, 4)
        assert status_latency < 1.0 and live_status['arbitration']['priority_policy'] == 'interactive_first'

        t_cancel0 = time.monotonic()
        chats.cancel(caller, s_busy['assistant_message']['message_id'])
        cancel_latency = round(time.monotonic() - t_cancel0, 4)
        assert cancel_latency < 1.0

        d_busy = wait_for(
            lambda: chats.detail(caller.user_id, s_busy['conversation_id']),
            lambda d: d['messages'][-1]['status'] in ('cancelled', 'complete'),
            30,
        )
        assert d_busy['messages'][-1]['status'] in ('cancelled', 'complete')
        settled_bg = wait_for(
            lambda: next(j for j in jobs.list() if j['job_id'] == bg_job['job_id']),
            lambda j: j['status'] == 'completed',
            15,
        )
        assert settled_bg['status'] == 'completed'

        if os.environ.get('FYP_WRITE_EVIDENCE') == '1':
            evidence = {
                'task': 'B406',
                'qualifications': {
                    'qwen3:0.6b': ov_06['active'],
                    'qwen3:1.7b': ov_17['active'],
                },
                'reasoning_control_flg015': {
                    'off': {
                        'prompt_tokens': tr_off['timings']['prompt_tokens'],
                        'used_input_tokens': tr_off['context']['used_input_tokens'],
                        'output_tokens': tr_off['timings']['output_tokens'],
                        'seconds': tr_off['timings']['seconds'],
                        'reasoning_chars': len(tr_off['reasoning_text'] or ''),
                        'visible_answer': r_off['content'][:160],
                        'configuration_sha256': tr_off['configuration']['sha256'],
                    },
                    'on': {
                        'prompt_tokens': tr_on['timings']['prompt_tokens'],
                        'used_input_tokens': tr_on['context']['used_input_tokens'],
                        'output_tokens': tr_on['timings']['output_tokens'],
                        'seconds': tr_on['timings']['seconds'],
                        'reasoning_chars': len(tr_on['reasoning_text'] or ''),
                        'reasoning_excerpt': (tr_on['reasoning_text'] or '')[:220],
                        'visible_answer': r_on['content'][:160],
                        'configuration_sha256': tr_on['configuration']['sha256'],
                    },
                    'auto_heuristic': {
                        'simple_greeting_enabled': en_simple,
                        'step_by_step_proof_enabled': en_complex,
                    },
                },
                'tool_subset_routing_flg055': {
                    'without_tools_factual': {
                        'tools_offered_count': 0,
                        'framing_tokens': 0,
                        'prompt_tokens': tr_off['timings']['prompt_tokens'],
                        'seconds': tr_off['timings']['seconds'],
                        'succeeded': 'paris' in r_off['content'].lower(),
                    },
                    'without_tools_workspace': {
                        'tools_offered_count': len(tr_notools['context']['tools_offered']),
                        'framing_tokens': tr_notools['context']['framing_tokens'],
                        'prompt_tokens': tr_notools['timings']['prompt_tokens'],
                        'seconds': sec_notools,
                        'workspace_token_recovered': 'ORBIT406' in r_notools['content'],
                        'reply_excerpt': r_notools['content'][:160],
                    },
                    'all_mode': {
                        'tools_offered_count': len(tr_all['context']['tools_offered']),
                        'tools_offered': tr_all['context']['tools_offered'],
                        'tool_calls_executed': [c['tool'] for c in tr_all['tool_calls']],
                        'framing_tokens': framing_all,
                        'prompt_tokens': tokens_all,
                        'seconds': sec_all,
                        'succeeded': 'ORBIT406' in r_all['content'],
                    },
                    'auto_mode': {
                        'tools_offered_count': len(tr_auto['context']['tools_offered']),
                        'tools_offered': tr_auto['context']['tools_offered'],
                        'tool_calls_executed': [c['tool'] for c in tr_auto['tool_calls']],
                        'framing_tokens': framing_auto,
                        'prompt_tokens': tokens_auto,
                        'seconds': sec_auto,
                        'succeeded': 'ORBIT406' in r_auto['content'],
                    },
                    'prompt_tokens_saved': saved_tokens,
                    'framing_tokens_saved': saved_framing,
                    'latency_delta_seconds': round(sec_all - sec_auto, 3),
                },
                'arbitration_a16': {
                    'status_latency_seconds': status_latency,
                    'cancel_latency_seconds': cancel_latency,
                    'subsecond_responsive': status_latency < 1.0 and cancel_latency < 1.0,
                    'final_arbitration': runtime.status()['arbitration'],
                },
                'missing_capability_and_strict_local_a03_a10_verified': True,
            }
            ev_path = ROOT / 'docs/development/evidence/b406-verification.json'
            ev_path.parent.mkdir(parents=True, exist_ok=True)
            ev_path.write_text(json.dumps(evidence, indent=2) + '\n')
    finally:
        jobs.close()
        work.close()
        chats.close()
        runtime.close()
        store.close()
    proc = subprocess.run(['pgrep', '-af', 'fyp-inference|acp_worker.mjs'], capture_output=True, text=True)
    assert proc.returncode != 0, proc.stdout
