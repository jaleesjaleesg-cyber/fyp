"""Current product native runtime proofs, distinct from legacy transport tests."""
import hashlib,json,time,os,signal
from pathlib import Path
import pytest
from fyp_contracts.models import SendMessage,RuntimeOverview
from fyp_supervisor.native_runtime import NativeRuntime,verify_backend,default_backend
from fyp_supervisor.model_files import gguf_metadata,blob_path
from fyp_supervisor.store import Store
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller
from fyp_supervisor.models import Models
from engine_stub import wait_for
from gguf_fixture import tiny_gguf
from test_models import registry

ROOT=Path(__file__).resolve().parents[2]
MODELS=ROOT/'.local/m0/models'
REAL=default_backend().joinpath('fyp-inference').is_file() and MODELS.is_dir()

def test_native_missing_or_tampered_backend_refuses_execution(tmp_path):
    store=Store(tmp_path/'db.sqlite');manager=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    try:
        assert manager.status()['state']=='not_installed'
        assert manager.generation_target() is None
        RuntimeOverview.model_validate_json(json.dumps(manager.overview()))
        home=tmp_path/'missing';home.mkdir()
        (home/'fyp-inference').write_text('not executable')
        (home/'backend.json').write_text(json.dumps({'engine':'fyp-native','backend_revision':'wrong','files':{}}))
        assert manager.make_installer().status()['state']=='failed'
        assert manager.status()['state']=='invalid' and manager.status()['pid'] is None
        assert manager.existing()==[]
        from fyp_supervisor.native_runtime import REVISION
        original=(home/'fyp-inference').read_bytes()
        (home/'backend.json').write_text(json.dumps({'engine':'fyp-native','backend_revision':REVISION,
                                                   'files':{'fyp-inference':hashlib.sha256(original).hexdigest()}}))
        assert manager.make_installer().start_verify()['state']=='complete'
        assert manager.status()['state']=='stopped'
        (home/'fyp-inference').write_bytes(b'!'+original[1:])
        assert manager.make_installer().status()['state']=='failed'
        assert manager.status()['state']=='invalid'
        (home/'fyp-inference').write_bytes(original)
        assert manager.make_installer().start_verify()['state']=='complete'
        assert manager.status()['state']=='stopped'

    finally:manager.close();store.close()


def test_gguf_and_blob_paths_reject_malformed_inputs(tmp_path):
    valid=tmp_path/'valid.gguf';valid.write_bytes(tiny_gguf())
    assert gguf_metadata(valid)['general.architecture']=='qwen3'
    valid.write_bytes(valid.read_bytes()[:-4])
    with pytest.raises(ValueError,match='missing'):gguf_metadata(valid)
    for digest in ['../../outside','sha256:../outside','sha256:'+'z'*64]:
        with pytest.raises(ValueError):blob_path(tmp_path,digest)
    target=tmp_path/'blobs'/('sha256-'+'a'*64);target.parent.mkdir();target.symlink_to(valid)
    with pytest.raises(ValueError,match='symlinks'):blob_path(tmp_path,'sha256:'+'a'*64)


def test_same_size_corruption_detected_and_download_repairs_it(manager_factory,registry):
    from test_models import make_models,finished
    manager=manager_factory();models=make_models(manager,registry)
    models.download('demo-small');assert finished(models)['state']=='complete'
    data=json.loads(registry.manifests['small']);blob=data['layers'][0]
    path=models._blob(blob['digest']);before=path.read_bytes();path.write_bytes(bytes([before[0]^1])+before[1:])
    assert path.stat().st_size==len(before)
    assert models.installed()[0]['status']=='incomplete'
    models.download('demo-small');assert finished(models)['state']=='complete'
    assert path.read_bytes()==before and models.installed()[0]['status']=='verified'


def test_automatic_import_keeps_versions_without_starting_an_engine(manager_factory,registry):
    from test_models import make_models
    manager=manager_factory();models=make_models(manager,registry)
    models.start()
    try:
        path=models.imports/'Example.gguf';path.write_bytes(tiny_gguf('First'))
        wait_for(models.installed,lambda rows:len(rows)==1,8)
        first=models.installed()[0]['name']
        path.write_bytes(tiny_gguf('Second'))
        wait_for(models.installed,lambda rows:len(rows)==2,8)
        assert first in {row['name'] for row in models.installed()}
        assert manager.status()['owned'] is False
        assert not registry.requests
        assert path.exists()
    finally:models.close()


@pytest.mark.skipif(not REAL,reason='Source-built native worker and prepared model weights are not present')
def test_real_native_conversation_cancel_recovery_and_no_server(tmp_path):
    store=Store(tmp_path/'db.sqlite');profile=tmp_path/'profile';runtime=NativeRuntime(store,profile,models_dir=MODELS)
    chats=None;report={'engine':'fyp-native','external_application_required':False}
    try:
        runtime.request_start(probe=True)
        state=wait_for(runtime.status,lambda s:s['state']=='ready',60)
        assert state['engine']=='fyp-native' and state['endpoint'] is None
        assert Path(f"/proc/{state['pid']}/exe").resolve().name=='fyp-inference'
        chats=Conversations(store,runtime);caller=Caller(store.identity['user_id'],'direct_ui')
        first=chats.send(caller,SendMessage(idempotency_key='native_real_first',content='My favorite color is teal. Reply with one short sentence.'))
        detail=lambda:chats.detail(caller.user_id,first['conversation_id'])
        reply=wait_for(lambda:detail()['messages'][-1],lambda m:m['status'] in {'complete','failed'},60)
        assert reply['status']=='complete' and reply['content']
        second=chats.send(caller,SendMessage(idempotency_key='native_real_recall',conversation_id=first['conversation_id'],content='What is my favorite color? Answer with only the color.'))
        recall=wait_for(lambda:detail()['messages'][-1],lambda m:m['status'] in {'complete','failed'},60)
        assert recall['status']=='complete' and 'teal' in recall['content'].lower()
        long=chats.send(caller,SendMessage(idempotency_key='native_real_cancel',conversation_id=first['conversation_id'],content='Count from 1 to 300, separated by commas.'))
        wait_for(lambda:detail()['messages'][-1],lambda m:m['status']=='streaming' and bool(m['content']),30)
        began=time.monotonic();chats.cancel(caller,long['assistant_message']['message_id'])
        cancelled=wait_for(lambda:detail()['messages'][-1],lambda m:m['status']=='cancelled',3)
        seconds=time.monotonic()-began
        assert seconds<2 and cancelled['content']
        snapshot=detail()['messages'];chats.close();chats=None;runtime.close();store.close()
        store=Store(tmp_path/'db.sqlite')
        assert Conversations(store,None).detail(caller.user_id,first['conversation_id'])['messages']==snapshot
        report.update(passed=True,answer_probe=state['probe'],conversation_completed=True,recall_passed=True,
                      cancellation_seconds=round(seconds,3),partial_preserved=True,messages_survive_restart=True,
                      private_pipe_transport=True,no_runtime_http_endpoint=True)
        if os.environ.get('FYP_WRITE_EVIDENCE')=='1':
            (ROOT/'docs/development/evidence/native-reuse-real-conversation.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        if chats:chats.close()
        runtime.close();store.close()


def test_refused_delete_does_not_unload_the_active_model(manager_factory,registry):
    from test_models import make_models,finished
    manager=manager_factory();models=make_models(manager,registry)
    models.download('demo-small');assert finished(models)['state']=='complete'
    calls=[];manager.unload=lambda name:calls.append(name)
    class ActiveTask:
        def is_alive(self):return True
    models.thread=ActiveTask()
    with pytest.raises(Exception,match='current model task'):models.delete('demo:small')
    assert not calls and models.installed()
    models.thread=None


@pytest.fixture
def real_library_profile():
    # Model copies must live on disk. Fedora /tmp is tmpfs; two copies of a
    # 1.3 GB model would consume test-host RAM and distort resource admission.
    import tempfile
    root=ROOT/'.local/native/test-profiles';root.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:yield Path(directory)


@pytest.mark.skipif(not REAL,reason='Source-built native worker and prepared model weights are not present')
def test_real_writable_model_library_import_switch_unload_delete_offline(real_library_profile):
    """Fresh owned profile; real weights, runtime, API and shared blob lifecycle."""
    tmp_path=real_library_profile
    from fastapi.testclient import TestClient
    from fyp_supervisor.api import create_app
    from fyp_supervisor.model_files import installed_records
    from test_models import finished
    from unittest.mock import patch
    import shutil
    source=installed_records(MODELS)['qwen3:1.7b']['path']
    store=Store(tmp_path/'db.sqlite');runtime=NativeRuntime(store,tmp_path/'profile')
    imports=runtime.profile/'imports';imports.mkdir(parents=True)
    first=imports/'Assistant.Q4.gguf';shutil.copyfile(source,first)
    os.utime(first,(time.time()-20,time.time()-20))
    store.set_setting('source_access','strict_local')
    app=create_app(store,'test-secret',runtime=runtime)
    report={'fresh_owned_library':True,'network_attempts':0,'engine':'fyp-native'}
    try:
        with patch('urllib.request.OpenerDirector.open',side_effect=AssertionError('Offline lifecycle must never contact a source')) as outbound:
            with TestClient(app,base_url='http://127.0.0.1',headers={'Authorization':'Bearer test-secret'}) as client:
                assert client.post('/v1/models/import',json={}).status_code==202
                rows=wait_for(lambda:client.get('/v1/models').json()['installed'],lambda rows:len(rows)==1,60)
                one=rows[0]['name']
                assert client.post('/v1/models/use',json={'name':one}).status_code==202
                wait_for(runtime.status,lambda s:s['state']=='ready',90)
                assert runtime.generation_target()['model']==one
                # Another model identity sharing the same bytes coexists.
                two=imports/'Second.Q4.gguf';os.link(first,two);os.utime(two,(time.time()-20,time.time()-20))
                assert client.post('/v1/models/import',json={}).status_code==202
                rows=wait_for(lambda:client.get('/v1/models').json()['installed'],lambda rows:len(rows)==2,60)
                second=next(row['name'] for row in rows if row['name']!=one)
                assert client.post('/v1/models/use',json={'name':second}).status_code==202
                wait_for(runtime.status,lambda s:s['state']=='ready' and s['probe']['model']==second,90)
                assert client.post('/v1/models/unload',json={'name':second}).status_code==200
                assert runtime.status()['pid'] is None and runtime.generation_target() is None
                assert client.post('/v1/models/use',json={'name':second}).status_code==202
                wait_for(runtime.status,lambda s:s['state']=='ready',90)
                removed=client.post('/v1/models/delete',json={'name':second}).json()
                assert removed['shared_kept']==2 and removed['freed_bytes']==0
                assert runtime.status()['pid'] is None and store.setting('active_model')==''
                assert first.exists() and two.exists()
                remaining=client.get('/v1/models').json()['installed'];assert [m['name'] for m in remaining]==[one]
                assert client.post('/v1/models/use',json={'name':one}).status_code==202
                wait_for(runtime.status,lambda s:s['state']=='ready',90)
                report.update(passed=True,imported_models=2,real_switch_checks=4,shared_blobs_preserved=True,
                              active_delete_unloads=True,explicit_unload=True,originals_preserved=True,strict_local=True)
                assert not outbound.called
    finally:
        runtime.close();store.close()
    if os.environ.get('FYP_WRITE_EVIDENCE')=='1':
        (ROOT/'docs/development/evidence/b202-real-native-lifecycle.json').write_text(json.dumps(report,indent=2)+'\n')


# Fake workers speak the native pipe protocol so the supervisor's real spawn,
# fallback, confirmation and stop paths run without model weights or CUDA.
FAKE_WORKER='''#!{python} -I
import json,sys,time
from pathlib import Path
name=Path(sys.argv[0]).name;behavior={behavior!r}
if sys.argv[1]=='--hardware':
    print(json.dumps({{'protocol':1,'cuda_compiled':True,'gpu_offload':True,'devices':[{{'id':'CUDA0','name':'Fake','free_bytes':64*1024**3,'total_bytes':64*1024**3}}]}}),flush=True);sys.exit(0)
with open({log!r},'a') as out:out.write(name+'\\n')
if behavior=='oom':print(json.dumps({{'error':'CUDA out of memory'}}),flush=True);sys.exit(7)
if behavior=='slow':time.sleep(60)
gpu=behavior in {{'good','unconfirmed'}}
print(json.dumps({{'ready':True,'protocol':1,'context_tokens':4096,'architecture':'qwen3','binary':name,'compute':'gpu' if gpu else 'cpu',
    'offloaded_layers':9 if gpu else 0,'total_layers':9,'gpu_weight_bytes':3*1024**2 if behavior=='good' else 0,
    'host_weight_bytes':1024**2 if behavior=='good' else 4*1024**2,'weight_buffers':{{'CUDA0':3*1024**2,'CPU_Mapped':1024**2}} if behavior=='good' else {{'CPU':4*1024**2}}}}),flush=True)
for line in sys.stdin:
    print(json.dumps({{'piece_hex':'READY_OK'.encode().hex()}}),flush=True);print(json.dumps({{'done':True}}),flush=True)
'''

def fake_backend(home,log,*,main='good',cpu='cpu',list_cpu=True,cuda=True):
    import sys
    from fyp_supervisor.native_runtime import REVISION
    home.mkdir(parents=True,exist_ok=True);files={}
    for name,behavior in [('fyp-inference',main),('fyp-inference-cpu',cpu)]:
        if behavior is None:continue
        path=home/name;path.write_text(FAKE_WORKER.format(python=sys.executable,behavior=behavior,log=str(log)));path.chmod(0o755)
        if name=='fyp-inference' or list_cpu:files[name]=hashlib.sha256(path.read_bytes()).hexdigest()
    (home/'backend.json').write_text(json.dumps({'engine':'fyp-native','backend_revision':REVISION,'build':{'cuda':cuda},'files':files}))

def fake_model(models):
    data=tiny_gguf('Fake');digest=hashlib.sha256(data).hexdigest()
    (models/'blobs').mkdir(parents=True,exist_ok=True);(models/'blobs'/('sha256-'+digest)).write_bytes(data)
    manifest=models/'manifests/registry.ollama.ai/library/fake/latest';manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'layers':[{'mediaType':'application/vnd.fyp.gguf','digest':'sha256:'+digest,'size':len(data)}]}))
    return 'fake:latest'

@pytest.fixture
def fake_runtime(tmp_path):
    made=[]
    def make(mode='auto',**backend):
        log=tmp_path/'spawned.log';log.write_text('')
        fake_backend(tmp_path/'backend',log,**backend)
        store=Store(tmp_path/'db.sqlite');store.set_setting('compute_mode',mode)
        runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'backend',models_dir=tmp_path/'models')
        made.append((runtime,store));name=fake_model(tmp_path/'models')
        return runtime,name,lambda:log.read_text().split()
    yield make
    for runtime,store in made:runtime.close();store.close()

def test_confirmed_gpu_execution_reports_measured_weights(fake_runtime):
    runtime,name,spawned=fake_runtime('auto',main='good')
    runtime.request_probe(name);state=wait_for(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},30)
    assert state['state']=='ready' and spawned()==['fyp-inference']
    execution=runtime.execution
    assert execution['compute']=='gpu' and execution['gpu_weight_bytes']==3*1024**2 and execution['host_weight_bytes']==1024**2
    assert execution['reason']=='Worker measured 3 MiB of model weights on GPU, 1 MiB in system memory'
    assert execution['planned_reason'].startswith('CUDA allocation estimated') and execution['estimate_only']
    assert runtime.hardware()['selected_compute']=='gpu'
    RuntimeOverview.model_validate_json(json.dumps(runtime.overview()))

@pytest.mark.parametrize('failure',['oom','unconfirmed'])
def test_auto_cuda_failure_retries_same_model_on_verified_cpu_worker(fake_runtime,failure):
    runtime,name,spawned=fake_runtime('auto',main=failure)
    runtime.request_probe(name);state=wait_for(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},30)
    assert state['state']=='ready' and spawned()==['fyp-inference','fyp-inference-cpu']
    assert runtime.execution['compute']=='cpu' and runtime.execution['binary']=='fyp-inference-cpu' and runtime.execution['gpu_layers']==0
    assert runtime.execution['reason'].startswith('CUDA allocation failed; using CPU for the same model')
    assert (failure=='oom' and 'out of memory' in runtime.execution['reason']) or 'did not confirm GPU-resident' in runtime.execution['reason']

@pytest.mark.parametrize('failure',['oom','unconfirmed'])
def test_explicit_gpu_refuses_without_measured_gpu_weights(fake_runtime,failure):
    runtime,name,spawned=fake_runtime('gpu',main=failure)
    runtime.request_probe(name);state=wait_for(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},30)
    assert state['state']=='degraded' and state['pid'] is None and not state['owned']
    assert ('out of memory' if failure=='oom' else 'did not confirm GPU-resident') in state['detail']
    assert spawned()==['fyp-inference'] and runtime.execution is None  # no silent CPU run

@pytest.mark.parametrize('listed,symlink,cuda,expected',[(False,False,False,'fyp-inference'),(False,True,False,'fyp-inference'),(True,False,True,'fyp-inference-cpu')])
def test_cpu_plan_runs_only_a_manifest_listed_cpu_worker(fake_runtime,tmp_path,listed,symlink,cuda,expected):
    runtime,name,spawned=fake_runtime('cpu',main='cpu',list_cpu=listed,cuda=cuda)
    if symlink:
        cpu=tmp_path/'backend/fyp-inference-cpu';real=tmp_path/'elsewhere';cpu.rename(real);cpu.symlink_to(real)
    runtime.request_probe(name);state=wait_for(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},30)
    assert state['state']=='ready' and spawned()==[expected] and runtime.execution['binary']==expected

def test_cuda_manifest_without_cpu_worker_is_not_trusted(tmp_path):
    fake_backend(tmp_path/'backend',tmp_path/'log',list_cpu=False,cuda=True)
    with pytest.raises(ValueError,match='CPU worker'):verify_backend(tmp_path/'backend')

def test_stop_before_worker_start_leaves_no_worker_or_retry(fake_runtime):
    runtime,name,spawned=fake_runtime('auto',main='good')
    original=runtime.backend_hardware;calls=[]
    def stop_during_planning():
        value=original()
        if runtime.status()['state']=='probing' and not calls:calls.append(1);runtime.stop()  # lands in the pre-Popen window
        return value
    runtime.backend_hardware=stop_during_planning
    runtime.request_probe(name)
    wait_for(lambda:calls,bool,30);time.sleep(1);state=runtime.status()
    assert state['state']=='stopped' and state['pid'] is None and not state['owned']
    assert spawned()==[] and runtime.execution is None and runtime.process is None

def test_stop_during_model_load_kills_the_loading_worker(fake_runtime):
    runtime,name,spawned=fake_runtime('auto',main='slow')
    runtime.request_probe(name);wait_for(spawned,lambda names:names==['fyp-inference'],30)
    with runtime.lock:process=runtime.process
    assert process is not None and process.poll() is None
    runtime.stop()
    assert process.poll() is not None
    time.sleep(.5);state=runtime.status()
    assert state['state']=='stopped' and state['pid'] is None and spawned()==['fyp-inference']

def test_worker_thread_count_reserves_desktop_headroom():
    from fyp_supervisor.native_runtime import worker_thread_count
    assert worker_thread_count(0)==1
    assert worker_thread_count(1)==1
    assert worker_thread_count(2)==2
    assert worker_thread_count(4)==3
    assert worker_thread_count(6)==4
    assert worker_thread_count(8)==6
    assert worker_thread_count(12)==8
    assert worker_thread_count(16)==8

