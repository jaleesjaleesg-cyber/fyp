"""Shared test double for `ollama serve` and polling helpers."""
import time
from pathlib import Path

# A stand-in `ollama serve`: records its environment and requests, spawns one
# child "runner" in its process group, and answers version/tags/generate/chat.
# Modes (file `mode` next to bin/): ok, slow (long chat stream), wrong, empty,
# old (version), exit (dies at start), chatfail.
STUB = r'''#!/usr/bin/python3
import json, os, subprocess, sys, time, http.server
from pathlib import Path
here = Path(sys.argv[0]).resolve().parents[1]
mode = (here / "mode").read_text().strip() if (here / "mode").exists() else "ok"
(here / "env.json").write_text(json.dumps(dict(os.environ)))
runner = subprocess.Popen(["/usr/bin/sleep", "300"])
(here / "runner.pid").write_text(str(runner.pid))
if mode == "exit":
    sys.exit(3)
host, port = os.environ["OLLAMA_HOST"].rsplit(":", 1)
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, data):
        body = json.dumps(data).encode(); self.send_response(200)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path == "/api/version": self.reply({"version": "0.1.0" if mode == "old" else "0.40.15"})
        elif self.path == "/api/tags":
            store = Path(os.environ["OLLAMA_MODELS"]) / "manifests"
            names = sorted((r + ":" + t) if n == "library" else f"{n}/{r}:{t}" for h, n, r, t in
                           (p.relative_to(store).parts for p in store.glob("*/*/*/*") if p.is_file() and not p.name.startswith("."))) if store.is_dir() else []
            self.reply({"models": [] if mode == "empty" else [{"name": n} for n in (names or ["qwen3:0.6b"])]})
        else: self.send_error(404)
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/api/blobs/"):
            blobs = Path(os.environ["OLLAMA_MODELS"]) / "blobs"; blobs.mkdir(parents=True, exist_ok=True)
            (blobs / self.path.rsplit("/", 1)[1].replace(":", "-")).write_bytes(body)
            self.send_response(201); self.send_header("Content-Length", "0"); self.end_headers(); return
        request = json.loads(body)
        with open(here / "requests.jsonl", "a") as log: log.write(json.dumps({"path": self.path, **request}) + "\n")
        if self.path == "/api/create":
            name, tag = request["model"].split(":")
            digest = list(request["files"].values())[0]
            target = Path(os.environ["OLLAMA_MODELS"]) / "manifests/registry.ollama.ai/library" / name / tag
            target.parent.mkdir(parents=True, exist_ok=True)
            size = (Path(os.environ["OLLAMA_MODELS"]) / "blobs" / digest.replace(":", "-")).stat().st_size
            target.write_text(json.dumps({"config": {"digest": digest, "size": size}, "layers": []}))
            self.reply({"status": "success"}); return
        if self.path == "/api/chat":
            if mode == "chatfail": self.send_error(500); return
            tokens = ["Hello", " from", " the", " local", " engine."] if mode != "slow" else ["word "] * 400
            self.send_response(200); self.send_header("Content-Type", "application/x-ndjson"); self.end_headers()
            try:
                for token in tokens:
                    self.wfile.write((json.dumps({"message": {"role": "assistant", "content": token}, "done": False}) + "\n").encode()); self.wfile.flush()
                    time.sleep(0.05 if mode == "slow" else 0.01)
                self.wfile.write((json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": len(tokens)}) + "\n").encode()); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                (here / "chat_aborted").write_text("1")
            return
        self.reply({"response": "something else" if mode == "wrong" or "bad" in request.get("model", "") else "READY_OK"})
http.server.ThreadingHTTPServer((host, int(port)), Handler).serve_forever()
'''


def wait_for(read, predicate, timeout=15):
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(0.05)
    raise AssertionError(f"Condition not reached; last value: {value}")


def alive(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat[stat.rfind(")") + 2] != "Z"
    except OSError:
        return False
