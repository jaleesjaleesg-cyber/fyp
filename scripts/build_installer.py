"""Build a reproducible rootless Linux x86_64 installer & user-service package (B903).

Assembles `personal-assistant-installer-linux-x86_64.tar.gz` containing:
- `install.sh`: zero-dev-toolchain POSIX rootless installer, verifier, updater,
  rollback manager (with A23 schema-downgrade guard), optional systemd --user
  service controller, and clean uninstaller
- `installer-manifest.json`: machine-readable release, schema_version, ABI floor
  (FLG-020), bubblewrap confinement (FLG-048), and Firefox BiDi floor metadata
- `personal-assistant.desktop.in`, `personal-assistant.svg`, and disabled-by-default
  `personal-assistant-supervisor.service.in`
- `payload/personal-assistant/`: complete hash-verified desktop + frozen supervisor +
  staged native worker + attribution/dependency/model manifests bundle.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import build_desktop
import generate_release_manifests

ROOT = build_desktop.ROOT
STATE = build_desktop.STATE
DEPLOY_LINUX = ROOT / "deploy/linux"

# Canonical Store.SCHEMA_VERSION parsed without importing runtime packages so the
# builder can run under plain system Python as well as the locked dev venv.
def _read_schema_version(root: Path = ROOT) -> int:
    import re
    text = (root / "services/supervisor/src/fyp_supervisor/store.py").read_text(encoding="utf-8")
    match = re.search(r"^SCHEMA_VERSION\s*=\s*([0-9]+)\b", text, re.MULTILINE)
    if not match:
        raise RuntimeError("Unable to locate SCHEMA_VERSION in store.py")
    return int(match.group(1))


def _read_min_firefox_major(root: Path = ROOT) -> int:
    import re
    text = (root / "services/supervisor/src/fyp_supervisor/browser.py").read_text(encoding="utf-8")
    match = re.search(r"^MIN_FIREFOX_MAJOR\s*=\s*([0-9]+)\b", text, re.MULTILINE)
    return int(match.group(1)) if match else 128


def verify_bundle_integrity(bundle: Path) -> dict[str, str]:
    manifest_path = bundle / "build-manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError(f"Bundle build-manifest.json missing at {bundle}")
    manifest: dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not manifest:
        raise ValueError("Empty build-manifest.json")
    for rel, expected_sha in manifest.items():
        target = bundle / rel
        if not target.is_file() or target.is_symlink():
            raise ValueError(f"Bundle entry missing or symlink: {rel}")
        actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError(f"Bundle SHA-256 mismatch for {rel}: {actual_sha} != {expected_sha}")
    native_dir = bundle / "lib/Personal Assistant/service/native"
    if not native_dir.is_dir() or native_dir.is_symlink():
        raise ValueError("Bundle native backend directory must be a non-symlink directory")
    return manifest


def render_installer_readme(installer_manifest: dict[str, object]) -> str:
    return "\n".join(
        [
            "Personal Assistant — Linux x86_64 Offline Installer & Service Package",
            "=====================================================================",
            "",
            f"Version: {installer_manifest['version']} (release {installer_manifest['release_id']})",
            f"Canonical SQLite Schema Version: v{installer_manifest['schema_version']}",
            f"Required GNU libc ABI Floor: GLIBC_{installer_manifest['artifact_glibc_floor']}+",
            f"Qualified Interactive Browser Floor: Firefox {installer_manifest['min_firefox_major']}+ (W3C WebDriver BiDi)",
            "",
            "1. Rootless Per-User Installation (No sudo or developer toolchain required)",
            "---------------------------------------------------------------------------",
            "  ./install.sh preflight",
            "  ./install.sh install --prefix \"$HOME/.local\"",
            "",
            "Launch the desktop application:",
            "  \"$HOME/.local/bin/personal-assistant\"",
            "",
            "2. Optional Background Service (Disabled by default per R11 / B603)",
            "-------------------------------------------------------------------",
            "  \"$HOME/.local/bin/personal-assistant-ctl\" enable-service",
            "  \"$HOME/.local/bin/personal-assistant-ctl\" disable-service",
            "",
            "3. In-Place Upgrade & Verified Rollback (A23)",
            "---------------------------------------------",
            "Running `./install.sh install` over an existing prefix backs up `canonical.sqlite`",
            "(`0600` permissions), preserves the previous release slot, and switches `current`",
            "atomically. To roll back to the previous release:",
            "  \"$HOME/.local/bin/personal-assistant-ctl\" rollback",
            "",
            "If a newer release migrated `canonical.sqlite` to a newer schema version, rollback",
            "fails closed with explicit backup-restore instructions (`--restore-backup <path>`).",
            "",
            "4. Clean Uninstall",
            "------------------",
            "Remove binaries, launchers, desktop entry, and unit while keeping your profile data:",
            "  \"$HOME/.local/bin/personal-assistant-ctl\" uninstall",
            "",
            "To also delete your profile database and local models:",
            "  \"$HOME/.local/bin/personal-assistant-ctl\" uninstall --purge-data",
            "",
        ]
    )


def build_installer_package(
    *,
    bundle_dir: Path,
    output_archive: Path,
    release_id: str | None = None,
    schema_version_override: int | None = None,
    root: Path = ROOT,
    stage_parent: Path | None = None,
) -> dict[str, object]:
    """Assemble and deterministically package personal-assistant-installer-linux-x86_64.tar.gz."""
    bundle_dir = Path(bundle_dir)
    output_archive = Path(output_archive)
    verify_bundle_integrity(bundle_dir)

    dep_manifest_path = bundle_dir / "dependency-manifest.json"
    if not dep_manifest_path.is_file():
        generate_release_manifests.populate_bundle_manifests(bundle_dir, root=root)
        build_desktop.write_bundle_manifest(bundle_dir)
    dep_manifest = json.loads(dep_manifest_path.read_text(encoding="utf-8"))
    tauri_conf = json.loads((Path(root) / "apps/desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    version = str(tauri_conf["version"])
    effective_release_id = release_id or version
    schema_version = int(schema_version_override if schema_version_override is not None else _read_schema_version(root))
    min_ff = _read_min_firefox_major(root)
    abi = dep_manifest.get("native_abi_qualification") or {}
    glibc_floor = str(abi.get("artifact_glibc_floor") or "2.39")
    glibcxx_floor = abi.get("artifact_glibcxx_floor")
    build_manifest_sha256 = hashlib.sha256((bundle_dir / "build-manifest.json").read_bytes()).hexdigest()

    installer_manifest: dict[str, object] = {
        "manifest_version": 1,
        "product_name": tauri_conf["productName"],
        "identifier": tauri_conf["identifier"],
        "version": version,
        "release_id": effective_release_id,
        "platform": "linux-x86_64",
        "schema_version": schema_version,
        "artifact_glibc_floor": glibc_floor,
        "artifact_glibcxx_floor": glibcxx_floor,
        "min_firefox_major": min_ff,
        "background_service_default": "disabled",
        "developer_toolchain_required": False,
        "payload_build_manifest_sha256": build_manifest_sha256,
        "rollback_policy": {
            "preserves_previous_release_slot": True,
            "creates_pre_upgrade_sqlite_backup_0600": True,
            "schema_downgrade_behavior": "fail_closed_unless_explicit_restore_backup",
        },
    }

    parent = stage_parent if stage_parent is not None else (STATE / "installer-work")
    parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="stage-", dir=parent))
    try:
        pkg_root = work_dir / "personal-assistant-installer"
        (pkg_root / "payload").mkdir(parents=True)
        shutil.copytree(bundle_dir, pkg_root / "payload/personal-assistant", symlinks=False)

        for asset_name, mode in (
            ("install.sh", 0o755),
            ("personal-assistant.desktop.in", 0o644),
            ("personal-assistant.svg", 0o644),
            ("personal-assistant-supervisor.service.in", 0o644),
        ):
            dst = pkg_root / asset_name
            shutil.copyfile(Path(root) / "deploy/linux" / asset_name, dst)
            dst.chmod(mode)

        manifest_out = pkg_root / "installer-manifest.json"
        manifest_out.write_text(json.dumps(installer_manifest, indent=2) + "\n", encoding="utf-8")
        manifest_out.chmod(0o644)

        readme_out = pkg_root / "README.txt"
        readme_out.write_text(render_installer_readme(installer_manifest), encoding="utf-8")
        readme_out.chmod(0o644)

        output_archive.parent.mkdir(parents=True, exist_ok=True)
        archive_sha256 = build_desktop.write_deterministic_tar_gz(
            pkg_root,
            output_archive,
            arcname="personal-assistant-installer",
        )
        sha_file = output_archive.with_name(output_archive.name + ".sha256")
        sha_file.write_text(f"{archive_sha256}  {output_archive.name}\n", encoding="utf-8")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "installer_archive": str(output_archive),
        "sha256": archive_sha256,
        "bytes": output_archive.stat().st_size,
        "release_id": effective_release_id,
        "schema_version": schema_version,
        "artifact_glibc_floor": glibc_floor,
        "min_firefox_major": min_ff,
        "payload_build_manifest_sha256": build_manifest_sha256,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-desktop-build", action="store_true", help="Package existing built bundle in .local/product/bundle/personal-assistant")
    parser.add_argument("--cuda", action="store_true")
    parser.add_argument("--cuda-architectures", default="native")
    parser.add_argument("--release-id", default=None)
    parser.add_argument("--output", type=Path, default=STATE / "personal-assistant-installer-linux-x86_64.tar.gz")
    parser.add_argument("--verify-reproducible", action="store_true", help="Build installer archive twice and assert identical SHA-256")
    args = parser.parse_args()

    bundle_dir = STATE / "bundle/personal-assistant"
    if not args.skip_desktop_build or not bundle_dir.is_dir():
        cmd = [sys.executable, str(ROOT / "scripts/build_desktop.py")]
        if args.cuda:
            cmd += ["--cuda", "--cuda-architectures", args.cuda_architectures]
        subprocess.run(cmd, check=True)

    result = build_installer_package(
        bundle_dir=bundle_dir,
        output_archive=args.output,
        release_id=args.release_id,
        root=ROOT,
    )

    if args.verify_reproducible:
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            second_archive = Path(tmp) / args.output.name
            second = build_installer_package(
                bundle_dir=bundle_dir,
                output_archive=second_archive,
                release_id=args.release_id,
                root=ROOT,
            )
            if second["sha256"] != result["sha256"] or second["bytes"] != result["bytes"]:
                raise RuntimeError(
                    f"Installer archive is not reproducible: {result['sha256']} vs {second['sha256']}"
                )
            result["reproducible_verified"] = True
            result["second_build_sha256"] = second["sha256"]

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
