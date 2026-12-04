"""Product-owned local inference runtime (Ollama) lifecycle and readiness.

Health ("the server answers with the pinned version") is distinct from
readiness ("a real generation with an installed model returned the expected
answer"). An Ollama the product did not start is detected read-only and is
never modified, stopped, configured, or used for inference.
"""
import ctypes
import hashlib
import json
import os
import queue
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from fyp_contracts.models import RuntimeStatus, ExistingRuntime, identifier, now
from fyp_supervisor import hardware as hardware_module
from experiments.legacy_ollama.install import quick_check

# Official Ollama v0.40.15 linux-amd64 release (archive sha256 628c0184…7379,
# verified in M0). The binary hash pins the executable extracted from it.
PIN = {"version": "0.40.15", "binary_sha256": "5b8be7213d4ba3ba587bceaeed897ef39a09fc44c51e490c098aa31ba7b9d3cf"}
# Models that passed the M0 real local generation proof, in preference order.
REVIEWED_PROBE_MODELS = ("qwen3:1.7b", "qwen3:0.6b")
PROBE_PROMPT = "Reply with exactly READY_OK and nothing else."
PROBE_TOKEN = "READY_OK"
DEFAULT_EXTERNAL = ("127.0.0.1:11434",)
PROXY_VARIABLES = {"http_proxy", "https_proxy", "all_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("Redirect refused")


# Loopback-only client: ignores ambient proxy variables and refuses redirects,
# so a status check can never be forwarded to another host.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _http(endpoint, path, *, body=None, timeout=2.0):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://{endpoint}{path}", data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"} if body is not None else {})
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read(4 * 1024 * 1024) or b"{}")


def _numeric_loopback(endpoint):
    host, _, port = endpoint.rpartition(":")
    return host == "127.0.0.1" and port.isdigit() and 0 < int(port) < 65536


def detect_existing(candidates=DEFAULT_EXTERNAL, *, exclude=(), timeout=0.5):
    """Read-only discovery: one GET /api/version per numeric-loopback candidate."""
    results = []
    for endpoint in dict.fromkeys(candidates):
        if endpoint in exclude or not _numeric_loopback(endpoint):
            continue
        try:
            version = _http(endpoint, "/api/version", timeout=timeout).get("version")
            version = str(version)[:40] if version is not None else None
            responded = True
        except (OSError, ValueError, urllib.error.URLError):
            continue
        reason = ("Started by another program. Its network/cloud routing and model store cannot be verified "
                  "read-only, so local-only mode keeps it untouched and uses the product-managed runtime.")
        if version != PIN["version"]:
            reason = f"Version {version or 'unknown'} differs from the qualified {PIN['version']}. " + reason
        results.append(ExistingRuntime(endpoint=endpoint, version=version, responded=responded, reusable=False,
                                       reason=reason).model_dump(mode="json"))
    return results


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _start_time(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat[stat.rfind(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _parent_death_signal():
    # Runs in the child before exec. The owner thread that spawns the runtime
    # lives for the supervisor's lifetime, so PDEATHSIG tracks the supervisor.
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)


class RuntimeManager:
    def __init__(self, store, profile, *, runtime_home=None, models_dir=None, external_candidates=DEFAULT_EXTERNAL,
                 pin=PIN, reviewed_models=REVIEWED_PROBE_MODELS, hardware_root=Path("/"), health_timeout=30.0,
                 probe_timeout=240.0, stop_timeout=5.0):
        self.store = store
        self.profile = Path(profile)
        self.home = self.profile / "runtime"
        self.runtime_home = Path(runtime_home) if runtime_home else self.home / "engine"
        self.models_dir = Path(models_dir) if models_dir else self.profile / "models"
        self.binary = self.runtime_home / "bin/ollama"
        self.external_candidates = tuple(external_candidates)
        self.pin, self.reviewed_models, self.hardware_root = pin, tuple(reviewed_models), hardware_root
        self.health_timeout, self.probe_timeout, self.stop_timeout = health_timeout, probe_timeout, stop_timeout
        self.lock = threading.RLock()
        self.managed_install = False
        self.process = None
        self.endpoint = None
        self.generation = 0
        self.session_id = None
        self._hardware = None
        self._existing = (0.0, [])
        self._status = {"state": "stopped", "reported_version": None, "installed_models": [],
                        "probe": None, "detail": "Runtime not started"}
        self.commands = queue.Queue()
        self.closed = False
        self.owner = threading.Thread(target=self._owner_loop, name="fyp-runtime-owner", daemon=True)
        self.owner.start()
        self._refresh_installation()

    # ----- status -----
    def _set(self, **changes):
        with self.lock:
            self._status.update(changes)

    def status(self):
        with self.lock:
            data = dict(self._status)
            process = self.process
            return RuntimeStatus.model_validate({
                **data, "engine": "ollama", "pinned_version": self.pin["version"],
                "owned": process is not None and process.poll() is None,
                "endpoint": self.endpoint if process is not None else None,
                "pid": process.pid if process is not None and process.poll() is None else None,
                "updated_at": now()}, strict=False).model_dump(mode="json")

    def hardware(self):
        with self.lock:
            cached = self._hardware
        if cached is None or time.monotonic() - cached[0] > 15:
            cached = (time.monotonic(), hardware_module.inspect(self.profile, root=self.hardware_root))
            with self.lock:
                self._hardware = cached
        return cached[1]

    def existing(self):
        with self.lock:
            checked, cached = self._existing
            exclude = (self.endpoint,) if self.endpoint else ()
        if time.monotonic() - checked > 10:
            cached = detect_existing(self.external_candidates, exclude=exclude)
            with self.lock:
                self._existing = (time.monotonic(), cached)
        return cached

    def overview(self):
        return {"version": 1, "runtime": self.status(), "hardware": self.hardware(), "existing": self.existing()}

    def generation_target(self):
        """The owned runtime and its verified model, or None. Never anything else."""
        with self.lock:
            process, probe = self.process, self._status.get("probe")
            if (self._status["state"] != "ready" or process is None or process.poll() is not None
                    or not probe or not probe.get("passed") or not _numeric_loopback(self.endpoint or "")):
                return None
            return {"endpoint": self.endpoint, "model": probe["model"]}

    @property
    def ready(self):
        with self.lock:
            return self._status["state"] == "ready"

    # ----- events -----
    def _event(self, kind, **data):
        with self.store.transaction() as db:
            if self.session_id is None:
                self.session_id = identifier()
                db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (self.session_id, self.store.identity["user_id"], None, now()))
            self.store.event(db, session_id=self.session_id, job_id=None, kind=kind, data=data)

    # ----- installation -----
    def installation_changed(self, start=True, problem=None):
        """Called after an install/verify: re-read the installation, then (optionally) start and check it."""
        if problem:
            self.stop(record=False)
            self._set(state="invalid", detail=problem + "; reinstall the engine to repair it")
            return
        with self.lock:
            if self._status["state"] == "invalid":
                self._status.update(state="stopped")
        if self._refresh_installation() and start and not self.closed:
            self.request_start(probe=True)

    def _refresh_installation(self):
        if not self.binary.is_file():
            self._set(state="not_installed", detail="The local runtime is not installed in this profile yet")
            return False
        if _sha256(self.binary) != self.pin["binary_sha256"]:
            self._set(state="invalid", detail="Runtime executable does not match the pinned release; it will not be started")
            return False
        # App-installed runtimes carry a per-file manifest: cheap size/mtime check
        # of every file on each start. A development override has none.
        problem = quick_check(self.runtime_home)
        if problem:
            self._set(state="invalid", detail=problem + "; reinstall the engine to repair it")
            return False
        self.managed_install = problem is not None
        with self.lock:
            if self._status["state"] in {"not_installed", "invalid"}:
                self._status.update(state="stopped", detail="Runtime installed and verified; not started")
        return True

    # ----- owner thread -----
    def _owner_loop(self):
        while True:
            operation = self.commands.get()
            if operation is None:
                return
            if self.closed:
                continue
            try:
                operation()
            except Exception as exc:  # Keep the owner alive; surface the failure truthfully.
                self._set(state="failed", detail=f"Runtime operation failed: {type(exc).__name__}")
                try:self._event("runtime.failed", reason=type(exc).__name__)
                except Exception:pass

    def request_start(self, *, probe=False):
        if self.closed:
            raise RuntimeError("Runtime manager closed")
        with self.lock:
            # Reflect the request immediately; _start corrects it if the
            # installation is missing/invalid or a runtime is already live.
            if (self.process is None or self.process.poll() is not None) and self._status["state"] in {"stopped", "failed", "degraded"}:
                self._status.update(state="starting", probe=None, detail="Start requested")
        self.commands.put(self._start)
        if probe:
            self.commands.put(lambda: self._probe(None))
        return self.status()

    def request_switch(self, model):
        """Check the new model with a real answer; keep the previous one if it fails (rollback)."""
        if self.closed:
            raise RuntimeError("Runtime manager closed")
        with self.lock:
            probe = self._status.get("probe")
            previous = probe["model"] if probe and probe.get("passed") else None
            if self.process is not None and self.process.poll() is None:
                self._status.update(state="probing", detail=f"Switching to {model}: running a real answer check")
        def switch():
            self._probe(model)
            with self.lock:
                failed = self._status["state"] != "ready"
                failure = self._status.get("detail", "")
            if failed and previous and previous != model:
                self._probe(previous)
                self._set(detail=f"{model} did not pass the answer check ({failure}); kept {previous}")
                self._event("runtime.switch_rolled_back", model=model, kept=previous)
        self.commands.put(switch)
        return self.status()

    def engine_endpoint(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None and self._status["state"] in {"healthy", "ready", "degraded", "probing"}:
                return self.endpoint
        return None

    def unload(self, model):
        endpoint = self.engine_endpoint()
        if endpoint:
            try:
                _http(endpoint, "/api/generate", body={"model": model, "keep_alive": 0}, timeout=10)
            except (OSError, ValueError, urllib.error.URLError):
                pass

    def model_removed(self, model):
        with self.lock:
            probe = self._status.get("probe")
            active = probe and probe.get("model") == model
            if active:
                self._status.update(state="degraded", probe=None, detail=f"{model} was deleted; checking another installed model")
        if self.store.setting("active_model") == model:
            self.store.set_setting("active_model", "")
        if active and self.engine_endpoint():
            self.request_probe(None)
        else:
            endpoint = self.engine_endpoint()
            if endpoint:
                self._set(installed_models=self._models(endpoint))

    def request_probe(self, model=None):
        if self.closed:
            raise RuntimeError("Runtime manager closed")
        self.commands.put(lambda: self._probe(model))
        return self.status()

    # ----- lifecycle -----
    def _cleanup_stale(self):
        owner = self.home / "owner.json"
        try:
            record = json.loads(owner.read_text())
        except (OSError, ValueError):
            owner.unlink(missing_ok=True)
            return None
        pid = record.get("pid")
        cleaned = None
        # Only terminate a process proven to be this profile's earlier runtime:
        # same pid, same kernel start time, same pinned executable.
        if isinstance(pid, int) and pid > 1 and _start_time(pid) == record.get("start_time"):
            try:
                binary = os.path.realpath(self.binary)
                argv = [a.decode(errors="replace") for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if a]
                same = (os.path.realpath(f"/proc/{pid}/exe") == binary
                        or (len(argv) >= 2 and binary in {os.path.realpath(a) for a in argv[:2]} and "serve" in argv))
            except OSError:
                same = False
            if same:
                try:
                    os.killpg(pid, signal.SIGTERM)
                    deadline = time.monotonic() + self.stop_timeout
                    while time.monotonic() < deadline and _start_time(pid) == record.get("start_time"):
                        time.sleep(0.05)
                    if _start_time(pid) == record.get("start_time"):
                        os.killpg(pid, signal.SIGKILL)
                    cleaned = pid
                except ProcessLookupError:
                    pass
        owner.unlink(missing_ok=True)
        return cleaned

    def _environment(self, port):
        home = self.home / "home"
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        compute = self.hardware()["selected_compute"]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": os.environ.get("LANG", "C.UTF-8"),
               "OLLAMA_HOST": f"127.0.0.1:{port}", "OLLAMA_MODELS": str(self.models_dir),
               "OLLAMA_NO_CLOUD": "1", "OLLAMA_NOPRUNE": "1", "OLLAMA_NUM_PARALLEL": "1",
               "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_CONTEXT_LENGTH": "2048", "OLLAMA_KEEP_ALIVE": "5m"}
        if compute == "cpu":
            env["OLLAMA_LLM_LIBRARY"] = "cpu"
        assert not PROXY_VARIABLES & env.keys()
        return env

    def _start(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                if self._status["state"] == "starting":
                    self._status.update(state="healthy", detail="Runtime already running")
                return
        if not self._refresh_installation():
            return
        stale = self._cleanup_stale()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.models_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        port = _free_port()
        endpoint = f"127.0.0.1:{port}"
        log_path = self.home / "runtime.log"
        if log_path.exists():
            log_path.replace(self.home / "runtime.previous.log")
        self._set(state="starting", probe=None, reported_version=None, detail="Starting the local runtime")
        with open(log_path, "wb") as log:
            process = subprocess.Popen([str(self.binary), "serve"], env=self._environment(port), cwd=self.home,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True, preexec_fn=_parent_death_signal)
        record = {"pid": process.pid, "start_time": _start_time(process.pid), "executable": str(self.binary), "endpoint": endpoint}
        temporary = self.home / "owner.partial"
        temporary.write_text(json.dumps(record))
        temporary.chmod(0o600)
        temporary.replace(self.home / "owner.json")
        with self.lock:
            self.generation += 1
            generation = self.generation
            self.process, self.endpoint = process, endpoint
            self._existing = (0.0, [])
        threading.Thread(target=self._watch, args=(process, generation), name="fyp-runtime-watch", daemon=True).start()
        deadline = time.monotonic() + self.health_timeout
        version = None
        while time.monotonic() < deadline and process.poll() is None:
            try:
                version = _http(endpoint, "/api/version", timeout=1).get("version")
                break
            except (OSError, ValueError, urllib.error.URLError):
                time.sleep(0.1)
        with self.lock:
            superseded = generation != self.generation
        if superseded:
            return  # Stopped (or closed) while starting; stop() already recorded the state.
        if process.poll() is not None or version is None:
            self._terminate(process)  # Also reaps runners left in the group by an early exit.
            self._clear_owner(process.pid)
            with self.lock:
                if self.process is process:
                    self.process = None
            self._set(state="failed", detail="The local runtime did not become healthy")
            self._event("runtime.failed", reason="health_timeout" if version is None else "exited")
            return
        if str(version) != self.pin["version"]:
            with self.lock:
                self.process = None
            self._terminate(process)
            self._clear_owner(process.pid)
            self._set(state="invalid", reported_version=str(version)[:40], detail="Runtime reported an unexpected version; stopped")
            self._event("runtime.failed", reason="version_mismatch")
            return
        models = self._models(endpoint)
        detail = "Runtime healthy; a real inference check has not run yet" if models else "Runtime healthy, but no model is installed"
        self._set(state="healthy" if models else "degraded", reported_version=str(version), installed_models=models, detail=detail)
        self._event("runtime.started", version=str(version), stale_process_cleaned=stale is not None, models=len(models))

    def _models(self, endpoint):
        try:
            data = _http(endpoint, "/api/tags", timeout=3)
            return sorted({str(m.get("name"))[:200] for m in data.get("models", []) if m.get("name")})
        except (OSError, ValueError, urllib.error.URLError):
            return []

    def _probe(self, model):
        with self.lock:
            process, endpoint, generation = self.process, self.endpoint, self.generation
        if process is None or process.poll() is not None:
            self._set(detail="Start the runtime before checking readiness")
            return
        models = self._models(endpoint)
        self._set(installed_models=models)
        preferred = self.store.setting("active_model")
        if model is not None and model not in models:
            choice = None
            reason = "Requested model is not installed"
        else:
            choice = model or (preferred if preferred in models else None) or next((m for m in self.reviewed_models if m in models), None)
            reason = "No qualified model is installed; install or import one to enable answers"
        if choice is None:
            self._set(state="degraded", detail=reason)
            self._event("runtime.degraded", reason=reason)
            return
        self._set(state="probing", detail=f"Running a real local inference check with {choice}")
        started = time.monotonic()
        passed, detail = False, "No answer"
        try:
            reply = _http(endpoint, "/api/generate", timeout=self.probe_timeout, body={
                "model": choice, "prompt": PROBE_PROMPT, "stream": False, "think": False,
                "options": {"temperature": 0, "num_predict": 32, "num_ctx": 2048}})
            passed = PROBE_TOKEN in str(reply.get("response", ""))
            detail = "Real local generation returned the expected answer" if passed else "Model answered, but not with the expected check result"
        except (OSError, ValueError, urllib.error.URLError) as exc:
            detail = f"Inference check failed ({type(exc).__name__})"
        seconds = round(time.monotonic() - started, 3)
        with self.lock:
            if generation != self.generation or self.process is not process or process.poll() is not None:
                return  # Stopped, restarted, or crashed meanwhile; the watcher/stop recorded that state.
        probe = {"version": 1, "model": choice, "passed": passed, "seconds": seconds, "detail": detail, "checked_at": now()}
        self._set(state="ready" if passed else "degraded", probe=probe,
                  detail="Ready: local answers verified" if passed else detail)
        if passed:
            self.store.set_setting("active_model", choice)  # Remembered for the next start.
        self._event("runtime.ready" if passed else "runtime.degraded", model=choice, passed=passed, seconds=seconds)

    def _watch(self, process, generation):
        code = process.wait()
        with self.lock:
            # During "starting", _start owns and records the outcome itself.
            expected = (generation != self.generation or self.process is not process
                        or self._status["state"] in {"stopped", "starting"})
            if not expected:
                self.process = None
                try:  # Reap any runner the crashed server left in its process group.
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self._status.update(state="failed", probe=None, detail=f"The local runtime stopped unexpectedly (exit {code}); no other engine is used")
        if not expected:
            self._clear_owner(process.pid)
            self._event("runtime.failed", reason="exited", exit_code=code)

    def _clear_owner(self, pid):
        owner = self.home / "owner.json"
        try:
            if json.loads(owner.read_text()).get("pid") == pid:
                owner.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

    def _terminate(self, process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=self.stop_timeout)
        except subprocess.TimeoutExpired:
            try:os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait()
        try:  # Reap any runner left in the group after the server exited.
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def stop(self, *, record=True):
        with self.lock:
            process = self.process
            self.generation += 1
            self.process = None
            was_running = process is not None and process.poll() is None
            self._status.update(state="stopped", probe=None, detail="Runtime stopped")
        if process is not None:
            self._terminate(process)
            self._clear_owner(process.pid)
        self._refresh_installation()
        if record and was_running:
            self._event("runtime.stopped")
        return self.status()

    def make_installer(self):
        from experiments.legacy_ollama.install import Installer
        return Installer(self.profile, settings=lambda:self.store.setting('source_access'),
                         before_publish=lambda:self.stop(),on_installed=self.installation_changed)

    def stream_chat(self,target,messages,cancel,*,max_tokens=512,holder=None):
        import http.client
        host,port=target['endpoint'].rsplit(':',1)
        if host!='127.0.0.1':raise RuntimeError('Experimental transport must stay on numeric loopback')
        connection=http.client.HTTPConnection(host,int(port),timeout=180)
        if holder is not None:
            import socket
            holder['cancel']=lambda: connection.sock.shutdown(socket.SHUT_RDWR) if connection.sock else None
        try:
            connection.request('POST','/api/chat',body=json.dumps({'model':target['model'],'messages':messages,'stream':True,'think':False,'options':{'num_ctx':2048}}),headers={'Content-Type':'application/json'})
            response=connection.getresponse()
            if response.status!=200:raise RuntimeError(f'Local engine refused the request ({response.status})')
            while not cancel.is_set():
                line=response.readline(1024*1024)
                if not line:break
                chunk=json.loads(line)
                yield chunk
                if chunk.get('done'):return
        except http.client.HTTPException as exc:raise RuntimeError('Experimental engine stream failed') from exc
        finally:connection.close()

    def close(self):
        self.closed = True
        self.stop(record=False)
        self.commands.put(None)
        self.owner.join(timeout=self.probe_timeout + self.stop_timeout)
