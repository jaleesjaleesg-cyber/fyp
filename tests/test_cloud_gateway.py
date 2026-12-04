from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cloud_runtime import Gateway


class Engine(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(data)
        self.send_response(200)
        if data.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n')
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"role":"assistant","content":"hello"}}]}')


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.backend = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
        self.backend.calls = []
        self.gateway = Gateway(("127.0.0.1", 0), {"profile_id": "fixture", "profile": {"model": "approved:q8", "tools_advertised": True},
            "context": 4096, "expires_at_unix": time.time() + 60}, "test-only-token", self.backend.server_port)
        self.threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in [self.backend, self.gateway]]
        for t in self.threads:
            t.start()

    def tearDown(self):
        self.gateway.shutdown()
        self.backend.shutdown()
        self.gateway.server_close()
        self.backend.server_close()

    def call(self, path="/v1/chat/completions", body=None, token="test-only-token"):
        req = urllib.request.Request("http://127.0.0.1:" + str(self.gateway.server_port) + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=3)

    def payload(self, **extra):
        return {"model": "approved:q8", "messages": [{"role": "user", "content": "fixture"}], **extra}

    def test_credentials_fail_closed_before_backend(self):
        for path in ["/health", "/v1/models"]:
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.call(path, token="wrong")
            self.assertEqual(context.exception.code, 401)
        self.assertEqual(self.backend.calls, [])

    def test_denied_model_context_and_output_never_reach_engine(self):
        for payload in [self.payload(model="other"), self.payload(options={"num_ctx": 9999}), self.payload(max_tokens=999999),
                        self.payload(messages=[{"role": "user", "content": [{"image_url": "https://private"}]}]),
                        self.payload(messages=[{"role": "user", "content": "x" * 5000}])]:
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.call(body=payload)
            self.assertEqual(context.exception.code, 400)
        self.assertEqual(self.backend.calls, [])

    def test_remote_loopback_descriptor_still_denied_in_local_only_mode(self):
        from cloud_models import request
        with self.assertRaises(PermissionError):
            request({"base_url": "http://127.0.0.1:1/v1", "location": "remote_colab"}, "/health", local_only=True)

    def test_list_and_stream_are_compatible_and_remote_identity_visible(self):
        with self.call("/health") as response:
            self.assertEqual(json.load(response)["location"], "remote_colab")
        with self.call("/v1/models") as response:
            self.assertEqual(json.load(response)["data"][0]["id"], "approved:q8")
        with self.call(body=self.payload(stream=True)) as response:
            self.assertIn(b"data: [DONE]", response.read())
        self.assertEqual(self.backend.calls[0]["model"], "approved:q8")

    def test_busy_is_bounded_without_implicit_retry(self):
        self.gateway.slot.acquire()
        try:
            with self.assertRaises(urllib.error.HTTPError) as context:
                self.call(body=self.payload())
            self.assertEqual(context.exception.code, 429)
        finally:
            self.gateway.slot.release()
        self.assertEqual(self.backend.calls, [])

    def test_unavailable_engine_returns_explicit_failure_no_fallback(self):
        self.backend.shutdown()
        self.backend.server_close()
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.call(body=self.payload())
        self.assertEqual(context.exception.code, 502)


if __name__ == "__main__":
    unittest.main()
