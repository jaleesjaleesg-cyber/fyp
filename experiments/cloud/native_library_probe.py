"""Actual authenticated product API: official download/cancel/resume and library lifecycle.

Synthetic prompts and a public pinned model only. The report never includes
connection tokens. Run after native_probe.py, on the same prepared target.
"""
from pathlib import Path
import argparse,json,os,shutil,subprocess,sys,time,urllib.request,traceback

def wait(read,test,seconds=180):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        result=read()
        if test(result):return result
        time.sleep(.05)
    raise TimeoutError(str(read())[:500])

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--profile',type=Path,required=True);parser.add_argument('--report',type=Path,required=True);args=parser.parse_args()
    args.profile.mkdir(parents=True,exist_ok=True,mode=0o700)
    report={'passed':False,'location':'remote_colab','real_supervisor_api':True,'foreign_inference_application':False}
    log=(args.profile/'probe-service.log').open('w');process=subprocess.Popen([sys.executable,'-m','fyp_supervisor','--state',str(args.profile)],stdout=log,stderr=log)
    connection=None
    def call(path,payload=None):
        request=urllib.request.Request(connection['url']+path,data=json.dumps(payload).encode() if payload is not None else None,
                headers={'Authorization':'Bearer '+connection['token'],'Content-Type':'application/json'})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=30) as response:return json.load(response)
    def task():return call('/v1/models')['task']
    def settled():return wait(task,lambda t:t['state'] in {'complete','failed','cancelled'},900)
    def ready(name):
        call('/v1/models/use',{'name':name})
        state=wait(lambda:call('/v1/runtime')['runtime'],lambda s:s['state']=='ready' and s.get('probe',{}).get('model')==name,180)
        assert state['probe']['model']==name;return state
    try:
        descriptor=args.profile/'connection.json'
        wait(lambda:descriptor.exists(),bool,60);connection=json.loads(descriptor.read_text());call('/v1/health')
        review=call('/v1/models/review',{'repository':'qwen3','tag':'1.7b'})
        report['official_preview']={k:review[k] for k in ['source_name','manifest_sha256']}
        assert review['manifest_sha256']=='8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7'
        call('/v1/models/download',{'id':'qwen3-1.7b'})
        wait(task,lambda t:t['bytes_done']>2*1024**2 and t['state']=='running',120)
        began=time.monotonic();call('/v1/models/cancel',{})
        cancelled=settled();assert cancelled['state']=='cancelled',cancelled
        report['cancel_seconds']=time.monotonic()-began;assert report['cancel_seconds']<5
        assert list((args.profile/'models/blobs').glob('*.partial'))
        report['resume_prefix_bytes']=max(p.stat().st_size for p in (args.profile/'models/blobs').glob('*.partial'))
        call('/v1/models/download',{'id':'qwen3-1.7b'});complete=settled();assert complete['state']=='complete',complete
        rows=call('/v1/models')['installed'];assert len(rows)==1 and rows[0]['status']=='verified'
        report['official_download_bytes']=complete['bytes_total'];report['readiness']=ready('qwen3:1.7b')['probe']
        # Pin the same immutable official data as a distinct user-accepted version.
        pin=call('/v1/models/pin',{'repository':'qwen3','tag':'1.7b','manifest_sha256':review['manifest_sha256']})
        entry=next(e for e in pin['catalog'] if e['id'].startswith('p'))
        call('/v1/models/download',{'id':entry['id']});assert settled()['state']=='complete'
        rows=call('/v1/models')['installed'];assert len(rows)==2
        ready(entry['name'])
        call('/v1/models/unload',{'name':entry['name']});assert call('/v1/runtime')['runtime']['pid'] is None
        removed=call('/v1/models/delete',{'name':entry['name']});assert removed['shared_kept']>0
        assert len(call('/v1/models')['installed'])==1
        call('/v1/settings',{'source_access':'strict_local'})
        from fyp_supervisor.model_files import installed_records
        source=installed_records(args.profile/'models')['qwen3:1.7b']['path'];imports=args.profile/'imports';imports.mkdir(exist_ok=True)
        original=imports/'Local-copy.gguf';shutil.copyfile(source,original);os.utime(original,(time.time()-10,time.time()-10))
        call('/v1/models/import',{});assert settled()['state']=='complete'
        rows=call('/v1/models')['installed'];local=next(row['name'] for row in rows if row['name'].startswith('local-copy:'))
        ready(local);call('/v1/models/delete',{'name':local})
        assert call('/v1/runtime')['runtime']['pid'] is None and original.exists()
        report.update(passed=True,actual_official_download_and_resume=True,variants_coexist=True,real_native_switches=True,
                      shared_blobs_preserved=True,explicit_unload=True,active_delete_unloads=True,strict_local_import=True,original_preserved=True)
    except BaseException as exc:report.update(error=str(exc),traceback=traceback.format_exc());raise
    finally:
        if process.poll() is None:
            try:
                if connection:call('/v1/shutdown',{})
            except OSError:process.terminate()
            try:process.wait(timeout=15)
            except subprocess.TimeoutExpired:process.kill();process.wait()
        log.close();report['supervisor_stopped']=process.poll() is not None
        args.report.write_text(json.dumps(report,indent=2)+'\n')

if __name__=='__main__':main()
