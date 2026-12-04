"""Reproduce native CUDA qualification in an owned, bounded Colab G4 session.

Uploads only selected product source, public model pins and synthetic probes.
No Drive, foreign AI server, public inference listener or user files. Existing
Colab OAuth login is required. Secrets remain in the private CLI state/logs.
"""
from pathlib import Path
import argparse,hashlib,json,os,secrets,shutil,subprocess,tarfile,time
ROOT=Path(__file__).resolve().parents[1]
COLAB=shutil.which('colab') or '/home/goraya/.local/bin/colab'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ttl',type=int,default=7200)
    parser.add_argument('--jobs',type=int,default=8)
    parser.add_argument('--quick',action='store_true',help='Short recheck: 1.7B model only, measured placement/hybrid/CPU/fallback probe; no large-model or library run')
    args=parser.parse_args()
    if not 600<=args.ttl<=14400 or not 1<=args.jobs<=16:parser.error('TTL must be 600..14400 seconds and jobs 1..16')
    run=time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(3)
    state=ROOT/'.local/native-cloud'/run;state.mkdir(parents=True,mode=0o700)
    config=state/'sessions.json';session='fyp-native-'+run.lower();report=ROOT/'docs/development/evidence'/(('native-cuda-recheck-' if args.quick else 'native-cuda-')+run+'.json')
    control=state/'control.log';owned=False
    def cli(*values,timeout=90):
        with control.open('a') as output:
            subprocess.run([COLAB,'--config',str(config),*map(str,values)],stdout=output,stderr=subprocess.STDOUT,timeout=timeout,check=True)
    archive=state/'source.tar.gz'
    def include(info):
        return None if '__pycache__' in info.name or '.egg-info' in info.name else info
    with tarfile.open(archive,'w:gz') as tar:
        for name in ['vendor','services/inference','services/supervisor','packages/contracts','pyproject.toml','uv.lock',
                     'scripts/build_inference.py','scripts/model_store.py','experiments/cloud/profiles.json','experiments/cloud/native_probe.py','experiments/cloud/native_library_probe.py','experiments/cloud/native_gpu_recheck.py']:
            tar.add(ROOT/name,arcname=name,filter=include)
    job="""from pathlib import Path
import subprocess,sys,os,json,tarfile,traceback
r=Path('/content/fyp-native');root=r/'source'
def stage(name): (r/'stage.json').write_text(json.dumps({'stage':name}))
try:
 stage('product_environment')
 subprocess.run([sys.executable,'-m','pip','install','--quiet','--target',str(r/'uv-tools'),'uv==0.11.32','ninja==1.13.0'],check=True)
 uv=r/'uv-tools/bin/uv';ninja_dir=str(r/'uv-tools/bin')+':'+str(r/'uv-tools/ninja/data/bin')
 env={**os.environ,'UV_PYTHON_INSTALL_DIR':str(r/'python'),'UV_PROJECT_ENVIRONMENT':str(root/'.venv'),'UV_CACHE_DIR':str(r/'uv-cache')}
 subprocess.run([str(uv),'sync','--locked','--all-packages','--no-dev','--python','3.11.15'],cwd=root,env=env,check=True)
 py=root/'.venv/bin/python';stage('native_cuda_build')
 build_env={**os.environ,'PATH':ninja_dir+':/usr/local/cuda/bin:'+os.environ.get('PATH','/usr/bin:/bin')}
 subprocess.run([str(py),str(root/'scripts/build_inference.py'),'--cuda','--cuda-architectures','120','--jobs',JOBS],cwd=root,env=build_env,check=True)
 with tarfile.open(r/'backend-cuda.tar.gz','w:gz') as bt:bt.add(root/'.local/native/backend',arcname='backend')
 stage('verified_model_downloads');sys.path.insert(0,str(root/'scripts'));from model_store import acquire_ollama
 profiles=json.loads((root/'experiments/cloud/profiles.json').read_text())['profiles']
 for key in PROFILES:acquire_ollama(profiles[key],r/'models')
 stage('product_runtime_qualification')
 subprocess.run([str(py),str(root/'experiments/cloud'/PROBE),'--workspace',str(root),'--models',str(r/'models'),'--profile',str(r/'profile'),'--report',str(r/'result.json')],cwd=root,check=True)
 if LIBRARY:
  stage('library_api_qualification')
  subprocess.run([str(py),str(root/'experiments/cloud/native_library_probe.py'),'--profile',str(r/'library-profile'),'--report',str(r/'library-result.json')],cwd=root,check=True)
 stage('finished')
except BaseException:
 (r/'job-error.txt').write_text(traceback.format_exc());stage('failed');raise
""".replace('JOBS',repr(str(args.jobs))).replace('PROFILES',repr(['smoke-1.7b'] if args.quick else ['smoke-1.7b','coder-next-q4'])).replace('PROBE',repr('native_gpu_recheck.py' if args.quick else 'native_probe.py')).replace('LIBRARY',repr(not args.quick))
    boot=state/'bootstrap.py'
    boot.write_text("import pathlib,subprocess,sys,tarfile\nr=pathlib.Path('/content/fyp-native');r.mkdir(exist_ok=True)\n"
        "root=r/'source';root.mkdir(exist_ok=True)\nwith tarfile.open('/content/source.tar.gz') as t:t.extractall(root,filter='data')\n"
        "(r/'job.py').write_text("+repr(job)+")\n"
        "subprocess.Popen(['timeout','--kill-after=20',"+repr(str(args.ttl))+",sys.executable,str(r/'job.py')],stdout=(r/'job.log').open('w'),stderr=subprocess.STDOUT,start_new_session=True)\n")
    status=state/'status.py';status.write_text("from pathlib import Path\nimport json\nr=Path('/content/fyp-native')\nprint((r/'stage.json').read_text() if (r/'stage.json').exists() else '{}')\n")
    outcome={'run':run,'session':session,'passed':False,'session_stopped':False,'report':str(report)}
    try:
        print('Allocating owned G4 session '+session,flush=True);owned=True
        cli('new','--gpu','G4','-s',session,timeout=180)
        cli('upload','-s',session,archive,'/content/source.tar.gz',timeout=300)
        cli('exec','-s',session,'-f',boot,'--timeout','30')
        deadline=time.monotonic()+args.ttl;previous=None
        while time.monotonic()<deadline:
            result=subprocess.run([COLAB,'--config',str(config),'exec','-s',session,'-f',str(status),'--timeout','30'],capture_output=True,text=True,timeout=60)
            line=next((line for line in result.stdout.splitlines() if line.startswith('{')),None)
            if line:
                stage=json.loads(line).get('stage')
                if stage!=previous:print('Native qualification stage: '+str(stage),flush=True);previous=stage
                if stage in {'finished','failed'}:break
            time.sleep(20)
        else:raise TimeoutError('Native qualification lease expired')
        cli('download','-s',session,'/content/fyp-native/job.log',state/'remote.log',timeout=120)
        try:cli('download','-s',session,'/content/fyp-native/result.json',report,timeout=120)
        except subprocess.CalledProcessError:raise RuntimeError('No result report; inspect private remote.log')
        cuda_bundle=ROOT/'.local/product/fyp-native-cuda-colab-sm120.tar.gz'
        cuda_bundle.parent.mkdir(parents=True,exist_ok=True)
        try:
            cli('download','-s',session,'/content/fyp-native/backend-cuda.tar.gz',cuda_bundle,timeout=300)
            outcome['cuda_bundle_sha256']=hashlib.sha256(cuda_bundle.read_bytes()).hexdigest()
            outcome['cuda_bundle_bytes']=cuda_bundle.stat().st_size
        except subprocess.CalledProcessError:pass
        passed=bool(json.loads(report.read_text()).get('passed'))
        if args.quick and passed:
            shutil.copy2(report,ROOT/'docs/development/evidence/native-cuda-recheck.json')
        if not args.quick:
            library_report=report.with_name(report.stem+'-library.json')
            cli('download','-s',session,'/content/fyp-native/library-result.json',library_report,timeout=120)
            passed=passed and bool(json.loads(library_report.read_text()).get('passed'))
        outcome['passed']=passed
        if not outcome['passed']:raise RuntimeError('Native qualification failed; inspect '+str(report))
    finally:
        if owned:
            try:cli('stop','-s',session,timeout=90);outcome['session_stopped']=True
            except (subprocess.SubprocessError,OSError):pass
        (state/'outcome.json').write_text(json.dumps(outcome,indent=2)+'\n');os.chmod(state/'outcome.json',0o600)
        print(json.dumps(outcome),flush=True)

if __name__=='__main__':main()
