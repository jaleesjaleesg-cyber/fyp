"""Bounded private Colab inference worker. Invoked by cloud_models.py over CLI.

No notebooks, personal files, or Drive connection are needed. The OpenAI-style
gateway listens only on remote loopback; clients connect through authenticated
Colab SSH and a project-private bearer credential.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

from model_store import acquire_ollama, atomic_json, sha256


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, config, token, backend_port=11434):
        super().__init__(address, Handler)
        self.config, self.token, self.backend_port = config, token, backend_port
        self.slot = threading.BoundedSemaphore(1)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass  # Never log prompts, authorization headers, or generated content.

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        expected = "Bearer " + self.server.token
        if not secrets.compare_digest(self.headers.get("Authorization", ""), expected):
            self.close_connection = True
            self.reply(401, {"error": {"code": "unauthorized", "message": "Valid bearer credential required"}})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        config = self.server.config
        if self.path == "/health":
            self.reply(200, {"status": "ready", "profile": config["profile_id"],
                             "model": config["profile"]["model"],
                             "location": "remote_colab", "context_tokens": config["context"],
                             "expires_at_unix": config["expires_at_unix"]})
        elif self.path == "/v1/models":
            self.reply(200, {"object": "list", "data": [{"id": config["profile"]["model"],
                        "object": "model", "owned_by": "fyp-colab-experiment"}]})
        else:
            self.reply(404, {"error": {"code": "unknown_route"}})

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/v1/chat/completions":
            self.close_connection = True
            self.reply(404, {"error": {"code": "unknown_route"}})
            return
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Chunked request bodies are unsupported")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024 * 1024:
                raise ValueError("Request body must be 1 byte to 1 MiB")
            self.connection.settimeout(30)
            data = json.loads(self.rfile.read(length))
            self.validate(data)
        except (ValueError, TypeError, KeyError, socket.timeout) as exc:
            self.close_connection = True
            self.reply(400, {"error": {"code": "invalid_request", "message": str(exc)}})
            return
        if not self.server.slot.acquire(blocking=False):
            self.reply(429, {"error": {"code": "busy", "message": "One active request; retry explicitly"}})
            return
        connection = http.client.HTTPConnection("127.0.0.1", self.server.backend_port, timeout=300)
        started = False
        try:
            data.setdefault("max_tokens", 1024)
            connection.request("POST", "/v1/chat/completions", json.dumps(data), {"Content-Type": "application/json"})
            response = connection.getresponse()
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
            self.send_header("Connection", "close")
            self.end_headers()
            started = True
            self.close_connection = True
            while block := response.read1(16384):
                self.wfile.write(block)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # Closing upstream propagates client cancellation to the engine.
        except (OSError, http.client.HTTPException):
            if not started:
                self.reply(502, {"error": {"code": "engine_unavailable", "message": "No fallback was attempted"}})
        finally:
            connection.close()
            self.server.slot.release()

    def validate(self, data):
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
        allowed = {"model", "messages", "stream", "temperature", "top_p", "seed", "stop",
                   "max_tokens", "tools", "tool_choice", "response_format", "stream_options"}
        if set(data) - allowed:
            raise ValueError("Unsupported fields; context and engine settings are server-controlled")
        if data.get("model") != self.server.config["profile"]["model"]:
            raise ValueError("Model is not the selected validated profile")
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages or len(messages) > 128:
            raise ValueError("Expected 1 to 128 messages")
        # This initial text/tool endpoint deliberately rejects URLs/images.
        for message in messages:
            if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant", "tool"}:
                raise ValueError("Invalid message")
            content = message.get("content")
            if content is not None and not isinstance(content, str):
                raise ValueError("Only text/tool messages are enabled")
        if type(data.get("stream", False)) is not bool:
            raise ValueError("stream must be boolean")
        limit = data.get("max_tokens", 1024)
        if type(limit) is not int or not 1 <= limit <= 4096:
            raise ValueError("max_tokens must be between 1 and 4096")
        # Until a model-specific tokenizer budgeter is integrated, admit a
        # conservative UTF-8 byte budget rather than silently truncate prompts.
        budget = self.server.config["context"] - limit - 2048 - 32 * len(messages)
        if len(json.dumps(data, ensure_ascii=False).encode()) > budget:
            raise ValueError("Input exceeds conservative context admission budget")
        if "tools" in data and not self.server.config["profile"]["tools_advertised"]:
            raise ValueError("Profile has no declared native-tool capability")


def api(port, path, data=None, timeout=10):
    request = urllib.request.Request("http://127.0.0.1:" + str(port) + path,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def hardware():
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError("No usable CUDA device")
    info = torch.cuda.get_device_properties(0)
    mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return {"gpu": info.name, "vram_bytes": info.total_memory,
            "ram_available_bytes": int(mem["MemAvailable"].split()[0]) * 1024,
            "disk_free_bytes": shutil.disk_usage("/content").free}


def run(config):
    root = Path(config["remote_root"])
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    config["expires_at_unix"] = time.time() + config["ttl"]
    resources = hardware()
    profile = config["profile"]
    minimum = profile["minimum_vram_gib"] * 1024**3
    if config["placement"] == "gpu" and resources["vram_bytes"] < minimum:
        raise RuntimeError("Profile exceeds conservative GPU admission budget")
    if config["placement"] == "hybrid" and resources["vram_bytes"] + resources["ram_available_bytes"] < profile["download_bytes"] * 1.2 + 12 * 1024**3:
        raise RuntimeError("Insufficient combined memory estimate; this is not unified GPU memory")
    if config["context"] > profile["context_tokens"] or config["context"] < 1024:
        raise ValueError("Context exceeds reviewed starting profile; review a new profile first")
    atomic_json(root / "hardware.json", resources)
    print("Measured hardware:", json.dumps(resources), flush=True)
    runtime = config["runtime"]
    archive = root / "ollama.tar.zst"
    if not archive.exists() or sha256(archive) != runtime["sha256"]:
        subprocess.run(["curl", "-4", "-fLsS", "--retry", "3", "--max-time", "600",
                        "-o", str(archive), runtime["url"]], check=True)
    if sha256(archive) != runtime["sha256"]:
        raise RuntimeError("Runtime integrity failure")
    if shutil.which("zstd"):
        subprocess.run(["tar", "--zstd", "-xf", str(archive), "-C", str(root)], check=True)
    else:
        # Colab does not always include the zstd executable. Install the small
        # decompressor in this disposable worker's private directory only.
        deps = root / "deps"
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(deps),
                        "zstandard==0.25.0"], check=True)
        sys.path.insert(0, str(deps))
        import zstandard
        with archive.open("rb") as source, zstandard.ZstdDecompressor().stream_reader(source) as decoded:
            with tarfile.open(fileobj=decoded, mode="r|") as tar:
                tar.extractall(root, filter="data")
    integrity = acquire_ollama(profile, root / "models", on_progress=lambda s: print(s, flush=True))
    atomic_json(root / "model-integrity.json", integrity)
    token = secrets.token_urlsafe(32)
    credential = root / "api-key"
    credential.write_text(token)
    credential.chmod(0o600)
    env = os.environ.copy()
    env.update({"OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_MODELS": str(root / "models"),
                "OLLAMA_NO_CLOUD": "1", "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_CONTEXT_LENGTH": str(config["context"]), "OLLAMA_KEEP_ALIVE": "10m",
                "OLLAMA_FLASH_ATTENTION": "1"})
    process = None
    gateway = None
    def expired(*_):
        raise TimeoutError("Experiment lease expired")
    signal.signal(signal.SIGALRM, expired)
    signal.signal(signal.SIGTERM, expired)
    signal.alarm(config["ttl"])
    try:
        with (root / "ollama.log").open("w") as log:
            process = subprocess.Popen([str(root / "bin/ollama"), "serve"], env=env,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("Runtime exited; inspect private ollama.log")
                try:
                    version = api(11434, "/api/version")
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise TimeoutError("Runtime readiness timed out")
            print("Loading validated model...", flush=True)
            loaded = api(11434, "/api/chat", {"model": profile["model"],
                "messages": [{"role": "user", "content": "Reply with OK."}], "stream": False,
                "think": False, "options": {"num_ctx": config["context"], "num_predict": 8}}, timeout=300)
            residency = api(11434, "/api/ps")
            if config["placement"] == "gpu":
                active = next(m for m in residency["models"] if m["name"] == profile["model"])
                if active.get("size_vram", 0) < active.get("size", 1) * 0.95:
                    raise RuntimeError("GPU profile unexpectedly offloaded to CPU; select hybrid explicitly")
            atomic_json(root / "ready.json", {"runtime": version, "profile": config["profile_id"],
                "model": profile["model"], "manifest_sha256": profile["manifest_sha256"],
                "context_tokens": config["context"], "placement": config["placement"],
                "resources": resources, "residency": residency,
                "warmup_output": loaded.get("message", {}).get("content"),
                "expires_at_unix": config["expires_at_unix"]})
            gateway = Gateway(("127.0.0.1", 18080), config, token)
            print("FYP_GATEWAY_READY", flush=True)
            gateway.timeout = 1
            while time.time() < config["expires_at_unix"]:
                if process.poll() is not None:
                    raise RuntimeError("Engine exited after readiness")
                gateway.handle_request()
    finally:
        signal.alarm(0)
        if gateway:
            gateway.server_close()
        if process and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        credential.unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("config", type=Path)
    run(json.loads(p.parse_args().config.read_text()))
