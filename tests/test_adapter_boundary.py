"""Failure-path checks for the disposable delegated-process boundary."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments/m0"))
from adapter_boundary import TraceImporter, local_engine, run_worker


class AdapterBoundaryTests(unittest.TestCase):
    def event(self, **changes):
        return json.dumps(dict({"version": 1, "job_id": "job", "seq": 1,
                                "kind": "started", "data": {}}, **changes)).encode()

    def test_foreign_replayed_and_unsupported_traces_fail_closed(self):
        for changes in [{"job_id": "other"}, {"version": 2}, {"seq": 2},
                        {"kind": "grant_network"}, {"data": []}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                TraceImporter("job").accept(self.event(**changes))
        trace = TraceImporter("job")
        trace.accept(self.event())
        with self.assertRaises(ValueError):
            trace.accept(self.event())

    def test_oversized_and_after_terminal_events_rejected(self):
        with self.assertRaises(ValueError):
            TraceImporter("job").accept(self.event(data={"text": "x" * 65_536}))
        trace = TraceImporter("job")
        trace.accept(self.event())
        trace.accept(self.event(seq=2, kind="completed"))
        with self.assertRaises(ValueError):
            trace.accept(self.event(seq=3, kind="tool_started"))

    def test_remote_loopback_rejected_before_transport_construction(self):
        with self.assertRaises(PermissionError):
            local_engine("http://127.0.0.1:18143", location="remote_colab")
        for host in ["http://1.1.1.1:80", "http://user:pass@127.0.0.1:80", "http://127.0.0.1:80/v1"]:
            with self.assertRaises(PermissionError):
                local_engine(host)

    def run_code(self, code, **kwargs):
        return run_worker([sys.executable, "-c", code], job_id="job",
                          env={"PATH": "/usr/bin:/bin"}, stderr=subprocess.DEVNULL, **kwargs)

    def test_success_requires_terminal_event_and_clean_exit(self):
        started = self.event().decode()
        completed = self.event(seq=2, kind="completed").decode()
        for code, status in [(f"print({started!r},flush=True)", "failed"),
                             (f"print({started!r}); print({completed!r}); raise SystemExit(1)", "failed"),
                             (f"print({started!r}); print({completed!r})", "completed")]:
            self.assertEqual(self.run_code(code, timeout=3)["status"], status)

    def test_partial_line_cannot_prevent_deadline(self):
        result = self.run_code("import os,time; os.write(1,b'{'); time.sleep(60)", timeout=0.2)
        self.assertEqual(result["status"], "timed_out")
        self.assertLess(result["seconds"], 3)

    def test_cancellation_stops_descendant_before_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "unwanted.txt"
            child = f"import time; from pathlib import Path; time.sleep(1); Path({str(marker)!r}).write_text('escaped')"
            code = (f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); "
                    f"print({self.event().decode()!r},flush=True); time.sleep(60)")
            result = self.run_code(code, timeout=5, cancel_after="started")
            self.assertEqual(result["status"], "cancelled")
            time.sleep(1.1)
            self.assertFalse(marker.exists())
            self.assertTrue(result["events"][-1]["data"]["process_reaped"])

    def test_invalid_protocol_stops_worker(self):
        result = self.run_code("import time; print('not-json',flush=True); time.sleep(60)", timeout=5)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["type"], "JSONDecodeError")
        self.assertLess(result["seconds"], 3)


if __name__ == "__main__":
    unittest.main()
