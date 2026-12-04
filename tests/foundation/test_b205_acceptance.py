"""B205 acceptance verification: applicable A01, A02, and A03 scenarios for Milestone 2."""
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch
import uuid
from fastapi.testclient import TestClient
from fyp_contracts.models import RuntimeOverview, SendResult, Settings
from fyp_supervisor.api import create_app
from fyp_supervisor.native_runtime import OOM_GUIDANCE, REVISION, NativeRuntime
from fyp_supervisor.store import Store
from engine_stub import wait_for
from gguf_fixture import tiny_gguf

ACCEPTANCE_WORKER = '''#!{python} -I
import json, os, signal, sys
from pathlib import Path

state_file = Path({state_file!r}) if {state_file!r} else None
cancelled = False
def on_usr1(signum, frame):
    global cancelled
    cancelled = True
signal.signal(signal.SIGUSR1, on_usr1)

if sys.argv[1] == '--hardware':
    print(json.dumps({{'protocol': 1, 'cuda_compiled': False, 'gpu_offload': False, 'devices': []}}), flush=True)
    sys.exit(0)

mode = 'ok'
if state_file and os.path.exists(state_file):
    with open(state_file) as f:
        mode = json.load(f).get('mode', 'ok')

if mode == 'load_oom':
    print(json.dumps({{'error': 'Model could not be loaded: CUDA error: out of memory', 'code': 'model_load_failed'}}), flush=True)
    sys.exit(4)

print(json.dumps({{
    'ready': True, 'protocol': 1, 'context_tokens': 4096, 'architecture': 'qwen3',
    'compute': 'cpu', 'offloaded_layers': 0, 'total_layers': 9,
    'gpu_weight_bytes': 0, 'host_weight_bytes': 4 * 1024 ** 2,
    'weight_buffers': {{'CPU_Mapped': 4 * 1024 ** 2}},
}}), flush=True)

for line in sys.stdin:
    cancelled = False
    req = json.loads(line)
    count = sum(len(m['content'].encode()) + 10 for m in req['messages']) + 20
    if req.get('count_only'):
        print(json.dumps({{'done': True, 'prompt_tokens': count, 'context_tokens': 4096}}), flush=True)
        continue
    prompt = req['messages'][-1]['content']
    if 'READY_OK' in prompt:
        reply = 'READY_OK'
    else:
        reply = 'Local M2 acceptance answer from this device.'
    print(json.dumps({{'piece_hex': reply.encode().hex()}}), flush=True)
    print(json.dumps({{'done': True, 'cancelled': False, 'eval_count': 7, 'prompt_tokens': count}}), flush=True)
'''


def setup_acceptance_profile(tmp_path: Path, mode: str = 'ok'):
    backend = tmp_path / 'backend'
    backend.mkdir(parents=True, exist_ok=True)
    state_file = tmp_path / 'worker_state.json'
    state_file.write_text(json.dumps({'mode': mode}))
    binary = backend / 'fyp-inference'
    binary.write_text(ACCEPTANCE_WORKER.format(python=os.sys.executable, state_file=str(state_file)))
    binary.chmod(0o755)
    (backend / 'backend.json').write_text(json.dumps({
        'engine': 'fyp-native',
        'backend_revision': REVISION,
        'build': {'cuda': False},
        'files': {'fyp-inference': hashlib.sha256(binary.read_bytes()).hexdigest()},
    }))
    profile = tmp_path / 'profile'
    store = Store(profile / 'supervisor.sqlite')
    runtime = NativeRuntime(store, profile, runtime_home=backend, auto_restart=False)
    token = 'a01-a03-token-123456'
    app = create_app(store, token, runtime=runtime, autostart_runtime=False)
    headers = {'authorization': f'Bearer {token}'}
    return app, store, runtime, profile, state_file, headers


def test_a01_fresh_install_setup_import_readiness_and_local_response(tmp_path):
    app, store, runtime, profile, _, headers = setup_acceptance_profile(tmp_path)
    try:
        import_dir = profile / 'imports'
        import_dir.mkdir(parents=True, exist_ok=True)
        gguf = import_dir / 'qwen3-a01.gguf'
        gguf.write_bytes(tiny_gguf('Qwen3-A01'))
        os.utime(gguf, (1_700_000_000, 1_700_000_000))

        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            # Verify initial clean profile state.
            health = client.get('/v1/health', headers=headers).json()
            assert health['model_ready'] is False
            settings = Settings.model_validate_json(client.get('/v1/settings', headers=headers).text)
            assert settings.onboarding_completed is False

            # Guided setup step 1: verify bundled runtime.
            verify = client.post('/v1/runtime/verify', headers=headers).json()
            assert verify['state'] == 'complete'

            # Guided setup step 2: import verified local model and activate it.
            client.post('/v1/models/import', headers=headers)
            models = wait_for(
                lambda: client.get('/v1/models', headers=headers).json(),
                lambda m: m['task']['state'] == 'complete' and len(m['installed']) == 1,
                10,
            )
            installed_name = models['installed'][0]['name']
            client.post('/v1/models/use', headers=headers, json={'name': installed_name})

            # Guided setup step 3: wait for runtime readiness and answer check.
            wait_for(
                lambda: client.get('/v1/runtime', headers=headers).json()['runtime'],
                lambda r: r['state'] == 'ready' and r['probe'] and r['probe']['passed'] is True,
                15,
            )

            # Guided setup step 4: obtain a useful local response without terminal/API configuration.
            sent = SendResult.model_validate_json(client.post(
                '/v1/messages',
                headers=headers,
                json={'idempotency_key': 'a01_' + uuid.uuid4().hex, 'conversation_id': None, 'content': 'Hello local assistant'},
            ).text)
            detail = wait_for(
                lambda: client.get(f'/v1/conversations/{sent.conversation_id}', headers=headers).json(),
                lambda d: d['messages'][-1]['status'] == 'complete',
                10,
            )
            assert 'Local M2 acceptance answer' in detail['messages'][-1]['content']
    finally:
        runtime.close(); store.close()


def test_a02_fully_disconnected_prepared_installation_coexistence_and_corrupt_rejection(tmp_path):
    app, store, runtime, profile, _, headers = setup_acceptance_profile(tmp_path)
    try:
        import_dir = profile / 'imports'
        import_dir.mkdir(parents=True, exist_ok=True)
        # Two distinct GGUF revisions/quantizations plus one corrupt file.
        q4 = import_dir / 'qwen3-q4.gguf'
        q8 = import_dir / 'qwen3-q8.gguf'
        corrupt = import_dir / 'corrupt.gguf'
        q4.write_bytes(tiny_gguf('Qwen3-Q4'))
        q8.write_bytes(tiny_gguf('Qwen3-Q8'))
        corrupt.write_bytes(b'NOT_A_VALID_GGUF_FILE_PAYLOAD')
        for p in (q4, q8, corrupt):
            os.utime(p, (1_700_000_000, 1_700_000_000))

        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            # Enable strict_local mode and block all outbound HTTP/TCP.
            client.post('/v1/settings', headers=headers, json={'source_access': 'strict_local'})
            with patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('Network call forbidden in A02')):
                # Discovery and online update checks are refused in strict_local mode.
                assert client.post('/v1/models/discover', headers=headers).status_code == 409
                assert client.post('/v1/models/check-updates', headers=headers).status_code == 409

                # Offline import validates and imports the two valid models while rejecting corrupt.gguf.
                client.post('/v1/models/import', headers=headers)
                models = wait_for(
                    lambda: client.get('/v1/models', headers=headers).json(),
                    lambda m: m['task']['state'] in {'complete', 'failed'} and len(m['installed']) == 2,
                    10,
                )
                names = sorted(m['name'] for m in models['installed'])
                assert len(names) == 2 and names[0] != names[1]
                assert all('corrupt' not in n for n in names)

                # Switch between coexisting models and Rollback to the first, preserving immutable identity.
                client.post('/v1/models/use', headers=headers, json={'name': names[0]})
                wait_for(lambda: client.get('/v1/runtime', headers=headers).json()['runtime'], lambda r: r['state'] == 'ready', 15)
                assert client.get('/v1/models', headers=headers).json()['active_model'] == names[0]

                client.post('/v1/models/use', headers=headers, json={'name': names[1]})
                wait_for(
                    lambda: client.get('/v1/runtime', headers=headers).json()['runtime'],
                    lambda r: r['state'] == 'ready' and r['probe'] and r['probe']['model'] == names[1],
                    15,
                )
                assert client.get('/v1/models', headers=headers).json()['active_model'] == names[1]

                # Roll back to names[0].
                client.post('/v1/models/use', headers=headers, json={'name': names[0]})
                wait_for(
                    lambda: client.get('/v1/runtime', headers=headers).json()['runtime'],
                    lambda r: r['state'] == 'ready' and r['probe'] and r['probe']['model'] == names[0],
                    15,
                )
                assert client.get('/v1/models', headers=headers).json()['active_model'] == names[0]
    finally:
        runtime.close(); store.close()


def test_a03_hosted_credentials_configured_local_unavailable_never_falls_back_online(tmp_path, monkeypatch):
    for key, val in {
        'OPENAI_API_KEY': 'sk-a03-openai-secret',
        'ANTHROPIC_API_KEY': 'sk-ant-a03-secret',
        'GEMINI_API_KEY': 'AIza-a03-gemini-secret',
        'DEEPSEEK_API_KEY': 'sk-a03-deepseek-secret',
    }.items():
        monkeypatch.setenv(key, val)

    app, store, runtime, profile, state_file, headers = setup_acceptance_profile(tmp_path, mode='load_oom')
    try:
        import_dir = profile / 'imports'
        import_dir.mkdir(parents=True, exist_ok=True)
        gguf = import_dir / 'qwen3-oom.gguf'
        gguf.write_bytes(tiny_gguf('Qwen3-OOM'))
        os.utime(gguf, (1_700_000_000, 1_700_000_000))

        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            client.post('/v1/models/import', headers=headers)
            models = wait_for(
                lambda: client.get('/v1/models', headers=headers).json(),
                lambda m: len(m['installed']) == 1,
                10,
            )
            with patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('External HTTP attempted')) as http_mock:
                client.post('/v1/models/use', headers=headers, json={'name': models['installed'][0]['name']})
                degraded = wait_for(
                    lambda: client.get('/v1/runtime', headers=headers).json()['runtime'],
                    lambda r: r['state'] == 'degraded',
                    15,
                )
                assert degraded['failure_kind'] == 'out_of_memory'
                assert degraded['recovery_guidance'] == OOM_GUIDANCE

                # Sending a chat message while local model is unavailable returns a helpful 409 local refusal, never calling any external API.
                refused = client.post(
                    '/v1/messages',
                    headers=headers,
                    json={'idempotency_key': 'a03_' + uuid.uuid4().hex, 'conversation_id': None, 'content': 'Should not use cloud'},
                )
                assert refused.status_code == 409
                assert refused.json()['error'] == 'engine_not_ready'
                assert not http_mock.called
    finally:
        runtime.close(); store.close()
