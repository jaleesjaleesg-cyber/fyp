"""Bounded qualification of the actual product runtime on an allocated GPU host.

Only synthetic prompts/fixtures. Native private pipes, no foreign inference
server. Tools here are an experiment allowlist, not the future product gateway.
Run with the locked product Python 3.11 environment. Outputs atomic evidence.
"""
from pathlib import Path
import argparse,hashlib,json,os,secrets,subprocess,threading,time,traceback
from fyp_contracts.models import ComputeSettings,SendMessage
from fyp_supervisor.native_runtime import NativeRuntime,verify_backend
from fyp_supervisor.store import Store
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller,evaluate


def wait(read,predicate,seconds=300):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        value=read()
        if predicate(value):return value
        time.sleep(.05)
    raise TimeoutError(str(read())[:600])


def memory(runtime):
    result={'system_gpu':subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total,memory.used,memory.free','--format=csv,noheader,nounits'],text=True).strip()}
    pid=runtime.status()['pid']
    if pid:
        result['worker_pid']=pid
        result['worker_smaps']={line.split(':')[0]:line.split(':',1)[1].strip() for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines()[1:] if ':' in line}
        rows=subprocess.check_output(['nvidia-smi','--query-compute-apps=pid,used_gpu_memory','--format=csv,noheader,nounits'],text=True)
        result['worker_gpu_mib']=[line.split(',')[1].strip() for line in rows.splitlines() if line.split(',')[0].strip()==str(pid)]
    return result


def collect(runtime,messages,*,tools=None,maximum=128,cancel_after=None):
    cancel=threading.Event();began=time.monotonic();first=None;parts=[];terminal=None;cancel_at=None
    for chunk in runtime.stream_chat(runtime.generation_target(),messages,cancel,max_tokens=maximum,tools=tools):
        piece=chunk.get('message',{}).get('content','')
        if piece:
            if first is None:first=time.monotonic()-began
            parts.append(piece)
            if cancel_after is not None and len(parts)>=cancel_after and cancel_at is None:
                cancel_at=time.monotonic();cancel.set()
        if chunk.get('done'):terminal=chunk
    elapsed=time.monotonic()-began
    return {'text':''.join(parts),'first_piece_seconds':first,'seconds':elapsed,'pieces':len(parts),'terminal':terminal,
            'cancel_seconds':time.monotonic()-cancel_at if cancel_at else None,
            'tokens_per_second':terminal.get('eval_count',0)/elapsed if terminal else None}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--models',type=Path,required=True)
    parser.add_argument('--profile',type=Path,required=True);parser.add_argument('--report',type=Path,required=True);args=parser.parse_args()
    report={'version':1,'passed':False,'location':'remote_colab','engine':'fyp-native','foreign_application_required':False,'phases':{},'started_at':time.time()}
    store=Store(args.profile/'db.sqlite');runtime=NativeRuntime(store,args.profile,runtime_home=args.workspace/'.local/native/backend',models_dir=args.models)
    chats=None
    def save():
        temp=args.report.with_suffix('.partial');temp.write_text(json.dumps(report,indent=2)+'\n');os.replace(temp,args.report)
    def load(mode,layers,model,context=4096):
        runtime.configure(ComputeSettings(mode=mode,gpu_layers=layers,context_tokens=context))
        runtime.request_switch(model)
        state=wait(runtime.status,lambda s:s['state'] in {'ready','degraded','failed'},600)
        if state['state']!='ready':raise RuntimeError('Model did not pass actual readiness: '+json.dumps(state))
        return {'status':state,'execution':runtime.execution,'memory':memory(runtime)}
    try:
        report['source_sha256']={name:hashlib.sha256((args.workspace/name).read_bytes()).hexdigest() for name in
            ['services/inference/worker.cpp','services/inference/tools.hpp','services/inference/CMakeLists.txt',
             'services/supervisor/src/fyp_supervisor/native_runtime.py','services/supervisor/src/fyp_supervisor/compute.py',
             'services/supervisor/src/fyp_supervisor/model_files.py','vendor/llama.cpp/src/models/qwen3next.cpp',
             'vendor/llama.cpp.provenance.json','experiments/cloud/native_probe.py']}
        report['backend_manifest']=verify_backend(runtime.runtime_home)
        report['hardware']=runtime.hardware();report['backend']=runtime.backend_hardware();save()
        assert report['backend']['cuda_compiled'] and report['backend']['devices']
        small='qwen3:1.7b';big='qwen3-coder-next:q4_K_M'
        for mode in ['cpu','gpu']:
            phase=load(mode,-1,small)
            phase['answer']=collect(runtime,[{'role':'user','content':'Reply with exactly NATIVE_OK.'}],maximum=32)
            assert 'NATIVE_OK' in phase['answer']['text']
            assert phase['execution']['compute']==mode
            report['phases']['small_'+mode]=phase;save()
        phase=load('auto',-1,big,16384);report['phases']['next_gpu']=phase;save()
        assert phase['execution']['compute']=='gpu' and phase['execution']['offloaded_layers']>0
        chats=Conversations(store,runtime);caller=Caller(store.identity['user_id'],'direct_ui')
        began=time.monotonic();sent=chats.send(caller,SendMessage(idempotency_key='native_cuda_stream',content='My favorite color is teal. Acknowledge in one sentence.'))
        detail=lambda:chats.detail(caller.user_id,sent['conversation_id'])
        first=wait(lambda:detail()['messages'][-1],lambda m:bool(m['content']) or m['status']=='failed',180)
        phase['durable_first_piece_seconds']=time.monotonic()-began
        reply=wait(lambda:detail()['messages'][-1],lambda m:m['status'] in {'complete','failed'},180)
        assert reply['status']=='complete' and reply['content'];phase['durable_reply']=reply['content']
        chats.send(caller,SendMessage(idempotency_key='native_cuda_recall',conversation_id=sent['conversation_id'],content='What is my favorite color? Reply with just the color.'))
        recall=wait(lambda:detail()['messages'][-1],lambda m:m['status'] in {'complete','failed'},180)
        assert recall['status']=='complete' and 'teal' in recall['content'].lower();phase['recall']=recall['content']
        cancelled=collect(runtime,[{'role':'user','content':'Count all the numbers from 1 to 10000 with commas. Keep going.'}],maximum=1024,cancel_after=10)
        assert cancelled['pieces']>=10 and cancelled['cancel_seconds'] is not None and cancelled['cancel_seconds']<3
        assert cancelled['terminal'] and cancelled['terminal']['cancelled'];phase['cancellation']=cancelled
        reused=collect(runtime,[{'role':'user','content':'Reply exactly REUSED_OK.'}],maximum=32)
        assert 'REUSED_OK' in reused['text'];phase['after_cancel']=reused
        # The model must ask; only this experiment dispatches the single exact
        # synthetic lookup after validating both its name and arguments.
        tools=[{'type':'function','function':{'name':'read_probe','description':'Read the synthetic verification token. The token is not available from memory.',
               'parameters':{'type':'object','properties':{'key':{'type':'string','enum':['verification']}},'required':['key'],'additionalProperties':False}}}]
        messages=[{'role':'system','content':'Use the provided function when asked for the verification token. Never invent the token.'},
                  {'role':'user','content':'Call read_probe with key verification, then tell me the exact token returned by it.'}]
        proposal=collect(runtime,messages,tools=tools,maximum=256);calls=proposal['terminal']['tool_calls']
        assert len(calls)==1 and calls[0]['function']=={'name':'read_probe','arguments':{'key':'verification'}},proposal
        token='native_'+secrets.token_hex(12);fixture=args.profile/'synthetic-tool-fixture.txt';fixture.write_text(token)
        # No file path, shell command, URL, or tool name from model text is used.
        result=fixture.read_text();messages+=[{'role':'assistant','content':'','tool_calls':calls},{'role':'tool','content':json.dumps({'token':result})}]
        final=collect(runtime,messages,tools=tools,maximum=128)
        assert token in final['text'];assert not final['terminal']['tool_calls'];fixture.unlink()
        phase['tools']={'proposal':proposal,'result':final,'exact_allowlist_verified':True,'synthetic_fixture_only':True,
                        'production_general_tool_gateway_enabled':False,'ungranted_external_denied':evaluate(None,user_id=caller.user_id,job_id='test',capability='model.generate',location='remote_provider')[0] is False}
        snapshot=detail()['messages'];chats.close();chats=None
        assert Conversations(store,None).detail(caller.user_id,sent['conversation_id'])['messages']==snapshot
        phase['durable_snapshot_preserved']=True;phase['memory_after_generation']=memory(runtime);save()
        hybrid=load('gpu',12,big,4096)
        hybrid['answer']=collect(runtime,[{'role':'user','content':'Reply exactly HYBRID_OK.'}],maximum=32)
        assert 'HYBRID_OK' in hybrid['answer']['text']
        assert hybrid['execution']['offloaded_layers']==12 and hybrid['execution']['total_layers']>12
        report['phases']['next_hybrid']=hybrid;save()
        os.environ['CUDA_VISIBLE_DEVICES']='';runtime.backend_cache=None
        fallback=load('auto',-1,small)
        fallback['binary']=Path('/proc/'+str(runtime.status()['pid'])+'/exe').resolve().name
        assert fallback['execution']['compute']=='cpu' and fallback['binary']=='fyp-inference-cpu'
        try:runtime.configure(ComputeSettings(mode='gpu'))
        except ValueError as exc:fallback['explicit_gpu_refusal']=str(exc)
        else:raise AssertionError('Explicit GPU mode must refuse when device visibility hides all GPUs')
        assert runtime.ready
        report['phases']['gpu_disabled_fallback']=fallback;save()
        # CPU-only comparison was measured on the small model to bound cost.
        report['large_cpu_comparison']='Not run; hybrid and full GPU measured on the 51.7 GB model, CPU/GPU comparison on 1.7B.'
        report['passed']=True
    except BaseException as exc:
        report['error']=str(exc);report['traceback']=traceback.format_exc();raise
    finally:
        if chats:chats.close()
        pid=runtime.status()['pid'];runtime.close();store.close()
        report['cleanup']={'runtime_closed':True,'worker_pid':pid,'worker_alive':bool(pid and Path('/proc/'+str(pid)).exists())}
        report['finished_at']=time.time();save()

if __name__=='__main__':main()
