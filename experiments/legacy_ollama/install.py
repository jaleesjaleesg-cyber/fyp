"""In-app installation of the pinned local runtime with a per-file manifest.

Sources: the official release URL (resumable HTTPS download, only when the
profile's source-access setting allows it and the user asked), or the same
archive placed in the profile's import folder (offline preparation). The
archive hash is checked before extraction; extraction rejects unsafe tar
members; the extracted executable must match the pinned hash; publication is
an atomic rename. A manifest (path, size, SHA-256, mtime) lets each start do a
cheap size/mtime check, with a full re-hash on request.
"""
import hashlib
import json
import os
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
import zstandard
from fyp_contracts.models import identifier, now

RELEASE = {
    "version": "0.40.15",
    "archive": "ollama-linux-amd64.tar.zst",
    "url": "https://github.com/ollama/ollama/releases/download/v0.40.15/ollama-linux-amd64.tar.zst",
    "size": 1543547172,
    "sha256": "628c018404a4206493efd38e46251c154ede5141b8b8dc85c659b3b027c47379",
    "binary_sha256": "5b8be7213d4ba3ba587bceaeed897ef39a09fc44c51e490c098aa31ba7b9d3cf",
    # Extracted size measured from the verified archive (M0), plus a working reserve.
    "extracted_bytes": 2_600_000_000,
}
MANIFEST = "install-manifest.json"
RESERVE = 1024**3


from fyp_supervisor.downloads import InstallError, Cancelled, _HttpsOnlyRedirect


def sha256_file(path, cancel=None, progress=None):
    digest = hashlib.sha256()
    done = 0
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            digest.update(block)
            done += len(block)
            if progress:
                progress(done)
    return digest.hexdigest()


def quick_check(engine):
    """Size+mtime check of every manifest entry. None when no manifest (unmanaged)."""
    path = Path(engine) / MANIFEST
    if not path.is_file():
        return None
    try:
        files = json.loads(path.read_text())["files"]
    except (OSError, ValueError, KeyError):
        return "Installation manifest is unreadable"
    for item in files:
        target = Path(engine) / item["path"]
        try:
            info = target.lstat()
        except OSError:
            return f"Missing runtime file: {item['path']}"
        if "link" in item:
            if not target.is_symlink() or os.readlink(target) != item["link"]:
                return f"Runtime link changed: {item['path']}"
        elif target.is_symlink() or info.st_size != item["size"] or info.st_mtime_ns != item["mtime_ns"]:
            return f"Runtime file changed: {item['path']}"
    return ""


def full_verify(engine, cancel=None):
    path = Path(engine) / MANIFEST
    files = json.loads(path.read_text())["files"]
    for item in files:
        target = Path(engine) / item["path"]
        if "link" in item:
            if not target.is_symlink() or os.readlink(target) != item["link"]:
                return f"Runtime link changed: {item['path']}"
            continue
        if not target.is_file() or target.is_symlink() or target.stat().st_size != item["size"]:
            return f"Missing or resized runtime file: {item['path']}"
        if sha256_file(target, cancel) != item["sha256"]:
            return f"Runtime file content changed: {item['path']}"
    return ""


class Installer:
    def __init__(self, profile, *, release=RELEASE, settings=None, free_space=None, before_publish=None, on_installed=None,
                 chunk=1024 * 1024, retries=5):
        self.profile = Path(profile)
        self.engine = self.profile / "runtime/engine"
        self.downloads = self.profile / "runtime/downloads"
        self.imports = self.profile / "imports"
        self.release = release
        self.settings = settings or (lambda: "on_request")
        self.free_space = free_space or (lambda path: shutil.disk_usage(path).free)
        self.before_publish = before_publish  # e.g. stop a running engine
        self.on_installed = on_installed
        self.chunk, self.retries = chunk, retries
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.thread = None
        self._status = {"version": 1, "state": "idle", "phase": None, "source": None, "bytes_done": 0, "bytes_total": 0,
                        "detail": "", "updated_at": now()}

    # ----- status -----
    def _set(self, **changes):
        with self.lock:
            self._status.update(changes, updated_at=now())

    def status(self):
        with self.lock:
            data = dict(self._status)
        data["import_folder"] = str(self.imports)
        data["local_archive_present"] = (self.imports / self.release["archive"]).is_file()
        data["download_bytes"] = self.release["size"]
        data["source_access"] = self.settings()
        return data

    # ----- control -----
    def start(self, source):
        if source not in ("download", "local_archive"):
            raise InstallError("Unknown installation source")
        if source == "download" and self.settings() == "strict_local":
            raise InstallError("Strict local mode is on: downloads are blocked. Place the archive in the import folder instead.")
        if source == "local_archive" and not (self.imports / self.release["archive"]).is_file():
            raise InstallError(f"Put {self.release['archive']} in {self.imports} first")
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                raise InstallError("An installation is already running")
            self.cancel.clear()
            self._status.update(state="running", phase="checking", source=source, bytes_done=0, bytes_total=0,
                                detail="Checking free space", updated_at=now())
            self.thread = threading.Thread(target=self._run, args=(source,), name="fyp-runtime-install", daemon=True)
            self.thread.start()
        return self.status()

    def start_verify(self):
        """Full re-hash of the installed runtime against its manifest (background)."""
        if not (self.engine / MANIFEST).is_file():
            raise InstallError("This runtime was not installed by the app, so there is no manifest to verify against")
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                raise InstallError("An installation or check is already running")
            self.cancel.clear()
            self._status.update(state="running", phase="verifying_installed", source=None, bytes_done=0, bytes_total=0,
                                detail="Checking every installed engine file", updated_at=now())
            self.thread = threading.Thread(target=self._verify, name="fyp-runtime-verify", daemon=True)
            self.thread.start()
        return self.status()

    def _verify(self):
        try:
            problem = full_verify(self.engine, self.cancel)
            if problem:
                self._set(state="failed", phase=None, detail=problem + ". Reinstall the engine to repair it.")
            else:
                self._set(state="complete", phase=None, detail="Every installed engine file matches its record")
            if self.on_installed:
                self.on_installed(start=False, problem=problem or None)
        except Cancelled:
            self._set(state="cancelled", phase=None, detail="Check cancelled")
        except (OSError, ValueError, KeyError) as exc:
            self._set(state="failed", phase=None, detail=f"Check failed ({type(exc).__name__})")

    def request_cancel(self):
        self.cancel.set()
        return self.status()

    def close(self):
        self.cancel.set()
        if self.thread is not None:
            self.thread.join(timeout=15)

    # ----- work -----
    def _run(self, source):
        staging = None
        try:
            self.imports.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.downloads.mkdir(parents=True, exist_ok=True, mode=0o700)
            need = self.release["extracted_bytes"] + RESERVE + (self.release["size"] if source == "download" else 0)
            partial = self.downloads / (self.release["archive"] + ".partial")
            if source == "download" and partial.exists():
                need -= partial.stat().st_size
            free = self.free_space(self.profile)
            if free < need:
                raise InstallError(f"Not enough free space: {need / 1024**3:.1f} GiB needed, {free / 1024**3:.1f} GiB free")
            if source == "download":
                archive = self._download(partial)
            else:
                archive = self.imports / self.release["archive"]
                self._set(phase="verifying", bytes_done=0, bytes_total=self.release["size"], detail="Checking the archive")
                if archive.stat().st_size != self.release["size"] or \
                        sha256_file(archive, self.cancel, lambda n: self._set(bytes_done=n)) != self.release["sha256"]:
                    raise InstallError("The archive in the import folder is not the pinned official release")
            staging = self.profile / f"runtime/.install-{identifier()}"
            self._extract(archive, staging)
            manifest = self._manifest(staging)
            binary = staging / "bin/ollama"
            if not binary.is_file() or manifest["binary_sha256"] != self.release["binary_sha256"]:
                raise InstallError("Extracted runtime does not match the pinned executable")
            if self.cancel.is_set():
                raise Cancelled()
            self._set(phase="publishing", detail="Finishing installation")
            if self.before_publish:
                self.before_publish()
            previous = None
            if self.engine.exists():
                previous = self.engine.with_name(f".engine-old-{identifier()}")
                os.replace(self.engine, previous)
            os.replace(staging, self.engine)
            staging = None
            if previous is not None:
                shutil.rmtree(previous, ignore_errors=True)
            if source == "download":
                archive.unlink(missing_ok=True)  # Verified and extracted; reclaim the space.
            self._set(state="complete", phase=None, detail=f"Engine {self.release['version']} installed and verified")
            if self.on_installed:
                self.on_installed()
        except Cancelled:
            self._set(state="cancelled", phase=None, detail="Installation cancelled; a partial download is kept so it can resume")
        except InstallError as exc:
            self._set(state="failed", phase=None, detail=str(exc))
        except (OSError, tarfile.TarError, zstandard.ZstdError, urllib.error.URLError, ValueError) as exc:
            self._set(state="failed", phase=None, detail=f"Installation failed ({type(exc).__name__}): {str(exc)[:160]}")
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def _download(self, partial):
        size, url = self.release["size"], self.release["url"]
        if not (url.startswith("https://") or url.startswith("http://127.0.0.1:")):  # Loopback only for tests.
            raise InstallError("Release URL must use HTTPS")
        opener = urllib.request.build_opener(_HttpsOnlyRedirect())
        self._set(phase="downloading", bytes_total=size, detail="Downloading the engine")
        attempt = 0
        while True:
            have = partial.stat().st_size if partial.exists() else 0
            if have > size:
                partial.unlink()
                have = 0
            self._set(bytes_done=have)
            if have == size:
                break
            if self.cancel.is_set():
                raise Cancelled()
            request = urllib.request.Request(url, headers={"Range": f"bytes={have}-", "User-Agent": "fyp-assistant"})
            try:
                with opener.open(request, timeout=30) as response:
                    if have and response.status != 206:
                        raise InstallError("Download server did not resume from the saved position")
                    if response.status == 206:
                        expected = f"bytes {have}-{size - 1}/{size}"
                        if response.headers.get("Content-Range", "") != expected:
                            raise InstallError("Download server returned an unexpected byte range")
                    elif response.status != 200:
                        raise InstallError(f"Download failed (HTTP {response.status})")
                    with open(partial, "ab") as out:
                        while True:
                            if self.cancel.is_set():
                                raise Cancelled()
                            block = response.read(self.chunk)
                            if not block:
                                break
                            out.write(block)
                            have += len(block)
                            if have > size:
                                raise InstallError("Download is larger than the pinned release")
                            self._set(bytes_done=have)
                        out.flush()
                        os.fsync(out.fileno())
                attempt = 0
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code not in (408, 425, 429, 500, 502, 503, 504):
                    raise InstallError(f"Download failed (HTTP {exc.code})")
                attempt += 1
                if attempt > self.retries:
                    raise InstallError("Download interrupted repeatedly; it will resume from the saved position next time")
                self._set(detail=f"Connection interrupted; resuming (attempt {attempt})")
                if self.cancel.wait(min(2 ** attempt, 10) * (0.05 if self.chunk < 65536 else 1)):
                    raise Cancelled()
        self._set(phase="verifying", bytes_done=0, detail="Checking the download")
        if sha256_file(partial, self.cancel, lambda n: self._set(bytes_done=n)) != self.release["sha256"]:
            partial.unlink()  # Never reuse corrupt bytes.
            raise InstallError("Downloaded archive failed verification and was deleted")
        return partial

    def _extract(self, archive, staging):
        self._set(phase="extracting", bytes_done=0, bytes_total=self.release["size"], detail="Unpacking")
        staging.mkdir(parents=True, mode=0o700)
        with open(archive, "rb") as raw:
            reader = zstandard.ZstdDecompressor().stream_reader(raw)
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                for member in tar:
                    if self.cancel.is_set():
                        raise Cancelled()
                    # Refuse absolute names outright (the filter would only strip the slash);
                    # the "data" filter then rejects parent paths, links escaping the
                    # destination, device files and unsafe modes.
                    if member.name.startswith("/") or "\x00" in member.name:
                        raise InstallError("Unsafe entry in the runtime archive")
                    tar.extract(member, staging, filter="data")
                    self._set(bytes_done=raw.tell())

    def _manifest(self, staging):
        self._set(phase="recording", detail="Recording installed files")
        files, binary = [], None
        for path in sorted(staging.rglob("*")):
            relative = str(path.relative_to(staging))
            if path.is_symlink():  # Internal library links (the tar filter kept them inside the tree).
                files.append({"path": relative, "link": os.readlink(path)})
                continue
            if not path.is_file():
                continue
            digest = sha256_file(path, self.cancel)
            info = path.stat()
            files.append({"path": relative, "size": info.st_size, "sha256": digest, "mtime_ns": info.st_mtime_ns})
            if relative == "bin/ollama":
                binary = digest
        record = {"version": 1, "runtime_version": self.release["version"], "archive_sha256": self.release["sha256"],
                  "binary_sha256": binary, "installed_at": now(), "files": files}
        (staging / MANIFEST).write_text(json.dumps(record, indent=1))
        return record
