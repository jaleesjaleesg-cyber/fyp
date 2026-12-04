"""Engine installation: resumable verified download, offline archive, safe extraction, manifest checks."""
import hashlib
import http.server
import io
import json
import os
import tarfile
import threading
import time
from pathlib import Path
import pytest
import zstandard
from fastapi.testclient import TestClient
from fyp_supervisor.api import create_app
from experiments.legacy_ollama.install import Installer, quick_check, full_verify, MANIFEST
from experiments.legacy_ollama.runtime import RuntimeManager
from fyp_supervisor.store import Store
from engine_stub import STUB, wait_for


def make_archive(extra=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        def add(name, data, mode=0o755):
            info = tarfile.TarInfo(name); info.size = len(data); info.mode = mode
            tar.addfile(info, io.BytesIO(data))
        add("bin/ollama", STUB.encode())
        add("lib/ollama/libggml-base.so.0.29.0", os.urandom(300_000), 0o644)
        link = tarfile.TarInfo("lib/ollama/libggml-base.so.0"); link.type = tarfile.SYMTYPE; link.linkname = "libggml-base.so.0.29.0"
        tar.addfile(link)
        for member in extra or []:
            tar.addfile(member)
    return zstandard.ZstdCompressor().compress(buffer.getvalue())


def release_for(data, url="http://127.0.0.1:1/x"):
    return {"version": "0.40.15", "archive": "ollama-linux-amd64.tar.zst", "url": url, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "binary_sha256": hashlib.sha256(STUB.encode()).hexdigest(),
            "extracted_bytes": 1_000_000}


class Server(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        data, srv = self.server.data, self.server
        srv.requests.append(self.headers.get("Range"))
        start = int((self.headers.get("Range") or "bytes=0-").split("=")[1].split("-")[0])
        if start:
            self.send_response(206); self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data) - start)); self.end_headers()
        body = data[start:]
        if srv.drop_after and not srv.dropped:  # Simulate a broken connection mid-transfer.
            srv.dropped = True
            self.wfile.write(body[:srv.drop_after]); self.wfile.flush()
            self.connection.shutdown(2); return
        for i in range(0, len(body), 65536):
            if srv.slow: time.sleep(srv.slow)
            try: self.wfile.write(body[i:i + 65536])
            except (BrokenPipeError, ConnectionResetError): return


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    srv.data, srv.requests, srv.drop_after, srv.dropped, srv.slow = b"", [], 0, False, 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def installer(tmp_path, release, **kwargs):
    kwargs.setdefault("chunk", 32768)
    return Installer(tmp_path / "profile", release=release, **kwargs)


def done(inst, timeout=20):
    return wait_for(inst.status, lambda s: s["state"] in {"complete", "failed", "cancelled"}, timeout)


def test_interrupted_download_resumes_verifies_and_publishes_with_manifest(tmp_path, server):
    server.data = make_archive()
    server.drop_after = len(server.data) // 3
    inst = installer(tmp_path, release_for(server.data, f"http://127.0.0.1:{server.server_address[1]}/archive"))
    inst.start("download")
    final = done(inst)
    assert final["state"] == "complete", final
    assert server.requests[0] in (None, "bytes=0-") and any(r and r != "bytes=0-" for r in server.requests[1:])  # resumed
    engine = tmp_path / "profile/runtime/engine"
    record = json.loads((engine / MANIFEST).read_text())
    assert {f["path"] for f in record["files"]} == {"bin/ollama", "lib/ollama/libggml-base.so.0.29.0", "lib/ollama/libggml-base.so.0"}
    assert quick_check(engine) == "" and full_verify(engine) == ""
    assert not (tmp_path / "profile/runtime/downloads/ollama-linux-amd64.tar.zst.partial").exists()  # space reclaimed


def test_corrupt_download_is_deleted_and_never_published(tmp_path, server):
    server.data = make_archive()
    release = release_for(server.data, f"http://127.0.0.1:{server.server_address[1]}/a")
    release["sha256"] = "0" * 64
    inst = installer(tmp_path, release)
    inst.start("download")
    final = done(inst)
    assert final["state"] == "failed" and "verification" in final["detail"]
    assert not (tmp_path / "profile/runtime/engine").exists()
    assert not (tmp_path / "profile/runtime/downloads/ollama-linux-amd64.tar.zst.partial").exists()


def test_cancel_keeps_partial_for_resume(tmp_path, server):
    server.data = make_archive() + b""
    server.slow = 0.05
    inst = installer(tmp_path, release_for(server.data, f"http://127.0.0.1:{server.server_address[1]}/a"))
    inst.start("download")
    wait_for(inst.status, lambda s: s["bytes_done"] > 0)
    inst.request_cancel()
    assert done(inst)["state"] == "cancelled"
    partial = tmp_path / "profile/runtime/downloads/ollama-linux-amd64.tar.zst.partial"
    assert 0 < partial.stat().st_size < len(server.data)
    server.slow = 0
    inst.start("download")
    assert done(inst)["state"] == "complete"


def test_strict_local_blocks_download_but_offline_archive_installs(tmp_path, server):
    data = make_archive()
    inst = installer(tmp_path, release_for(data, f"http://127.0.0.1:{server.server_address[1]}/a"), settings=lambda: "strict_local")
    with pytest.raises(Exception, match="Strict local"):
        inst.start("download")
    assert server.requests == []  # No source traffic at all.
    with pytest.raises(Exception, match="import folder|Put"):
        inst.start("local_archive")
    (tmp_path / "profile/imports").mkdir(parents=True)
    (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").write_bytes(data)
    assert inst.status()["local_archive_present"]
    inst.start("local_archive")
    assert done(inst)["state"] == "complete"
    assert (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").exists()  # The user's file is preserved.
    assert server.requests == []


@pytest.mark.parametrize("name,kind,target", [("../escape", tarfile.REGTYPE, None), ("/abs/file", tarfile.REGTYPE, None),
                                               ("lib/evil", tarfile.SYMTYPE, "/etc/passwd"), ("lib/up", tarfile.SYMTYPE, "../../../x")])
def test_unsafe_archive_members_are_rejected(tmp_path, name, kind, target):
    member = tarfile.TarInfo(name); member.type = kind
    if target: member.linkname = target
    data = make_archive([member])
    inst = installer(tmp_path, release_for(data))
    (tmp_path / "profile/imports").mkdir(parents=True)
    (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").write_bytes(data)
    inst.start("local_archive")
    final = done(inst)
    assert final["state"] == "failed", final
    assert not (tmp_path / "profile/runtime/engine").exists()
    assert not (tmp_path / "escape").exists() and not list((tmp_path / "profile/runtime").glob(".install-*"))


def test_wrong_offline_archive_and_low_disk_refused(tmp_path):
    data = make_archive()
    (tmp_path / "profile/imports").mkdir(parents=True)
    (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").write_bytes(data + b"x")
    inst = installer(tmp_path, release_for(data))
    inst.start("local_archive")
    assert "not the pinned" in done(inst)["detail"]
    tiny = installer(tmp_path, release_for(data), free_space=lambda path: 10)
    (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").write_bytes(data)
    tiny.start("local_archive")
    assert "Not enough free space" in done(tiny)["detail"]


def test_installed_engine_starts_and_tampering_is_detected(tmp_path):
    data = make_archive()
    store = Store(tmp_path / "state.sqlite")
    pin = {"version": "0.40.15", "binary_sha256": hashlib.sha256(STUB.encode()).hexdigest()}
    manager = RuntimeManager(store, tmp_path / "profile", models_dir=tmp_path / "models", pin=pin, external_candidates=(),
                             stop_timeout=2, health_timeout=8)
    try:
        assert manager.status()["state"] == "not_installed"
        inst = installer(tmp_path, release_for(data), before_publish=manager.stop, on_installed=manager.installation_changed)
        (tmp_path / "profile/imports").mkdir(parents=True)
        (tmp_path / "profile/imports/ollama-linux-amd64.tar.zst").write_bytes(data)
        inst.start("local_archive")
        assert done(inst)["state"] == "complete"
        wait_for(manager.status, lambda s: s["state"] == "ready")  # Installed → started → real answer check (stub).
        assert manager.managed_install
        manager.stop()
        library = tmp_path / "profile/runtime/engine/lib/ollama/libggml-base.so.0.29.0"
        library.write_bytes(library.read_bytes()[:-1] + b"!")  # Same size, different content and mtime.
        manager.request_start()
        invalid = wait_for(manager.status, lambda s: s["state"] == "invalid")
        assert "changed" in invalid["detail"]
        # Same size and restored mtime: only the full re-hash catches it.
        record = json.loads((tmp_path / "profile/runtime/engine" / MANIFEST).read_text())
        entry = next(f for f in record["files"] if f["path"].endswith("0.29.0"))
        os.utime(library, ns=(entry["mtime_ns"], entry["mtime_ns"]))
        assert quick_check(tmp_path / "profile/runtime/engine") == ""
        inst.start_verify()
        assert "content changed" in done(inst)["detail"]
        assert manager.status()["state"] == "invalid"
    finally:
        manager.close(); store.close()


def test_install_api_authenticated_and_strict_local_cancels_running_download(tmp_path, server, manager_factory):
    server.data = make_archive(); server.slow = 0.05
    manager = manager_factory()
    store = manager.store
    inst = installer(tmp_path, release_for(server.data, f"http://127.0.0.1:{server.server_address[1]}/a"),
                     settings=lambda: store.setting("source_access"))
    with TestClient(create_app(store, "secret", runtime=manager, installer=inst), base_url="http://127.0.0.1") as anonymous:
        assert anonymous.post("/v1/runtime/install", json={"source": "download"}).status_code == 401
    with TestClient(create_app(store, "secret", runtime=manager_factory(), installer=inst), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer secret"}) as client:
        assert client.get("/v1/settings").json()["source_access"] == "on_request"
        assert client.post("/v1/runtime/install", json={"source": "elsewhere"}).status_code == 422
        assert client.post("/v1/runtime/install", json={"source": "download"}).status_code == 202
        wait_for(lambda: client.get("/v1/runtime/install").json(), lambda s: s["bytes_done"] > 0)
        assert client.post("/v1/settings", json={"source_access": "strict_local"}).json()["source_access"] == "strict_local"
        assert wait_for(lambda: client.get("/v1/runtime/install").json(), lambda s: s["state"] != "running")["state"] == "cancelled"
        refused = client.post("/v1/runtime/install", json={"source": "download"})
        assert refused.status_code == 409 and "Strict local" in refused.json()["detail"]
        assert client.post("/v1/settings", json={"source_access": "anything"}).status_code == 422
        assert client.post("/v1/runtime/verify", json={}).status_code == 409  # Nothing installed yet.
