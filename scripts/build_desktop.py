"""Build the product preview with locked dependencies, release manifests, and deterministic tar.gz packaging."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile

import dev
import generate_release_manifests

ROOT = dev.ROOT
STATE = ROOT / ".local/product"
DEFAULT_SOURCE_DATE_EPOCH = 1794700800  # 2026-11-15T00:00:00Z deterministic archive timestamp


def write_deterministic_tar_gz(source_dir: Path, archive_path: Path, *, arcname: str, epoch: int | None = None) -> str:
    """Write a byte-reproducible .tar.gz archive from source_dir with normalized headers and sorted entries."""
    source_dir = Path(source_dir)
    archive_path = Path(archive_path)
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH", str(DEFAULT_SOURCE_DATE_EPOCH)) if epoch is None else epoch)
    tmp_archive = archive_path.with_name(f".{archive_path.name}.tmp-{os.getpid()}")
    entries = [source_dir] + sorted(
        source_dir.rglob("*"),
        key=lambda p: p.relative_to(source_dir).as_posix(),
    )
    try:
        with tmp_archive.open("wb") as raw_fh:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, compresslevel=6, mtime=0) as gz_fh:
                with tarfile.open(mode="w", fileobj=gz_fh, format=tarfile.PAX_FORMAT) as tar:
                    for path in entries:
                        if path == source_dir:
                            rel_arc = arcname
                        else:
                            rel_arc = f"{arcname}/{path.relative_to(source_dir).as_posix()}"
                        st = path.lstat()
                        info = tarfile.TarInfo(name=rel_arc)
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        info.mtime = mtime
                        info.pax_headers = {}
                        if stat.S_ISLNK(st.st_mode):
                            info.type = tarfile.SYMTYPE
                            info.linkname = os.readlink(path)
                            info.mode = 0o777
                            info.size = 0
                            tar.addfile(info)
                        elif stat.S_ISDIR(st.st_mode):
                            info.type = tarfile.DIRTYPE
                            info.mode = 0o755
                            info.size = 0
                            tar.addfile(info)
                        elif stat.S_ISREG(st.st_mode):
                            info.type = tarfile.REGTYPE
                            info.mode = 0o755 if (st.st_mode & 0o111) else 0o644
                            info.size = st.st_size
                            with path.open("rb") as data_fh:
                                tar.addfile(info, fileobj=data_fh)
                        else:
                            raise ValueError(f"Unsupported file type in archive tree: {path}")
        os.replace(tmp_archive, archive_path)
    finally:
        if tmp_archive.exists():
            tmp_archive.unlink(missing_ok=True)
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


def write_bundle_manifest(bundle: Path) -> dict[str, str]:
    """Compute sorted SHA-256 build-manifest.json across all regular files in bundle."""
    files = {
        p.relative_to(bundle).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(bundle.rglob("*"), key=lambda item: item.relative_to(bundle).as_posix())
        if p.is_file() and not p.is_symlink() and p.name != "build-manifest.json"
    }
    manifest_path = bundle / "build-manifest.json"
    manifest_path.write_text(json.dumps(files, indent=2) + "\n", encoding="utf-8")
    manifest_path.chmod(0o644)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cuda",
        action="store_true",
        help="Build native CUDA kernels plus our CPU fallback (requires NVIDIA toolkit on build host)",
    )
    parser.add_argument("--cuda-architectures", default="native")
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    native_args = ["--cuda", "--cuda-architectures", args.cuda_architectures] if args.cuda else []
    subprocess.run(["python3", str(ROOT / "scripts/build_inference.py"), *native_args], check=True)
    dev.npm("run", "build")
    with (STATE / "service-build.log").open("w") as log:
        subprocess.run(
            [
                str(dev.PYTHON),
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(STATE / "service"),
                "--workpath",
                str(STATE / "freeze-work"),
                str(ROOT / "services/supervisor/supervisor.spec"),
            ],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    shutil.copytree(ROOT / ".local/native/backend", STATE / "service/fyp-supervisor/native", dirs_exist_ok=True)
    sdk = ROOT / ".local/packaging/sdk"
    if not sdk.exists():
        raise RuntimeError("Native SDK unavailable: follow the measured Linux packaging guide or install equivalent build prerequisites")
    env = dict(
        os.environ,
        CARGO_HOME=str(ROOT / ".local/m0/cargo-cache"),
        CARGO_TARGET_DIR=str(ROOT / ".local/packaging/target"),
        CARGO_BUILD_JOBS="2",
        PKG_CONFIG_SYSROOT_DIR=str(sdk),
        PKG_CONFIG_PATH=str(sdk / "usr/lib64/pkgconfig") + ":" + str(sdk / "usr/share/pkgconfig"),
    )
    manifest = ROOT / "apps/desktop/src-tauri/Cargo.toml"
    with (STATE / "desktop-build.log").open("w") as log:
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(manifest)], env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    bundle = STATE / "bundle/personal-assistant"
    if bundle.exists():
        shutil.rmtree(bundle)
    (bundle / "bin").mkdir(parents=True)
    shutil.copy2(ROOT / ".local/packaging/target/debug/fyp-desktop", bundle / "bin/fyp-desktop")
    (bundle / "bin/fyp-desktop").chmod(0o755)
    shutil.copytree(STATE / "service/fyp-supervisor", bundle / "lib/Personal Assistant/service")
    dep_manifest, model_manifest, notices_md = generate_release_manifests.populate_bundle_manifests(bundle, root=ROOT)
    generate_release_manifests.write_repo_manifests(dep_manifest, model_manifest, notices_md, root=ROOT)
    files = write_bundle_manifest(bundle)
    archive = STATE / "personal-assistant-preview-linux-x86_64.tar.gz"
    digest = write_deterministic_tar_gz(bundle, archive, arcname=bundle.name)
    print(
        json.dumps(
            {
                "archive": str(archive),
                "sha256": digest,
                "bytes": archive.stat().st_size,
                "verified_files": len(files),
                "scope": "Release-candidate desktop & service bundle (unsigned): local chat, engine, activity, workspace history, scoped context, personal-fact lifecycle, deletion/retention & optional AES-256-GCM encrypted export/restore (M3 + FLG-038), confined tools, web reader, sandboxed Firefox BiDi browser (F404-1), versioned customizations & confined DeepSeek ACP harness (B405), capability-aware local routing (B406), explicit Gemini/Anthropic/OpenAI-compatible providers (M5 + B901), persistent responsibilities & background service (M6), remote VPS/GCP/Azure worker profiles (M7 + M8), accessible UI & Troubleshooting (B902), and embedded third-party attribution, dependency/ABI, confinement, and model manifests (B903)",
            }
        )
    )


if __name__ == "__main__":
    main()
