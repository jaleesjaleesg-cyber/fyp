"""Disposable B004 boundary experiment, not the product execution gateway.

The controller owns job identity, lifecycle and process cancellation. Workers
can report a small versioned event vocabulary; events never grant capabilities.
The local engine factory deliberately bypasses upstream discovery/fallback.
"""

from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time
from urllib.parse import urlsplit


EVENTS = {"started", "runtime_ready", "isolation_checked", "model_started", "model_chunk",
          "model_finished", "tool_started", "tool_finished", "completed", "failed"}
LIMIT = 65_536


def local_engine(host, *, location="local_process", timeout=180):
    """Only a controller-attested local runtime is eligible in this experiment."""
    if location != "local_process":
        raise PermissionError("Strict local mode rejects remote runtime residency")
    parsed = urlsplit(host)
    if (parsed.scheme != "http" or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not parsed.hostname or not parsed.port
            or not ipaddress.ip_address(parsed.hostname).is_loopback):
        raise PermissionError("Expected numeric loopback runtime endpoint")
    import httpx
    from openjarvis.engine.ollama import OllamaEngine

    engine = OllamaEngine(host=host, timeout=timeout)
    engine._client.close()

    def reject_error(response):
        # Raise BEFORE OllamaEngine can silently retry a 400 without tools.
        if response.status_code >= 400:
            response.read()  # Upstream's exception formatter accesses .text.
            response.raise_for_status()

    engine._client = httpx.Client(base_url=host, timeout=timeout, trust_env=False,
                                 follow_redirects=False,
                                 event_hooks={"response": [reject_error]})
    return engine


class TraceImporter:
    def __init__(self, job_id):
        self.job_id = job_id
        self.events = []
        self.worker_seq = 0
        self.terminal = False

    def accept(self, line):
        if len(line) > LIMIT:
            raise ValueError("Oversized worker event")
        event = json.loads(line)
        if (not isinstance(event, dict) or set(event) != {"version", "job_id", "seq", "kind", "data"}
                or type(event["version"]) is not int or event["version"] != 1
                or event["job_id"] != self.job_id
                or type(event["seq"]) is not int or event["seq"] != self.worker_seq + 1
                or event["kind"] not in EVENTS or not isinstance(event["data"], dict)
                or self.terminal or (self.worker_seq == 0 and event["kind"] != "started")
                or (self.worker_seq > 0 and event["kind"] == "started")):
            raise ValueError("Unsupported, out-of-order or foreign worker event")
        self.worker_seq += 1
        self.terminal = event["kind"] in {"completed", "failed"}
        self.append(event["kind"], event["data"], source="worker")
        return event

    def append(self, kind, data, *, source="controller"):
        self.events.append({"version": 1, "job_id": self.job_id,
                            "seq": len(self.events) + 1, "kind": kind,
                            "source": source, "data": data,
                            "recorded_at_utc": datetime.now(timezone.utc).isoformat()})


def stop_group(process):
    """Stop the owned namespace and all descendants, even after leader exit."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=3)


def process_family(pid):
    """Linux-only observation of owned descendants for this experiment."""
    parents = {}
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            parents[int(entry.name)] = int(fields[1])
        except (OSError, ValueError, IndexError):
            continue
    family = {pid}
    while True:
        expanded = family | {child for child, parent in parents.items() if parent in family}
        if expanded == family:
            return family
        family = expanded


def still_running(pids):
    result = []
    for pid in pids:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            if state not in {"Z", "X"}:
                result.append(pid)
        except (OSError, IndexError):
            pass
    return sorted(result)


def run_worker(command, *, job_id, env, stderr, timeout=180, cancel_after=None):
    """Read bounded JSONL without blocking on partial lines or inherited pipes."""
    trace = TraceImporter(job_id)
    trace.append("job_admitted", {"deadline_seconds": timeout})
    started = time.monotonic()
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=stderr, env=env, start_new_session=True)
    status = "failed"
    buffer = b""
    error = None
    cancelled_at = None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if time.monotonic() - started >= timeout:
                    status = "timed_out"
                    trace.append("deadline_exceeded", {})
                    break
                if not selector.select(timeout=0.05):
                    continue
                chunk = os.read(process.stdout.fileno(), 8192)
                if not chunk:
                    if buffer:
                        raise ValueError("Truncated event at EOF")
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    event = trace.accept(line)
                    if event["kind"] == cancel_after:
                        cancelled_at = time.monotonic()
                        trace.append("cancellation_requested", {"after": cancel_after})
                        status = "cancelled"
                        break
                if status == "cancelled":
                    break
                if len(buffer) > LIMIT or len(trace.events) > 1000:
                    raise ValueError("Worker protocol budget exceeded")
        if status not in {"cancelled", "timed_out"}:
            code = process.wait(timeout=min(1, max(0.01, timeout - (time.monotonic() - started))))
            status = "completed" if code == 0 and trace.terminal and trace.events[-1]["kind"] == "completed" else "failed"
    except Exception as exc:
        error = {"type": type(exc).__name__, "message": str(exc)[:500]}
        status = "failed"
    finally:
        family = process_family(process.pid)
        stop_group(process)
        process.stdout.close()
        cleanup_deadline = time.monotonic() + 2
        remaining = still_running(family)
        while remaining and time.monotonic() < cleanup_deadline:
            time.sleep(0.02)
            remaining = still_running(family)
        if remaining:
            status = "failed"
            error = {"type": "CleanupFailure", "message": "Owned descendants still running"}
        trace.append("job_" + status, {"process_reaped": process.poll() is not None,
                                     "observed_process_count": len(family), "remaining_running_pids": remaining})
    return {"job_id": job_id, "status": status, "events": trace.events,
            "error": error, "exit_code": process.returncode,
            "seconds": round(time.monotonic() - started, 3),
            "cancellation_seconds": None if cancelled_at is None else round(time.monotonic() - cancelled_at, 3)}
