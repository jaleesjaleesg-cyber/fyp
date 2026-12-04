"""Real end-to-end engine installation from the official GitHub release through the product installer.

Interrupts the transfer once (cancel) and resumes it, then verifies, extracts,
records the manifest and checks a real answer with the M0 model store.
Writes docs/development/evidence/f201-real-download.json. Removes its profile.
"""
import json, os, shutil, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/supervisor/src"), str(ROOT / "packages/contracts/src")]
from fyp_supervisor.install import Installer, RELEASE, quick_check, MANIFEST
from fyp_supervisor.runtime import RuntimeManager
from fyp_supervisor.store import Store


def wait(read, test, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = read()
        if test(value):
            return value
        time.sleep(0.5)
    raise TimeoutError(read())


work = Path(tempfile.mkdtemp(prefix="real-download-", dir=ROOT / ".local"))
store = Store(work / "state.sqlite")
manager = RuntimeManager(store, work / "profile", models_dir=ROOT / ".local/m0/models", external_candidates=())
report = {"started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "url": RELEASE["url"], "size": RELEASE["size"]}
try:
    installer = Installer(work / "profile", before_publish=manager.stop, on_installed=manager.installation_changed)
    started = time.monotonic()
    installer.start("download")
    wait(installer.status, lambda s: s["bytes_done"] >= 60 * 1024 * 1024 or s["state"] != "running", 900)
    installer.request_cancel()
    cancelled = wait(installer.status, lambda s: s["state"] != "running", 60)
    partial = work / "profile/runtime/downloads" / (RELEASE["archive"] + ".partial")
    report["cancelled_state"] = cancelled["state"]
    report["partial_bytes_kept"] = partial.stat().st_size if partial.exists() else 0
    installer.start("download")
    final = wait(installer.status, lambda s: s["state"] != "running", 3600)
    report["final_state"], report["final_detail"] = final["state"], final["detail"]
    report["total_seconds"] = round(time.monotonic() - started, 1)
    if final["state"] == "complete":
        ready = wait(manager.status, lambda s: s["state"] in {"ready", "degraded", "failed", "invalid"}, 300)
        report["runtime_state"], report["probe"] = ready["state"], ready["probe"]
        report["manifest_ok"] = quick_check(work / "profile/runtime/engine") == ""
        report["archive_removed_after_install"] = not partial.exists()
    report["passed"] = report.get("runtime_state") == "ready" and report["partial_bytes_kept"] > 0 and report["cancelled_state"] == "cancelled"
finally:
    manager.close(); store.close()
    shutil.rmtree(work, ignore_errors=True)
    report["finished_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (ROOT / "docs/development/evidence/f201-real-download.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
