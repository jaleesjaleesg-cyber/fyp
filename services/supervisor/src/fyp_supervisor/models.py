"""Models: reviewed catalog, verified downloads, installed integrity, delete, update checks, folder import.

Downloads use the official Ollama registry. The tag's manifest must hash to the
reviewed pin before any weights are fetched; each blob is downloaded to a
partial file (resumable), hashed, then renamed; the manifest is published last,
so the engine never sees an incomplete model. Source traffic happens only on a
direct user action and never in strict-local mode. Folder imports are inspected, hashed and registered by our own model store.
No external application, HTTP create API or engine is required to import files.
"""
import base64
import socket
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import http.client
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from fyp_contracts.models import now
from fyp_supervisor.downloads import Cancelled, _HttpsOnlyRedirect
from fyp_supervisor.model_files import blob_path, gguf_metadata, manifest_paths, package_gguf

CATALOG = Path(__file__).with_name("catalog.json")
REGISTRY = "https://registry.ollama.ai"
LIBRARY_PAGE = "https://ollama.com/library/{repository}/tags"
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
RESERVE = 1024**3
STABLE_SECONDS = 5.0


class ModelError(Exception):
    pass


class IncompleteResponse(ModelError):
    """A source body ended early; never compared as if it were the source's real content."""


def _pin_id(repository, tag, manifest_sha256):
    # Identity covers the reviewed name as well as the bytes: alias tags often share one manifest.
    return "p" + hashlib.sha256(f"{repository}:{tag}@{manifest_sha256}".encode()).hexdigest()[:63]


PIN_WEIGHTS = "application/vnd.ollama.image.model"


def _pin_fields(repository, tag, raw):
    """Fields of a pinned entry derived from the pinned manifest bytes, never trusted from storage."""
    digest = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("config"), dict) or not isinstance(data.get("layers"), list):
        raise ValueError("Malformed pinned manifest")
    blobs = [data["config"], *data["layers"]]
    if len(blobs) > 128 or not all(isinstance(b, dict) for b in blobs):
        raise ValueError("Malformed pinned manifest")
    for blob in blobs:
        if not isinstance(blob.get("digest"), str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", blob["digest"]) or type(blob.get("size")) is not int or not 0 < blob["size"] < 1024**4:
            raise ValueError("Invalid official artifact descriptor")
    weights = [b for b in data["layers"] if b.get("mediaType") == PIN_WEIGHTS]
    if len(weights) != 1:
        raise ValueError("Pinned manifest needs exactly one GGUF weight file")
    storage_tag = tag[:48] + "--" + digest[:12]
    return {"id": _pin_id(repository, tag, digest), "name": repository + ":" + storage_tag, "family": repository, "format": "gguf",
            "source": {"kind": "ollama_library", "repository": repository, "tag": tag, "page": f"https://ollama.com/library/{repository}:{tag}"},
            "storage_tag": storage_tag, "manifest_sha256": digest, "pinned_manifest_b64": base64.b64encode(raw).decode(),
            "download_bytes": sum(b["size"] for b in blobs), "memory_bytes": int(weights[0]["size"] * 1.1) + 512 * 1024**2,
            "license": "See official model license before use", "capabilities": ["chat"],
            "qualification": {"answer_check": "not yet qualified; check after download", "tool_calls": "not yet qualified"},
            "summary": "Official library variant, pinned by you. Hardware compatibility is checked separately when loading."}


def _sha(path, cancel=None):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            digest.update(block)
    return digest.hexdigest()


class Models:
    def __init__(self, store, runtime, *, catalog_path=CATALOG, registry=REGISTRY, library_page=LIBRARY_PAGE,
                 free_space=None, chunk=1024 * 1024, retries=5, stable_seconds=STABLE_SECONDS):
        self.store, self.runtime = store, runtime
        self.root = Path(runtime.models_dir)
        self.imports = Path(runtime.profile) / "imports"
        self.catalog_data = json.loads(Path(catalog_path).read_text())
        self.registry, self.library_page = registry.rstrip("/"), library_page
        self.free_space = free_space or (lambda path: shutil.disk_usage(path).free)
        self.chunk, self.retries, self.stable_seconds = chunk, retries, stable_seconds
        self.verified = {};self.formats={};self.pin_error=None
        self.verifying=set();self.verifiers=[]
        self.lock = threading.RLock()
        self.responses={};self.closed=False
        self.pins_path=Path(runtime.profile)/"official-pins.json"
        self._load_pins()
        self.monitor_error=None
        self.next_check=time.time()+int(store.setting("monitor_hours"))*3600
        self.cancel = threading.Event()
        self.stop_watch=threading.Event()
        self.watcher=None
        self.thread = None
        self._rescan_requested = False
        self.task = {"version": 1, "kind": None, "target": None, "state": "idle", "bytes_done": 0, "bytes_total": 0,
                     "detail": "", "updated_at": now()}
        self.updates = {"checked_at": None, "results": []}
        self.discovered = {"checked_at": None, "variants": []}
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),_HttpsOnlyRedirect())
        # The runtime's automatic choice (first start, or after the active model is
        # deleted) uses the catalog's qualified models, largest first.
        qualified = [e for e in self.catalog_data["entries"] if e["qualification"]["answer_check"].startswith("passed")]
        runtime.reviewed_models = tuple(e["name"] for e in sorted(qualified, key=lambda e: -e["memory_bytes"]))

    def _load_pins(self):
        if not self.pins_path.exists():return
        message='Saved official pins could not be validated. Installed files are preserved; review and pin their official versions again.'
        try:
            entries=json.loads(self.pins_path.read_text())['entries']
            if not isinstance(entries,list):raise ValueError('Invalid pin list')
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            self.pin_error=message
            try:os.replace(self.pins_path,self.pins_path.with_name('official-pins.invalid-'+str(time.time_ns())+'.json'))
            except OSError:pass
            return
        valid,rejected=[],[]
        for entry in entries:
            # Each entry is checked alone; only the bad ones are quarantined.
            try:
                raw=base64.b64decode(entry['pinned_manifest_b64'],validate=True)
                if hashlib.sha256(raw).hexdigest()!=entry['manifest_sha256']:raise ValueError('Pinned manifest was changed')
                repository,tag=entry['source']['repository'],entry['source']['tag']
                if not isinstance(repository,str) or not isinstance(tag,str) or not NAME.fullmatch(repository) or not NAME.fullmatch(tag):raise ValueError('Invalid pinned source')
                # Legacy pins used the manifest digest alone; both load, and are migrated to the current identity.
                if entry['id'] not in (_pin_id(repository,tag,entry['manifest_sha256']),'p'+entry['manifest_sha256'][:63]):raise ValueError('Invalid pin identity')
                expected=tag[:48]+'--'+entry['manifest_sha256'][:12]
                if entry.get('storage_tag')!=expected or entry['name']!=repository+':'+expected:raise ValueError('Invalid pinned storage path')
                rebuilt=_pin_fields(repository,tag,raw)
                rebuilt.update(parameters=str(entry.get('parameters','Not specified'))[:100],quantization=str(entry.get('quantization','Not specified'))[:100])
                if any(e['id']==rebuilt['id'] for e in valid):continue
                valid.append(rebuilt)
            except (ValueError,KeyError,TypeError,AttributeError):rejected.append(entry)
        self.catalog_data['entries'].extend(valid)
        if rejected:
            self.pin_error=message
            try:
                if valid:
                    quarantine=self.pins_path.with_name('official-pins.invalid-'+str(time.time_ns())+'.json')
                    quarantine.write_text(json.dumps({'version':1,'entries':rejected},indent=2));os.chmod(quarantine,0o600)
                    self._save_pins()
                else:os.replace(self.pins_path,self.pins_path.with_name('official-pins.invalid-'+str(time.time_ns())+'.json'))
            except (OSError,TypeError,ValueError):pass

    def _save_pins(self):
        self.pins_path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        temporary=self.pins_path.with_suffix('.partial')
        with temporary.open('w') as output:
            json.dump({'version':1,'entries':[e for e in self.catalog_data['entries'] if 'pinned_manifest_b64' in e]},output,indent=2)
            output.flush();os.fsync(output.fileno())
        os.chmod(temporary,0o600);os.replace(temporary,self.pins_path)

    # ----- helpers -----
    def _mutations_allowed(self):
        if getattr(self.runtime,"models_read_only",False):
            raise ModelError("This development model store is read-only; use a normal application profile to add or remove models")

    def _source_allowed(self):
        if self.store.setting("source_access") == "strict_local":
            raise ModelError("Strict local mode is on: the app will not contact model sources. Use the import folder instead.")

    def _url(self, url):
        if not (url.startswith("https://") or url.startswith("http://127.0.0.1:")):  # Loopback only for tests.
            raise ModelError("Model sources must use HTTPS")
        return url

    def _set(self, **changes):
        with self.lock:
            self.task.update(changes, updated_at=now())

    def _entry(self, entry_id):
        entry = next((e for e in self.catalog_data["entries"] if e["id"] == entry_id), None)
        if entry is None:
            raise ModelError("Unknown catalog entry")
        return entry

    def _manifest_path(self, repository, tag, host="registry.ollama.ai", namespace="library"):
        return self.root / "manifests" / host / namespace / repository / tag

    def _manifests(self):
        # Both layouts, with the same symlink policy the runtime uses to list and load models.
        return manifest_paths(self.root)

    # ----- reads -----
    def installed(self):
        pins = {(e["source"]["repository"], e.get("storage_tag",e["source"]["tag"])): e for e in self.catalog_data["entries"]}
        models = []
        for host, namespace, repository, tag, path in self._manifests():
            raw = path.read_bytes() if path.stat().st_size<=1024*1024 else b"invalid oversized manifest"
            digest = hashlib.sha256(raw).hexdigest()
            name = repository + ":" + tag if namespace == "library" else f"{namespace}/{repository}:{tag}"
            entry = pins.get((repository, tag)) if host in ("registry.ollama.ai", "ollama.com") and namespace == "library" else None
            try:
                data = json.loads(raw)
                blobs = [data["config"], *data["layers"]]
                states=[self._valid_blob(b) for b in blobs]
                missing = [b for b,value in zip(blobs,states) if value is False]
                checking=any(value is None for value in states)
                size = sum(b["size"] for b in blobs)
            except (ValueError, KeyError, TypeError):
                missing, size, checking = ["manifest"], 0, False
            if missing:
                status, detail = "incomplete", "Some files are missing, corrupt, or the wrong size"
            elif checking:
                status,detail="checking","Checking model file integrity in the background"
            elif entry is not None and entry["manifest_sha256"] != digest:
                status, detail = "changed", "Differs from the reviewed version"
            elif entry is not None:
                status, detail = "verified", "Official reviewed version"
            else:
                status, detail = "imported", "Added by you; not reviewed or qualified"
            if not missing and not checking and hasattr(self.runtime,'backend_hardware'):
                weights=[b for b in data.get('layers',[]) if b.get('mediaType') in {'application/vnd.ollama.image.model','application/vnd.fyp.gguf'}]
                if len(weights)!=1:
                    status,detail='incompatible','This native backend needs one GGUF weight file'
                else:
                    file=self._blob(weights[0]['digest']);info=file.stat();key=(str(file),info.st_size,info.st_mtime_ns,info.st_ctime_ns)
                    if key not in self.formats:
                        try:gguf_metadata(file);self.formats[key]=None
                        except (OSError,ValueError) as exc:self.formats[key]=str(exc)
                    if self.formats[key]:status,detail='incompatible','GGUF validation failed: '+self.formats[key]
            models.append({"version": 1, "name": name, "catalog_id": entry["id"] if entry else None, "status": status,
                           "detail": detail, "bytes": size, "provenance": "official" if entry else "owner_supplied"})
        return models

    def _blob(self, digest):
        return blob_path(self.root,digest)

    def _mark_valid(self,blob):
        info=self._blob(blob['digest']).stat()
        self.verified[(blob['digest'],info.st_size,info.st_mtime_ns,info.st_ctime_ns)]=True

    def _valid_blob(self,blob):
        path=self._blob(blob['digest'])
        if not path.is_file():return False
        info=path.stat()
        if info.st_size!=blob['size']:return False
        key=(blob['digest'],info.st_size,info.st_mtime_ns,info.st_ctime_ns)
        if key not in self.verified:
            worker=threading.current_thread() is self.thread
            if info.st_size<=8*1024**2 or worker:
                # Only the task thread obeys the task's cancel event; it stays set after a cancel.
                try:self.verified[key]=_sha(path,self.cancel if worker else None)==blob['digest'].split(':')[1]
                except OSError:self.verified[key]=False
            else:
                with self.lock:
                    if key not in self.verifying and not self.closed and not any(t.is_alive() for t in self.verifiers):
                        self.verifying.add(key)
                        def check():
                            try:
                                valid=_sha(path,self.stop_watch)==blob['digest'].split(':')[1]
                                current=path.stat()
                                if (current.st_size,current.st_mtime_ns,current.st_ctime_ns)==key[1:]:self.verified[key]=valid
                            except OSError:self.verified[key]=False
                            except Cancelled:pass
                            finally:
                                with self.lock:self.verifying.discard(key)
                        thread=threading.Thread(target=check,name='fyp-model-integrity',daemon=True)
                        self.verifiers=[t for t in self.verifiers if t.is_alive()];self.verifiers.append(thread);thread.start()
                return None
        return self.verified[key]

    def task_snapshot(self):
        with self.lock:
            return dict(self.task)

    def overview(self):
        hardware = self.runtime.hardware()
        installed = {m["name"]: m for m in self.installed()}
        status = self.runtime.status()
        active = status["probe"]["model"] if status.get("probe") and status["probe"]["passed"] else None
        free = self.free_space(self.root if self.root.exists() else self.root.parent)
        entries = []
        for entry in self.catalog_data["entries"]:
            fits = entry["memory_bytes"] <= (hardware["memory_available_bytes"] + (max((a.get("vram_available_bytes") or 0 for a in hardware["accelerators"]),default=0) if hardware["selected_compute"]=="gpu" else 0)) * 0.85
            entries.append({**{k: entry[k] for k in ["id", "name", "family", "parameters", "quantization", "download_bytes",
                                                    "memory_bytes", "license", "capabilities", "summary"]},
                            "page": entry["source"]["page"], "qualification": entry["qualification"],
                            "installed": entry["name"] in installed, "fits_device": fits,
                            "disk_ok": entry["name"] in installed or free >= entry["download_bytes"] + RESERVE})
        with self.lock:
            task = dict(self.task)
        return {"version": 1, "catalog": entries, "recommended": self.recommend(entries, hardware), "installed": list(installed.values()),
                "active_model": active, "task": task, "updates": self.updates, "discovered": self.discovered,
                "import_folder": str(self.imports), "source_access": self.store.setting("source_access"), "read_only":getattr(self.runtime,"models_read_only",False),"monitor":self.monitor_status(),"catalog_error":self.pin_error}

    def recommend(self, entries, hardware):
        """Largest qualified model that fits comfortably; otherwise the smallest."""
        qualified = [e for e in entries if e["qualification"]["answer_check"].startswith("passed") and e["fits_device"]]
        if qualified:
            return max(qualified, key=lambda e: e["memory_bytes"])["id"]
        return min(entries, key=lambda e: e["memory_bytes"])["id"] if entries else None

    # ----- background tasks -----
    def _launch(self, kind, target, work):
        with self.lock:
            if self.closed:raise ModelError("Model manager is closed")
            if self.thread is not None and self.thread.is_alive():
                raise ModelError("Another model task is running")
            self.cancel.clear()
            self.task.update(kind=kind, target=target, state="running", bytes_done=0, bytes_total=0, detail="Starting", updated_at=now())
            self.thread = threading.Thread(target=self._guard, args=(work,), name="fyp-models", daemon=True)
            self.thread.start()
        return self.overview()

    def _guard(self, work):
        try:
            detail = work()
            self._set(state="complete", detail=detail)
        except Cancelled:
            self._set(state="cancelled", detail="Cancelled; finished files are kept and the rest resumes next time")
        except ModelError as exc:
            self._set(state="cancelled" if self.cancel.is_set() else "failed", detail=str(exc))
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, urllib.error.URLError) as exc:
            self._set(state="cancelled" if self.cancel.is_set() else "failed", detail="Cancelled; partial files can resume" if self.cancel.is_set() else f"{type(exc).__name__}: {str(exc)[:160]}")
        except Exception as exc:  # A task never stays 'running' after its thread exits.
            self._set(state="cancelled" if self.cancel.is_set() else "failed", detail=f"{type(exc).__name__}: {str(exc)[:160]}")

    def _interrupt_network(self,task_only=False):
        # A task cancel interrupts only the task's own transfers; strict local and close interrupt all.
        with self.lock:responses=[r for r,owner in self.responses.items() if not task_only or owner is self.thread]
        for response in responses:
            try:response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError,OSError):pass

    def request_cancel(self):
        self.cancel.set();self._interrupt_network(task_only=True)
        return self.overview()

    def start(self):
        self.imports.mkdir(parents=True,exist_ok=True,mode=0o700)
        def watch():
            previous=None
            while not self.stop_watch.wait(1):
                try:
                    paths=[p for p in self.imports.iterdir() if not p.is_symlink() and (p.suffix.lower()=='.gguf' and p.is_file() or p.suffix.lower()=='.fypmodel' and p.is_dir())]
                    paths += [child for package in list(paths) if package.is_dir() for child in package.rglob('*') if child.is_file() and not child.is_symlink()]
                    signature=tuple(sorted((p.name,p.stat().st_size,p.stat().st_mtime_ns) for p in paths))
                    if paths and signature!=previous and all(time.time()-p.stat().st_mtime>=self.stable_seconds for p in paths):
                        try:self.scan_imports();previous=signature
                        except ModelError:pass
                except OSError:pass
                if self.store.setting('source_monitor')=='on' and self.store.setting('source_access')!='strict_local' and time.time()>=self.next_check:
                    self.next_check=time.time()+int(self.store.setting('monitor_hours'))*3600
                    try:self.check_updates();self.discover();self.monitor_error=None
                    except Cancelled:return
                    except (ModelError,OSError,ValueError,http.client.HTTPException) as exc:self.monitor_error=str(exc)[:200]
        self.watcher=threading.Thread(target=watch,name='fyp-import-watch',daemon=True);self.watcher.start()

    def close(self):
        self.closed=True;self.stop_watch.set();self.cancel.set();self._interrupt_network()
        if self.watcher:self.watcher.join(timeout=2)
        self.cancel.set()
        if self.thread is not None:
            self.thread.join(timeout=8)
        for thread in self.verifiers:thread.join(timeout=2)

    # ----- download -----
    def download(self, entry_id):
        self._mutations_allowed()
        entry = self._entry(entry_id)
        self._source_allowed()
        return self._launch("download", entry["name"], lambda: self._download(entry))

    @contextmanager
    def _get(self,url,headers=None,timeout=3):
        self._source_allowed()
        if self.closed:raise Cancelled()
        # Bounded connect/read time also covers the period before a response can
        # be registered for socket shutdown. No ambient proxy credentials.
        response=self.opener.open(urllib.request.Request(self._url(url),headers={"User-Agent":"fyp-assistant",**(headers or {})}),timeout=min(timeout,3))
        with self.lock:self.responses[response]=threading.current_thread()
        try:
            self._source_allowed()
            yield response
        finally:
            with self.lock:self.responses.pop(response,None)
            response.close()

    def _read_complete(self,response,limit=1024*1024):
        """Whole bounded body; a short or interrupted read is an error, never content to compare."""
        raw=response.read(limit+1)
        if self.closed or threading.current_thread() is self.thread and self.cancel.is_set():raise Cancelled()
        if len(raw)>limit:raise ModelError('Manifest exceeds supported size')
        expected=response.headers.get('Content-Length')
        if not raw or expected is not None and (not expected.strip().isdigit() or len(raw)!=int(expected)):
            raise IncompleteResponse('The source response ended early; nothing was compared. Try again.')
        return raw

    def _download(self, entry):
        repository, tag = entry["source"]["repository"], entry["source"]["tag"]
        self._set(detail="Checking the official source")
        if 'pinned_manifest_b64' in entry:raw=base64.b64decode(entry['pinned_manifest_b64'],validate=True)
        else:
            with self._get(f"{self.registry}/v2/library/{repository}/manifests/{tag}",
                           {"Accept": "application/vnd.docker.distribution.manifest.v2+json"}) as response:
                raw = self._read_complete(response)
        if hashlib.sha256(raw).hexdigest() != entry["manifest_sha256"]:
            raise ModelError("The official source changed this version since it was reviewed; nothing was downloaded")
        data = json.loads(raw)
        blobs = list({b["digest"]: b for b in [data["config"], *data["layers"]]}.values())
        for blob in blobs:
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", blob["digest"]) or type(blob["size"]) is not int or blob["size"] <= 0:
                raise ModelError("Malformed model manifest")
        (self.root / "blobs").mkdir(parents=True, exist_ok=True, mode=0o700)
        todo = [b for b in blobs if not self._valid_blob(b)]
        partial_bytes = sum(self._partial(b).stat().st_size for b in todo if self._partial(b).exists() and self._partial(b).stat().st_size<=b["size"])
        need = sum(b["size"] for b in todo) - partial_bytes + RESERVE
        if self.free_space(self.root) < need:
            raise ModelError(f"Not enough free space: {need / 1024**3:.1f} GiB needed")
        total = sum(b["size"] for b in blobs)
        done = total - sum(b["size"] for b in todo)
        self._set(bytes_total=total, bytes_done=done + partial_bytes, detail=f"Downloading {entry['name']}")
        for blob in todo:
            self._blob_download(repository, blob, done)
            done += blob["size"]
        target = self._manifest_path(repository, entry.get("storage_tag",tag))
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.cancel.is_set():raise Cancelled()
        temporary = target.with_name("." + target.name + ".partial")
        temporary.write_bytes(raw)
        os.replace(temporary, target)  # Published last: the engine never sees a partial model.
        return f"{entry['name']} downloaded and verified"

    def _partial(self, blob):
        return self._blob(blob["digest"]).with_name(self._blob(blob["digest"]).name + ".partial")

    def _blob_download(self, repository, blob, done_before):
        partial, size, expected = self._partial(blob), blob["size"], blob["digest"].split(":", 1)[1]
        attempt = 0
        while True:
            initial = partial.stat().st_size if partial.exists() else 0
            have = partial.stat().st_size if partial.exists() else 0
            if have > size:
                partial.unlink(); have = 0
            if have == size:
                break
            if self.cancel.is_set():
                raise Cancelled()
            try:
                with self._get(f"{self.registry}/v2/library/{repository}/blobs/{blob['digest']}", {"Range": f"bytes={have}-"}, 60) as response:
                    if have and response.status != 206:
                        raise ModelError("The source did not resume the transfer")
                    if response.status == 206 and response.headers.get("Content-Range", "") != f"bytes {have}-{size - 1}/{size}":
                        raise ModelError("The source returned an unexpected byte range")
                    with open(partial, "ab") as out:
                        while True:
                            if self.cancel.is_set():
                                raise Cancelled()
                            chunk = response.read1(self.chunk)
                            if not chunk:
                                break
                            out.write(chunk)
                            have += len(chunk)
                            if have > size:
                                raise ModelError("Transfer is larger than the manifest says")
                            self._set(bytes_done=done_before + have)
                        out.flush(); os.fsync(out.fileno())
                if self.cancel.is_set():raise Cancelled()
                if have == initial:
                    raise ModelError("The source sent no model bytes; try again later")
                attempt = 0
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as exc:
                if self.cancel.is_set():raise Cancelled()
                if isinstance(exc, urllib.error.HTTPError) and exc.code not in (408, 425, 429, 500, 502, 503, 504):
                    raise ModelError(f"Download failed (HTTP {exc.code})")
                attempt += 1
                if attempt > self.retries:
                    raise ModelError("Download interrupted repeatedly; it will resume from the saved position next time")
                self._set(detail=f"Connection interrupted; resuming (attempt {attempt})")
                if self.cancel.wait(min(2 ** attempt, 10) * (0.02 if self.chunk < 65536 else 1)):
                    raise Cancelled()
        self._set(detail="Checking the downloaded file")
        if _sha(partial, self.cancel) != expected:
            partial.unlink()
            raise ModelError("A downloaded file failed verification and was deleted")
        os.replace(partial, self._blob(blob["digest"]))
        self._mark_valid(blob)

    # ----- delete -----
    def delete(self, name):
        self._mutations_allowed()
        target = next(((h, n, r, t, p) for h, n, r, t, p in self._manifests()
                       if (r + ":" + t if n == "library" else f"{n}/{r}:{t}") == name), None)
        if target is None:
            raise ModelError("Model is not installed")
        if self.thread is not None and self.thread.is_alive():
            raise ModelError("Wait for the current model task to finish before deleting")
        self.runtime.unload(name)
        path = target[4]
        try:
            blobs = {b["digest"] for b in (lambda d: [d["config"], *d["layers"]])(json.loads(path.read_bytes()))}
        except (ValueError, KeyError, TypeError):
            blobs = set()
        path.unlink()
        still_used = set()
        for *_, other in self._manifests():
            try:
                data = json.loads(other.read_bytes())
                still_used |= {b["digest"] for b in [data["config"], *data["layers"]]}
            except (ValueError, KeyError, TypeError):
                pass
        freed = 0
        for digest in blobs - still_used:  # Shared blobs stay for the models still using them.
            blob = self._blob(digest)
            if blob.is_file():
                freed += blob.stat().st_size
                blob.unlink()
        self.runtime.model_removed(name)
        return {"version": 1, "deleted": name, "freed_bytes": freed, "shared_kept": len(blobs & still_used)}

    # ----- source checks -----
    def check_updates(self):
        self._source_allowed()
        results = []
        for entry in self.catalog_data["entries"]:
            repository, tag = entry["source"]["repository"], entry["source"]["tag"]
            try:
                with self._get(f"{self.registry}/v2/library/{repository}/manifests/{tag}",
                               {"Accept": "application/vnd.docker.distribution.manifest.v2+json"}) as response:
                    observed = hashlib.sha256(self._read_complete(response)).hexdigest()
                results.append({"id": entry["id"], "name": entry["name"], "changed": observed != entry["manifest_sha256"]})
            except (urllib.error.URLError, OSError, http.client.HTTPException, ModelError) as exc:
                results.append({"id": entry["id"], "name": entry["name"], "changed": None, "error": type(exc).__name__})
        # A check interrupted by strict local mode or shutdown is not recorded.
        self._source_allowed()
        if self.closed:raise Cancelled()
        self.updates = {"checked_at": now(), "results": results,
                        "note": "A changed upstream version is shown for review only; installed versions stay as they are."}
        return self.updates

    def discover(self):
        self._source_allowed()
        repositories = sorted({e["source"]["repository"] for e in self.catalog_data["entries"]})
        variants = []
        for repository in repositories:
            with self._get(self.library_page.format(repository=repository)) as response:
                page = response.read(4 * 1024 * 1024).decode(errors="replace")

            class Links(HTMLParser):
                def __init__(self):
                    super().__init__(); self.tags = set()

                def handle_starttag(self, tag, attrs):
                    href = dict(attrs).get("href") or ""
                    prefix = f"/library/{repository}:"
                    if tag == "a" and href.startswith(prefix):
                        value = href[len(prefix):].split("?", 1)[0]
                        if NAME.fullmatch(value) and "cloud" not in value:
                            self.tags.add(value)
            parser = Links(); parser.feed(page)
            reviewed = {e["source"]["tag"] for e in self.catalog_data["entries"] if e["source"]["repository"] == repository}
            variants += [{"name": f"{repository}:{t}", "reviewed": t in reviewed} for t in sorted(parser.tags)]
        self.discovered = {"checked_at": now(), "variants": variants,
                           "note": "Review a variant to pin its exact manifest, then download. Checks never replace installed models."}
        return self.discovered

    def monitor_status(self):
        return {'enabled':self.store.setting('source_monitor')=='on','interval_hours':int(self.store.setting('monitor_hours')),
                'paused':self.store.setting('source_access')=='strict_local',
                'next_check':datetime.fromtimestamp(self.next_check,timezone.utc).isoformat(),'error':self.monitor_error}

    def set_monitor(self,request):
        if request.enabled:self._source_allowed()
        self.store.set_setting('source_monitor','on' if request.enabled else 'off')
        self.store.set_setting('monitor_hours',str(request.interval_hours))
        self.next_check=time.time()+request.interval_hours*3600
        return self.monitor_status()

    def review_variant(self,request):
        self._source_allowed()
        repository,tag=request.repository,request.tag
        if not NAME.fullmatch(repository) or not NAME.fullmatch(tag) or 'cloud' in tag:raise ModelError('Choose a downloadable local library variant')
        with self._get(f'{self.registry}/v2/library/{repository}/manifests/{tag}',{'Accept':'application/vnd.docker.distribution.manifest.v2+json'}) as response:raw=self._read_complete(response)
        data=json.loads(raw)
        if not isinstance(data,dict) or not isinstance(data.get('config'),dict) or not isinstance(data.get('layers'),list) or not all(isinstance(b,dict) for b in data['layers']):raise ModelError('Malformed official manifest')
        blobs=[data['config'],*data['layers']]
        if len(blobs)>128:raise ModelError('Too many model artifacts')
        for blob in blobs:
            if not re.fullmatch(r'sha256:[a-f0-9]{64}',blob['digest']) or type(blob['size']) is not int or not 0<blob['size']<1024**4:raise ModelError('Invalid official artifact descriptor')
        weights=[b for b in data['layers'] if b.get('mediaType')=='application/vnd.ollama.image.model']
        if len(weights)!=1 or any(b.get('mediaType','').endswith(('.adapter','.projector')) for b in data['layers']):raise ModelError('Only single-file text GGUF models are supported; adapters and multimodal bundles are not yet supported')
        if data['config']['size']>1024*1024:raise ModelError('Model config exceeds supported size')
        with self._get(f"{self.registry}/v2/library/{repository}/blobs/{data['config']['digest']}") as response:config_raw=self._read_complete(response)
        if len(config_raw)!=data['config']['size'] or hashlib.sha256(config_raw).hexdigest()!=data['config']['digest'].split(':')[1]:raise ModelError('Official config failed verification')
        config=json.loads(config_raw)
        if config.get('model_format','gguf')!='gguf':raise ModelError('This model format is unsupported; choose GGUF')
        if not isinstance(config,dict):raise ModelError('Official config is malformed')
        digest=hashlib.sha256(raw).hexdigest()
        entry={**_pin_fields(repository,tag,raw),'parameters':str(config.get('model_type','Not specified'))[:100],
               'quantization':str(config.get('file_type','Not specified'))[:100]}
        return {'version':1,'entry':entry,'source_name':repository+':'+tag,'manifest_sha256':digest,
                'note':'This does not download weights or change your active model. Pin this exact version to add it to your catalog.'}

    def pin_variant(self,request):
        self._mutations_allowed()
        reviewed=self.review_variant(request)
        if reviewed['manifest_sha256']!=request.manifest_sha256:raise ModelError('The source changed since preview; review the new manifest before pinning')
        entry=reviewed['entry']
        with self.lock:
            if not any(e['id']==entry['id'] for e in self.catalog_data['entries']):
                self.catalog_data['entries'].append(entry)
                try:self._save_pins()
                except BaseException:self.catalog_data['entries'].remove(entry);raise
            self.pin_error=None
        return self.overview()

    # ----- folder import -----
    def scan_imports(self):
        self._mutations_allowed()
        with self.lock:
            if not self.closed and self.thread is not None and self.thread.is_alive() and self.task.get("kind") == "import":
                self._rescan_requested = True
                return self.overview()
            self._rescan_requested = False
            return self._launch("import", None, self._scan)

    def _scan(self):
        self.imports.mkdir(parents=True, exist_ok=True, mode=0o700)
        results = []
        processed = set()
        while True:
            with self.lock:
                self._rescan_requested = False
            files = sorted(p for p in self.imports.iterdir() if p.suffix.lower() == ".gguf" and p.is_file() and not p.is_symlink())
            expected = {}
            for package in sorted(self.imports.glob('*.fypmodel')):
                try:
                    path, digest = package_gguf(package, cancel=self.cancel.is_set)
                    files.append(path); expected[path] = digest
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    msg = f'{package.name}: {exc}'
                    if msg not in results: results.append(msg)
            if not files and not results:
                raise ModelError(f'No .gguf files or .fypmodel packages found in {self.imports}')
            for path in files:
                if self.cancel.is_set():
                    raise Cancelled()
                name = re.sub(r"[^a-z0-9._-]+", "-", path.stem.lower()).strip("-.")[:60] or "imported"
                first = path.stat()
                sig = (str(path), first.st_size, first.st_mtime_ns)
                if sig in processed:
                    continue
                if time.time() - first.st_mtime < self.stable_seconds:
                    msg = f"{path.name}: still being written; try again shortly"
                    if msg not in results: results.append(msg)
                    continue
                try:
                    metadata = gguf_metadata(path, self.cancel.is_set)
                except (OSError, ValueError) as exc:
                    msg = f'{path.name}: {exc}'
                    if msg not in results: results.append(msg)
                    processed.add(sig)
                    continue
                self._set(detail=f"Checking {path.name}", bytes_total=first.st_size, bytes_done=0)
                digest = _sha(path, self.cancel)
                if path in expected and expected[path] != digest:
                    raise ModelError("Package weights changed after validation")
                again = path.stat()
                if (again.st_size, again.st_mtime_ns) != (first.st_size, first.st_mtime_ns):
                    msg = f"{path.name}: changed while being checked; try again"
                    if msg not in results: results.append(msg)
                    continue
                self._set(detail=f"Adding {path.name} to your model library")
                self.root.joinpath('blobs').mkdir(parents=True, exist_ok=True)
                target = self._blob('sha256:' + digest)
                if not self._valid_blob({'digest': 'sha256:' + digest, 'size': first.st_size}):
                    if self.free_space(self.root) < first.st_size + RESERVE:
                        raise ModelError('Not enough free space to import this model')
                    temporary = target.with_suffix('.importing')
                    try:
                        with path.open('rb') as source, temporary.open('wb') as output:
                            while True:
                                if self.cancel.is_set(): raise Cancelled()
                                block = source.read(self.chunk)
                                if not block: break
                                output.write(block)
                            output.flush(); os.fsync(output.fileno())
                        if _sha(temporary, self.cancel) != digest:
                            raise ModelError('The import changed while it was copied')
                        os.replace(temporary, target)
                    finally:
                        temporary.unlink(missing_ok=True)
                self._mark_valid({'digest': 'sha256:' + digest, 'size': first.st_size})
                config = json.dumps({'format': 'gguf', 'metadata': metadata}, sort_keys=True).encode()
                config_digest = 'sha256:' + hashlib.sha256(config).hexdigest()
                config_path = self._blob(config_digest)
                # An earlier interrupted write can leave a corrupt config; verify and replace it atomically.
                if not config_path.is_file() or config_path.stat().st_size != len(config) or 'sha256:' + _sha(config_path) != config_digest:
                    temporary = config_path.with_suffix('.importing')
                    try:
                        with temporary.open('wb') as output:
                            output.write(config); output.flush(); os.fsync(output.fileno())
                        os.replace(temporary, config_path)
                    finally:
                        temporary.unlink(missing_ok=True)
                self._mark_valid({'digest': config_digest, 'size': len(config)})
                tag = digest[:12]
                manifest = {'schemaVersion': 2, 'config': {'digest': config_digest, 'size': len(config)},
                            'layers': [{'mediaType': 'application/vnd.fyp.gguf', 'digest': 'sha256:' + digest, 'size': first.st_size}],
                            'fyp': {'format': 'gguf', 'provenance': 'owner_supplied', 'metadata': metadata, 'source_name': path.name}}
                destination = self._manifest_path(name, tag, host='fyp.local')
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_name('.' + tag + '.partial'); temporary.write_text(json.dumps(manifest)); os.replace(temporary, destination)
                processed.add(sig)
                msg = f'{path.name}: added as {name}:{tag} (owner-supplied; run the answer check before use)'
                if msg not in results: results.append(msg)
            with self.lock:
                if not self._rescan_requested or self.cancel.is_set() or self.closed:
                    break
        return "; ".join(results)
