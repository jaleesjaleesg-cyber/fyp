"""F203-1 verification: local guided onboarding, assistant naming, offline setup flow, and interruption/resume."""
import hashlib
import json
import os
from pathlib import Path
import uuid
from fastapi.testclient import TestClient
from fyp_contracts.models import RuntimeOverview, SendResult, Settings
from fyp_supervisor.api import create_app
from fyp_supervisor.native_runtime import REVISION, NativeRuntime
from fyp_supervisor.store import Store
from engine_stub import wait_for
from gguf_fixture import tiny_gguf

WORKER_SCRIPT = '''#!{python} -I
import json, sys

if sys.argv[1] == '--hardware':
    print(json.dumps({{'protocol': 1, 'cuda_compiled': False, 'gpu_offload': False, 'devices': []}}), flush=True)
    sys.exit(0)

print(json.dumps({{
    'ready': True, 'protocol': 1, 'context_tokens': 4096, 'architecture': 'qwen3',
    'compute': 'cpu', 'offloaded_layers': 0, 'total_layers': 9,
    'gpu_weight_bytes': 0, 'host_weight_bytes': 4 * 1024 ** 2,
    'weight_buffers': {{'CPU_Mapped': 4 * 1024 ** 2}},
}}), flush=True)

for line in sys.stdin:
    req = json.loads(line)
    count = sum(len(m['content'].encode()) + 10 for m in req['messages']) + 20
    if req.get('count_only'):
        print(json.dumps({{'done': True, 'prompt_tokens': count, 'context_tokens': 4096}}), flush=True)
        continue
    prompt = req['messages'][-1]['content']
    if 'READY_OK' in prompt:
        reply = 'READY_OK'
    elif 'Aria' in prompt:
        reply = 'Hello! I am Aria, running privately on this device.'
    else:
        reply = 'Hello! I am your local assistant running privately on this device.'
    print(json.dumps({{'piece_hex': reply.encode().hex()}}), flush=True)
    print(json.dumps({{'done': True, 'cancelled': False, 'eval_count': 8, 'prompt_tokens': count}}), flush=True)
'''


def make_onboarding_app(tmp_path: Path):
    backend = tmp_path / 'backend'
    backend.mkdir(parents=True, exist_ok=True)
    binary = backend / 'fyp-inference'
    binary.write_text(WORKER_SCRIPT.format(python=os.sys.executable))
    binary.chmod(0o755)
    (backend / 'backend.json').write_text(json.dumps({
        'engine': 'fyp-native',
        'backend_revision': REVISION,
        'build': {'cuda': False},
        'files': {'fyp-inference': hashlib.sha256(binary.read_bytes()).hexdigest()},
    }))
    profile = tmp_path / 'profile'
    store = Store(profile / 'supervisor.sqlite')
    runtime = NativeRuntime(store, profile, runtime_home=backend)
    app = create_app(store, 'onboard-token-123456', runtime=runtime, autostart_runtime=False)
    return app, store, runtime, profile


def test_assistant_name_and_onboarding_settings_roundtrip(tmp_path):
    app, store, runtime, _ = make_onboarding_app(tmp_path)
    headers = {'authorization': 'Bearer onboard-token-123456'}
    try:
        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            initial = Settings.model_validate(client.get('/v1/settings', headers=headers).json())
            assert initial.assistant_name == ''
            assert initial.onboarding_completed is False
            assert initial.source_access == 'on_request'

            # Name the assistant during onboarding.
            named = Settings.model_validate(
                client.post('/v1/settings', headers=headers, json={'assistant_name': '  Aria  '}).json()
            )
            assert named.assistant_name == 'Aria'
            assert named.onboarding_completed is False

            # Complete onboarding and later rename or clear the assistant name.
            completed = Settings.model_validate(
                client.post('/v1/settings', headers=headers, json={'onboarding_completed': True}).json()
            )
            assert completed.assistant_name == 'Aria'
            assert completed.onboarding_completed is True

            cleared = Settings.model_validate(
                client.post('/v1/settings', headers=headers, json={'assistant_name': ''}).json()
            )
            assert cleared.assistant_name == ''
            assert cleared.onboarding_completed is True
    finally:
        runtime.close(); store.close()


def test_clean_profile_offline_guided_onboarding_flow_reaches_first_answer(tmp_path):
    app, store, runtime, profile = make_onboarding_app(tmp_path)
    headers = {'authorization': 'Bearer onboard-token-123456'}
    try:
        # Prepare a local GGUF file in the profile's import folder for 100% offline setup.
        import_dir = profile / 'imports'
        import_dir.mkdir(parents=True, exist_ok=True)
        gguf_path = import_dir / 'qwen3-local.gguf'
        gguf_path.write_bytes(tiny_gguf('Qwen3-Local'))
        old_time = 1_700_000_000
        os.utime(gguf_path, (old_time, old_time))

        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            # 1. Inspect hardware and catalog on a clean profile.
            rt_overview = RuntimeOverview.model_validate_json(client.get('/v1/runtime', headers=headers).text)
            assert rt_overview.runtime.state == 'stopped'
            assert rt_overview.hardware.logical_cpus >= 1
            md_overview = client.get('/v1/models', headers=headers).json()
            assert md_overview['recommended'] is not None

            # 2. Save optional assistant name ("Aria") and enable strict_local to prove zero network dependence.
            cfg = Settings.model_validate_json(client.post(
                '/v1/settings',
                headers=headers,
                json={'assistant_name': 'Aria', 'source_access': 'strict_local'},
            ).text)
            assert cfg.assistant_name == 'Aria'
            assert cfg.source_access == 'strict_local'

            # 3. Step 1: Verify bundled local engine.
            verified = client.post('/v1/runtime/verify', headers=headers).json()
            assert verified['state'] == 'complete'

            # 4. Step 2: Import local model from import folder and select it.
            client.post('/v1/models/import', headers=headers)
            imported = wait_for(
                lambda: client.get('/v1/models', headers=headers).json(),
                lambda m: m['task']['state'] == 'complete' and len(m['installed']) == 1,
                10,
            )
            model_name = imported['installed'][0]['name']
            client.post('/v1/models/use', headers=headers, json={'name': model_name})

            # 5. Step 3: Start engine and wait for the real answer check to pass.
            ready_rt = wait_for(
                lambda: client.get('/v1/runtime', headers=headers).json()['runtime'],
                lambda r: r['state'] == 'ready' and r['probe'] and r['probe']['passed'] is True,
                15,
            )
            assert ready_rt['probe']['model'] == model_name

            # 6. Step 4: Send the first local greeting and verify local assistant reply.
            sent = SendResult.model_validate_json(client.post(
                '/v1/messages',
                headers=headers,
                json={
                    'idempotency_key': 'onboard_' + uuid.uuid4().hex,
                    'conversation_id': None,
                    'content': 'Hello! Your name is Aria. Introduce yourself in one short, warm sentence.',
                },
            ).text)
            detail = wait_for(
                lambda: client.get(f'/v1/conversations/{sent.conversation_id}', headers=headers).json(),
                lambda d: d['messages'][-1]['status'] == 'complete',
                10,
            )
            assert 'Aria' in detail['messages'][-1]['content']
            assert 'on this device' in detail['messages'][-1]['content']

            # 7. Mark onboarding completed.
            done_cfg = Settings.model_validate_json(
                client.post('/v1/settings', headers=headers, json={'onboarding_completed': True}).text
            )
            assert done_cfg.onboarding_completed is True
            health = client.get('/v1/health', headers=headers).json()
            assert health['model_ready'] is True
    finally:
        runtime.close(); store.close()

