"""Copy only source/locks, then bootstrap/check without the M0 environment."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    base = ROOT / ".local/fresh-source"
    base.mkdir(parents=True, exist_ok=True)
    copy = Path(tempfile.mkdtemp(prefix="check-", dir=base))
    ignored = shutil.ignore_patterns(".local", ".venv", "node_modules", "dist", "__pycache__", "*.egg-info", ".pytest_cache", "gen", "target")
    for name in ["apps", "services", "packages", "scripts", "tests", "experiments", "vendor", "deploy"]:
        shutil.copytree(ROOT / name, copy / name, ignore=ignored)
    for name in ["pyproject.toml", "uv.lock", "toolchains.json"]:
        shutil.copy2(ROOT / name, copy / name)
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "m0_state_copied": False, "private_state_copied": False}
    try:
        with (copy / "check.log").open("w") as log:
            for command in ["bootstrap", "check"]:
                result = subprocess.run([sys.executable, str(copy / "scripts/dev.py"), command], cwd=copy,
                                        stdout=log, stderr=subprocess.STDOUT, timeout=900)
                report[command + "_exit_code"] = result.returncode
                if result.returncode:
                    break
        report["passed"] = report.get("bootstrap_exit_code") == 0 and report.get("check_exit_code") == 0
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        (ROOT / "docs/development/evidence/fresh-source-check.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({**report, "private_log": str(copy / "check.log")}))
    finally:
        # Preserve the isolated copy/log for failure inspection; it is ignored.
        pass
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
