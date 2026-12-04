"""Runtime ownership, readiness and existing-runtime safety (test double engine)."""
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
import hashlib
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import RuntimeOverview, RuntimeStatus
from fyp_supervisor.api import create_app
from experiments.legacy_ollama.runtime import RuntimeManager, detect_existing
from fyp_supervisor.store import Store
from engine_stub import wait_for, alive

def kinds(store):
    return [e["kind"] for e in store.events() if e["kind"].startswith("runtime.")]


def test_missing_and_tampered_runtime_never_start(tmp_path, engine, manager_factory):
    home, pin = engine
    missing = manager_factory(runtime_home=tmp_path / "absent")
    assert missing.status()["state"] == "not_installed"
    missing.request_start(probe=True)
    time.sleep(0.3)
    assert missing.status()["state"] == "not_installed"
    tampered = manager_factory(pin={**pin, "binary_sha256": "0" * 64})
    assert tampered.status()["state"] == "invalid"
    tampered.request_start()
    time.sleep(0.5)
    assert tampered.status()["state"] == "invalid" and not (home / "env.json").exists()


def test_health_then_real_probe_readiness_private_environment(engine, manager_factory, monkeypatch, tmp_path):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    home, _ = engine
    manager = manager_factory()
    manager.request_start()
    healthy = wait_for(manager.status, lambda s: s["state"] == "healthy")
    assert healthy["reported_version"] == "0.40.15" and healthy["installed_models"] == ["qwen3:0.6b"]
    assert healthy["probe"] is None and not manager.ready  # Health alone is not readiness.
    env = json.loads((home / "env.json").read_text())
    assert env["OLLAMA_NO_CLOUD"] == "1" and env["OLLAMA_NOPRUNE"] == "1"
    assert env["HOME"].startswith(str(tmp_path / "profile")) and env["OLLAMA_MODELS"] == str(tmp_path / "models")
    host, port = env["OLLAMA_HOST"].rsplit(":", 1)
    assert host == "127.0.0.1" and port != "11434" and healthy["endpoint"] == env["OLLAMA_HOST"]
    assert not {k for k in env if "proxy" in k.lower()}
    manager.request_probe()
    ready = wait_for(manager.status, lambda s: s["state"] == "ready")
    assert ready["probe"]["passed"] and ready["probe"]["model"] == "qwen3:0.6b" and manager.ready
    request = json.loads((home / "requests.jsonl").read_text().splitlines()[-1])
    assert request["stream"] is False and request["options"]["temperature"] == 0
    RuntimeStatus.model_validate_json(json.dumps(ready))
    assert kinds(manager.store) == ["runtime.started", "runtime.ready"]


@pytest.mark.parametrize("mode,model,expected", [
    ("wrong", None, "not with the expected"), ("empty", None, "No qualified model"), ("ok", "qwen3:32b", "not installed")])
def test_unusable_inference_is_degraded_not_ready(manager_factory, mode, model, expected):
    manager = manager_factory(mode)
    manager.request_start()
    wait_for(manager.status, lambda s: s["state"] in {"healthy", "degraded"})
    manager.request_probe(model)
    final = wait_for(manager.status, lambda s: s["state"] == "degraded" and expected in s["detail"])
    assert not manager.ready and (final["probe"] is None or final["probe"]["passed"] is False)


def test_crash_is_reported_without_fallback_and_stop_reaps_group(engine, manager_factory):
    home, _ = engine
    manager = manager_factory()
    manager.request_start()
    pid = wait_for(manager.status, lambda s: s["state"] == "healthy")["pid"]
    runner = int((home / "runner.pid").read_text())
    os.kill(pid, signal.SIGKILL)
    failed = wait_for(manager.status, lambda s: s["state"] == "failed")
    assert "unexpectedly" in failed["detail"] and failed["endpoint"] is None and not manager.ready
    assert "runtime.failed" in kinds(manager.store)
    manager.stop()
    manager.request_start()
    pid = wait_for(manager.status, lambda s: s["state"] == "healthy")["pid"]
    runner = int((home / "runner.pid").read_text())
    assert manager.stop()["state"] == "stopped"
    assert not alive(pid) and not alive(runner)
    assert not (manager.home / "owner.json").exists()


def test_startup_failures_are_truthful(manager_factory):
    exits = manager_factory("exit")
    exits.request_start()
    assert "did not become healthy" in wait_for(exits.status, lambda s: s["state"] == "failed")["detail"]
    old = manager_factory("old")
    old.request_start()
    invalid = wait_for(old.status, lambda s: s["state"] == "invalid")
    assert invalid["reported_version"] == "0.1.0" and invalid["pid"] is None


def test_stale_owned_runtime_cleaned_but_unrelated_process_untouched(tmp_path, manager_factory):
    first = manager_factory()
    first.request_start()
    old_pid = wait_for(first.status, lambda s: s["state"] == "healthy")["pid"]
    first.closed = True  # Simulate an abandoned supervisor: owner record and process remain.
    second = manager_factory()
    second.request_start()
    new = wait_for(second.status, lambda s: s["state"] == "healthy" and s["pid"] != old_pid)
    assert not alive(old_pid) and new["pid"]
    assert any(e["data"].get("stale_process_cleaned") for e in second.store.events() if e["kind"] == "runtime.started")
    second.stop()
    # A recycled/forged owner record that names an unrelated process is ignored.
    bystander = subprocess.Popen(["/usr/bin/sleep", "30"], start_new_session=True)
    try:
        (second.home / "owner.json").write_text(json.dumps({"pid": bystander.pid, "start_time": 1, "executable": "x"}))
        third = manager_factory()
        third.request_start()
        wait_for(third.status, lambda s: s["state"] == "healthy")
        assert bystander.poll() is None
        third.stop()
    finally:
        bystander.kill(); bystander.wait()


class Recorder(http.server.BaseHTTPRequestHandler):
    seen = None
    def log_message(self, *a): pass
    def handle_one_request(self):
        super().handle_one_request()
    def _record(self):
        type(self).seen.append((self.command, self.path, self.server.server_address[1]))
    def do_GET(self):
        self._record()
        target = getattr(self.server, "redirect_to", None)
        if target:
            self.send_response(302); self.send_header("Location", f"http://127.0.0.1:{target}/api/version"); self.end_headers(); return
        body = json.dumps({"version": self.server.version}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        self._record(); self.send_error(500)
    do_DELETE = do_PUT = do_POST


def serve(version="0.40.15", redirect_to=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    server.version, server.redirect_to = version, redirect_to
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_existing_runtime_detected_read_only_and_never_reused(monkeypatch, manager_factory):
    Recorder.seen = []
    user, other = serve(), serve("0.30.0")
    target = serve()
    redirecting = serve(redirect_to=target.server_address[1])
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{target.server_address[1]}")
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0)); unused = closed.getsockname()[1]
    try:
        found = detect_existing([f"127.0.0.1:{user.server_address[1]}", f"127.0.0.1:{other.server_address[1]}",
                                 f"127.0.0.1:{redirecting.server_address[1]}", f"127.0.0.1:{unused}",
                                 f"localhost:{user.server_address[1]}", f"10.0.0.1:{user.server_address[1]}"])
        assert [f["endpoint"].rsplit(":", 1)[1] for f in found] == [str(user.server_address[1]), str(other.server_address[1])]
        assert all(f["responded"] and f["reusable"] is False for f in found)
        assert "differs" in found[1]["reason"]
        # Only GET /api/version reached any server; proxy and redirect target received nothing.
        assert {(m, p) for m, p, _ in Recorder.seen} == {("GET", "/api/version")}
        assert target.server_address[1] not in {port for *_, port in Recorder.seen}
        manager = manager_factory(external_candidates=[f"127.0.0.1:{user.server_address[1]}"])
        manager.request_start()
        status = wait_for(manager.status, lambda s: s["state"] == "healthy")
        assert status["endpoint"] != f"127.0.0.1:{user.server_address[1]}"
        overview = RuntimeOverview.model_validate_json(json.dumps(manager.overview()))
        assert overview.existing[0].reusable is False and overview.runtime.owned
        assert {(m, p) for m, p, _ in Recorder.seen} == {("GET", "/api/version")}
    finally:
        for server in (user, other, target, redirecting):
            server.shutdown()


def test_runtime_api_is_authenticated_and_contract_valid(tmp_path, manager_factory):
    manager = manager_factory()
    store = manager.store
    with TestClient(create_app(store, "secret", runtime=manager_factory()), base_url="http://127.0.0.1") as anonymous:
        assert anonymous.get("/v1/runtime").status_code == 401
        assert anonymous.post("/v1/runtime/start", json={}).status_code == 401
    with TestClient(create_app(store, "secret", runtime=manager), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer secret"}) as client:
        assert client.get("/v1/health").json()["model_ready"] is False
        assert client.post("/v1/runtime/start", json={}).status_code == 202
        # This legacy transport fixture advertises only 0.6B; product catalog
        # qualification now belongs to the native backend, so choose explicitly.
        assert client.post("/v1/runtime/probe", json={"model":"qwen3:0.6b"}).status_code == 202
        wait_for(lambda: client.get("/v1/runtime").json()["runtime"]["state"], lambda s: s == "ready")
        assert client.get("/v1/health").json()["model_ready"] is True
        RuntimeOverview.model_validate_json(client.get("/v1/runtime").content)
        assert client.post("/v1/runtime/probe", json={"model": "bad model;rm"}).status_code == 422
        assert client.post("/v1/runtime/probe", json={"model": "qwen3:0.6b", "extra": 1}).status_code == 422
        assert client.post("/v1/runtime/stop", json={}).json()["state"] == "stopped"
        assert client.get("/v1/health").json()["model_ready"] is False
    with TestClient(create_app(store, "secret"), base_url="http://127.0.0.1", headers={"Authorization": "Bearer secret"}) as bare:
        assert bare.get("/v1/runtime").status_code == 503
