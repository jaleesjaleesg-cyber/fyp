"""Model catalog, verified downloads, integrity, delete, switching, source gating and folder import (test doubles)."""
import hashlib
import http.server
import json
import os
import threading
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_supervisor.api import create_app
from fyp_supervisor.models import Models, ModelError
from engine_stub import wait_for
from gguf_fixture import tiny_gguf

MT = "application/vnd.ollama.image."


def blob(data):
    return {"digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}


class Registry(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        srv = self.server
        srv.requests.append(self.path)
        if self.path.startswith("/library/"):  # Official tags page for discovery.
            body = srv.page.encode(); self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if "/manifests/" in self.path:
            tag = self.path.rsplit("/", 1)[1]
            body = srv.manifests[tag]
            if srv.on_manifest: srv.on_manifest(tag)
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            if tag in srv.short:  # Connection ends mid-body: http.client returns the short bytes without raising.
                self.wfile.write(body[:len(body) // 2]); self.wfile.flush(); self.connection.shutdown(2); return
            self.wfile.write(body); return
        digest = self.path.rsplit("/", 1)[1]
        data = srv.blobs[digest]
        if digest in srv.corrupt:
            data = data[:-1] + bytes([data[-1] ^ 1])
        start = int((self.headers.get("Range") or "bytes=0-").split("=")[1].split("-")[0])
        if start:
            self.send_response(206); self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start:]
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        if digest in srv.drop and not srv.dropped.get(digest):
            srv.dropped[digest] = True
            self.wfile.write(body[:len(body) // 2]); self.wfile.flush(); self.connection.shutdown(2); return
        for i in range(0, len(body), 16384):
            if srv.slow: time.sleep(srv.slow)
            try: self.wfile.write(body[i:i + 16384])
            except (BrokenPipeError, ConnectionResetError): return


@pytest.fixture
def registry(tmp_path):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
    shared_template = b"{{ .Prompt }}"
    srv.blobs, srv.manifests, srv.requests, srv.corrupt, srv.drop, srv.dropped, srv.slow = {}, {}, [], set(), set(), {}, 0
    srv.short, srv.on_manifest = set(), None
    entries = []
    for tag, size in [("small", 400_000), ("big", 900_000)]:
        weights, config = os.urandom(size), json.dumps({"tag": tag}).encode()
        layers = [dict(blob(weights), mediaType=MT + "model"), dict(blob(shared_template), mediaType=MT + "template")]
        for data in (weights, config, shared_template):
            srv.blobs["sha256:" + hashlib.sha256(data).hexdigest()] = data
        raw = json.dumps({"schemaVersion": 2, "config": dict(blob(config), mediaType="application/vnd.docker.container.image.v1+json"), "layers": layers}).encode()
        srv.manifests[tag] = raw
        entries.append({"id": f"demo-{tag}", "name": f"demo:{tag}", "family": "Demo", "parameters": tag, "quantization": "Q4",
                        "format": "gguf", "source": {"kind": "ollama_library", "repository": "demo", "tag": tag, "page": "https://ollama.com/library/demo"},
                        "manifest_sha256": hashlib.sha256(raw).hexdigest(), "download_bytes": size, "memory_bytes": size * 2,
                        "license": "Apache-2.0", "capabilities": ["chat"],
                        "qualification": {"answer_check": "passed (test)", "tool_calls": "not tested"}, "summary": tag})
    srv.page = '<a href="/library/demo:small">s</a><a href="/library/demo:big">b</a><a href="/library/demo:huge">h</a><a href="/library/demo:huge-cloud">c</a>'
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "entries": entries}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.catalog, srv.url = catalog, f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()


def make_models(manager, registry, **kwargs):
    return Models(manager.store, manager, catalog_path=registry.catalog, registry=registry.url,
                  library_page=registry.url + "/library/{repository}/tags", chunk=16384, stable_seconds=0, **kwargs)


def finished(models, timeout=20):
    return wait_for(lambda: models.overview()["task"], lambda t: t["state"] in {"complete", "failed", "cancelled"}, timeout)


def test_download_resumes_verifies_and_publishes_manifest_last(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    weights = json.loads(registry.manifests["small"])["layers"][0]["digest"]
    registry.drop.add(weights)
    assert [m["installed"] for m in models.overview()["catalog"]] == [False, False]
    models.download("demo-small")
    task = finished(models)
    assert task["state"] == "complete", task
    ranged = [r for r in registry.requests if weights in r]
    assert len(ranged) >= 2  # Interrupted once, then resumed.
    installed = models.installed()
    assert installed == [{"version": 1, "name": "demo:small", "catalog_id": "demo-small", "status": "verified",
                          "detail": "Official reviewed version", "bytes": installed[0]["bytes"], "provenance": "official"}]
    assert not list((manager.models_dir / "blobs").glob("*.partial"))
    assert models.overview()["catalog"][0]["installed"]


def test_changed_upstream_pin_downloads_nothing(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.manifests["small"] = registry.manifests["small"].replace(b'"schemaVersion": 2', b'"schemaVersion":  2')
    models.download("demo-small")
    task = finished(models)
    assert task["state"] == "failed" and "changed this version" in task["detail"]
    assert not any("/blobs/" in r for r in registry.requests) and models.installed() == []


def test_corrupt_blob_deleted_and_model_not_published(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.corrupt.add(json.loads(registry.manifests["small"])["layers"][0]["digest"])
    models.download("demo-small")
    task = finished(models)
    assert task["state"] == "failed" and "failed verification" in task["detail"]
    assert models.installed() == [] and not list((manager.models_dir / "blobs").glob("*.partial"))


def test_cancel_keeps_progress_then_resumes(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.slow = 0.02
    models.download("demo-big")
    wait_for(lambda: models.overview()["task"], lambda t: t["bytes_done"] > 50_000)
    models.request_cancel()
    assert finished(models)["state"] == "cancelled"
    assert list((manager.models_dir / "blobs").glob("*.partial"))
    registry.slow = 0
    models.download("demo-big")
    assert finished(models)["state"] == "complete"


def test_strict_local_blocks_all_source_traffic(manager_factory, registry):
    manager = manager_factory()
    manager.store.set_setting("source_access", "strict_local")
    models = make_models(manager, registry)
    for action in (lambda: models.download("demo-small"), models.check_updates, models.discover):
        with pytest.raises(ModelError, match="Strict local"):
            action()
    assert registry.requests == []
    assert models.overview()["source_access"] == "strict_local"


def test_delete_keeps_shared_blobs_and_active_model_falls_back(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    for entry in ("demo-small", "demo-big"):
        models.download(entry); assert finished(models)["state"] == "complete"
    manager.request_start()
    wait_for(manager.status, lambda s: s["state"] == "healthy")
    manager.request_switch("demo:big")
    assert wait_for(manager.status, lambda s: s["state"] == "ready")["probe"]["model"] == "demo:big"
    assert manager.store.setting("active_model") == "demo:big"
    result = models.delete("demo:big")
    assert result["shared_kept"] == 1 and result["freed_bytes"] > 900_000
    assert [m["name"] for m in models.installed()] == ["demo:small"]
    assert models.installed()[0]["status"] == "verified"  # Shared template blob kept for it.
    assert wait_for(manager.status, lambda s: s["state"] in {"ready", "degraded"} and s["probe"])["probe"]["model"] == "demo:small"
    with pytest.raises(ModelError):
        models.delete("demo:big")


def test_switch_to_failing_model_rolls_back(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    models.download("demo-small"); finished(models)
    # A second, owner-supplied model the stub answers wrongly.
    src = manager.models_dir / "manifests/registry.ollama.ai/library/demo/small"
    bad = manager.models_dir / "manifests/registry.ollama.ai/library/bad/model"
    bad.parent.mkdir(parents=True); bad.write_bytes(src.read_bytes())
    manager.request_start()
    wait_for(manager.status, lambda s: s["state"] == "healthy")
    manager.request_switch("demo:small")
    wait_for(manager.status, lambda s: s["state"] == "ready")
    manager.request_switch("bad:model")
    final = wait_for(manager.status, lambda s: "kept demo:small" in s["detail"])
    assert final["state"] == "ready" and final["probe"]["model"] == "demo:small"
    assert manager.store.setting("active_model") == "demo:small"
    assert {m["name"]: m["provenance"] for m in models.installed()}["bad:model"] == "owner_supplied"


def test_incomplete_and_changed_status_are_truthful(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    models.download("demo-small"); finished(models)
    weights = json.loads(registry.manifests["small"])["layers"][0]["digest"]
    (manager.models_dir / "blobs" / weights.replace(":", "-")).unlink()
    assert models.installed()[0]["status"] == "incomplete"
    models.download("demo-small"); finished(models)  # Re-download repairs only the missing file.
    assert models.installed()[0]["status"] == "verified"
    manifest = manager.models_dir / "manifests/registry.ollama.ai/library/demo/small"
    manifest.write_bytes(manifest.read_bytes() + b" ")
    assert models.installed()[0]["status"] == "changed"


def test_update_check_and_discovery_report_without_installing(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.manifests["big"] = registry.manifests["big"] + b" "
    updates = models.check_updates()
    assert {r["id"]: r["changed"] for r in updates["results"]} == {"demo-small": False, "demo-big": True}
    found = models.discover()
    assert {v["name"]: v["reviewed"] for v in found["variants"]} == {"demo:big": True, "demo:huge": False, "demo:small": True}
    assert models.installed() == [] and not any("/blobs/" in r for r in registry.requests)


def test_gguf_folder_import_registers_owner_supplied_model(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    # Import belongs to our store and works with no engine running.
    imports = manager.profile / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    data=tiny_gguf()
    (imports / "My Model.Q4.gguf").write_bytes(data)
    (imports / "notes.gguf").write_bytes(b"not a model")
    models.scan_imports()
    task = finished(models)
    assert task["state"] == "complete", task
    name="my-model.q4:"+hashlib.sha256(data).hexdigest()[:12]
    assert name in task["detail"] and "notes.gguf: Not a GGUF" in task["detail"]
    imported = {m["name"]: m for m in models.installed()}[name]
    assert imported["provenance"] == "owner_supplied" and imported["status"] == "imported"
    assert (imports / "My Model.Q4.gguf").exists()  # The user's file is preserved.


def test_models_api_authenticated_validated(manager_factory, registry):
    manager = manager_factory()
    models_runtime = manager
    with TestClient(create_app(manager.store, "secret", runtime=manager_factory()), base_url="http://127.0.0.1") as anonymous:
        assert anonymous.get("/v1/models").status_code == 401
        assert anonymous.post("/v1/models/download", json={"id": "qwen3-0.6b"}).status_code == 401
    with TestClient(create_app(manager.store, "secret", runtime=models_runtime), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer secret"}) as client:
        overview = client.get("/v1/models").json()
        assert {e["id"] for e in overview["catalog"]} >= {"qwen3-0.6b", "qwen3-1.7b"} and overview["recommended"]
        assert client.post("/v1/models/download", json={"id": "../etc"}).status_code == 422
        assert client.post("/v1/models/download", json={"id": "nope"}).status_code == 409
        assert client.post("/v1/models/delete", json={"name": "x; rm -rf"}).status_code == 422
        assert client.post("/v1/models/delete", json={"name": "never:installed"}).status_code == 409
        client.post("/v1/settings", json={"source_access": "strict_local"})
        refused = client.post("/v1/models/check-updates", json={})
        assert refused.status_code == 409 and "Strict local" in refused.json()["detail"]


def test_truncated_manifest_reads_are_unknown_not_changed(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.short.add("big")
    results = {r["id"]: r for r in models.check_updates()["results"]}
    assert results["demo-small"]["changed"] is False
    assert results["demo-big"]["changed"] is None and results["demo-big"]["error"] == "IncompleteResponse"
    # A built-in download with a short manifest read is a transfer error, not a claim that the source changed.
    models.download("demo-big")
    task = finished(models)
    assert task["state"] == "failed" and "ended early" in task["detail"] and "changed this version" not in task["detail"]
    assert not any("/blobs/" in r for r in registry.requests)


def test_check_interrupted_by_strict_local_is_not_recorded(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    registry.on_manifest = lambda tag: tag == "big" and manager.store.set_setting("source_access", "strict_local")
    with pytest.raises(ModelError, match="Strict local"):
        models.check_updates()
    assert models.updates["checked_at"] is None and models.updates["results"] == []


def test_task_cancel_interrupts_only_task_transfers(manager_factory, registry):
    models = make_models(manager_factory(), registry)
    shut = []
    class Sock:
        def __init__(self, name): self.name = name
        def shutdown(self, how): shut.append(self.name)
    def response(name):
        return type("R", (), {"fp": type("F", (), {"raw": type("W", (), {"_sock": Sock(name)})()})()})()
    task = threading.Thread(target=lambda: None); models.thread = task
    models.responses = {response("task"): task, response("monitor"): threading.current_thread()}
    models._interrupt_network(task_only=True)
    assert shut == ["task"]
    models._interrupt_network()
    assert sorted(shut) == ["monitor", "task", "task"]


def test_truncated_or_unknown_tensor_data_is_refused(manager_factory, registry, tmp_path):
    from fyp_supervisor.model_files import gguf_metadata
    path = tmp_path / "cut.gguf"
    path.write_bytes(tiny_gguf(shape=(1024,), data=b"\0" * 10))  # F32 [1024] needs 4096 bytes.
    with pytest.raises(ValueError, match="incomplete"):
        gguf_metadata(path)
    path.write_bytes(tiny_gguf(shape=(1024,)))
    assert gguf_metadata(path)["tensor_count"] == 1
    path.write_bytes(tiny_gguf(shape=(256, 2), kind=12, data=b"\0" * 288))  # Q4_K: 2 blocks of 144 bytes.
    assert gguf_metadata(path)["tensor_count"] == 1
    path.write_bytes(tiny_gguf(shape=(256, 2), kind=12, data=b"\0" * 287))
    with pytest.raises(ValueError, match="truncated"):
        gguf_metadata(path)
    path.write_bytes(tiny_gguf(shape=(100,), kind=12, data=b"\0" * 144))  # Rows must hold whole blocks.
    with pytest.raises(ValueError, match="shape for its type"):
        gguf_metadata(path)
    for kind in (4, 31, 44, 99):  # Removed or unknown ggml types.
        path.write_bytes(tiny_gguf(kind=kind, data=b"\0" * 64))
        with pytest.raises(ValueError, match=f"Unsupported GGUF tensor type {kind}"):
            gguf_metadata(path)
    models = make_models(manager_factory(), registry)
    models.imports.mkdir(parents=True, exist_ok=True)
    (models.imports / "cut.gguf").write_bytes(tiny_gguf(shape=(1024,), data=b"\0" * 10))
    models.scan_imports()
    task = finished(models)
    assert "cut.gguf: GGUF tensor data is incomplete" in task["detail"] and models.installed() == []


@pytest.mark.parametrize("manifest", [[], {"schema_version": 1, "format": "gguf", "files": ["weights.gguf"]},
                                      {"schema_version": 1, "format": "gguf", "files": [{"path": 7, "size": 1, "sha256": "a" * 64}]},
                                      {"schema_version": 1, "format": "gguf", "files": [{"path": "w.gguf", "size": 1, "sha256": 5}]}])
def test_malformed_package_manifest_reaches_a_terminal_state(manager_factory, registry, manifest):
    models = make_models(manager_factory(), registry)
    package = models.imports / "bad.fypmodel"; package.mkdir(parents=True)
    (package / "model.json").write_text(json.dumps(manifest))
    models.scan_imports()
    task = finished(models)
    assert task["state"] == "complete" and task["detail"].startswith("bad.fypmodel: ") and models.installed() == []


def test_unexpected_task_error_is_reported_failed(manager_factory, registry):
    models = make_models(manager_factory(), registry)
    def broken(): raise AttributeError("unexpected")
    models._scan = broken
    models.scan_imports()
    task = finished(models)
    assert task["state"] == "failed" and "AttributeError: unexpected" in task["detail"]


def test_verification_after_cancel_and_unreadable_blob_are_truthful(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    models.imports.mkdir(parents=True, exist_ok=True)
    (models.imports / "one.gguf").write_bytes(tiny_gguf())
    models.scan_imports(); assert finished(models)["state"] == "complete"
    fresh = make_models(manager, registry)  # Nothing verified yet, as after a restart.
    fresh.request_cancel()  # The task cancel event stays set until the next task starts.
    assert [m["status"] for m in fresh.overview()["installed"]] == ["imported"]
    config = json.loads([p for p in (manager.models_dir / "manifests/fyp.local").rglob("*") if p.is_file()][0].read_bytes())["config"]
    path = manager.models_dir / "blobs" / config["digest"].replace(":", "-")
    again = make_models(manager, registry)
    path.chmod(0)
    try:
        if os.access(path, os.R_OK): pytest.skip("running with privileges that ignore file modes")
        assert [m["status"] for m in again.installed()] == ["incomplete"]
    finally:
        path.chmod(0o644)


def test_corrupt_existing_import_config_is_repaired(manager_factory, registry):
    manager = manager_factory()
    models = make_models(manager, registry)
    models.imports.mkdir(parents=True, exist_ok=True)
    (models.imports / "one.gguf").write_bytes(tiny_gguf())
    models.scan_imports(); assert finished(models)["state"] == "complete"
    manifest = [p for p in (manager.models_dir / "manifests/fyp.local").rglob("*") if p.is_file()][0]
    config = json.loads(manifest.read_bytes())["config"]
    path = manager.models_dir / "blobs" / config["digest"].replace(":", "-")
    original = path.read_bytes(); path.write_bytes(original[:len(original) // 2])  # An interrupted earlier write.
    broken = make_models(manager, registry)
    assert [m["status"] for m in broken.installed()] == ["incomplete"]
    broken.scan_imports(); assert finished(broken)["state"] == "complete"
    assert path.read_bytes() == original
    assert [m["status"] for m in make_models(manager, registry).installed()] == ["imported"]


def test_symlinked_manifest_directories_hidden_consistently(manager_factory, registry, tmp_path):
    from fyp_supervisor.model_files import installed_records
    manager = manager_factory()
    models = make_models(manager, registry)
    models.download("demo-small"); assert finished(models)["state"] == "complete"
    repository = manager.models_dir / "manifests/registry.ollama.ai/library/demo"
    elsewhere = tmp_path / "elsewhere"; repository.rename(elsewhere); repository.symlink_to(elsewhere, target_is_directory=True)
    # The Models library and the runtime see the same set: neither trusts the symlinked directory.
    assert models.installed() == [] and "demo:small" not in installed_records(manager.models_dir)


def test_concurrent_scan_imports_coalesces_and_rescans_newly_added_files(manager_factory, registry, monkeypatch):
    import fyp_supervisor.models as models_mod
    manager = manager_factory()
    models = make_models(manager, registry)
    models.imports.mkdir(parents=True, exist_ok=True)
    first_file = models.imports / "first.gguf"
    second_file = models.imports / "second.gguf"
    first_file.write_bytes(tiny_gguf("FirstModel"))

    entered = threading.Event()
    proceed = threading.Event()
    real_sha = models_mod._sha

    def slow_first_sha(path, cancel=None):
        if Path(path) == first_file and not entered.is_set():
            entered.set()
            proceed.wait(timeout=5)
        return real_sha(path, cancel)

    monkeypatch.setattr(models_mod, "_sha", slow_first_sha)
    models.scan_imports()
    assert entered.wait(timeout=5)
    # While first.gguf is being hashed, add second.gguf and call scan_imports() again (simulating watch() + API call).
    second_file.write_bytes(tiny_gguf("SecondModel"))
    coalesced = models.scan_imports()
    assert coalesced["task"]["state"] == "running" and coalesced["task"]["kind"] == "import"
    proceed.set()
    task = finished(models)
    assert task["state"] == "complete", task
    installed_names = {m["name"].split(":")[0] for m in models.installed()}
    assert {"first", "second"} <= installed_names

