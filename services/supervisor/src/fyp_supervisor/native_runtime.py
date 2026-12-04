"""Own native runtime: no upstream application, HTTP server or discovery.

The worker is our executable built from the recorded native component source.
Only inherited private pipes carry model input/output. No public listener,
provider fallback, application CLI, model download, plugin or shell entry point.
"""
import codecs,errno,hashlib,json,os,queue,signal,stat,subprocess,sys,threading,time
from pathlib import Path
from contextlib import contextmanager
from fyp_contracts.models import now,identifier
from fyp_supervisor import hardware as hardware_module
from fyp_supervisor import compute
from fyp_supervisor.model_files import installed_records,checked_record,gguf_metadata

REVISION='7d7f0287530bc8981690f361d8c1627dbae1c99a'
PROTOCOL='1'

def default_backend():
    if getattr(sys,'frozen',False):return Path(sys.executable).parent/'native'
    return Path(__file__).resolve().parents[4]/'.local/native/backend'

def worker_environment(profile):
    # OS driver/runtime locations, never ambient loader paths or proxy settings.
    env={'PATH':'/usr/bin:/bin','HOME':str(profile),'LANG':'C.UTF-8'}
    locations=['/usr/lib64-nvidia','/usr/lib/x86_64-linux-gnu/nvidia/current',
               '/usr/local/cuda/lib64','/usr/local/cuda/targets/x86_64-linux/lib']
    trusted=[]
    for location in locations:
        try:
            path=Path(location).resolve();info=path.stat()
            if path.is_dir() and info.st_uid==0 and not info.st_mode&0o022:trusted.append(str(path))
        except OSError:pass
    if trusted:env['LD_LIBRARY_PATH']=os.pathsep.join(trusted)
    visible=os.environ.get('CUDA_VISIBLE_DEVICES')
    if visible is not None:
        import re
        if re.fullmatch(r'(?:-1|[0-9]+(?:,[0-9]+)*|GPU-[a-fA-F0-9-]+(?:,GPU-[a-fA-F0-9-]+)*|)',visible):env['CUDA_VISIBLE_DEVICES']=visible
    return env

def worker_thread_count(logical_cpus=None):
    # Reserve 1-2 cores on multi-core desktops for the OS, Tauri UI, and supervisor
    # so ggml-cpu barrier synchronization never busy-spins on contended cores.
    cpus=int(logical_cpus if logical_cpus is not None else (os.cpu_count() or 1))
    if cpus<=2:return max(1,cpus)
    if cpus<=4:return cpus-1
    return min(cpus-2,8)

def _read_backend_file(dir_fd,name):
    try:fd=os.open(name,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0),dir_fd=dir_fd)
    except FileNotFoundError:raise
    except OSError as exc:
        if exc.errno==errno.ELOOP:raise ValueError('Native backend failed integrity verification') from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):raise ValueError('Native backend failed integrity verification')
        chunks=[]
        while True:
            block=os.read(fd,1024*1024)
            if not block:break
            chunks.append(block)
        return b''.join(chunks)
    finally:os.close(fd)

def _verify_backend_once(home):
    home=Path(home)
    if home.is_symlink():raise ValueError('Backend directory symlinks are refused')
    flags=os.O_RDONLY|getattr(os,'O_DIRECTORY',0)|getattr(os,'O_NOFOLLOW',0)
    try:dir_fd=os.open(home,flags)
    except FileNotFoundError:raise
    except OSError as exc:
        if exc.errno==errno.ELOOP:raise ValueError('Backend directory symlinks are refused') from None
        raise
    try:
        dir_ino=os.fstat(dir_fd).st_ino
        try:
            raw_manifest=_read_backend_file(dir_fd,'backend.json')
            manifest=json.loads(raw_manifest.decode('utf-8'))
            if manifest.get('engine')!='fyp-native' or manifest.get('backend_revision')!=REVISION:raise ValueError('Unsupported native backend revision')
            if 'fyp-inference' not in manifest['files']:raise ValueError('Native worker is missing from the manifest')
            for name,expected in manifest['files'].items():
                if Path(name).name!=name:raise ValueError('Invalid backend manifest path')
                if hashlib.sha256(_read_backend_file(dir_fd,name)).hexdigest()!=expected:return None,dir_ino,raw_manifest
        except FileNotFoundError:
            # If RENAME_EXCHANGE swapped home to a new directory inode while we held the retired
            # directory fd (which stage_and_publish_backend then unlinks), signal retry on new inode.
            try:cur_ino=os.lstat(home).st_ino
            except OSError:raise
            if cur_ino!=dir_ino:return 'inode_swapped',dir_ino,b''
            raise
        # A CUDA build ships a hashed CPU worker; never run an unlisted one instead.
        if manifest.get('build',{}).get('cuda') and 'fyp-inference-cpu' not in manifest['files']:raise ValueError('CUDA backend is missing its verified CPU worker')
        return manifest,dir_ino,raw_manifest
    finally:os.close(dir_fd)

def verify_backend(home):
    prev_ino=None;prev_raw=None
    for attempt in range(4):
        result,dir_ino,raw=_verify_backend_once(home)
        if isinstance(result,dict):return result
        if result=='inode_swapped':continue
        if attempt>0 and dir_ino==prev_ino and raw==prev_raw:break
        prev_ino,prev_raw=dir_ino,raw
        time.sleep(0.005)
    raise ValueError('Native backend failed integrity verification')

def _size(value):
    return f'{value/1024**3:.1f} GiB' if value>=1024**3 else f'{round(value/1024**2)} MiB'

OOM_GUIDANCE = ('Reduce Context tokens or GPU layers in Models, unload the active model when idle, '
                'or switch to a smaller quantization. Nothing is ever sent to an external service.')
TOOL_FORMATS=('qwen3_json','qwen3_coder_xml')
TOOL_PROBE_TOOLS=[{'type':'function','function':{'name':'readiness_check','description':'Report the readiness check code.',
    'parameters':{'type':'object','properties':{'code':{'type':'string','enum':['TOOL_OK'],'description':'The check code'}},
                  'required':['code'],'additionalProperties':False}}}]
CRASH_GUIDANCE = ('The local worker stopped unexpectedly. A bounded local restart is attempted '
                  'automatically, or you can select Start engine in Models. No external service is used.')
EXTERNAL_ENV_KEYS = ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL',
                     'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'COHERE_API_KEY', 'MISTRAL_API_KEY',
                     'GROQ_API_KEY', 'OPENROUTER_API_KEY', 'TOGETHER_API_KEY', 'DEEPSEEK_API_KEY',
                     'OLLAMA_HOST', 'OLLAMA_ORIGINS', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')

def ignored_external_providers(environ=None):
    source = os.environ if environ is None else environ
    return sorted(key for key in EXTERNAL_ENV_KEYS if source.get(key))

def is_oom(text='', *, code=None, returncode=None):
    if code in {'out_of_memory', 'context_allocation_failed'} or returncode in {-9, 137}:
        return True
    low = str(text).lower()
    return any(marker in low for marker in (
        'out of memory', 'failed to allocate', 'cannot allocate memory', 'bad_alloc',
        'exceeds the configured token context budget', 'exceeds estimated free vram',
        'exceeds available system ram', 'cannot accommodate an estimated layer',
        'context could not be allocated', 'cudamalloc failed', 'not enough memory',
    ))

class NativeRuntime:
    def __init__(self,store,profile,*,runtime_home=None,models_dir=None,auto_restart=True,max_restarts=2,restart_backoff=0.4,idle_timeout_seconds=None):
        self.store,self.profile=store,Path(profile)
        self.runtime_home=Path(runtime_home) if runtime_home else default_backend()
        self.binary=self.runtime_home/'fyp-inference'
        self.models_dir=Path(models_dir) if models_dir else self.profile/'models'
        self.models_read_only=models_dir is not None
        self.models_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.lock=threading.RLock();self.io=threading.Lock();self.commands=queue.Queue()
        self.process=None;self.lines=None;self.model=None;self.closed=False;self.log=None;self.session_id=None
        self.reviewed_models=('qwen3:1.7b','qwen3:0.6b')
        self.execution=None;self.backend_cache=None;self.backend_checked=0;self.epoch=0
        self.auto_restart=auto_restart;self.max_restarts=max_restarts;self.restart_backoff=restart_backoff
        self.restart_attempts=0;self._restart_timer=None;self._crash_recorded_for_pid=None;self._log_offset=0
        self.last_active=time.monotonic();self.idle_unloaded=False;self.idle_unloaded_model=None
        self._idle_timeout_override=idle_timeout_seconds
        self.tool_format=None
        self.arbitrator=None
        self._status={'state':'stopped','reported_version':None,'probe':None,'tool_probe':None,'tool_format':None,'detail':'Native backend not started',
                      'failure_kind':None,'recovery_guidance':None,'restart_attempts':0,'idle_unloaded':False}
        self.owner=threading.Thread(target=self._owner,name='fyp-native-owner',daemon=True);self.owner.start()
        self._refresh()

    def _set(self,**changes):
        with self.lock:self._status.update(changes)

    def _worker_log_tail(self):
        try:
            path=self.profile/'native-worker.log'
            if not path.is_file():return ''
            with self.lock:offset=self._log_offset
            with path.open('rb') as handle:
                size=handle.seek(0,os.SEEK_END)
                start=max(offset,size-4096)
                handle.seek(start)
                return handle.read(max(0,size-start)).decode('utf-8','replace')
        except OSError:return ''

    def _cancel_restart_timer(self):
        with self.lock:
            if self._restart_timer is not None:
                self._restart_timer.cancel();self._restart_timer=None

    def _refresh(self):
        try:
            manifest=verify_backend(self.runtime_home)
            with self.lock:
                if self._status['state'] in {'invalid','not_installed'}:
                    self._status.update(state='stopped',detail='Native backend files verified; start the engine to check a model',
                                        failure_kind=None,recovery_guidance=None)
            return manifest
        except FileNotFoundError:self._set(state='not_installed',detail='The native backend is missing; install a complete application build')
        except (OSError,ValueError,KeyError,TypeError):self._set(state='invalid',detail='Native backend files failed verification; repair the application build')
        return False

    def idle_unload_seconds(self):
        if self._idle_timeout_override is not None:return float(self._idle_timeout_override)
        return int(self.store.setting('idle_unload_minutes'))*60.0

    def check_idle_unload(self,now_monotonic=None):
        if self.store.db.in_transaction:return False
        now_ts=time.monotonic() if now_monotonic is None else float(now_monotonic)
        timeout=self.idle_unload_seconds()
        with self.lock:
            if timeout<=0 or self._status['state']!='ready' or self.process is None or self.process.poll() is not None:
                return False
            if now_ts-self.last_active<timeout:
                return False
        if not self.io.acquire(blocking=False):return False
        try:
            timeout=self.idle_unload_seconds()
            with self.lock:
                if timeout<=0 or self._status['state']!='ready' or self.process is None or self.process.poll() is not None or now_ts-self.last_active<timeout:
                    return False
                unloaded_model=self.model;last_probe=self._status.get('probe')
                elapsed=round(now_ts-self.last_active,3)
            self._terminate()
            with self.lock:
                self.idle_unloaded=True;self.idle_unloaded_model=unloaded_model
                self._status.update(state='healthy',probe=last_probe,idle_unloaded=True,failure_kind=None,recovery_guidance=None,
                                    detail=f'Unloaded {unloaded_model} while idle to free memory; it will reload automatically on the next message')
            self._event('runtime.idle_unloaded',model=unloaded_model,idle_seconds=elapsed,location='local_runtime')
            return True
        finally:self.io.release()

    def _schedule_or_exhaust_restart(self,crashed_model,epoch,*,rc=None):
        with self.lock:
            can_restart=(self.auto_restart and not self.closed and bool(crashed_model)
                         and self.restart_attempts<self.max_restarts)
            if can_restart:
                self.restart_attempts+=1;attempt=self.restart_attempts
                delay=round(self.restart_backoff*(2**(attempt-1)),3)
                detail=f'The native worker stopped unexpectedly; bounded local restart {attempt}/{self.max_restarts} scheduled in {delay:.1f}s (no other engine is used)'
            elif self.restart_attempts>=self.max_restarts:
                detail=f'The native worker stopped unexpectedly; automatic local restart limit reached ({self.restart_attempts}/{self.max_restarts}). No other engine is used'
            else:
                detail='The native worker stopped unexpectedly; no other engine is used'
            self._status.update(state='failed',probe=None,detail=detail[:300],failure_kind='crash',
                                recovery_guidance=CRASH_GUIDANCE,restart_attempts=self.restart_attempts,idle_unloaded=False)
            self.idle_unloaded=False;self.idle_unloaded_model=None
        self._event('runtime.failed',reason='worker_exit',exit_code=rc,restart_attempts=self.restart_attempts,location='local_runtime')
        if can_restart:
            self._event('runtime.restart_scheduled',model=crashed_model,attempt=attempt,
                        max_attempts=self.max_restarts,backoff_seconds=delay,location='local_runtime')
            def trigger():
                if not self.closed and self.epoch==epoch:
                    self.commands.put(lambda:self._probe(crashed_model,epoch,auto_restart=True))
            timer=threading.Timer(delay,trigger);timer.daemon=True
            with self.lock:
                if self._restart_timer is not None:self._restart_timer.cancel()
                self._restart_timer=timer
            timer.start()

    def _handle_unexpected_exit(self):
        with self.lock:
            if self.process is None or self.process.poll() is None or self._status['state']=='probing':return
            pid=self.process.pid;rc=self.process.poll();crashed_model=self.model;epoch=self.epoch
            was_ready=self._status['state']=='ready' or bool((self._status.get('probe') or {}).get('passed'))
            if self._crash_recorded_for_pid==pid:return
            self._crash_recorded_for_pid=pid
            oom=is_oom(self._worker_log_tail(),returncode=rc)
            if oom or not was_ready:
                kind='out_of_memory' if oom else 'crash'
                guidance=OOM_GUIDANCE if oom else CRASH_GUIDANCE
                detail=('The native worker stopped unexpectedly due to out of memory; no other engine is used'
                        if oom else 'The native worker stopped unexpectedly; no other engine is used')
                self._status.update(state='failed',probe=None,detail=detail[:300],failure_kind=kind,
                                    recovery_guidance=guidance,restart_attempts=self.restart_attempts,idle_unloaded=False)
                self.idle_unloaded=False;self.idle_unloaded_model=None
        if oom or not was_ready:
            self._event('runtime.oom' if oom else 'runtime.failed',reason='out_of_memory' if oom else 'worker_exit',
                        exit_code=rc,restart_attempts=self.restart_attempts,location='local_runtime')
            return
        self._schedule_or_exhaust_restart(crashed_model,epoch,rc=rc)

    def status(self):
        self.check_idle_unload()
        arb = self.arbitrator.status() if self.arbitrator is not None else None
        with self.lock:
            dead_unexpected = (self.process is not None and self.process.poll() is not None and self._status['state']!='probing')
        if dead_unexpected and not self.store.db.in_transaction:
            self._handle_unexpected_exit()
        installed = sorted(installed_records(self.models_dir))
        with self.lock:
            return {'version':1,**self._status,'engine':'fyp-native','pinned_version':PROTOCOL,'owned':bool(self.process and self.process.poll() is None),
                    'pid':self.process.pid if self.process and self.process.poll() is None else None,'endpoint':None,
                    'installed_models':installed,'arbitration':arb,'updated_at':now()}

    def backend_hardware(self):
        if self.backend_cache is not None and time.monotonic()-self.backend_checked<3:
            return {**self.backend_cache,'ignored_external_env':ignored_external_providers()}
        value={'cuda_compiled':False,'gpu_offload':False,'devices':[],'external_fallback':'disabled'}
        try:
            manifest=verify_backend(self.runtime_home)
            value['cuda_compiled']=manifest.get('build',{}).get('cuda',False)
            result=subprocess.run([str(self.binary),'--hardware'],capture_output=True,text=True,timeout=10,
                                  env=worker_environment(self.profile))
            if result.returncode!=0:raise ValueError('Native accelerator query failed: required driver/runtime libraries may be unavailable')
            value.update(json.loads(result.stdout))
        except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
            value['detail']='Accelerator detection unavailable; CPU can be used after backend verification'
        self.backend_cache=value;self.backend_checked=time.monotonic()
        return {**value,'ignored_external_env':ignored_external_providers()}

    def hardware(self):
        value=hardware_module.inspect(self.profile)
        try:
            planned=compute.plan(compute.settings(self.store),value,self.backend_hardware())
            value.update(selected_compute=planned['compute'],compute_reason=planned['reason'])
        # Only explicit GPU mode refuses here, and it never runs on the processor.
        except ValueError as exc:value.update(selected_compute='unavailable',compute_reason=('GPU mode cannot run: '+str(exc))[:300])
        with self.lock:
            # Model switching/idle unload clears these together. Keep a local
            # snapshot instead of dereferencing self.execution after poll().
            execution=dict(self.execution) if self.execution is not None else None
            process=self.process
            running=process is not None and process.poll() is None
        if execution and running:
            value.update(selected_compute=execution['compute'],compute_reason=execution.get('reason','Native worker allocation confirmed')[:300])
        return value

    def configure(self,request):
        if not self.io.acquire(blocking=False):raise ValueError('Wait for the current answer or model check before changing compute settings')
        try:
            config=request.model_dump(mode='json')
            if config['mode']=='gpu' and config['gpu_layers']==0:raise ValueError('GPU mode requires a positive layer count or Auto layers (-1)')
            idle=config.get('idle_unload_minutes',30)
            pairs=[('compute_mode',config['mode']),('gpu_layers',str(config['gpu_layers'])),
                   ('context_tokens',str(config['context_tokens'])),('compute_device',config['device']),
                   ('idle_unload_minutes',str(idle))]
            # Refuse before stopping anything: a rejected request changes no state.
            for name,value in pairs:self.store.check_setting(name,value)
            compute.plan(config,hardware_module.inspect(self.profile),self.backend_hardware())
            self.stop()
            self.store.set_settings(pairs)
            if self._refresh():self._set(detail='Compute settings saved; start the engine, then select Check answers to load and verify the model')
            return self.overview()
        finally:self.io.release()

    def make_installer(self):return NativeInstaller(self)
    def existing(self):return []  # Never discover or use another application's runtime.
    def overview(self):return {'version':1,'runtime':self.status(),'hardware':self.hardware(),'existing':[],
                              'compute_settings':compute.settings(self.store),'backend':self.backend_hardware(),'execution':self.execution}
    @property
    def ready(self):
        s=self.status()
        return s['state']=='ready' or bool(s.get('idle_unloaded') and self.idle_unloaded_model)
    def generation_target(self):
        if not self.store.db.in_transaction:
            self.status()
        with self.lock:
            if self.idle_unloaded and self.idle_unloaded_model:
                return {'model':self.idle_unloaded_model,'worker_pid':None,'backend':'fyp-native','idle_unloaded':True}
            if self._status['state']!='ready' or self.process is None or self.process.poll() is not None:return None
            self.last_active=time.monotonic()
            return {'model':self.model,'worker_pid':self.process.pid,'backend':'fyp-native'}

    def _event(self,kind,**data):
        with self.store.transaction() as db:
            if self.session_id is None:
                self.session_id=identifier();db.execute('INSERT INTO sessions VALUES (?,?,?,?)',(self.session_id,self.store.identity['user_id'],None,now()))
            self.store.event(db,session_id=self.session_id,job_id=None,kind=kind,data=data)

    def _owner(self):
        while True:
            work=self.commands.get()
            if work is None:return
            if self.closed:continue
            try:work()
            except Exception as exc:
                oom=is_oom(exc)
                self._set(state='failed',probe=None,detail=str(exc)[:280],
                          failure_kind='out_of_memory' if oom else 'crash',
                          recovery_guidance=OOM_GUIDANCE if oom else CRASH_GUIDANCE)
                self._event('runtime.oom' if oom else 'runtime.failed',reason=type(exc).__name__)

    def request_start(self,*,probe=False):
        if self.closed:raise RuntimeError('Runtime is closed')
        self._cancel_restart_timer()
        with self.lock:self.restart_attempts=0;self._status['restart_attempts']=0
        self.commands.put(self._start)
        if probe:self.commands.put(lambda epoch=self.epoch:self._probe(None,epoch))
        return self.status()

    def _start(self):
        if not self._refresh():return
        with self.lock:
            if self.process and self.process.poll() is None:return
            dead=self.process is not None
            self.idle_unloaded=False;self.idle_unloaded_model=None
        if dead:self._terminate()
        self._set(state='healthy',reported_version=PROTOCOL,detail='Native backend verified; select a model to check answers',
                  failure_kind=None,recovery_guidance=None,idle_unloaded=False)
        self._event('runtime.started',engine='fyp-native',backend_revision=REVISION)

    def request_probe(self,model=None):
        self._cancel_restart_timer()
        with self.lock:self.restart_attempts=0;self._status['restart_attempts']=0
        self.commands.put(lambda epoch=self.epoch:self._probe(model,epoch));return self.status()
    def request_switch(self,model):return self.request_probe(model)

    def _discard(self,process):
        with self.lock:mine=process is not None and self.process is process
        if mine:self._terminate()

    def _spawn(self,record,plan,epoch):
        self._terminate()
        if self.closed:raise RuntimeError('Runtime is closed')
        manifest=self._refresh()
        if not manifest:raise RuntimeError('Native backend is not valid')
        self.profile.mkdir(parents=True,exist_ok=True,mode=0o700)
        with self.lock:
            # stop() bumps the epoch under this lock: either this spawn sees it
            # and aborts, or stop()'s _terminate sees the new process.
            if self.closed or epoch!=self.epoch:raise RuntimeError('Runtime stopped before the worker started')
            # Only a manifest-listed (hashed, non-symlink) CPU worker is executed.
            binary=self.runtime_home/'fyp-inference-cpu' if plan['compute']=='cpu' and 'fyp-inference-cpu' in manifest['files'] else self.binary
            self.log=(self.profile/'native-worker.log').open('ab')
            self._log_offset=self.log.tell()
            process=subprocess.Popen([str(binary),str(record['path']),str(worker_thread_count()),str(os.getpid()),json.dumps({k:plan[k] for k in ('gpu_layers','context_tokens','device')})],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,bufsize=0,start_new_session=True,
            cwd=self.profile,env=worker_environment(self.profile))
            lines=queue.Queue()
            self.process,self.lines,self.model=process,lines,record['name']
            self.idle_unloaded=False;self.idle_unloaded_model=None
        def read():
            try:
                while True:
                    line=process.stdout.readline(1024*1024)
                    if not line:break
                    lines.put(line)
            finally:lines.put(None)
        threading.Thread(target=read,name='fyp-native-output',daemon=True).start()
        try:
            try:line=lines.get(timeout=180)
            except queue.Empty:raise RuntimeError('Native model load timed out')
            if not line:
                rc=process.poll()
                if is_oom(self._worker_log_tail(),returncode=rc):
                    raise RuntimeError('Native worker ran out of memory during model load')
                raise RuntimeError('Native worker exited during model load')
            try:response=json.loads(line)
            except ValueError:raise RuntimeError('Native worker sent an invalid ready frame')
            if not isinstance(response,dict) or not response.get('ready') or response.get('protocol')!=1:
                raise RuntimeError(response.get('error','Native worker protocol mismatch') if isinstance(response,dict) else 'Native worker protocol mismatch')
            gpu,host=response.get('gpu_weight_bytes',0),response.get('host_weight_bytes',0)
            if type(gpu) is not int or type(host) is not int or gpu<0 or host<0:raise RuntimeError('Native worker reported invalid weight placement')
            # Confirmation is measured weight bytes on the GPU, never the
            # requested layer count echoed back by the loader.
            if plan['compute']=='gpu' and (response.get('compute')!='gpu' or gpu<=0):
                raise RuntimeError('Worker did not confirm GPU-resident model weights')
        except BaseException:self._discard(process);raise
        # Only formats our worker implements are accepted; the worker decides from
        # the model architecture, and readiness still requires a real probe.
        fmt=response.get('tool_format')
        with self.lock:
            self.tool_format=fmt if fmt in TOOL_FORMATS else None
            # A check result belongs to one model and format; reloading the same
            # model (idle reload) keeps it, any other model needs a new check.
            previous=self._status.get('tool_probe')
            keep=bool(previous and previous.get('model')==record['name'] and previous.get('format')==self.tool_format)
            self._status.update(tool_format=self.tool_format,tool_probe=previous if keep else None)
        buffers=response.get('weight_buffers')
        buffers={str(k)[:40]:v for k,v in list(buffers.items())[:16] if type(v) is int} if isinstance(buffers,dict) else {}
        measured='gpu' if gpu>0 else 'cpu'
        reason=f'Worker measured {_size(gpu)} of model weights on GPU, {_size(host)} in system memory' if measured=='gpu' else plan['reason']
        with self.lock:self.loaded_record={'name':record['name'],'sha256':record.get('sha256'),'bytes':record.get('bytes')}
        self.execution={**plan,**response,'compute':measured,'gpu_weight_bytes':gpu,'host_weight_bytes':host,'weight_buffers':buffers,
                        'planned_reason':plan['reason'],'reason':reason}
        self.last_active=time.monotonic()
        self._event('runtime.allocation',compute=measured,offloaded_layers=response.get('offloaded_layers',0),context_tokens=response['context_tokens'],
                    gpu_weight_bytes=gpu,host_weight_bytes=host)

    def _spawn_with_policy(self,choice,epoch):
        record=checked_record(self.models_dir,choice,cancel=lambda:self.closed or epoch!=self.epoch)
        config=compute.settings(self.store)
        planned=compute.plan(config,hardware_module.inspect(self.profile),self.backend_hardware(),record)
        try:self._spawn(record,planned,epoch)
        except (RuntimeError,OSError) as exc:
            if self.closed or epoch!=self.epoch:return
            if config['mode']!='auto' or planned['compute']!='gpu':raise
            fallback=compute.plan({**config,'mode':'cpu'},hardware_module.inspect(self.profile),{},record)
            fallback['reason']=('CUDA allocation failed; using CPU for the same model: '+str(exc))[:280]
            self._spawn(record,fallback,epoch)

    def _probe(self,model,epoch=None,*,auto_restart=False):
        if epoch is None:epoch=self.epoch
        if epoch!=self.epoch or self.closed:return
        if not self._refresh():return
        records=installed_records(self.models_dir);preferred=self.store.setting('active_model')
        choice=model or (preferred if preferred in records else None)
        if choice is None:
            for name in self.reviewed_models:
                if name not in records:continue
                try:
                    candidate={**records[name],'metadata':gguf_metadata(records[name]['path'])}
                    compute.plan(compute.settings(self.store),hardware_module.inspect(self.profile),self.backend_hardware(),candidate)
                    choice=name;break
                except (OSError,ValueError):continue
        if choice is None:
            self._set(state='degraded',probe=None,detail='Add a model from the catalog or import folder to enable answers',
                      failure_kind=None,recovery_guidance=None,idle_unloaded=False);return
        previous=self.model if self._status['state']=='ready' else None
        self._set(state='probing',probe=None,tool_probe=None,detail=('Recovering and checking ' if auto_restart else 'Loading and checking ')+choice,
                  failure_kind=None,recovery_guidance=None,idle_unloaded=False)
        started=time.monotonic();spawned=None
        try:
            with self.io:
                if self.closed or epoch!=self.epoch:return
                if self.model!=choice or self.process is None or self.process.poll() is not None:
                    self._spawn_with_policy(choice,epoch)
                    spawned=self.process
                current=self.process
            if current is None:raise RuntimeError('The native worker stopped before the answer check')
            target={'model':choice,'worker_pid':current.pid,'backend':'fyp-native'}
            chunks=list(self.stream_chat(target,[{'role':'user','content':'Reply with exactly READY_OK and nothing else.'}],threading.Event(),max_tokens=32,_probe=True))
            reply=''.join(chunk.get('message',{}).get('content','') for chunk in chunks)
            passed='READY_OK' in reply
            detail=('Local worker recovered and verified' if auto_restart and passed
                    else 'Real local answer verified' if passed
                    else 'The model did not return the expected check answer')
            result={'version':1,'model':choice,'passed':passed,'seconds':round(time.monotonic()-started,3),'detail':detail,'checked_at':now()}
            if epoch!=self.epoch or self.closed:self._discard(spawned);return
            self._set(state='ready' if passed else 'degraded',probe=result,detail=detail,
                      failure_kind=None,recovery_guidance=None,idle_unloaded=False)
            if passed:
                self.store.set_setting('active_model',choice)
                self.last_active=time.monotonic()
            self._event('runtime.ready' if passed else 'runtime.degraded',model=choice,passed=passed,auto_restart=auto_restart)
            if passed and self.store.setting('assistant_tools')!='off':
                self._tool_probe(target,epoch)
        except (OSError,ValueError,RuntimeError) as exc:
            if epoch!=self.epoch or self.closed:self._discard(spawned);return
            rc=spawned.poll() if spawned else None
            oom=is_oom(exc,returncode=rc) or is_oom(self._worker_log_tail(),returncode=rc)
            self._terminate()
            if oom:
                self._set(state='failed' if auto_restart else 'degraded',probe=None,detail=str(exc)[:280],
                          failure_kind='out_of_memory',recovery_guidance=OOM_GUIDANCE,idle_unloaded=False)
                self._event('runtime.oom',model=choice,detail=str(exc)[:280],guidance=OOM_GUIDANCE)
            elif auto_restart:
                self._schedule_or_exhaust_restart(choice,epoch,rc=rc)
            else:
                self._set(state='degraded',probe=None,detail=str(exc)[:280],
                          failure_kind=None,recovery_guidance=None,idle_unloaded=False)
        # An explicitly requested switch may restore the prior verified model.
        # It never switches provider/location or retries a failed conversation.
        if model and not auto_restart and self._status['state']!='ready' and previous and previous!=model:
            self._probe(previous,epoch)
            if self._status['state']=='ready':self._set(detail=f'{model} could not be used; restored {previous}')

    def request_tool_probe(self):
        """Check structured tool requests for the loaded model (owner enabled tool use)."""
        def work(epoch=self.epoch):
            target=self.generation_target()
            if target is None or epoch!=self.epoch or self.closed:return
            self._tool_probe(target,epoch)
        self.commands.put(work);return self.status()

    def _tool_probe(self,target,epoch):
        """FLG-003: a model is offered tools only after it makes one exact,
        schema-valid structured request. Nothing is executed by this check."""
        model=target['model'];fmt=self.tool_format;started=time.monotonic()
        def result(passed,detail):
            return {'version':1,'model':model,'format':fmt,'passed':passed,'seconds':round(time.monotonic()-started,3),'detail':detail[:300],'checked_at':now()}
        if not fmt:
            outcome=result(False,'This model is not qualified for tool use in this app')
        else:
            try:
                chunks=list(self.stream_chat(target,[{'role':'user','content':'Call the readiness_check function with code TOOL_OK.'}],threading.Event(),
                                             max_tokens=64,tools=TOOL_PROBE_TOOLS,_probe=True))
                final=chunks[-1] if chunks and chunks[-1].get('done') else {}
                calls=final.get('tool_calls')
                if final.get('tool_call_error'):
                    outcome=result(False,'The model made an unreadable tool request: '+str(final['tool_call_error']))
                elif calls==[{'type':'function','function':{'name':'readiness_check','arguments':{'code':'TOOL_OK'}}}]:
                    outcome=result(True,'Structured tool request verified')
                else:
                    outcome=result(False,'The model did not make the expected tool request')
            except (OSError,ValueError,RuntimeError) as exc:
                outcome=result(False,'Tool check failed: '+str(exc))
        if epoch!=self.epoch or self.closed:return
        with self.lock:
            if self.model!=model:return
            self._status['tool_probe']=outcome
        self._event('runtime.tool_probe',model=model,format=fmt,passed=outcome['passed'])

    def configuration(self, *, think=None):
        """What a reply ran on: model file digest, engine and measured placement."""
        with self.lock:
            record=getattr(self,'loaded_record',None) or {}
            ex=self.execution or {}
            model=self.model or (self.idle_unloaded_model if self.idle_unloaded else None)
            same=record.get('name')==model
            if ex.get('architecture')=='qwen3':
                reasoning_label='on' if think else 'off'
            else:
                reasoning_label='model default'
            return {'engine':'fyp-native','backend_revision':REVISION,'protocol':PROTOCOL,'location':'local_runtime',
                    'model':{'name':model,'sha256':record.get('sha256') if same else None,'bytes':record.get('bytes') if same else None},
                    'architecture':ex.get('architecture'),'compute':ex.get('compute'),'context_tokens':ex.get('context_tokens'),
                    'offloaded_layers':ex.get('offloaded_layers'),'total_layers':ex.get('total_layers'),'tool_format':self.tool_format,
                    'sampler':'greedy','reasoning':reasoning_label}

    def tool_support(self,model):
        """The verified tool format for this model, or None."""
        with self.lock:
            probe=self._status.get('tool_probe')
            loaded=self.model if self.model is not None else (self.idle_unloaded_model if self.idle_unloaded else None)
            return self.tool_format if probe and probe.get('passed') and probe.get('model')==model and model==loaded else None

    @contextmanager
    def _io_slot(self,cancel):
        while not self.io.acquire(timeout=.1):
            if cancel.is_set():raise RuntimeError('Local inference cancelled while waiting for the worker')
        try:
            if cancel.is_set():raise RuntimeError('Local inference cancelled before using the worker')
            yield
        finally:self.io.release()

    def stream_chat(self,target,messages,cancel,*,max_tokens=512,holder=None,tools=None,think=False,_probe=False,_count_only=False):
        with self._io_slot(cancel):
            with self.lock:
                need_reload=(self.idle_unloaded and (self.process is None or self.process.poll() is not None)
                             and target.get('model')==self.idle_unloaded_model)
                epoch=self.epoch
            if need_reload:
                model_name=target['model']
                self._spawn_with_policy(model_name,epoch)
                with self.lock:
                    target={**target,'worker_pid':self.process.pid if self.process else None,'idle_unloaded':False}
                    self.idle_unloaded=False;self.idle_unloaded_model=None
                    self._status.update(state='ready',idle_unloaded=False,detail=f'Reloaded {model_name} on demand')
                self._event('runtime.reloaded',model=model_name,location='local_runtime')
            with self.lock:
                if target.get('idle_unloaded') and self.process is not None and self.process.poll() is None and target.get('model')==self.model:
                    target={**target,'worker_pid':self.process.pid,'idle_unloaded':False}
                process,lines=self.process,self.lines
            if process is None or process.poll() is not None or target.get('worker_pid')!=process.pid or target['model']!=self.model:
                raise RuntimeError('The selected native model changed before generation')
            self.last_active=time.monotonic()
            if holder is not None:
                holder['cancel']=lambda:os.kill(process.pid,signal.SIGUSR1) if process.poll() is None else None
            payload={'messages':messages,'max_tokens':max_tokens}
            if _count_only:payload['count_only']=True
            if tools is not None:payload['tools']=tools
            if think:payload['think']=True
            encoded=(json.dumps(payload)+'\n').encode()
            if len(encoded)>262144:raise RuntimeError('Conversation input exceeds native request limit')
            process.stdin.write(encoded);process.stdin.flush()
            decoder=codecs.getincrementaldecoder('utf-8')('replace');rdecoder=codecs.getincrementaldecoder('utf-8')('replace');deadline=time.monotonic()+180;cancel_since=None
            while True:
                if cancel.is_set():
                    cancel_since=cancel_since or time.monotonic()
                    if process.poll() is None:os.kill(process.pid,signal.SIGUSR1)
                    if time.monotonic()-cancel_since>2:
                        self._terminate();self._set(state='degraded',probe=None,detail='Check the model again after cancellation');return
                if time.monotonic()>deadline:
                    self._terminate();raise RuntimeError('Native generation timed out')
                try:line=lines.get(timeout=.1)
                except queue.Empty:continue
                if line is None:
                    # EOF can win the race with waitpid/poll. Reap briefly so
                    # the terminal classification uses this worker's actual
                    # exit status before saving the failed message.
                    try: process.wait(timeout=.25)
                    except subprocess.TimeoutExpired: pass
                    if not _probe:
                        self._handle_unexpected_exit()
                        if self._status.get('failure_kind')=='out_of_memory':
                            raise RuntimeError(f'The native worker ran out of memory while answering — {OOM_GUIDANCE}')
                    elif is_oom(self._worker_log_tail(),returncode=process.poll()):
                        raise RuntimeError(f'The native worker ran out of memory during answer check — {OOM_GUIDANCE}')
                    raise RuntimeError('The native worker stopped while answering')
                data=json.loads(line)
                if data.get('error'):
                    err=data['error']
                    if is_oom(err,code=data.get('code')):
                        self._set(failure_kind='out_of_memory',recovery_guidance=OOM_GUIDANCE)
                        self._event('runtime.oom',model=self.model,detail=err[:280],guidance=OOM_GUIDANCE)
                        raise RuntimeError(f'{err} — {OOM_GUIDANCE}')
                    self._set(failure_kind=None,recovery_guidance=None)
                    raise RuntimeError(err)
                if 'reasoning_hex' in data:
                    self.last_active=time.monotonic()
                    rtext=rdecoder.decode(bytes.fromhex(data['reasoning_hex']))
                    if rtext:yield {'message':{'content':'','reasoning':rtext},'done':False}
                if 'piece_hex' in data:
                    self.last_active=time.monotonic()
                    text=decoder.decode(bytes.fromhex(data['piece_hex']));yield {'message':{'content':text},'done':False}
                if data.get('done'):
                    self.last_active=time.monotonic()
                    if not _probe and not _count_only and not cancel.is_set():
                        with self.lock:
                            self.restart_attempts=0;self._status.update(restart_attempts=0,failure_kind=None,recovery_guidance=None)
                    rtail=rdecoder.decode(b'',final=True)
                    if rtail:yield {'message':{'content':'','reasoning':rtail},'done':False}
                    tail=decoder.decode(b'',final=True)
                    if tail:yield {'message':{'content':tail},'done':False}
                    yield data;return

    def count_chat(self, target, messages, cancel, tools=None, think=False):
        """Use exactly the worker's selected template/tokenizer, without decode."""
        result=list(self.stream_chat(target,messages,cancel,tools=tools,think=think,_count_only=True))
        if not result or not result[-1].get('done') or not all(isinstance(result[-1].get(k),int) and result[-1][k]>0 for k in ('prompt_tokens','context_tokens')):
            raise RuntimeError('The local tokenizer did not return a context count')
        return result[-1]['prompt_tokens'], result[-1]['context_tokens']

    def _terminate(self):
        with self.lock:process=self.process;self.process=None;self.lines=None;self.model=None;self.execution=None;self.backend_cache=None
        if process:
            if process.poll() is None:
                try:os.killpg(process.pid,signal.SIGTERM)
                except ProcessLookupError:pass
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait()
            for pipe in (process.stdin,process.stdout):
                if pipe:pipe.close()
        if self.log:self.log.close();self.log=None
    def stop(self,*,record=True):
        self._cancel_restart_timer()
        with self.lock:
            self.epoch+=1;self.restart_attempts=0;self.idle_unloaded=False;self.idle_unloaded_model=None
        self._terminate()
        self._set(state='stopped',probe=None,detail='Native engine stopped',
                  failure_kind=None,recovery_guidance=None,restart_attempts=0,idle_unloaded=False)
        if record:self._event('runtime.stopped')
        return self.status()
    def unload(self,model):
        if self.model==model or self.idle_unloaded_model==model:self.stop()
    def model_removed(self,model):
        if self.store.setting('active_model')==model:
            self.store.set_setting('active_model','')
            self.idle_unloaded=False;self.idle_unloaded_model=None
            self._set(probe=None,state='healthy',detail='Model removed; choose another model',idle_unloaded=False)
    def close(self):
        self._cancel_restart_timer()
        with self.lock:self.closed=True;self.epoch+=1
        self._terminate();self.commands.put(None);self.owner.join(timeout=5)

class NativeInstaller:
    """The backend ships with our app; never download another application."""
    def __init__(self,runtime):self.runtime=runtime
    def status(self):
        valid=self.runtime._refresh()
        return {'version':1,'state':'complete' if valid else 'failed','phase':None,'source':None,
            'bytes_done':0,'bytes_total':0,'detail':'Native backend included with this application' if valid else 'Repair the application to restore its native backend',
            'updated_at':now(),'import_folder':str(self.runtime.profile/'imports'),'local_archive_present':False,
            'download_bytes':0,'source_access':self.runtime.store.setting('source_access')}
    def start(self,source):
        from fyp_supervisor.downloads import InstallError
        raise InstallError('The source-built backend is included with this app; repair or reinstall the application build')
    def start_verify(self):return self.status()
    def request_cancel(self):return self.status()
    def close(self):pass
