"""Run the real OpenJarvis/Ollama smoke test inside an offline network namespace."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import time
import urllib.request


ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/m0"
HOST = "http://127.0.0.1:11539"
MODEL = os.environ.get("FYP_LOCAL_MODEL", "qwen3:0.6b")


def read_api(path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(HOST + path, timeout=3) as response:
        return json.load(response)


def wait_ready(process):
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("Ollama exited before readiness")
        try:
            return read_api("/api/version")
        except OSError:
            time.sleep(0.2)
    raise TimeoutError("Ollama readiness deadline exceeded")


def main():
    assert MODEL in {"qwen3:0.6b", "qwen3:1.7b"}, "Unreviewed model profile"
    from openjarvis.agents.orchestrator import OrchestratorAgent
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.tools.file_read import FileReadTool
    from openjarvis.core.types import Message, Role

    report = {
        "started_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "model": MODEL,
        "openjarvis_revision": "d77e0f92776a01f51655eb95ca87751def34efee",
        "scope": "Synthetic fixture only; loopback-only experimental worker",
        "model_calls": [],
        "http_calls": [],
        "test_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "configuration": {"num_ctx": 2048, "num_gpu": 0, "temperature": 0, "max_agent_turns": 4},
    }
    log_path = ROOT / "docs/development/evidence/local-ollama-offline.log"
    output = ROOT / "docs/development/evidence/local-model-poc.json"
    process = None
    try:
        # An external connection must fail in the bwrap --unshare-net namespace.
        with socket.socket() as probe:
            probe.settimeout(1)
            code = probe.connect_ex(("1.1.1.1", 443))
        report["external_connect_errno"] = code
        assert code != 0, "Offline namespace is not effective"
        with log_path.open("w") as log:
            process = subprocess.Popen([str(STATE / "runtime/bin/ollama"), "serve"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            report["runtime"] = wait_ready(process)

            class MeasuredEngine(OllamaEngine):
                def generate(self, messages, **kwargs):
                    kwargs.setdefault("num_ctx", 2048)
                    kwargs.setdefault("num_gpu", 0)
                    started = time.monotonic()
                    result = super().generate(messages, **kwargs)
                    report["model_calls"].append({"seconds": round(time.monotonic() - started, 3), "response": result})
                    return result

            engine = MeasuredEngine(host=HOST, timeout=180)
            def record_response(response):
                payload = json.loads(response.request.content)
                report["http_calls"].append({
                    "path": response.request.url.path,
                    "status": response.status_code,
                    "tools_present": bool(payload.get("tools")),
                })
            engine._client.event_hooks["response"].append(record_response)
            plain = engine.generate([Message(role=Role.USER, content="Reply with exactly LOCAL_MODEL_OK and nothing else.")], model=MODEL, temperature=0, max_tokens=32)
            report["plain_generation"] = plain["content"]
            fixture = STATE / "fixture"
            fixture.mkdir(exist_ok=True)
            marker = "FYP_READ_" + secrets.token_hex(8)
            sample = fixture / "sample.txt"
            sample.write_text("marker=" + marker + "\n")
            tool = FileReadTool(allowed_dirs=[str(fixture)])
            denied = tool.execute(path="/etc/os-release")
            report["outside_directory_denied"] = not denied.success

            def allow_tool(name, arguments):
                return name == "file_read" and Path(arguments.get("path", "")).resolve() == sample.resolve()

            agent = OrchestratorAgent(
                engine, MODEL, tools=[tool], max_turns=4, temperature=0,
                max_tokens=128, parallel_tools=False,
                system_prompt="Use file_read to read the file requested by the user. Never guess the marker. After the tool result, return only its marker value.",
                before_tool_call=allow_tool,
            )
            started = time.monotonic()
            result = agent.run(f"Read {sample} using file_read, then return its marker value.")
            report["native_function_calling"] = {
                "content": result.content,
                "tools": [{"name": r.tool_name, "success": r.success, "content": r.content} for r in result.tool_results],
            }
            report["selected_agent_mode"] = "function_calling"
            if not any(r.success and marker in r.content for r in result.tool_results):
                # Test an actual supported upstream harness alternative. Do not
                # fabricate a tool result or accept an invented marker.
                agent = OrchestratorAgent(
                    engine, MODEL, tools=[tool], max_turns=4, temperature=0,
                    max_tokens=128, parallel_tools=False, mode="structured",
                    system_prompt=(
                        "Follow this two-step file-reading protocol. If the latest user message starts "
                        "with Observation:, output one line FINAL_ANSWER: followed by the exact value "
                        "after marker= in that observation. Otherwise output exactly these two lines "
                        "and nothing else:\nTOOL: file_read\nINPUT: "
                        + json.dumps({"path": str(sample)})
                        + "\nDo not combine a tool request with a final answer. Never invent an observation."
                    ),
                    before_tool_call=allow_tool,
                )
                result = agent.run(f"Read {sample} using file_read, then return its marker value.")
                report["selected_agent_mode"] = "structured"
            report["agent_seconds"] = round(time.monotonic() - started, 3)
            report["agent"] = {
                "content": result.content, "turns": result.turns,
                "tools": [{"name": r.tool_name, "success": r.success, "content": r.content} for r in result.tool_results],
                "metadata": result.metadata,
            }
            report["loaded_models"] = read_api("/api/ps")
            report["installed_models"] = read_api("/api/tags")
            report["passed"] = (
                plain["content"].strip() == "LOCAL_MODEL_OK"
                and marker in result.content
                and any(r.success and marker in r.content for r in result.tool_results)
                and report["outside_directory_denied"]
            )
            engine._client.close()
            assert report["passed"], "Model or tool smoke-test assertion failed; inspect evidence"
    except Exception as exc:
        report["passed"] = False
        report["error"] = {"type": type(exc).__name__, "message": str(exc)[:1500]}
        raise
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        output.write_text(json.dumps(report, indent=2, default=str) + "\n")
        archived = output.with_name("local-model-poc-" + MODEL.replace(":", "-") + ".json")
        archived.write_bytes(output.read_bytes())
        print(json.dumps({"passed": report.get("passed"), "evidence": str(output), "error": report.get("error")}), flush=True)


if __name__ == "__main__":
    main()
