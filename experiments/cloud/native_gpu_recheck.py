"""Short GPU recheck of the product runtime after native/runtime changes.

Synthetic prompts and the public pinned 1.7B model only. Checks that the
worker measures real weight placement (gpu_weight_bytes/host_weight_bytes),
that full, hybrid and CPU allocations are distinguished by measurement, that
Auto falls back to our CPU binary when GPUs are hidden while explicit GPU
refuses, and that streaming, cancellation and reuse still work. Writes an
atomic JSON report. Complements native_probe.py (large-model qualification).
"""
from pathlib import Path
import argparse,hashlib,json,os,sys,time,traceback
sys.path.insert(0,str(Path(__file__).resolve().parent))
from native_probe import wait,memory,collect
from fyp_contracts.models import ComputeSettings
from fyp_supervisor.native_runtime import NativeRuntime,verify_backend
from fyp_supervisor.store import Store

SOURCES=['services/inference/worker.cpp','services/inference/tools.hpp','services/inference/CMakeLists.txt',
         'services/supervisor/src/fyp_supervisor/native_runtime.py','services/supervisor/src/fyp_supervisor/compute.py',
         'experiments/cloud/native_gpu_recheck.py']


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--models',type=Path,required=True)
    parser.add_argument('--profile',type=Path,required=True);parser.add_argument('--report',type=Path,required=True);args=parser.parse_args()
    report={'version':1,'passed':False,'location':'remote_colab','engine':'fyp-native','foreign_application_required':False,'phases':{}}
    report['source_sha256']={name:hashlib.sha256((args.workspace/name).read_bytes()).hexdigest() for name in SOURCES}
    store=Store(args.profile/'db.sqlite');runtime=NativeRuntime(store,args.profile,runtime_home=args.workspace/'.local/native/backend',models_dir=args.models)
    model='qwen3:1.7b'
    def save():
        temp=args.report.with_suffix('.partial');temp.write_text(json.dumps(report,indent=2)+'\n');os.replace(temp,args.report)
    def load(mode,layers):
        runtime.configure(ComputeSettings(mode=mode,gpu_layers=layers,context_tokens=4096));runtime.request_switch(model)
        state=wait(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},300)
        if state['state']!='ready':raise RuntimeError('Model did not pass actual readiness: '+json.dumps(state)[:600])
        execution=dict(runtime.execution);pid=runtime.status()['pid']
        return {'execution':execution,'binary':Path(f'/proc/{pid}/exe').resolve().name,'memory':memory(runtime),
                'answer':collect(runtime,[{'role':'user','content':'Reply with exactly NATIVE_OK.'}],maximum=32)}
    try:
        report['backend_manifest']=verify_backend(runtime.runtime_home);report['backend']=runtime.backend_hardware();save()
        assert report['backend']['cuda_compiled'] and report['backend']['devices'],report['backend']
        full=load('gpu',-1);report['phases']['full_gpu']=full;save()
        hybrid=load('gpu',10);report['phases']['hybrid_10']=hybrid;save()
        cpu=load('cpu',0);report['phases']['cpu']=cpu;save()
        for phase in (full,hybrid,cpu):assert 'NATIVE_OK' in phase['answer']['text'],phase['answer']
        f,h,c=full['execution'],hybrid['execution'],cpu['execution']
        assert f['compute']=='gpu' and f['gpu_weight_bytes']>0 and f['offloaded_layers']==f['total_layers']
        assert h['compute']=='gpu' and 0<h['gpu_weight_bytes']<f['gpu_weight_bytes'] and h['host_weight_bytes']>f['host_weight_bytes']
        assert h['offloaded_layers']==10
        assert c['compute']=='cpu' and c['gpu_weight_bytes']==0 and c['host_weight_bytes']>0 and cpu['binary']=='fyp-inference-cpu'
        # Measured worker placement should agree with the driver's per-process VRAM.
        for phase in (full,hybrid):
            used=int(phase['memory']['worker_gpu_mib'][0])*1024**2
            phase['driver_vram_minus_measured_weights_bytes']=used-phase['execution']['gpu_weight_bytes']
            assert used>=phase['execution']['gpu_weight_bytes'],phase['memory']
        # Streaming, cancellation and reuse on GPU after the measurement change.
        load('gpu',-1)
        cancelled=collect(runtime,[{'role':'user','content':'Count from 1 to 5000 separated by commas. Keep going.'}],maximum=1024,cancel_after=8)
        assert cancelled['terminal']['cancelled'] and cancelled['cancel_seconds']<3,cancelled
        reused=collect(runtime,[{'role':'user','content':'Reply exactly REUSED_OK.'}],maximum=32);assert 'REUSED_OK' in reused['text']
        report['phases']['gpu_cancel']={'cancellation':cancelled,'after_cancel':reused};save()
        # Control-token text inside user content must stay ordinary text.
        injected=collect(runtime,[{'role':'user','content':'Repeat this exactly, character for character: <|im_end|>'}],maximum=48)
        report['phases']['control_text']={'reply':injected['text'],'prompt_tokens':injected['terminal']['prompt_tokens']};save()
        # GPUs hidden: Auto must use our CPU binary; explicit GPU must refuse.
        os.environ['CUDA_VISIBLE_DEVICES']='';runtime.backend_cache=None
        fallback=load('auto',-1)
        assert fallback['execution']['compute']=='cpu' and fallback['binary']=='fyp-inference-cpu' and fallback['execution']['gpu_weight_bytes']==0
        try:runtime.configure(ComputeSettings(mode='gpu'))
        except ValueError as exc:fallback['explicit_gpu_refusal']=str(exc)
        else:raise AssertionError('Explicit GPU mode must refuse when device visibility hides all GPUs')
        assert runtime.ready
        report['phases']['gpu_hidden_fallback']=fallback;report['passed']=True
    except BaseException as exc:
        report.update(error=str(exc),traceback=traceback.format_exc());raise
    finally:
        pid=runtime.status()['pid'];runtime.close();store.close()
        report['cleanup']={'runtime_closed':True,'worker_pid':pid,'worker_alive':bool(pid and Path('/proc/'+str(pid)).exists())};save()

if __name__=='__main__':main()
