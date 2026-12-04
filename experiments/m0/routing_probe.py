"""Controlled upstream routing/proxy/tool-retry probes; no real provider calls.

Run with the private OpenJarvis Python. Provider health is a controlled double,
while upstream discovery, Ollama HTTP and LLMTool delegation execute unchanged.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import patch

from adapter_boundary import local_engine


class Sink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append({"method": "GET", "path": self.path})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"models": []}')

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self.server.calls.append({"method": "POST", "path": self.path, "tools": bool(payload.get("tools"))})
        self.send_response(400 if self.server.reject_tools and payload.get("tools") else 200)
        self.end_headers()
        self.wfile.write(b'{"message":{"content":"CONTROLLED_SINK"},"model":"fixture"}')


@contextmanager
def server(reject_tools=False):
    instance = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    instance.calls = []
    instance.reject_tools = reject_tools
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance, f"http://127.0.0.1:{instance.server_port}"
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=2)


def probe():
    import httpx
    from openjarvis.core.config import JarvisConfig
    from openjarvis.core.registry import EngineRegistry
    from openjarvis.core.types import Message, Role
    from openjarvis.engine import _discovery
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.tools.llm_tool import LLMTool

    report = {"scope": "Controlled loopback HTTP sinks, synthetic credentials; no hosted provider contacted"}
    with server() as (sink, host):
        calls = []

        class UnavailableLocal:
            is_cloud = False
            def health(self):
                calls.append("local.health")
                return False

        class AvailableCloud:
            is_cloud = True
            def health(self):
                calls.append("cloud.health")
                return os.environ.get("DEEPSEEK_API_KEY") == "synthetic-not-a-credential"
            def can_serve(self, model):
                return True
            def generate(self, messages, **kwargs):
                with httpx.Client(trust_env=False) as client:
                    return {"content": client.post(host + "/delegated", json={"fixture": True}).json()["message"]["content"]}

        engines = {"ollama": UnavailableLocal, "cloud": AvailableCloud}
        config = JarvisConfig()
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "synthetic-not-a-credential"}), \
                patch.object(EngineRegistry, "keys", return_value=tuple(engines)), \
                patch.object(EngineRegistry, "contains", side_effect=lambda key: key in engines), \
                patch.object(EngineRegistry, "get", side_effect=engines.__getitem__), \
                patch.object(_discovery, "_make_engine", side_effect=lambda key, cfg: engines[key]()), \
                patch.object(_discovery, "_maybe_register_mining_sidecar_engine"):
            chosen = _discovery.get_engine(config, model="fixture")
            delegated = LLMTool(chosen[1], model="fixture").execute(prompt="Synthetic task")
            baseline = {"selected": chosen[0], "probe_calls": list(calls), "http_requests": list(sink.calls),
                        "delegated_success": delegated.success}
            calls.clear()
            sink.calls.clear()
            explicit = _discovery.get_engine(config, engine_key="ollama", model="fixture")
            report["upstream_default_fallback"] = baseline
            report["upstream_explicit_engine"] = {"selected": explicit, "probe_calls": list(calls), "sink_requests": len(sink.calls)}

    tools = [{"type": "function", "function": {"name": "file_read", "parameters": {"type": "object"}}}]
    messages = [Message(role=Role.USER, content="Synthetic request")]
    with server(reject_tools=True) as (sink, host):
        raw = OllamaEngine(host=host, timeout=2)
        raw.generate(messages, model="fixture", tools=tools)
        raw.close()
        report["upstream_tool_400_retry"] = list(sink.calls)
        sink.calls.clear()
        strict = local_engine(host, timeout=2)
        error = None
        try:
            strict.generate(messages, model="fixture", tools=tools)
        except RuntimeError as exc:
            error = type(exc).__name__
        finally:
            strict.close()
        report["boundary_tool_400"] = {"error": error, "requests": list(sink.calls)}

    with server() as (proxy, proxy_host):
        # Numeric loopback is deliberately in the proxy environment too: a
        # tunnel address alone is not evidence of local execution/privacy.
        proxy_env = {"HTTP_PROXY": proxy_host, "HTTPS_PROXY": proxy_host,
                     "ALL_PROXY": proxy_host, "NO_PROXY": "", "no_proxy": ""}
        with patch.dict(os.environ, proxy_env):
            raw = OllamaEngine(host="http://127.0.0.1:9", timeout=1)
            health = raw.health()
            raw.close()
            report["upstream_environment_proxy"] = {"health": health, "proxy_requests": list(proxy.calls)}
            proxy.calls.clear()
            strict = local_engine("http://127.0.0.1:9", timeout=1)
            health = strict.health()
            strict.close()
            report["boundary_environment_proxy"] = {"health": health, "proxy_requests": list(proxy.calls)}
    with server() as (sink, host):
        refused = False
        try:
            local_engine(host, location="remote_colab")
        except PermissionError:
            refused = True
        failed = local_engine("http://127.0.0.1:9", timeout=1)
        local_health = failed.health()
        failed.close()
        report["boundary_local_failure"] = {"local_health": local_health, "remote_colab_refused": refused,
                                             "sink_requests": len(sink.calls)}

    report["passed"] = (
        baseline["selected"] == "cloud" and baseline["delegated_success"] and len(baseline["http_requests"]) == 1
        and report["upstream_explicit_engine"]["probe_calls"] == ["local.health"]
        and report["upstream_tool_400_retry"] == [{"method": "POST", "path": "/api/chat", "tools": True}, {"method": "POST", "path": "/api/chat", "tools": False}]
        and report["boundary_tool_400"]["error"] == "RuntimeError" and len(report["boundary_tool_400"]["requests"]) == 1
        and len(report["upstream_environment_proxy"]["proxy_requests"]) == 1
        and not report["boundary_environment_proxy"]["proxy_requests"]
        and not local_health and refused and not sink.calls)
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
