"""Execution selection is independent of inventory and backed by worker evidence."""
import json,threading
import pytest
from fyp_contracts.models import ComputeSettings,RuntimeOverview
from fyp_supervisor.compute import plan,GIB
from fyp_supervisor.native_runtime import NativeRuntime
from fyp_supervisor.store import Store

HW={'memory_available_bytes':176*GIB}
GPU={'cuda_compiled':True,'gpu_offload':True,'devices':[{'id':'CUDA0','free_bytes':95*GIB,'total_bytes':96*GIB}]}
MODEL={'bytes':50*GIB,'metadata':{'general.architecture':'qwen3next','qwen3next.block_count':48}}
def config(**kw):return ComputeSettings(**kw).model_dump()

def test_auto_full_gpu_and_explicit_cpu():
    assert plan(config(),HW,GPU,MODEL)['gpu_layers']==-1
    cpu=plan(config(mode='cpu'),HW,GPU,MODEL)
    assert cpu['compute']=='cpu' and cpu['estimated_host_weights_bytes']==MODEL['bytes']

def test_auto_hybrid_uses_free_not_total_vram():
    gpu={**GPU,'devices':[{**GPU['devices'][0],'free_bytes':25*GIB}]}
    selected=plan(config(),HW,gpu,MODEL)
    assert 0<selected['gpu_layers']<49 and selected['estimated_host_weights_bytes']>25*GIB
    assert selected['estimate_only']

def test_explicit_layers_and_resource_refusals():
    assert plan(config(mode='gpu',gpu_layers=12),HW,GPU,MODEL)['gpu_layers']==12
    with pytest.raises(ValueError,match='free VRAM'):
        plan(config(mode='gpu',gpu_layers=48),HW,{**GPU,'devices':[{**GPU['devices'][0],'free_bytes':10*GIB}]},MODEL)
    with pytest.raises(ValueError,match='system RAM'):plan(config(mode='cpu'),{'memory_available_bytes':GIB},GPU,MODEL)

def test_auto_fallback_and_gpu_only_refusal():
    assert plan(config(),HW,{},MODEL)['compute']=='cpu'
    for backend in [{},{**GPU,'cuda_compiled':False},{**GPU,'devices':[]}]:
        with pytest.raises(ValueError,match='explicit GPU'):plan(config(mode='gpu'),HW,backend,MODEL)
    with pytest.raises(ValueError):plan(config(mode='gpu',device='CUDA9'),HW,GPU,MODEL)

@pytest.mark.parametrize('values',[{'gpu_layers':-2},{'gpu_layers':1001},{'context_tokens':0},{'device':'../../outside'},{'mode':'external'}])
def test_compute_contract_rejects_invalid_options(values):
    with pytest.raises(ValueError):config(**values)

def test_settings_persist_and_refuse_changes_during_generation(tmp_path):
    store=Store(tmp_path/'db');runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    try:
        runtime.configure(ComputeSettings(mode='cpu',context_tokens=8192,gpu_layers=6))
        assert runtime.overview()['compute_settings']['context_tokens']==8192
        runtime.io.acquire()
        try:
            with pytest.raises(ValueError,match='current answer'):runtime.configure(ComputeSettings())
        finally:runtime.io.release()
        RuntimeOverview.model_validate_json(json.dumps(runtime.overview()))
        assert store.setting('compute_mode')=='cpu'
        with pytest.raises(ValueError):runtime.configure(ComputeSettings(mode='gpu'))
        assert store.setting('compute_mode')=='cpu'
    finally:runtime.close();store.close()


def test_loader_environment_ignores_arbitrary_paths_and_honors_disabled_gpu(tmp_path,monkeypatch):
    from fyp_supervisor.native_runtime import worker_environment
    monkeypatch.setenv('LD_LIBRARY_PATH','/tmp/untrusted-model-libraries')
    monkeypatch.setenv('HTTP_PROXY','http://private-proxy.invalid')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','')
    env=worker_environment(tmp_path)
    assert '/tmp/untrusted-model-libraries' not in env.get('LD_LIBRARY_PATH','')
    assert 'HTTP_PROXY' not in env and env['CUDA_VISIBLE_DEVICES']==''
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','$(malicious command)')
    assert 'CUDA_VISIBLE_DEVICES' not in worker_environment(tmp_path)


def test_auto_falls_back_to_cpu_when_manual_layers_exceed_free_vram():
    small={**GPU,'devices':[{**GPU['devices'][0],'free_bytes':10*GIB}]}
    auto=plan(config(gpu_layers=48),HW,small,MODEL)
    assert auto['compute']=='cpu' and auto['gpu_layers']==0 and 'free VRAM' in auto['reason']
    assert auto['estimated_host_weights_bytes']==MODEL['bytes']
    with pytest.raises(ValueError,match='free VRAM'):plan(config(mode='gpu',gpu_layers=48),HW,small,MODEL)

def test_gpu_refusal_never_claims_cpu_and_keeps_metadata_guidance():
    small={**GPU,'devices':[{**GPU['devices'][0],'free_bytes':4*GIB}]}
    bare={'bytes':20*GIB,'metadata':{'general.architecture':'llama'}}
    with pytest.raises(ValueError) as refused:plan(config(mode='gpu'),HW,small,bare)
    assert 'using CPU' not in str(refused.value) and 'layer metadata is unavailable' in str(refused.value)
    tiny={**GPU,'devices':[{**GPU['devices'][0],'free_bytes':int(1.6*GIB)}]}  # room for no layer
    with pytest.raises(ValueError) as refused:plan(config(mode='gpu'),HW,tiny,MODEL)
    assert 'using CPU' not in str(refused.value) and 'explicit GPU mode cannot fall back' in str(refused.value)
    assert 'layer metadata is unavailable' in plan(config(),HW,small,bare)['reason']

def test_unknown_layer_count_caps_estimates_at_whole_model():
    gpu={**GPU,'devices':[{**GPU['devices'][0],'free_bytes':8*GIB}]}
    bare={'bytes':2*GIB,'metadata':{'general.architecture':'llama'}}
    manual=plan(config(gpu_layers=20),HW,gpu,bare)
    assert manual['compute']=='gpu' and manual['gpu_layers']==20
    assert manual['estimated_host_weights_bytes']==bare['bytes']  # unknown split: safe upper bound

def test_rejected_device_changes_no_state(tmp_path):
    assert ComputeSettings(device='CUDA0').device=='CUDA0' and ComputeSettings(device='CUDA42').device=='CUDA42'
    for device in ['CUDA01','CUDA00','CUDA100']:
        with pytest.raises(ValueError):ComputeSettings(device=device)
    store=Store(tmp_path/'db');runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    try:
        before={name:store.setting(name) for name in ['compute_mode','gpu_layers','context_tokens','compute_device']}
        stops=[];runtime.stop=lambda **kw:stops.append(kw)
        with pytest.raises(ValueError):runtime.configure(ComputeSettings.model_construct(mode='cpu',gpu_layers=0,context_tokens=16384,device='CUDA01'))
        assert stops==[] and {name:store.setting(name) for name in before}==before
        with pytest.raises(ValueError):store.set_settings([('compute_mode','cpu'),('compute_device','CUDA01')])
        assert store.setting('compute_mode')==before['compute_mode']
    finally:runtime.close();store.close()

def test_saved_settings_point_to_the_visible_control(tmp_path):
    store=Store(tmp_path/'db');runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    home=tmp_path/'missing';home.mkdir();(home/'fyp-inference').write_bytes(b'x')
    import hashlib
    from fyp_supervisor.native_runtime import REVISION
    (home/'backend.json').write_text(json.dumps({'engine':'fyp-native','backend_revision':REVISION,'files':{'fyp-inference':hashlib.sha256(b'x').hexdigest()}}))
    try:
        overview=runtime.configure(ComputeSettings(mode='cpu'))
        assert overview['runtime']['state']=='stopped' and 'start the engine' in overview['runtime']['detail']
    finally:runtime.close();store.close()

def test_explicit_gpu_refusal_is_not_reported_as_processor(tmp_path):
    store=Store(tmp_path/'db');runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    try:
        store.set_setting('compute_mode','gpu')
        value=runtime.hardware()
        assert value['selected_compute']=='unavailable' and value['compute_reason'].startswith('GPU mode cannot run')
        RuntimeOverview.model_validate_json(json.dumps(runtime.overview()))
    finally:runtime.close();store.close()


def test_hardware_allocation_snapshot_survives_concurrent_unload(tmp_path):
    """Reproduce an unload exactly between the old truth test and lookup."""
    store=Store(tmp_path/'db')
    runtime=NativeRuntime(store,tmp_path/'profile',runtime_home=tmp_path/'missing')
    class UnloadOnPoll:
        def poll(self):
            runtime.execution=None
            runtime.process=None
            return None
    try:
        runtime.execution={'compute':'cpu','reason':'Measured CPU allocation'}
        runtime.process=UnloadOnPoll()
        value=runtime.hardware()
        assert value['selected_compute']=='cpu'
        assert value['compute_reason']=='Measured CPU allocation'
        assert runtime.execution is None and runtime.process is None
    finally:
        runtime.close();store.close()
