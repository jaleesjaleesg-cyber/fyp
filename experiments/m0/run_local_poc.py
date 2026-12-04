"""Prepare a private model cache, then run an offline OpenJarvis smoke test.

Requires the verified runtime already extracted under .local/m0/runtime and
the isolated Python environment under .local/m0/venv. No global service or
global Ollama directory is created. Initial model acquisition uses internet.
"""

import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import urllib.request
import json


ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/m0"
HOST = "http://127.0.0.1:11539"
MODEL = os.environ.get("FYP_LOCAL_MODEL", "qwen3:0.6b")


def sandbox(offline):
    command = [
        "bwrap", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev",
        "--tmpfs", str(Path.home()), "--bind", str(ROOT), str(ROOT),
        "--ro-bind", "/home/goraya/.local/share/uv/python", "/home/goraya/.local/share/uv/python",
        "--dir", str(Path.home() / ".ollama"),
        "--bind", str(STATE / "ollama-state"), str(Path.home() / ".ollama"),
        "--setenv", "OLLAMA_HOST", HOST,
        "--setenv", "OLLAMA_MODELS", str(STATE / "models"),
        "--setenv", "OLLAMA_NO_CLOUD", "1",
        "--setenv", "OLLAMA_NUM_PARALLEL", "1",
        "--setenv", "OLLAMA_MAX_LOADED_MODELS", "1",
        "--setenv", "OLLAMA_CONTEXT_LENGTH", "2048",
        "--setenv", "FYP_LOCAL_MODEL", MODEL,
        "--setenv", "OLLAMA_LLM_LIBRARY", "cpu",
        "--setenv", "CUDA_VISIBLE_DEVICES", "-1",
        "--setenv", "OPENJARVIS_HOME", str(STATE / "openjarvis-config"),
        "--setenv", "DO_NOT_TRACK", "1",
        "--setenv", "HF_HUB_DISABLE_TELEMETRY", "1",
        "--die-with-parent",
    ]
    if offline:
        command.append("--unshare-net")
    return command


def main():
    assert MODEL in {"qwen3:0.6b", "qwen3:1.7b"}, "Unreviewed model profile"
    for name in ["models", "ollama-state", "openjarvis-config"]:
        (STATE / name).mkdir(exist_ok=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 11539))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with (ROOT / "docs/development/evidence/local-ollama-acquisition.log").open("w") as log:
        process = subprocess.Popen(sandbox(False) + ["--", str(STATE / "runtime/bin/ollama"), "serve"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Private Ollama acquisition server exited")
                try:
                    with opener.open(HOST + "/api/version", timeout=2) as response:
                        print("Private runtime ready:", response.read().decode(), flush=True)
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise TimeoutError("Runtime startup timed out")
            with opener.open(HOST + "/api/tags", timeout=3) as response:
                installed = json.load(response)
            present = any(m.get("name") == MODEL for m in installed.get("models", []))
            request = urllib.request.Request(
                HOST + "/api/pull", data=json.dumps({"name": MODEL, "stream": False}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            if present:
                print("Verified imported model is available in the private cache.", flush=True)
            else:
                print("Preparing " + MODEL + " in the project-private cache...", flush=True)
                with opener.open(request, timeout=900) as response:
                    result = json.load(response)
                    assert result.get("status") == "success", result
            print("Model prepared. Restarting inside the offline network namespace.", flush=True)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
    subprocess.run(sandbox(True) + ["--", str(STATE / "venv/bin/python"), str(ROOT / "experiments/m0/local_model_poc.py")], check=True, timeout=600)


if __name__ == "__main__":
    main()
