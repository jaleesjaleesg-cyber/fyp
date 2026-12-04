"""Sustained-generation throughput of our native worker on an allocated GPU.

Synthetic prompt only. Reuses the product NativeRuntime and native_probe
helpers; complements native_probe.py, whose replies were too short (3-10
tokens) for meaningful tokens/second. Writes an atomic JSON report.
"""
from pathlib import Path
import argparse,json,os,sys,time,traceback
sys.path.insert(0,str(Path(__file__).resolve().parent))
from native_probe import wait,memory,collect
from fyp_contracts.models import ComputeSettings
from fyp_supervisor.native_runtime import NativeRuntime
from fyp_supervisor.store import Store

PROMPT=[{'role':'user','content':'Write a detailed, plain-text explanation of how a hash table handles collisions. Do not stop early.'}]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--models',type=Path,required=True)
    parser.add_argument('--profile',type=Path,required=True);parser.add_argument('--report',type=Path,required=True);args=parser.parse_args()
    store=Store(args.profile/'db.sqlite');runtime=NativeRuntime(store,args.profile,runtime_home=args.workspace/'.local/native/backend',models_dir=args.models)
    report={'version':1,'passed':False,'location':'remote_colab','engine':'fyp-native','runs':[]}
    def save():
        temp=args.report.with_suffix('.partial');temp.write_text(json.dumps(report,indent=2)+'\n');os.replace(temp,args.report)
    try:
        for model,mode,layers,maximum in [('qwen3-coder-next:q4_K_M','gpu',-1,256),('qwen3-coder-next:q4_K_M','gpu',24,128),
                                          ('qwen3-coder-next:q4_K_M','gpu',12,128),('qwen3:1.7b','cpu',0,128),('qwen3:1.7b','gpu',-1,256)]:
            began=time.monotonic();runtime.configure(ComputeSettings(mode=mode,gpu_layers=layers,context_tokens=4096));runtime.request_switch(model)
            state=wait(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},900)
            if state['state']!='ready':raise RuntimeError(json.dumps(state)[:500])
            load=time.monotonic()-began
            result=collect(runtime,PROMPT,maximum=maximum)
            term=result['terminal'];decode=result['seconds']-(result['first_piece_seconds'] or 0)
            run={'model':model,'mode':mode,'requested_layers':layers,'offloaded_layers':runtime.execution['offloaded_layers'],
                 'total_layers':runtime.execution['total_layers'],'load_and_check_seconds':round(load,2),'prompt_tokens':term['prompt_tokens'],
                 'generated_tokens':term['eval_count'],'first_piece_seconds':round(result['first_piece_seconds'],3),
                 'decode_tokens_per_second':round((term['eval_count']-1)/decode,1) if decode>0 else None,'memory':memory(runtime)}
            assert term['eval_count']>=32,run
            report['runs'].append(run);save()
        report['passed']=True
    except BaseException as exc:report.update(error=str(exc),traceback=traceback.format_exc());raise
    finally:
        runtime.close();store.close();save()

if __name__=='__main__':main()
