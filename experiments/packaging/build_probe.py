"""Build a disposable frozen sidecar/Tauri carrier using private build state."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/packaging"
SOURCE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["sidecar", "desktop", "bundle", "all"], default="all", nargs="?")
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    if args.stage in {"sidecar", "all"}:
        python = STATE / "venv/bin/python"
        with (STATE / "sidecar-build.log").open("w") as log:
            subprocess.run([str(python), "-m", "PyInstaller", "--noconfirm", "--clean",
                            "--distpath", str(STATE / "sidecar"),
                            "--workpath", str(STATE / "pyinstaller-work"), str(SOURCE / "service.spec")],
                           cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
        print("Frozen sidecar built", flush=True)
    if args.stage in {"desktop", "all"}:
        env = dict(os.environ, CARGO_HOME=str(ROOT / ".local/m0/cargo-cache"),
                   CARGO_TARGET_DIR=str(STATE / "target"), CARGO_BUILD_JOBS="2",
                   PKG_CONFIG_SYSROOT_DIR=str(STATE / "sdk"),
                   PKG_CONFIG_PATH=str(STATE / "sdk/usr/lib64/pkgconfig") + ":" + str(STATE / "sdk/usr/share/pkgconfig"))
        with (STATE / "desktop-build.log").open("w") as log:
            subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(SOURCE / "desktop/Cargo.toml")],
                           env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        print("Tauri carrier built", flush=True)
    if args.stage in {"bundle", "all"}:
        bundle = STATE / "bundle/fyp-packaging-probe"
        if bundle.exists():
            shutil.rmtree(bundle)
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "bin").mkdir()
        shutil.copy2(STATE / "target/debug/fyp-packaging-probe", bundle / "bin/fyp-packaging-probe")
        config = json.loads((SOURCE / "desktop/tauri.conf.json").read_text())
        resource_name = config["productName"]
        assert Path(resource_name).name == resource_name
        shutil.copytree(STATE / "sidecar/fyp-supervisor", bundle / "lib" / resource_name / "service")
        manifest = {str(p.relative_to(bundle)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in bundle.rglob("*") if p.is_file() and p.name != "build-manifest.json"}
        (bundle / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        archive = STATE / "fyp-packaging-probe-linux-x86_64.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(bundle, arcname=bundle.name)
        print(json.dumps({"archive": str(archive), "bytes": archive.stat().st_size,
                          "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                          "scope": "Disposable unsigned packaging probe, not a product installer"}), flush=True)


if __name__ == "__main__":
    main()
