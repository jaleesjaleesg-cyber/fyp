"""Verify a fresh extracted bundle with source/interpreters hidden and no network."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/packaging"


def main():
    run = STATE / "runs" / secrets.token_hex(8)
    (run / "output/home").mkdir(parents=True)
    archive = STATE / "fyp-packaging-probe-linux-x86_64.tar.gz"
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(run, filter="data")
    bundle = run / "fyp-packaging-probe"
    manifest = json.loads((bundle / "build-manifest.json").read_text())
    assert all(hashlib.sha256((bundle / p).read_bytes()).hexdigest() == sha for p, sha in manifest.items())
    report_file = run / "output/desktop.json"
    env = {key: value for key, value in os.environ.items() if key in
           {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "LANG"}}
    env.update(PATH="/usr/bin:/bin", HOME=str(run / "output/home"),
               LIBGL_ALWAYS_SOFTWARE="1", WEBKIT_DISABLE_DMABUF_RENDERER="1", GSETTINGS_BACKEND="memory")
    # GTK/glycin needs writable display-runtime state. This is an offline
    # packaging test with hidden source/home, not the production tool sandbox.
    command = ["bwrap", "--bind", "/", "/", "--tmpfs", str(Path.home()),
               "--ro-bind", str(bundle), str(bundle),
               "--bind", str(run / "output"), str(run / "output"),
               "--tmpfs", "/tmp", "--dev", "/dev",
               "--unshare-net", "--die-with-parent", "--chdir", str(bundle)]
    if Path("/tmp/.X11-unix").exists():
        command += ["--ro-bind", "/tmp/.X11-unix", "/tmp/.X11-unix"]
    # Preserve only the display authorization file if it lives in the hidden
    # home. No browser profile, application credentials or project state.
    auth = env.get("XAUTHORITY")
    if auth and Path(auth).is_file() and Path(auth).is_relative_to(Path.home()):
        command += ["--ro-bind", auth, auth]
    check = ("import socket,json,os; from pathlib import Path; "
             "s=socket.socket(); s.settimeout(.5); "
             "d={'external_connect_errno':s.connect_ex(('1.1.1.1',443)), "
             f"'source_visible':Path({str(ROOT / 'experiments/packaging/service.py')!r}).exists(), "
             f"'development_python_visible':Path({str(ROOT / '.local/m0/venv/bin/python')!r}).exists()}}; "
             "print(json.dumps(d),flush=True); "
             "assert d['external_connect_errno'] != 0 and not d['source_visible'] and not d['development_python_visible']; "
             f"os.execv({str(bundle / 'bin/fyp-packaging-probe')!r},[{str(bundle / 'bin/fyp-packaging-probe')!r},'--probe-report',{str(report_file)!r}])")
    command += ["--", "/usr/bin/python3", "-c", check]
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(),
              "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
              "verified_bundle_files": len(manifest), "scope": "Disposable Tauri/frozen-Python/native retrieval probe"}
    process = None
    with (run / "output/desktop.log").open("w") as log:
        try:
            process = subprocess.Popen(command, env=env, stdout=log, stderr=log, start_new_session=True)
            report["exit_code"] = process.wait(timeout=40)
        except subprocess.TimeoutExpired:
            report["timed_out"] = True
        finally:
            if process is not None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
    lines = (run / "output/desktop.log").read_text().splitlines()
    report["isolation"] = json.loads(lines[0]) if lines and lines[0].startswith("{") else None
    report["desktop"] = json.loads(report_file.read_text()) if report_file.exists() else None
    report["passed"] = (report.get("exit_code") == 0 and bool(report["isolation"])
                         and bool(report["desktop"]) and report["desktop"].get("webview_ipc_completed") is True)
    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    target = ROOT / "docs/development/evidence/packaging-desktop-probe.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "evidence": str(target), "private_log": str(run / "output/desktop.log")}))
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
