"""Real model download from the official Ollama registry through the product model manager.

Fresh profile store, pinned qwen3:0.6b manifest, one cancel + resume, then a
real answer check with the downloaded model, delete, and cleanup. Writes
docs/development/evidence/b202-real-download.json.
"""
import json, shutil, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/supervisor/src"), str(ROOT / "packages/contracts/src")]
from fyp_supervisor.models import Models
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


work = Path(tempfile.mkdtemp(prefix="real-model-", dir=ROOT / ".local"))
store = Store(work / "state.sqlite")
manager = RuntimeManager(store, work / "profile", runtime_home=ROOT / ".local/m0/runtime", models_dir=work / "profile/models", external_candidates=())
models = Models(store, manager)
report = {"started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "model": "qwen3:0.6b"}
try:
    manager.request_start()
    wait(manager.status, lambda s: s["state"] in {"healthy", "degraded", "failed"}, 60)
    started = time.monotonic()
    models.download("qwen3-0.6b")
    wait(lambda: models.overview()["task"], lambda t: t["bytes_done"] > 80 * 1024 * 1024 or t["state"] != "running", 900)
    models.request_cancel()
    cancelled = wait(lambda: models.overview()["task"], lambda t: t["state"] != "running", 60)
    report["cancelled_state"], report["bytes_kept_at_cancel"] = cancelled["state"], cancelled["bytes_done"]
    report["visible_to_engine_while_partial"] = bool(models.installed())
    models.download("qwen3-0.6b")
    final = wait(lambda: models.overview()["task"], lambda t: t["state"] != "running", 3600)
    report["final_state"], report["final_detail"], report["seconds"] = final["state"], final["detail"], round(time.monotonic() - started, 1)
    report["installed"] = models.installed()
    manager.request_switch("qwen3:0.6b")
    ready = wait(manager.status, lambda s: s["state"] in {"ready", "degraded", "failed"}, 300)
    report["runtime_state"], report["probe"] = ready["state"], ready["probe"]
    report["delete"] = models.delete("qwen3:0.6b")
    report["installed_after_delete"] = models.installed()
    report["passed"] = (report["cancelled_state"] == "cancelled" and not report["visible_to_engine_while_partial"]
                        and final["state"] == "complete" and report["installed"][0]["status"] == "verified"
                        and ready["state"] == "ready" and report["installed_after_delete"] == [])
finally:
    models.close(); manager.close(); store.close()
    shutil.rmtree(work, ignore_errors=True)
    report["finished_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (ROOT / "docs/development/evidence/b202-real-download.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
