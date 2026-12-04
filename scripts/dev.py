"""Private, locked Linux development commands. No model/cloud/service setup."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local/dev"
TOOLS = json.loads((ROOT / "toolchains.json").read_text())
NODE = STATE / ("node-v" + TOOLS["node"]["version"] + "-linux-x64")
PYTHON = STATE / "venv/bin/python"
NPM = STATE / "npm/node_modules/npm/bin/npm-cli.js"


def environment():
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("NPM_CONFIG_", "UV_INDEX"))}
    env.update(PATH=str(NODE / "bin") + os.pathsep + env.get("PATH", "/usr/bin:/bin"),
               UV_PROJECT_ENVIRONMENT=str(STATE / "venv"), UV_CACHE_DIR=str(STATE / "cache/uv"),
               UV_PYTHON_INSTALL_DIR=str(STATE / "python"),
               NPM_CONFIG_USERCONFIG=str(STATE / "npmrc"), NPM_CONFIG_CACHE=str(STATE / "cache/npm"),
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    return env


def run(args, *, cwd=ROOT):
    subprocess.run([str(x) for x in args], cwd=cwd, env=environment(), check=True)


def npm(*args):
    run([NODE / "bin/node", NPM, *args, "--registry=https://registry.npmjs.org"], cwd=ROOT / "apps/desktop")


def bootstrap(refresh=False):
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise RuntimeError("Current toolchain is qualified for Linux x86_64 only")
    if not shutil.which("uv"):
        raise RuntimeError("Install uv first; it is the documented development prerequisite")
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "npmrc").write_text("audit=false\nfund=false\nignore-scripts=true\n")
    if not (NODE / "bin/node").exists():
        archive = STATE / TOOLS["node"]["archive"]
        if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != TOOLS["node"]["sha256"]:
            temporary = archive.with_suffix(".partial")
            with urllib.request.urlopen(TOOLS["node"]["url"], timeout=60) as response, temporary.open("wb") as target:
                shutil.copyfileobj(response, target)
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != TOOLS["node"]["sha256"]:
                raise RuntimeError("Official Node archive failed pinned SHA-256 verification")
            temporary.replace(archive)
        with tarfile.open(archive) as tar:
            tar.extractall(STATE, filter="data")
    actual = subprocess.check_output([str(NODE / "bin/node"), "--version"], text=True).strip()
    if actual != "v" + TOOLS["node"]["version"]:
        raise RuntimeError("Private Node version differs from the pinned toolchain")
    if not NPM.exists():
        bundled_npm = NODE / "lib/node_modules/npm/bin/npm-cli.js"
        run([NODE / "bin/node", bundled_npm, "install", "--prefix", STATE / "npm", "--ignore-scripts", "--no-audit", "--no-fund", "--registry=https://registry.npmjs.org", "npm@" + TOOLS["npm"]])
    actual = subprocess.check_output([str(NODE / "bin/node"), str(NPM), "--version"], text=True, env=environment()).strip()
    if actual != TOOLS["npm"]:
        raise RuntimeError("Private npm version differs from the pinned toolchain")
    if refresh:
        run(["uv", "lock", "--python", TOOLS["python"], "--default-index", "https://pypi.org/simple"])
        npm("install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund")
    run(["uv", "sync", "--locked", "--all-packages", "--python", TOOLS["python"], "--default-index", "https://pypi.org/simple"])
    npm("ci", "--ignore-scripts", "--no-audit", "--no-fund")
    print("Private product dependencies ready; no global toolchain or model was installed.", flush=True)


def check():
    run([PYTHON, ROOT / "scripts/check_reuse_boundaries.py"])
    run([PYTHON, "-c", "import fyp_contracts,fyp_supervisor; print('Product packages import independently of M0')"])
    run([PYTHON, ROOT / "scripts/export_contracts.py", "--check"])
    with tempfile.TemporaryDirectory(dir=STATE) as temporary:
        projection = Path(temporary) / "contracts.ts"
        run([NODE / "bin/node", ROOT / "apps/desktop/node_modules/json-schema-to-typescript/dist/src/cli.js",
             "-i", ROOT / "packages/contracts/schema.json", "-o", projection])
        if projection.read_bytes() != (ROOT / "apps/desktop/src/generated/contracts.ts").read_bytes():
            raise RuntimeError("TypeScript contracts stale: regenerate with npm run contracts")
    if list((ROOT / "tests/foundation").glob("test_*.py")):
        run([PYTHON, "-m", "pytest", "tests/foundation"])
    npm("run", "build")
    run([NODE / "bin/node", "--test", ROOT / "tests/frontend/chat_request.test.ts", ROOT / "tests/frontend/management.test.ts", ROOT / "tests/frontend/markdown.test.ts", ROOT / "tests/frontend/responsibilities.test.ts", ROOT / "tests/frontend/workers.test.ts", ROOT / "tests/frontend/troubleshooting.test.ts"])
    run([PYTHON, "-m", "unittest", "discover", "-s", "tests", "-v"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["bootstrap", "check", "frontend", "supervisor"])
    parser.add_argument("--refresh-locks", action="store_true", help="Explicit maintainer-only lock generation/update")
    args = parser.parse_args()
    if args.command == "bootstrap":
        bootstrap(args.refresh_locks)
    elif args.command == "check":
        check()
    elif args.command == "frontend":
        npm("run", "dev")
    else:
        # Only weights may be reused read-only from the private experiment cache.
        # The backend is our source-built worker, never the old Ollama program.
        models=ROOT / '.local/m0/models'
        extra=['--models-dir',str(models)] if models.is_dir() else []
        run([PYTHON, '-m', 'fyp_supervisor', *extra])
