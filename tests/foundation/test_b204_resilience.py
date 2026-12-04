"""B204 verification: cancellation, distinct OOM/crash handling, bounded local restart, idle unload, offline assets, and no external fallback."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import time
import uuid
from unittest.mock import patch
import pytest
from fyp_contracts.models import ComputeSettings, RuntimeOverview, RuntimeStatus, SendMessage
from fyp_supervisor.conversations import Conversations, NotReady
from fyp_supervisor.native_runtime import CRASH_GUIDANCE, OOM_GUIDANCE, NativeRuntime, REVISION, ignored_external_providers, is_oom, worker_environment
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from engine_stub import wait_for
from gguf_fixture import tiny_gguf

ROOT = Path(__file__).resolve().parents[2]

RESILIENT_WORKER = '''#!{python} -I
import json, os, signal, sys, time
from pathlib import Path

state_file = Path({state_file!r})
log_file = Path({log_file!r})
cancelled = False
def on_usr1(signum, frame):
    global cancelled
    cancelled = True
signal.signal(signal.SIGUSR1, on_usr1)

if sys.argv[1] == '--hardware':
    print(json.dumps({{'protocol': 1, 'cuda_compiled': False, 'gpu_offload': False, 'devices': []}}), flush=True)
    sys.exit(0)

state = json.loads(state_file.read_text()) if state_file.exists() else {{'spawns': 0, 'mode': 'ok'}}
state['spawns'] = state.get('spawns', 0) + 1
state_file.write_text(json.dumps(state))
mode = state.get('mode', 'ok')

if mode == 'load_oom':
    sys.stderr.write('ggml_gallocr_reserve_n: failed to allocate CUDA0 buffer of size 10737418240\\n')
    sys.stderr.flush()
    print(json.dumps({{'error': 'Model could not be loaded: CUDA error: out of memory', 'code': 'model_load_failed'}}), flush=True)
    sys.exit(4)

if mode == 'ctx_oom':
    print(json.dumps({{'error': 'The model context could not be allocated: failed to allocate KV cache', 'code': 'context_allocation_failed'}}), flush=True)
    sys.exit(5)

if mode == 'crash_during_load':
    sys.exit(2)

print(json.dumps({{
    'ready': True, 'protocol': 1, 'context_tokens': 4096, 'architecture': 'qwen3',
    'compute': 'cpu', 'offloaded_layers': 0, 'total_layers': 9,
    'gpu_weight_bytes': 0, 'host_weight_bytes': 4 * 1024 ** 2,
    'weight_buffers': {{'CPU_Mapped': 4 * 1024 ** 2}},
}}), flush=True)

for line in sys.stdin:
    cancelled = False
    state = json.loads(state_file.read_text()) if state_file.exists() else {{'spawns': 1, 'mode': 'ok'}}
    mode = state.get('mode', 'ok')
    req = json.loads(line)
    count = sum(len(m['content'].encode()) + 10 for m in req['messages']) + 20
    if req.get('count_only'):
        print(json.dumps({{'done': True, 'prompt_tokens': count, 'context_tokens': 4096}}), flush=True)
        continue
    prompt = req['messages'][-1]['content']
    if 'READY_OK' in prompt:
        if mode == 'crash_during_probe':
            os._exit(2)
        print(json.dumps({{'piece_hex': 'READY_OK'.encode().hex()}}), flush=True)
        print(json.dumps({{'done': True, 'cancelled': False, 'eval_count': 2, 'prompt_tokens': 10}}), flush=True)
        if mode == 'crash_loop_after_probe':
            time.sleep(0.05)
            os._exit(1)
        continue
    if mode == 'gen_oom_frame':
        print(json.dumps({{'error': 'Conversation exceeds the configured token context budget', 'done': True}}), flush=True)
        continue
    if mode == 'gen_sigkill_oom':
        print(json.dumps({{'piece_hex': 'Partial before OOM '.encode().hex()}}), flush=True)
        sys.stderr.write('CUDA error: out of memory during decode\\n')
        sys.stderr.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    if mode == 'gen_crash_once':
        state['mode'] = 'ok'
        state_file.write_text(json.dumps(state))
        print(json.dumps({{'piece_hex': 'Partial before crash '.encode().hex()}}), flush=True)
        os._exit(1)
    if mode == 'slow_stream':
        i = 0
        for i in range(60):
            if cancelled:
                break
            print(json.dumps({{'piece_hex': f'token{{i}} '.encode().hex()}}), flush=True)
            time.sleep(0.05)
        print(json.dumps({{'done': True, 'cancelled': cancelled, 'eval_count': i + 1, 'prompt_tokens': count}}), flush=True)
        continue
    print(json.dumps({{'piece_hex': 'Local answer complete.'.encode().hex()}}), flush=True)
    print(json.dumps({{'done': True, 'cancelled': False, 'eval_count': 4, 'prompt_tokens': count}}), flush=True)
'''


def setup_resilient_env(tmp_path, mode='ok', **runtime_kwargs):
    home = tmp_path / 'backend'
    home.mkdir(parents=True, exist_ok=True)
    state_file = tmp_path / 'worker_state.json'
    log_file = tmp_path / 'worker.log'
    state_file.write_text(json.dumps({'spawns': 0, 'mode': mode}))
    binary = home / 'fyp-inference'
    binary.write_text(RESILIENT_WORKER.format(python=os.sys.executable, state_file=str(state_file), log_file=str(log_file)))
    binary.chmod(0o755)
    (home / 'backend.json').write_text(json.dumps({
        'engine': 'fyp-native', 'backend_revision': REVISION,
        'build': {'cuda': False},
        'files': {'fyp-inference': hashlib.sha256(binary.read_bytes()).hexdigest()},
    }))
    models_dir = tmp_path / 'models'
    data = tiny_gguf('Resilient')
    digest = hashlib.sha256(data).hexdigest()
    (models_dir / 'blobs').mkdir(parents=True, exist_ok=True)
    (models_dir / 'blobs' / ('sha256-' + digest)).write_bytes(data)
    manifest = models_dir / 'manifests/registry.ollama.ai/library/qwen3/1.7b'
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({'layers': [{'mediaType': 'application/vnd.fyp.gguf', 'digest': 'sha256:' + digest, 'size': len(data)}]}))
    store = Store(tmp_path / 'db.sqlite')
    store.set_setting('compute_mode', 'cpu')
    runtime = NativeRuntime(store, tmp_path / 'profile', runtime_home=home, models_dir=models_dir, **runtime_kwargs)
    return store, runtime, state_file


def set_worker_mode(state_file, mode):
    state = json.loads(state_file.read_text())
    state['mode'] = mode
    state_file.write_text(json.dumps(state))


def test_cancel_mid_stream_via_holder_wakes_immediately_and_preserves_partial(tmp_path):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='slow_stream')
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        sent = chats.send(caller, SendMessage(idempotency_key='cancel_' + uuid.uuid4().hex, content='Stream tokens slowly'))
        cid = sent['conversation_id']
        mid = sent['assistant_message']['message_id']
        wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                 lambda m: m['status'] == 'streaming' and 'token0' in m['content'], 10)
        began = time.monotonic()
        chats.cancel(caller, mid)
        final = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                         lambda m: m['status'] == 'cancelled', 3)
        elapsed = time.monotonic() - began
        assert elapsed < 1.0 and final['content'].startswith('token0') and final['error'] is None
        # Worker remains healthy and reusable for the next turn without restarting.
        set_worker_mode(state_file, 'ok')
        follow = chats.send(caller, SendMessage(idempotency_key='follow_' + uuid.uuid4().hex, conversation_id=cid, content='Next question'))
        reply = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                         lambda m: m['status'] == 'complete', 10)
        assert reply['content'] == 'Local answer complete.'
        assert json.loads(state_file.read_text())['spawns'] == 1
    finally:
        chats.close(); runtime.close(); store.close()


@pytest.mark.parametrize('load_mode,expected_text', [
    ('load_oom', 'out of memory'),
    ('ctx_oom', 'context could not be allocated'),
])
def test_oom_during_load_and_context_allocation_yields_distinct_state_and_guidance(tmp_path, load_mode, expected_text):
    store, runtime, _ = setup_resilient_env(tmp_path, mode=load_mode)
    try:
        runtime.request_start(probe=True)
        status = wait_for(runtime.status, lambda s: s['state'] == 'degraded', 15)
        assert expected_text in status['detail'].lower()
        assert status['failure_kind'] == 'out_of_memory'
        assert status['recovery_guidance'] == OOM_GUIDANCE
        RuntimeStatus.model_validate_json(json.dumps(status))
        RuntimeOverview.model_validate_json(json.dumps(runtime.overview()))
        oom_events = [e for e in store.events() if e['kind'] == 'runtime.oom']
        assert oom_events and oom_events[-1]['data']['guidance'] == OOM_GUIDANCE
    finally:
        runtime.close(); store.close()


@pytest.mark.parametrize('gen_mode', ['gen_oom_frame', 'gen_sigkill_oom'])
def test_oom_during_generation_surfaces_guidance_without_auto_restart_loop(tmp_path, gen_mode):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='ok', restart_backoff=0.1)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        set_worker_mode(state_file, gen_mode)
        sent = chats.send(caller, SendMessage(idempotency_key='oom_' + uuid.uuid4().hex, content='Trigger OOM'))
        cid = sent['conversation_id']
        failed = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                          lambda m: m['status'] == 'failed', 10)
        assert OOM_GUIDANCE in failed['error']
        status = runtime.status()
        assert status['failure_kind'] == 'out_of_memory'
        assert status['recovery_guidance'] == OOM_GUIDANCE
        msg_failed = [e for e in store.events() if e['kind'] == 'message.failed'][-1]
        assert msg_failed['data'].get('reason') == 'out_of_memory'
        assert msg_failed['data'].get('location') == 'local_runtime'
        # OOM kill must not trigger blind auto-restart with the same memory settings.
        if gen_mode == 'gen_sigkill_oom':
            time.sleep(0.25)
            assert runtime.status()['restart_attempts'] == 0
            assert json.loads(state_file.read_text())['spawns'] == 1
    finally:
        chats.close(); runtime.close(); store.close()


def test_crash_triggers_bounded_local_restart_with_backoff_and_stops_on_crash_loop(tmp_path):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='ok', auto_restart=True, max_restarts=2, restart_backoff=0.15)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        first_pid = ready['pid']
        # 1. Crash during chat reply: message fails truthfully (never retried automatically),
        #    while the local worker schedules bounded restart 1/2 and recovers to ready.
        set_worker_mode(state_file, 'gen_crash_once')
        sent = chats.send(caller, SendMessage(idempotency_key='crash_' + uuid.uuid4().hex, content='Crash once'))
        cid = sent['conversation_id']
        failed_msg = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                              lambda m: m['status'] == 'failed', 10)
        assert 'Partial before crash' in failed_msg['content']
        assert 'stopped while answering' in failed_msg['error']
        # Wait for bounded automatic local restart to bring the worker back to ready.
        recovered = wait_for(runtime.status, lambda s: s['state'] == 'ready' and s['pid'] != first_pid, 10)
        assert recovered['restart_attempts'] == 1
        assert 'recovered' in recovered['detail'].lower()
        scheduled = [e for e in store.events() if e['kind'] == 'runtime.restart_scheduled']
        assert len(scheduled) == 1 and scheduled[0]['data']['attempt'] == 1 and scheduled[0]['data']['location'] == 'local_runtime'
        # A subsequent user message succeeds and resets restart_attempts to 0.
        ok_sent = chats.send(caller, SendMessage(idempotency_key='after_' + uuid.uuid4().hex, conversation_id=cid, content='Hello again'))
        ok_reply = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                            lambda m: m['status'] == 'complete', 10)
        assert ok_reply['content'] == 'Local answer complete.'
        assert runtime.status()['restart_attempts'] == 0

        # 2. Now simulate a persistent crash loop: worker passes probe then exits immediately.
        set_worker_mode(state_file, 'crash_loop_after_probe')
        os.kill(runtime.status()['pid'], signal.SIGTERM)
        # It will attempt restart 1/2 and 2/2, then stop restarting at 2/2.
        exhausted = wait_for(
            runtime.status,
            lambda s: s['state'] == 'failed' and s['restart_attempts'] == 2 and 'limit reached (2/2)' in s['detail'],
            15,
        )
        assert exhausted['failure_kind'] == 'crash'
        assert exhausted['recovery_guidance'] == CRASH_GUIDANCE
        spawns_at_exhaustion = json.loads(state_file.read_text())['spawns']
        time.sleep(0.4)
        assert json.loads(state_file.read_text())['spawns'] == spawns_at_exhaustion
    finally:
        chats.close(); runtime.close(); store.close()


def test_idle_unload_frees_worker_and_reloads_automatically_on_next_message(tmp_path):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='ok', idle_timeout_seconds=0.2)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        # Setting persists through ComputeSettings contract.
        overview = runtime.configure(ComputeSettings(mode='cpu', gpu_layers=0, context_tokens=4096, idle_unload_minutes=15))
        assert overview['compute_settings']['idle_unload_minutes'] == 15
        assert store.setting('idle_unload_minutes') == '15'

        runtime.request_start(probe=True)
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        first_pid = ready['pid']
        assert first_pid is not None and not ready['idle_unloaded']

        # Wait for the 0.2s idle timeout to elapse; status() triggers check_idle_unload().
        unloaded = wait_for(runtime.status, lambda s: s['idle_unloaded'] is True, 5)
        assert unloaded['pid'] is None and not unloaded['owned']
        assert unloaded['state'] == 'healthy'
        assert 'Unloaded qwen3:1.7b while idle' in unloaded['detail']
        assert runtime.ready is True
        assert any(e['kind'] == 'runtime.idle_unloaded' for e in store.events())

        # Sending a new chat message automatically reloads the worker on demand and answers.
        sent = chats.send(caller, SendMessage(idempotency_key='reload_' + uuid.uuid4().hex, content='Wake up and answer'))
        cid = sent['conversation_id']
        reply = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                         lambda m: m['status'] == 'complete', 15)
        assert reply['content'] == 'Local answer complete.'
        reloaded_status = runtime.status()
        assert reloaded_status['state'] == 'ready' and not reloaded_status['idle_unloaded']
        assert reloaded_status['pid'] is not None and reloaded_status['pid'] != first_pid
        assert any(e['kind'] == 'runtime.reloaded' for e in store.events())

        # Explicit user unload stops the engine completely and does not leave idle_unloaded=True.
        runtime.unload('qwen3:1.7b')
        stopped = runtime.status()
        assert stopped['state'] == 'stopped' and not stopped['idle_unloaded'] and not runtime.ready
        with pytest.raises(NotReady):
            chats.send(caller, SendMessage(idempotency_key='stopped_' + uuid.uuid4().hex, content='Should refuse'))
    finally:
        chats.close(); runtime.close(); store.close()


def test_no_external_fallback_when_provider_env_vars_present_and_runtime_fails(tmp_path, monkeypatch):
    secret_values = {
        'OPENAI_API_KEY': 'sk-simulated-openai-secret-9999',
        'OPENAI_BASE_URL': 'https://api.openai.com/v1',
        'ANTHROPIC_API_KEY': 'sk-ant-simulated-secret-8888',
        'GEMINI_API_KEY': 'AIzaSimulatedGeminiSecret7777',
        'DEEPSEEK_API_KEY': 'sk-deepseek-simulated-6666',
        'OLLAMA_HOST': 'http://127.0.0.1:11434',
        'HTTP_PROXY': 'http://127.0.0.1:9999',
        'HTTPS_PROXY': 'http://127.0.0.1:9999',
    }
    for k, v in secret_values.items():
        monkeypatch.setenv(k, v)

    store, runtime, state_file = setup_resilient_env(tmp_path, mode='ok', auto_restart=False)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        # 1. Worker environment never inherits external API keys, endpoints, or proxies.
        w_env = worker_environment(tmp_path / 'profile')
        for k in secret_values:
            assert k not in w_env
        # 2. Backend hardware reports ignored provider variable names, never their secret values.
        bhw = runtime.backend_hardware()
        assert bhw['external_fallback'] == 'disabled'
        assert set(secret_values).issubset(set(bhw['ignored_external_env']))
        serialized = json.dumps(runtime.overview())
        for secret in secret_values.values():
            assert secret not in serialized

        # 3. Block all socket and URL connections while triggering a mid-reply crash and OOM.
        runtime.request_start(probe=True)
        wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        set_worker_mode(state_file, 'gen_oom_frame')
        with patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('External HTTP attempted')) as http_mock, \
             patch('socket.create_connection', side_effect=AssertionError('Outbound TCP connection attempted')) as sock_mock:
            sent = chats.send(caller, SendMessage(idempotency_key='nofallback_' + uuid.uuid4().hex, content='Fail locally'))
            cid = sent['conversation_id']
            failed = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                              lambda m: m['status'] == 'failed', 10)
            assert OOM_GUIDANCE in failed['error']
            assert not http_mock.called and not sock_mock.called
        for event in store.events():
            assert event['privacy'] == 'local_only'
            if 'location' in event['data']:
                assert event['data']['location'] in {'local_runtime', 'local_process'}
    finally:
        chats.close(); runtime.close(); store.close()


def test_frontend_assets_contain_no_external_urls_or_cdns():
    desktop = ROOT / 'apps/desktop'
    targets = [desktop / 'index.html', * (desktop / 'src').rglob('*')]
    if (desktop / 'dist').is_dir():
        targets.extend((desktop / 'dist').rglob('*'))
    # example.com is the IANA-reserved documentation domain: the web reader's
    # smoke and fixture use it as data; the frontend never loads it.
    forbidden = re.compile(
        r'(https?://(?!(?:tauri\.localhost|localhost|127\.0\.0\.1|www\.w3\.org|json-schema\.org|react\.dev/errors|example\.com/))[^\s"\')>`]+|@import\s+url\(|fonts\.googleapis\.com|fonts\.gstatic\.com|unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com)',
        re.IGNORECASE,
    )
    checked = 0
    for path in targets:
        if not path.is_file() or path.suffix not in {'.html', '.css', '.ts', '.tsx', '.js', '.svg'}:
            continue
        checked += 1
        text = path.read_text(encoding='utf-8', errors='replace')
        match = forbidden.search(text)
        assert match is None, f'External URL or CDN reference in {path}: {match.group(0)}'
    assert checked >= 8


def test_real_native_worker_cancel_context_oom_and_followup(tmp_path):
    backend = ROOT / '.local/native/backend'
    models_dir = ROOT / '.local/m0/models'
    if not (backend / 'fyp-inference').exists() or not (models_dir / 'manifests').exists():
        pytest.skip('Local native backend and Qwen3-1.7B weights required')
    store = Store(tmp_path / 'real_b204.sqlite')
    store.set_setting('compute_mode', 'cpu')
    store.set_setting('context_tokens', '640')
    runtime = NativeRuntime(store, tmp_path / 'profile', runtime_home=backend, models_dir=models_dir, auto_restart=False)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 60)
        worker_pid = ready['pid']
        assert worker_pid is not None

        # 1. Start a long response and cancel mid-stream via Conversations.cancel -> holder['cancel'] (SIGUSR1).
        sent = chats.send(caller, SendMessage(
            idempotency_key='real_cancel_' + uuid.uuid4().hex,
            content='Count from 1 to 100 with a short phrase on each line.',
        ))
        cid = sent['conversation_id']
        mid = sent['assistant_message']['message_id']
        streaming = wait_for(
            lambda: chats.detail(caller.user_id, cid)['messages'][-1],
            lambda m: m['status'] == 'streaming' and len(m['content'].strip()) >= 4,
            30,
        )
        t0 = time.monotonic()
        chats.cancel(caller, mid)
        cancelled = wait_for(
            lambda: chats.detail(caller.user_id, cid)['messages'][-1],
            lambda m: m['status'] == 'cancelled',
            5,
        )
        cancel_latency = time.monotonic() - t0
        assert cancel_latency < 2.0
        assert len(cancelled['content']) >= len(streaming['content'])
        assert runtime.status()['pid'] == worker_pid

        # 2. Token-count preflight rejects oversized input before decode, without reporting an allocation failure.
        huge_prompt = 'Explain local privacy. ' * 150
        oom_sent = chats.send(caller, SendMessage(
            idempotency_key='real_ctx_oom_' + uuid.uuid4().hex,
            content=huge_prompt,
        ))
        oom_cid = oom_sent['conversation_id']
        oom_msg = wait_for(
            lambda: chats.detail(caller.user_id, oom_cid)['messages'][-1],
            lambda m: m['status'] == 'failed',
            15,
        )
        assert 'context budget' in oom_msg['error'].lower()
        assert 'Shorten the message' in oom_msg['error']
        st = runtime.status()
        assert st['failure_kind'] is None
        assert st['recovery_guidance'] is None
        assert st['pid'] == worker_pid

        # 3. Worker remains alive on the same PID and answers a normal short question cleanly.
        follow_sent = chats.send(caller, SendMessage(
            idempotency_key='real_follow_' + uuid.uuid4().hex,
            content='Reply with the single word LOCAL.',
        ))
        follow_cid = follow_sent['conversation_id']
        follow_msg = wait_for(
            lambda: chats.detail(caller.user_id, follow_cid)['messages'][-1],
            lambda m: m['status'] == 'complete',
            45,
        )
        assert follow_msg['content'].strip()
        assert runtime.status()['pid'] == worker_pid
        assert runtime.status()['failure_kind'] is None
    finally:
        chats.close(); runtime.close(); store.close()


def test_idle_timeout_elapsing_without_prior_status_poll_reloads_on_send(tmp_path):
    store, runtime, _ = setup_resilient_env(tmp_path, mode='ok', idle_timeout_seconds=0.15)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        first_pid = ready['pid']
        # Let idle timeout expire WITHOUT calling runtime.status() before chats.send().
        time.sleep(0.25)
        sent = chats.send(caller, SendMessage(idempotency_key='unpolled_idle_' + uuid.uuid4().hex, content='Wake directly on send'))
        cid = sent['conversation_id']
        reply = wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1],
                         lambda m: m['status'] == 'complete', 15)
        assert reply['content'] == 'Local answer complete.'
        st = runtime.status()
        assert st['state'] == 'ready' and not st['idle_unloaded']
        assert st['pid'] is not None and st['pid'] != first_pid
        kinds = [e['kind'] for e in store.events()]
        assert 'runtime.idle_unloaded' in kinds and 'runtime.reloaded' in kinds
    finally:
        chats.close(); runtime.close(); store.close()


@pytest.mark.parametrize('crash_mode', ['crash_during_load', 'crash_during_probe'])
def test_crash_during_recovery_probe_retries_until_max_restarts_and_preserves_crash_state(tmp_path, crash_mode):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='ok', auto_restart=True, max_restarts=2, restart_backoff=0.1)
    try:
        runtime.request_start(probe=True)
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        set_worker_mode(state_file, crash_mode)
        os.kill(ready['pid'], signal.SIGTERM)
        exhausted = wait_for(
            runtime.status,
            lambda s: s['state'] == 'failed' and s['restart_attempts'] == 2 and 'limit reached (2/2)' in s['detail'],
            15,
        )
        assert exhausted['failure_kind'] == 'crash'
        assert exhausted['recovery_guidance'] == CRASH_GUIDANCE
        scheduled = [e for e in store.events() if e['kind'] == 'runtime.restart_scheduled']
        assert [e['data']['attempt'] for e in scheduled] == [1, 2]
    finally:
        runtime.close(); store.close()


def test_prior_oom_log_does_not_misclassify_subsequent_non_oom_crash(tmp_path):
    store, runtime, state_file = setup_resilient_env(tmp_path, mode='load_oom', auto_restart=True, max_restarts=2, restart_backoff=0.1)
    chats = Conversations(store, runtime)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        runtime.request_start(probe=True)
        oom_st = wait_for(runtime.status, lambda s: s['state'] == 'degraded', 15)
        assert oom_st['failure_kind'] == 'out_of_memory'
        # Now fix the worker mode and probe to ready; native-worker.log still has the earlier OOM line.
        set_worker_mode(state_file, 'ok')
        runtime.request_probe()
        ready = wait_for(runtime.status, lambda s: s['state'] == 'ready', 15)
        ready_pid = ready['pid']
        # Trigger a non-OOM crash; it must be classified as 'crash' and auto-restarted.
        set_worker_mode(state_file, 'gen_crash_once')
        sent = chats.send(caller, SendMessage(idempotency_key='post_oom_crash_' + uuid.uuid4().hex, content='Crash after prior OOM'))
        cid = sent['conversation_id']
        wait_for(lambda: chats.detail(caller.user_id, cid)['messages'][-1], lambda m: m['status'] == 'failed', 10)
        recovered = wait_for(runtime.status, lambda s: s['state'] == 'ready' and s['pid'] != ready_pid, 10)
        assert recovered['restart_attempts'] == 1
        assert recovered['failure_kind'] is None
    finally:
        chats.close(); runtime.close(); store.close()




def test_eof_waits_for_delayed_exit_status_before_saving_oom_guidance(tmp_path):
    store,runtime,state_file=setup_resilient_env(tmp_path,mode='ok',restart_backoff=.1)
    chats=Conversations(store,runtime);caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        runtime.request_start(probe=True)
        wait_for(runtime.status,lambda value:value['state']=='ready',15)
        process=runtime.process;poll,wait=process.poll,process.wait;reaped=[]
        # Deterministically model EOF winning the race with a nonblocking poll.
        process.poll=lambda:poll() if reaped else None
        def delayed_wait(*args,**kwargs):
            result=wait(*args,**kwargs);reaped.append(result);return result
        process.wait=delayed_wait
        set_worker_mode(state_file,'gen_sigkill_oom')
        sent=chats.send(caller,SendMessage(idempotency_key='eof_delayed_status',content='Exercise the worker exit'))
        failed=wait_for(lambda:chats.detail(caller.user_id,sent['conversation_id'])['messages'][-1],lambda message:message['status']=='failed',10)
        assert reaped and OOM_GUIDANCE in failed['error']
        assert runtime.status()['failure_kind']=='out_of_memory'
        assert runtime.status()['restart_attempts']==0
    finally:
        chats.close();runtime.close();store.close()
