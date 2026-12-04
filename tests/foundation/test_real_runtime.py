"""Real pinned Ollama + real local model: ownership, readiness, crash and isolation.

Runs only where the private verified M0 runtime and a reviewed model exist
(`.local/m0/runtime`, `.local/m0/models`); clean source copies skip it.
"""
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path
import pytest
from experiments.legacy_ollama.runtime import RuntimeManager, PIN, detect_existing
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller
from fyp_contracts.models import SendMessage
import uuid
from fyp_supervisor.store import Store

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / ".local/m0/runtime"
MODELS = ROOT / ".local/m0/models"
pytestmark = pytest.mark.skipif(
    not (RUNTIME / "bin/ollama").is_file() or not (MODELS / "manifests/registry.ollama.ai/library/qwen3").is_dir(),
    reason="Private verified runtime/model not present (expected in clean source copies)")


def tree(path):
    """Names, sizes and modification times: detects any write, prune or rename."""
    return {str(p.relative_to(path)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(path.rglob("*")) if p.is_file() or p.is_symlink()}


def wait_for(read, predicate, timeout):
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(0.2)
    raise AssertionError(f"Condition not reached; last value: {value}")


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


def test_real_runtime_lifecycle_readiness_and_unrelated_runtime_untouched(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0)); user_port = probe.getsockname()[1]
    # An unrelated "user" Ollama with its own home and store, as another program would run it.
    user_home, user_models = tmp_path / "user-home", tmp_path / "user-models"
    user_home.mkdir(); user_models.mkdir()
    user_log = (tmp_path / "user.log").open("wb")
    user = subprocess.Popen([str(RUNTIME / "bin/ollama"), "serve"], stdout=user_log, stderr=subprocess.STDOUT,
                            env={"PATH": "/usr/bin:/bin", "HOME": str(user_home), "OLLAMA_HOST": f"127.0.0.1:{user_port}",
                                 "OLLAMA_MODELS": str(user_models), "OLLAMA_NO_CLOUD": "1"}, start_new_session=True)
    store = Store(tmp_path / "state.sqlite")
    manager = None
    host_ollama_existed = (Path.home() / ".ollama").exists()
    try:
        wait_for(lambda: detect_existing([f"127.0.0.1:{user_port}"]), bool, 30)
        user_before, models_before = tree(user_home), tree(MODELS)
        manager = RuntimeManager(store, tmp_path / "profile", runtime_home=RUNTIME, models_dir=MODELS,
                                 external_candidates=[f"127.0.0.1:{user_port}"])
        assert manager.status()["state"] == "stopped"  # Installed and pin-verified, not started.
        overview = manager.overview()
        assert overview["existing"][0]["reusable"] is False and overview["existing"][0]["version"] == PIN["version"]
        assert overview["hardware"]["logical_cpus"] >= 1 and overview["hardware"]["memory_total_bytes"] > 0

        manager.request_start(probe=True)
        started = time.monotonic()
        healthy = wait_for(manager.status, lambda s: s["state"] in {"healthy", "probing", "ready", "degraded", "failed"}, 60)
        assert healthy["reported_version"] == PIN["version"] and healthy["endpoint"] != f"127.0.0.1:{user_port}"
        ready = wait_for(manager.status, lambda s: s["state"] in {"ready", "degraded", "failed"}, 300)
        assert ready["state"] == "ready", ready
        assert ready["probe"]["passed"] and ready["probe"]["model"] in {"qwen3:1.7b", "qwen3:0.6b"}
        first_ready_seconds = round(time.monotonic() - started, 1)

        # Crash: the server is killed; state is failed, no fallback engine is used.
        pid = ready["pid"]
        os.kill(pid, signal.SIGKILL)
        failed = wait_for(manager.status, lambda s: s["state"] == "failed", 15)
        assert failed["endpoint"] is None and not manager.ready
        assert not group_alive(pid)

        # Manual restart after failure, then an explicit stop reaps the whole group.
        manager.request_start()
        restarted = wait_for(manager.status, lambda s: s["state"] in {"healthy", "failed"}, 60)
        assert restarted["state"] == "healthy" and restarted["pid"] != pid
        new_pid = restarted["pid"]
        assert manager.stop()["state"] == "stopped" and not group_alive(new_pid)
        kinds = [e["kind"] for e in store.events() if e["kind"].startswith("runtime.")]
        assert kinds == ["runtime.started", "runtime.ready", "runtime.failed", "runtime.started", "runtime.stopped"]

        # The unrelated runtime is still running and nothing it owns was changed.
        assert user.poll() is None
        assert tree(user_home) == user_before
        assert tree(MODELS) == models_before
        assert (Path.home() / ".ollama").exists() == host_ollama_existed
        user_log.flush()
        requests = [re.search(r'\|\s*([A-Z]+)\s+"([^"]+)"', line) for line in (tmp_path / "user.log").read_text(errors="replace").splitlines() if "[GIN]" in line]
        requests = [(m.group(1), m.group(2)) for m in requests if m]
        assert requests and set(requests) == {("GET", "/api/version")}, requests
        evidence = {"recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "runtime_version": PIN["version"],
                    "runtime_binary_sha256": PIN["binary_sha256"], "probe": ready["probe"], "start_to_ready_seconds": first_ready_seconds,
                    "hardware": {k: overview["hardware"][k] for k in ["architecture", "logical_cpus", "memory_total_bytes", "selected_compute", "compute_reason"]},
                    "accelerators": overview["hardware"]["accelerators"],
                    "events": kinds, "crash_detected_without_fallback": True, "stop_reaped_process_group": True,
                    "unrelated_runtime": {"still_running": True, "home_unchanged": True, "requests_seen_by_unrelated_runtime": sorted({" ".join(r) for r in requests}),
                                          "reusable": False},
                    "shared_model_store_unchanged": True, "host_ollama_dir_created": False}
        target = ROOT / "docs/development/evidence/b201-real-runtime.json"
        if os.environ.get("FYP_WRITE_EVIDENCE") == "1":
            target.write_text(json.dumps(evidence, indent=2) + "\n")
    finally:
        if manager is not None:
            manager.close()
        store.close()
        os.killpg(user.pid, signal.SIGTERM)
        try:
            user.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(user.pid, signal.SIGKILL); user.wait()
        user_log.close()


def test_real_streamed_conversation_cancel_and_persistence(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    manager = RuntimeManager(store, tmp_path / "profile", runtime_home=RUNTIME, models_dir=MODELS, external_candidates=())
    chats = None
    try:
        manager.request_start(probe=True)
        assert wait_for(manager.status, lambda s: s["state"] in {"ready", "degraded", "failed"}, 300)["state"] == "ready"
        chats = Conversations(store, manager)
        caller = Caller(store.identity["user_id"], "direct_ui")
        def latest(conversation):
            return chats.detail(caller.user_id, conversation)["messages"][-1]
        started = time.monotonic()
        sent = chats.send(caller, SendMessage(idempotency_key="real_" + uuid.uuid4().hex,
                                              content="My favourite colour is teal. Reply with one short friendly sentence."))
        conversation = sent["conversation_id"]
        first = wait_for(lambda: latest(conversation), lambda m: m["status"] in {"complete", "failed"}, 180)
        assert first["status"] == "complete" and first["content"].strip(), first
        first_seconds = round(time.monotonic() - started, 2)
        chats.send(caller, SendMessage(idempotency_key="real_" + uuid.uuid4().hex, conversation_id=conversation,
                                       content="What is my favourite colour? Answer with just the colour."))
        second = wait_for(lambda: latest(conversation), lambda m: m["status"] in {"complete", "failed"}, 180)
        assert second["status"] == "complete"
        remembered = "teal" in second["content"].lower()
        # Cancellation of a long real generation keeps the partial text.
        long = chats.send(caller, SendMessage(idempotency_key="real_" + uuid.uuid4().hex, conversation_id=conversation,
                                              content="Write every integer from 1 to 400 in full without skipping any numbers or using ellipsis, separated by commas."))
        wait_for(lambda: latest(conversation), lambda m: m["status"] == "streaming" and len(m["content"]) > 10, 120)
        began = time.monotonic()
        chats.cancel(caller, long["assistant_message"]["message_id"])
        cancelled = wait_for(lambda: latest(conversation), lambda m: m["status"] in {"cancelled", "complete", "failed"}, 10)
        cancel_seconds = round(time.monotonic() - began, 2)
        assert cancelled["status"] == "cancelled" and cancelled["content"], cancelled
        snapshot = chats.detail(caller.user_id, conversation)
        chats.close(); manager.close(); store.close()
        chats = manager = None
        reopened = Store(tmp_path / "state.sqlite")
        try:
            assert Conversations(reopened, None).detail(caller.user_id, conversation) == snapshot
        finally:
            reopened.close()
        if os.environ.get("FYP_WRITE_EVIDENCE") == "1":
            (ROOT / "docs/development/evidence/b203-real-conversation.json").write_text(json.dumps({
                "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "model": first["model"],
                "first_reply_seconds_including_send": first_seconds, "first_reply_characters": len(first["content"]),
                "second_turn_recalled_earlier_fact": remembered, "second_reply": second["content"][:200],
                "cancel_to_cancelled_seconds": cancel_seconds, "cancelled_partial_characters": len(cancelled["content"]),
                "persisted_after_reopen": True, "messages": len(snapshot["messages"])}, indent=2) + "\n")
    finally:
        if chats is not None:
            chats.close()
        if manager is not None:
            manager.close()
            store.close()


ARCHIVE = ROOT / ".local/m0/downloads/ollama-linux-amd64-v0.40.15.tar.zst"


@pytest.mark.skipif(not ARCHIVE.is_file(), reason="Verified official runtime archive not present")
def test_real_offline_install_from_official_archive_then_ready():
    import shutil, tempfile
    from experiments.legacy_ollama.install import Installer, RELEASE, quick_check, MANIFEST
    work = Path(tempfile.mkdtemp(prefix="real-install-", dir=ROOT / ".local"))  # Not /tmp: ~2.4 GB is extracted.
    store = Store(work / "state.sqlite")
    manager = None
    try:
        profile = work / "profile"
        (profile / "imports").mkdir(parents=True)
        os.link(ARCHIVE, profile / "imports" / RELEASE["archive"])  # Same filesystem: no copy.
        manager = RuntimeManager(store, profile, models_dir=MODELS, external_candidates=())
        assert manager.status()["state"] == "not_installed"
        installer = Installer(profile, settings=lambda: "strict_local", before_publish=manager.stop,
                              on_installed=manager.installation_changed)
        started = time.monotonic()
        installer.start("local_archive")
        final = wait_for(installer.status, lambda s: s["state"] in {"complete", "failed", "cancelled"}, 600)
        assert final["state"] == "complete", final
        install_seconds = round(time.monotonic() - started, 1)
        ready = wait_for(manager.status, lambda s: s["state"] in {"ready", "degraded", "failed", "invalid"}, 300)
        assert ready["state"] == "ready", ready
        assert manager.managed_install and quick_check(profile / "runtime/engine") == ""
        files = json.loads((profile / "runtime/engine" / MANIFEST).read_text())["files"]
        if os.environ.get("FYP_WRITE_EVIDENCE") == "1":
            (ROOT / "docs/development/evidence/f201-real-install.json").write_text(json.dumps({
                "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": "official archive via import folder, strict_local",
                "archive_sha256": RELEASE["sha256"], "install_seconds": install_seconds, "manifest_files": len(files),
                "manifest_links": sum(1 for f in files if "link" in f), "installed_bytes": sum(f.get("size", 0) for f in files),
                "ready_probe": ready["probe"], "network_used": False}, indent=2) + "\n")
    finally:
        if manager is not None:
            manager.close()
        store.close()
        shutil.rmtree(work, ignore_errors=True)


def test_real_gguf_folder_import_then_switch():
    import shutil, tempfile
    from fyp_supervisor.native_runtime import NativeRuntime
    from fyp_supervisor.models import Models
    manifest = json.loads((MODELS / "manifests/registry.ollama.ai/library/qwen3/0.6b").read_text())
    weights = next(l for l in manifest["layers"] if l["mediaType"].endswith(".model"))
    gguf = MODELS / "blobs" / weights["digest"].replace(":", "-")
    work = Path(tempfile.mkdtemp(prefix="real-import-", dir=ROOT / ".local"))
    store = Store(work / "state.sqlite")
    manager = models = None
    try:
        profile = work / "profile"
        (profile / "imports").mkdir(parents=True)
        os.link(gguf, profile / "imports" / "Qwen3-0.6B-Q4_K_M.gguf")  # A bare GGUF file, as a user would download it.
        os.utime(profile / "imports" / "Qwen3-0.6B-Q4_K_M.gguf", (time.time() - 60, time.time() - 60))
        manager = NativeRuntime(store, profile)
        models = Models(store, manager)
        manager.request_start(probe=True)
        assert wait_for(manager.status, lambda s: s["state"] in {"degraded", "failed", "ready"}, 60)["state"] == "degraded"  # No model yet.
        models.scan_imports()
        task = wait_for(lambda: models.overview()["task"], lambda t: t["state"] in {"complete", "failed"}, 300)
        assert task["state"] == "complete", task
        imported = {m["name"]: m for m in models.installed()}
        name = "qwen3-0.6b-q4_k_m:"+weights["digest"].split(":")[1][:12]
        assert name in imported, (task, imported, sorted(str(p.relative_to(profile)) for p in (profile / "models").rglob("*") if "manifests" in str(p)))
        assert imported[name]["provenance"] == "owner_supplied"
        manager.request_switch(name)
        final = wait_for(manager.status, lambda s: s["probe"] is not None or s["state"] == "failed", 300)
        if os.environ.get("FYP_WRITE_EVIDENCE") == "1":
            (ROOT / "docs/development/evidence/b202-real-import.json").write_text(json.dumps({
                "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "file": "bare GGUF (qwen3 0.6B Q4_K_M weights)",
                "registered_as": name, "provenance": "owner_supplied", "task_detail": task["detail"],
                "answer_check": final["probe"], "runtime_state": final["state"], "user_file_preserved": (profile / "imports/Qwen3-0.6B-Q4_K_M.gguf").exists()},
                indent=2) + "\n")
        assert final["state"] in {"ready", "degraded"}  # Truthful either way: imported models are unqualified until checked.
    finally:
        if models is not None:
            models.close()
        if manager is not None:
            manager.close()
        store.close()
        shutil.rmtree(work, ignore_errors=True)
