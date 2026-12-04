"""Real offline OpenJarvis worker for the B004 process-boundary experiment."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

from adapter_boundary import local_engine


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--mode", choices=["task", "cancel"], default="task")
    args = parser.parse_args()
    seq = 0

    def emit(kind, data):
        nonlocal seq
        seq += 1
        print(json.dumps({"version": 1, "job_id": args.job_id, "seq": seq,
                          "kind": kind, "data": data}), flush=True)

    emit("started", {"adapter": "openjarvis-bounded-process-v1", "mode": args.mode})
    runtime = None
    engine = None
    try:
        from openjarvis.agents.orchestrator import OrchestratorAgent
        from openjarvis.core.types import Message, Role
        from openjarvis.engine._base import messages_to_dicts
        from openjarvis.tools.file_read import FileReadTool

        with socket.socket() as probe:
            probe.settimeout(0.5)
            external_errno = probe.connect_ex(("1.1.1.1", 443))
        # A subprocess must inherit the same blocked network, and host context
        # absent from the explicit snapshot must not be present in its mount view.
        child = subprocess.run([sys.executable, "-c", "import socket; s=socket.socket(); print(s.connect_ex(('1.1.1.1',443)))"],
                               capture_output=True, text=True, timeout=3, check=True)
        host_note_visible = (Path(__file__).resolve().parents[2] / ".session").exists()
        snapshot_read_only = False
        try:
            (args.snapshot / "forbidden-write.txt").write_text("must be rejected")
        except OSError:
            snapshot_read_only = True
        emit("isolation_checked", {"external_connect_errno": external_errno,
                                  "child_external_connect_errno": int(child.stdout),
                                  "host_session_visible": host_note_visible,
                                  "snapshot_read_only": snapshot_read_only,
                                  "synthetic_provider_key_present": os.environ.get("DEEPSEEK_API_KEY") == "synthetic-not-a-credential"})
        if external_errno == 0 or int(child.stdout) == 0 or host_note_visible or not snapshot_read_only:
            raise RuntimeError("Isolation check failed")
        host = "http://127.0.0.1:11539"
        env = dict(os.environ, OLLAMA_HOST=host, OLLAMA_MODELS=args.models,
                   OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1",
                   OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_CONTEXT_LENGTH="2048")
        log = (args.state / "runtime.log").open("w")
        runtime = subprocess.Popen([args.runtime, "serve"], env=env, stdout=log, stderr=log)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(100):
            if runtime.poll() is not None:
                raise RuntimeError("Runtime exited")
            try:
                with opener.open(host + "/api/version", timeout=1) as response:
                    version = json.load(response)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise TimeoutError("Runtime unavailable")
        emit("runtime_ready", version)
        engine = local_engine(host)
        original = engine.generate
        model = "qwen3:1.7b"
        calls = []

        def generate(messages, **kwargs):
            payload = messages_to_dicts(messages)
            emit("model_started", {"model": model, "message_count": len(payload),
                                   "context_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()})
            # In cancel mode the parent waits for actual HTTP request admission,
            # not just this pre-call event.
            result = original(messages, **dict(kwargs, num_ctx=2048, num_gpu=0))
            calls.append({"messages": payload, "tool_calls": result.get("tool_calls", [])})
            emit("model_finished", {"model": model, "tool_calls": len(result.get("tool_calls", []))})
            return result

        engine.generate = generate
        if args.mode == "cancel":
            # Observe a real token before cancellation, using the same hardened
            # synchronous HTTP transport. This does not qualify OJ async streaming.
            with engine._client.stream("POST", "/api/chat", json={
                "model": model, "messages": [{"role": "user", "content": "Write a long, detailed essay about sorting algorithms."}],
                "stream": True, "think": False,
                "options": {"num_ctx": 2048, "num_gpu": 0, "num_predict": 4096},
            }) as response:
                for line in response.iter_lines():
                    item = json.loads(line)
                    if item.get("message", {}).get("content"):
                        emit("model_chunk", {"bytes": len(item["message"]["content"].encode())})
            raise RuntimeError("Cancellation was not requested")

        sample = args.snapshot / "sample.txt"

        class ObservedRead(FileReadTool):
            def execute(self, **params):
                emit("tool_started", {"name": "file_read", "path": params.get("path")})
                result = super().execute(**params)
                emit("tool_finished", {"name": "file_read", "success": result.success})
                return result

        tool = ObservedRead(allowed_dirs=[str(args.snapshot)])
        denied = tool.execute(path=str(args.state / "private.txt"))
        if denied.success:
            raise RuntimeError("Out-of-snapshot tool access succeeded")

        def allowed(name, params):
            return name == "file_read" and set(params) <= {"path", "max_lines"} and Path(params.get("path", "")).resolve() == sample.resolve()

        agent = OrchestratorAgent(engine, model, tools=[tool], max_turns=4, temperature=0,
                                  max_tokens=128, parallel_tools=False,
                                  system_prompt="Use file_read to read the file requested by the user. Never guess the marker. After the tool result, return only its marker value.",
                                  before_tool_call=allowed)
        result = agent.run(f"Read {sample} using file_read, then return its marker value.")
        emit("completed", {"content": result.content, "turns": result.turns,
                           "tools": [{"name": t.tool_name, "success": t.success, "content": t.content} for t in result.tool_results],
                           "outside_snapshot_denied": not denied.success,
                           "shell_call_denied": not allowed("shell_exec", {"command": "true"}),
                           "trace_calls": calls})
    except Exception as exc:
        emit("failed", {"type": type(exc).__name__, "message": str(exc)[:500]})
        return 1
    finally:
        if engine is not None:
            engine.close()
        if runtime is not None and runtime.poll() is None:
            runtime.terminate()
            try:
                runtime.wait(timeout=2)
            except subprocess.TimeoutExpired:
                runtime.kill()
                runtime.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
