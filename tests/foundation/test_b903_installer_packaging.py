"""B903 verification: staged atomic backend publication (FLG-028), reproducible
release/dependency/attribution/model manifests (R14, FLG-020), Firefox BiDi &
bubblewrap host qualification (F404-1, FLG-048), and rootless Linux x86_64
installer install/upgrade/rollback/schema-guard/uninstall lifecycle (R01, A23).
"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time

import pytest

from fyp_contracts.models import BrowserStatus
from fyp_supervisor import browser as browser_module
from fyp_supervisor import fileworks
from fyp_supervisor.model_files import installed_records
from fyp_supervisor.native_runtime import REVISION as NATIVE_REVISION, verify_backend
from fyp_supervisor.store import SCHEMA_VERSION, Store

ROOT = Path(__file__).resolve().parents[2]


def _load_script_module(name: str, rel_path: str):
    path = ROOT / rel_path
    scripts_dir = str(ROOT / "scripts")
    added = False
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
        added = True
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if added and sys.path and sys.path[0] == scripts_dir:
            sys.path.pop(0)


build_inference = _load_script_module("b903_build_inference", "scripts/build_inference.py")
generate_manifests = _load_script_module("b903_generate_manifests", "scripts/generate_release_manifests.py")
build_desktop = _load_script_module("b903_build_desktop", "scripts/build_desktop.py")
build_installer = _load_script_module("b903_build_installer", "scripts/build_installer.py")


def test_b903_flg028_staged_atomic_backend_publication_under_active_worker(tmp_path: Path):
    """Publishing a verified backend bundle while a live worker executable is running
    must succeed atomically without ETXTBSY, symlinks, or torn backend.json pairs.
    """
    real_worker = ROOT / ".local/native/backend/fyp-inference"
    models_root = ROOT / ".local/m0/models"
    local_models = installed_records(models_root) if models_root.is_dir() else {}
    model_rec = local_models.get("qwen3:1.7b") or (
        min(local_models.values(), key=lambda r: r["bytes"]) if local_models else None
    )
    using_real_worker = real_worker.is_file() and model_rec is not None
    seed_binary = real_worker if using_real_worker else Path("/usr/bin/cat")
    assert seed_binary.is_file()

    def _worker_cmd(exe_path: Path) -> list[str]:
        if using_real_worker and model_rec is not None:
            return [
                str(exe_path),
                str(model_rec["path"]),
                "2",
                str(os.getpid()),
                json.dumps({"gpu_layers": 0, "context_tokens": 512}),
            ]
        return [str(exe_path)]

    # Create three distinct binary versions (differing by trailing benign bytes) so
    # SHA-256 hashes in backend.json genuinely change across publications while verify_backend runs.
    bin_v1 = tmp_path / "worker-v1"
    bin_v2 = tmp_path / "worker-v2"
    bin_v3 = tmp_path / "worker-v3"
    base_bytes = seed_binary.read_bytes()
    bin_v1.write_bytes(base_bytes)
    bin_v2.write_bytes(base_bytes + b"\x00FYP_B903_BUILD_V2\x00")
    bin_v3.write_bytes(base_bytes + b"\x00FYP_B903_BUILD_V3\x00")
    for b in (bin_v1, bin_v2, bin_v3):
        b.chmod(0o755)

    dest = tmp_path / "backend"
    m1, method1 = build_inference.stage_and_publish_backend(
        worker_binary=bin_v1,
        dest=dest,
        backend_revision=NATIVE_REVISION,
        root=ROOT,
    )
    assert method1 == "os_replace_initial"
    assert verify_backend(dest)["files"]["fyp-inference"] == m1["files"]["fyp-inference"]

    # Launch the worker binary directly from dest/fyp-inference and hold stdin open so the
    # Linux kernel holds VM_DENYWRITE on the active executable inode.
    # Redirect stderr to DEVNULL (matching NativeRuntime's log-file redirection) so llama.cpp's
    # multi-64KiB model-load logs never block on an unread stderr pipe.
    active_proc = subprocess.Popen(
        _worker_cmd(dest / "fyp-inference"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    reader_errors: list[str] = []
    reader_checks = 0
    stop_reader = threading.Event()

    def _concurrent_verifier():
        nonlocal reader_checks
        while not stop_reader.is_set():
            try:
                verify_backend(dest)
                reader_checks += 1
            except BaseException as exc:  # pragma: no cover - failure capture
                reader_errors.append(f"{type(exc).__name__}: {exc}")
                break

    verifier_thread = threading.Thread(target=_concurrent_verifier, daemon=True)
    try:
        if using_real_worker:
            assert active_proc.stdout is not None
            ready_line = active_proc.stdout.readline().decode("utf-8")
            ready_payload = json.loads(ready_line)
            assert ready_payload.get("ready") is True and ready_payload.get("context_tokens") == 512
        assert active_proc.poll() is None
        # Prove the kernel genuinely enforces ETXTBSY against in-place O_WRONLY|O_TRUNC writes
        # on the running executable's inode if someone tried the old copy2 behavior.
        proc_exe = Path(f"/proc/{active_proc.pid}/exe")
        with pytest.raises(OSError) as etxt_exc:
            os.open(str(dest / "fyp-inference"), os.O_WRONLY | os.O_TRUNC)
        assert etxt_exc.value.errno == errno.ETXTBSY
        assert proc_exe.exists()

        verifier_thread.start()
        while reader_checks < 25:
            time.sleep(0.005)

        # 1. Default atomic directory swap via renameat2(..., RENAME_EXCHANGE).
        m2, method2 = build_inference.stage_and_publish_backend(
            worker_binary=bin_v2,
            dest=dest,
            backend_revision=NATIVE_REVISION,
            root=ROOT,
        )
        assert method2 in {"renameat2_exchange", "os_replace_files"}
        if sys.platform == "linux":
            assert method2 == "renameat2_exchange"
        assert m2["files"]["fyp-inference"] != m1["files"]["fyp-inference"]
        assert verify_backend(dest)["files"]["fyp-inference"] == m2["files"]["fyp-inference"]

        # 2. Also exercise the atomic per-file os.replace fallback while a new worker holds v2 open!
        active_proc_v2 = subprocess.Popen(
            _worker_cmd(dest / "fyp-inference"),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            if using_real_worker:
                assert active_proc_v2.stdout is not None
                ready_v2 = json.loads(active_proc_v2.stdout.readline().decode("utf-8"))
                assert ready_v2.get("ready") is True
            with pytest.raises(OSError) as etxt_exc2:
                os.open(str(dest / "fyp-inference"), os.O_WRONLY | os.O_TRUNC)
            assert etxt_exc2.value.errno == errno.ETXTBSY

            m3, method3 = build_inference.stage_and_publish_backend(
                worker_binary=bin_v3,
                dest=dest,
                backend_revision=NATIVE_REVISION,
                root=ROOT,
                force_fallback=True,
            )
            assert method3 == "os_replace_files"
            assert m3["files"]["fyp-inference"] != m2["files"]["fyp-inference"]
            assert verify_backend(dest)["files"]["fyp-inference"] == m3["files"]["fyp-inference"]
        finally:
            if active_proc_v2.stdin:
                active_proc_v2.stdin.close()
            active_proc_v2.wait(timeout=5)

        time.sleep(0.03)
        stop_reader.set()
        verifier_thread.join(timeout=5)
        assert reader_errors == [], f"Concurrent verify_backend saw torn state: {reader_errors}"
        assert reader_checks >= 30

        # Active v1 worker must still be alive and functional on its unlinked-but-mapped inode!
        assert active_proc.poll() is None
        assert active_proc.stdin is not None and active_proc.stdout is not None
        if using_real_worker:
            active_proc.stdin.write(
                b'{"messages":[{"role":"user","content":"ping"}],"count_only":true}\n'
            )
            active_proc.stdin.flush()
            line = active_proc.stdout.readline().decode("utf-8")
            payload = json.loads(line)
            assert payload.get("done") is True and payload.get("context_tokens") == 512
        else:
            active_proc.stdin.write(b"ping-b903\n")
            active_proc.stdin.flush()
            assert active_proc.stdout.readline() == b"ping-b903\n"
        active_proc.stdin.close()
        active_proc.stdin = None
        assert active_proc.wait(timeout=5) == 0

        # Verify zero symlinks or staging leftovers exist.
        assert not dest.is_symlink()
        assert all(not p.is_symlink() for p in dest.iterdir())
        assert [p.name for p in tmp_path.iterdir() if ".stage-" in p.name] == []

        # Symlink destinations or symlink source binaries must be refused fail-closed.
        sym_dest = tmp_path / "symlink-dest"
        sym_dest.symlink_to(dest)
        with pytest.raises(ValueError, match="symlink"):
            build_inference.stage_and_publish_backend(
                worker_binary=bin_v3,
                dest=sym_dest,
                backend_revision=NATIVE_REVISION,
                root=ROOT,
            )
    finally:
        stop_reader.set()
        if active_proc.poll() is None:
            if active_proc.stdin:
                active_proc.stdin.close()
            active_proc.terminate()
            active_proc.wait(timeout=5)


def test_b903_release_manifests_provenance_abi_and_deterministic_archives(tmp_path: Path):
    """Dependency, attribution, and model manifests cover all locked dependencies,
    exclude libgcc_s.so.1, and deterministic tar.gz creation is byte-identical across runs.
    """
    bundle_dir = ROOT / ".local/product/bundle/personal-assistant"
    dep = generate_manifests.build_dependency_manifest(
        root=ROOT,
        bundle_dir=bundle_dir if bundle_dir.is_dir() else None,
    )
    mod = generate_manifests.build_model_manifest(root=ROOT)
    notices = generate_manifests.render_third_party_notices(dep, mod)

    assert dep["product"]["developer_toolchain_required_on_target"] is False
    assert dep["product"]["companion_assistant_runtime_required"] is False

    vendored_ids = {item["id"] for item in dep["vendored_sources"]}
    assert vendored_ids == {
        "llama_cpp_selected",
        "nlohmann_json",
        "qwen_model_templates",
        "deepseek_acp_selected",
    }
    assert all(item["companion_runtime_required"] is False for item in dep["vendored_sources"])

    # Every Python package in uv.lock has an explicit non-empty license & role.
    py_pkgs = dep["python_packages"]["packages"]
    assert dep["python_packages"]["package_count"] == len(py_pkgs) >= 30
    assert all(pkg["license"] and pkg["role"] for pkg in py_pkgs)

    # Frontend & Rust lockfiles are completely inventoried.
    assert dep["frontend_packages"]["package_count"] >= 70
    assert dep["rust_crates"]["crate_count"] >= 400
    assert set(dep["rust_crates"]["direct_dependencies"]) >= {"tauri", "reqwest", "serde", "serde_json"}

    # Model catalog pins & licenses are completely represented.
    catalog = json.loads((ROOT / "services/supervisor/src/fyp_supervisor/catalog.json").read_text())
    assert len(mod["models"]) == len(catalog["entries"]) == 6
    assert all(m["license"] == "Apache-2.0" and len(m["manifest_sha256"]) == 64 for m in mod["models"])
    assert mod["weights_bundled_in_installer"] is False

    # Host qualification contracts record FLG-048 (bubblewrap + Ubuntu AppArmor) & F404-1 (Firefox >= 128).
    contracts = dep["host_runtime_contracts"]
    assert contracts["bubblewrap_confinement"]["tracking_id"] == "FLG-048"
    assert "apparmor_restrict_unprivileged_userns" in contracts["bubblewrap_confinement"]["ubuntu_24_04_apparmor_guidance"]
    assert contracts["firefox_webdriver_bidi"]["min_major_version"] == 128

    # Notices markdown covers all 6 attribution sections.
    for marker in (
        "ggml-org/llama.cpp",
        "nlohmann/json",
        "deepseek-ai/deepseek-harness",
        "Qwen/Qwen3-Coder-Next",
        "Locked Python Dependencies",
        "Locked Desktop Frontend Dependencies",
        "Locked Rust / Tauri Carrier Dependencies",
        "Pinned Local Model Catalog Licenses",
    ):
        assert marker in notices

    if bundle_dir.is_dir():
        abi = dep["native_abi_qualification"]
        assert abi is not None
        assert abi["libgcc_s_excluded"] is True
        assert abi["bundled_libgcc_s"] == []
        assert abi["artifact_glibc_floor"] is not None
        floors = abi["component_glibc_floors"]
        assert floors["desktop_carrier"] is not None
        assert floors["frozen_supervisor"] is not None
        assert floors["native_inference_worker"] is not None

    # Prove deterministic tar.gz creation produces byte-identical archives across different filesystem mtimes/locations.
    tree_a = tmp_path / "tree_a/sample"
    tree_b = tmp_path / "tree_b/sample"
    for idx, tree in enumerate((tree_a, tree_b)):
        (tree / "bin").mkdir(parents=True)
        (tree / "NOTICES").mkdir(parents=True)
        exe = tree / "bin/app"
        exe.write_bytes(b"#!/bin/sh\necho deterministic\n")
        exe.chmod(0o755)
        doc = tree / "NOTICES/README.md"
        doc.write_text("Deterministic notice\n", encoding="utf-8")
        doc.chmod(0o644)
        # Deliberately stamp different wall-clock mtimes onto tree_a vs tree_b!
        ts = 1700000000 + idx * 99999
        os.utime(exe, (ts, ts))
        os.utime(doc, (ts, ts))
        os.utime(tree / "bin", (ts, ts))
        os.utime(tree, (ts, ts))

    arc_a = tmp_path / "out_a.tar.gz"
    arc_b = tmp_path / "out_b.tar.gz"
    sha_a = build_desktop.write_deterministic_tar_gz(tree_a, arc_a, arcname="personal-assistant", epoch=1794700800)
    sha_b = build_desktop.write_deterministic_tar_gz(tree_b, arc_b, arcname="personal-assistant", epoch=1794700800)
    assert sha_a == sha_b
    assert arc_a.read_bytes() == arc_b.read_bytes()


def test_b903_firefox_bidi_qualification_and_bwrap_apparmor_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Firefox version parser and BrowserStatus contract enforce Firefox >= 128 for WebDriver BiDi,
    and fileworks._userns_restriction_hint surfaces Ubuntu 24.04 AppArmor remediation (FLG-048).
    """
    assert browser_module.parse_firefox_version("Mozilla Firefox 156.0") == ("156.0", 156)
    assert browser_module.parse_firefox_version("Mozilla Firefox 128.4.0esr") == ("128.4.0esr", 128)
    assert browser_module.parse_firefox_version("Mozilla Firefox 115.16.0esr") == ("115.16.0esr", 115)
    assert browser_module.parse_firefox_version("unexpected output") == (None, None)

    if browser_module.FIREFOX.is_file():
        ok, ver, reason = browser_module.firefox_version_status(force=True)
        assert ok is True and ver is not None and reason is None
        store = Store(tmp_path / "profile/canonical.sqlite")
        try:
            raw_status = browser_module.Browser(store).status()
            validated = BrowserStatus(**raw_status, available=True, unavailable_reason=None)
            assert validated.firefox_version == ver
            assert validated.min_firefox_major == 128
        finally:
            store.close()

    # Simulate an outdated system Firefox (< 128) and verify Browser.available() fails closed with clear guidance.
    fake_ff = Path("/bin/sh")
    if fake_ff.exists():
        def _fake_run(argv, **kwargs):
            class _Res:
                returncode = 0
                stdout = "Mozilla Firefox 115.9.0esr\n"
                stderr = ""
            return _Res()

        monkeypatch.setattr(browser_module, "FIREFOX", fake_ff)
        monkeypatch.setattr(browser_module.subprocess, "run", _fake_run)
        ok_old, ver_old, why_old = browser_module.firefox_version_status(force=True)
        assert ok_old is False
        assert ver_old == "115.9.0esr"
        assert "128+" in str(why_old)
        avail, avail_why = browser_module.Browser.available()
        assert avail is False and "128+" in str(avail_why)
        monkeypatch.undo()
        browser_module.firefox_version_status(force=True)

    # Verify FLG-048 AppArmor hint formatting when kernel.apparmor_restrict_unprivileged_userns == 1.
    real_path_cls = fileworks.Path

    class _FakeSysctlPath:
        def __init__(self, raw: str):
            self._raw = raw

        def is_file(self) -> bool:
            return self._raw == "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"

        def read_text(self, **_kwargs) -> str:
            return "1\n"

    monkeypatch.setattr(
        fileworks,
        "Path",
        lambda p: _FakeSysctlPath(str(p)) if str(p).startswith("/proc/sys/kernel/") else real_path_cls(p),
    )
    hint = fileworks._userns_restriction_hint()
    assert "AppArmor" in hint and "user namespaces" in hint


def _make_synthetic_bundle(target_bundle: Path, *, marker: str) -> None:
    """Create a fast, hash-verified synthetic bundle exercising the real fyp_supervisor DB CLI."""
    (target_bundle / "bin").mkdir(parents=True)
    service_dir = target_bundle / "lib/Personal Assistant/service"
    native_dir = service_dir / "native"
    native_dir.mkdir(parents=True)

    desktop_bin = target_bundle / "bin/fyp-desktop"
    desktop_bin.write_text(f"#!/bin/sh\necho 'desktop-{marker}'\n", encoding="utf-8")
    desktop_bin.chmod(0o755)

    # Wrapper calls our real fyp_supervisor.__main__ so --check-db-state and --create-db-backup
    # run the exact production SQLite schema & 0600 backup logic!
    py_exe = sys.executable
    sup_src = ROOT / "services/supervisor/src"
    contracts_src = ROOT / "packages/contracts/src"
    sup_bin = service_dir / "fyp-supervisor"
    sup_bin.write_text(
        "#!/bin/sh\n"
        f'PYTHONPATH="{sup_src}:{contracts_src}" exec "{py_exe}" -m fyp_supervisor "$@"\n',
        encoding="utf-8",
    )
    sup_bin.chmod(0o755)

    worker_seed = Path("/usr/bin/true") if Path("/usr/bin/true").is_file() else Path("/bin/true")
    build_inference.stage_and_publish_backend(
        worker_binary=worker_seed,
        dest=native_dir,
        backend_revision=NATIVE_REVISION,
        root=ROOT,
    )
    generate_manifests.populate_bundle_manifests(target_bundle, root=ROOT)
    # Stamp a clear release marker file so upgrades/rollbacks prove exact active payload contents.
    (target_bundle / "NOTICES/RELEASE_MARKER.txt").write_text(marker + "\n", encoding="utf-8")
    build_desktop.write_bundle_manifest(target_bundle)


def test_b903_rootless_installer_lifecycle_upgrade_rollback_schema_guard_and_uninstall(tmp_path: Path):
    """End-to-end rootless installer test with PATH=/usr/bin:/bin:
    ABI preflight guard (FLG-020), tamper refusal, v1 install, durable SQLite state,
    v2 upgrade with automatic 0600 pre-upgrade backup, compatible rollback,
    A23 schema-downgrade fail-closed refusal + explicit --restore-backup recovery,
    and non-destructive vs --purge-data uninstall.
    """
    bundle_v1 = tmp_path / "build-v1/personal-assistant"
    bundle_v2 = tmp_path / "build-v2/personal-assistant"
    _make_synthetic_bundle(bundle_v1, marker="release-v1")
    _make_synthetic_bundle(bundle_v2, marker="release-v2")

    # Stamp GLIBC floor 2.39 into dependency-manifest.json so we can deterministically test
    # older-glibc refusal (--glibc-override 2.31) and passing host preflight (--glibc-override 2.43).
    for bdir in (bundle_v1, bundle_v2):
        dm_path = bdir / "dependency-manifest.json"
        dm = json.loads(dm_path.read_text(encoding="utf-8"))
        dm["native_abi_qualification"] = {"artifact_glibc_floor": "2.39", "libgcc_s_excluded": True}
        dm_path.write_text(json.dumps(dm, indent=2) + "\n", encoding="utf-8")
        build_desktop.write_bundle_manifest(bdir)

    arc_v1 = tmp_path / "dist/installer-v1.tar.gz"
    arc_v2 = tmp_path / "dist/installer-v2.tar.gz"
    res_v1 = build_installer.build_installer_package(
        bundle_dir=bundle_v1,
        output_archive=arc_v1,
        release_id="0.1.0-r1",
        root=ROOT,
        stage_parent=tmp_path,
    )
    # Build v1 a second time to verify full installer archive byte-reproducibility!
    arc_v1_repeat = tmp_path / "dist/installer-v1-repeat.tar.gz"
    res_v1_repeat = build_installer.build_installer_package(
        bundle_dir=bundle_v1,
        output_archive=arc_v1_repeat,
        release_id="0.1.0-r1",
        root=ROOT,
        stage_parent=tmp_path,
    )
    assert res_v1["sha256"] == res_v1_repeat["sha256"]
    assert arc_v1.read_bytes() == arc_v1_repeat.read_bytes()

    build_installer.build_installer_package(
        bundle_dir=bundle_v2,
        output_archive=arc_v2,
        release_id="0.1.0-r2",
        root=ROOT,
        stage_parent=tmp_path,
    )

    ext_v1 = tmp_path / "ext-v1"
    ext_v2 = tmp_path / "ext-v2"
    ext_v1.mkdir()
    ext_v2.mkdir()
    subprocess.run(["tar", "-xzf", str(arc_v1), "-C", str(ext_v1)], check=True)
    subprocess.run(["tar", "-xzf", str(arc_v2), "-C", str(ext_v2)], check=True)
    inst_v1 = ext_v1 / "personal-assistant-installer/install.sh"
    inst_v2 = ext_v2 / "personal-assistant-installer/install.sh"

    clean_env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "fake-home"), "LANG": "C.UTF-8"}
    (tmp_path / "fake-home").mkdir()
    prefix = tmp_path / "prefix"
    state_dir = tmp_path / "state"
    xdg_data = tmp_path / "xdg-data"
    xdg_cfg = tmp_path / "xdg-config"

    # 1. ABI preflight refusal on simulated older-glibc host (FLG-020).
    abi_fail = subprocess.run(
        ["/bin/sh", str(inst_v1), "install", "--prefix", str(prefix), "--state-dir", str(state_dir), "--glibc-override", "2.31"],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert abi_fail.returncode == 10
    assert "FLG-020" in abi_fail.stderr and "GLIBC_2.39+" in abi_fail.stderr
    assert not (prefix / "lib/personal-assistant").exists()

    # 2. Tampered payload refusal before activation.
    tampered_dir = tmp_path / "ext-tampered"
    shutil.copytree(ext_v1 / "personal-assistant-installer", tampered_dir)
    (tampered_dir / "payload/personal-assistant/NOTICES/RELEASE_MARKER.txt").write_text("CORRUPTED\n", encoding="utf-8")
    tamper_fail = subprocess.run(
        ["/bin/sh", str(tampered_dir / "install.sh"), "install", "--prefix", str(prefix), "--glibc-override", "2.43"],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert tamper_fail.returncode == 11
    assert "SHA-256 integrity verification failed" in tamper_fail.stderr
    assert not (prefix / "lib/personal-assistant/current").exists()

    # 3. Clean v1 installation without developer toolchain in PATH.
    ok_v1 = subprocess.run(
        [
            "/bin/sh",
            str(inst_v1),
            "install",
            "--prefix",
            str(prefix),
            "--state-dir",
            str(state_dir),
            "--xdg-data-home",
            str(xdg_data),
            "--xdg-config-home",
            str(xdg_cfg),
            "--glibc-override",
            "2.43",
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    install_v1_json = json.loads(ok_v1.stdout)
    assert install_v1_json["installed"] is True
    assert install_v1_json["release_id"] == "0.1.0-r1"
    assert install_v1_json["background_service_auto_enabled"] is False
    assert (prefix / "bin/personal-assistant").is_file()
    assert (prefix / "bin/personal-assistant-ctl").is_file()
    assert (xdg_data / "applications/personal-assistant.desktop").is_file()
    assert (xdg_cfg / "systemd/user/personal-assistant-supervisor.service").is_file()
    # Native backend directory inside active release must NOT be a symlink!
    active_native = (prefix / "lib/personal-assistant/current").resolve() / "lib/Personal Assistant/service/native"
    assert active_native.is_dir() and not active_native.is_symlink()
    assert verify_backend(active_native)["backend_revision"] == NATIVE_REVISION

    launch_out_v1 = subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip()
    assert launch_out_v1 == "desktop-release-v1"

    # 4. Create durable user profile state in canonical.sqlite at current SCHEMA_VERSION.
    store = Store(state_dir / "canonical.sqlite")
    store.set_setting("assistant_name", "B903PreservedAssistant")
    store.close()

    # 5. Upgrade in-place to v2 (0.1.0-r2): preserves previous slot + writes 0600 pre-upgrade backup.
    ok_v2 = subprocess.run(
        [
            "/bin/sh",
            str(inst_v2),
            "install",
            "--prefix",
            str(prefix),
            "--state-dir",
            str(state_dir),
            "--xdg-data-home",
            str(xdg_data),
            "--xdg-config-home",
            str(xdg_cfg),
            "--glibc-override",
            "2.43",
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    install_v2_json = json.loads(ok_v2.stdout)
    assert install_v2_json["release_id"] == "0.1.0-r2"
    assert install_v2_json["previous_release_id"] == "0.1.0-r1"
    assert subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip() == "desktop-release-v2"

    pre_backups = sorted(state_dir.glob("canonical.sqlite.pre-upgrade-0.1.0-r1-to-0.1.0-r2-*"))
    assert len(pre_backups) == 1
    assert (pre_backups[0].stat().st_mode & 0o777) == 0o600

    # User profile data survives upgrade intact!
    store_after_up = Store(state_dir / "canonical.sqlite")
    assert store_after_up.setting("assistant_name") == "B903PreservedAssistant"
    store_after_up.close()

    # 6. Compatible rollback (0.1.0-r2 -> 0.1.0-r1) succeeds cleanly!
    ctl = prefix / "bin/personal-assistant-ctl"
    rb_ok = subprocess.run(["/bin/sh", str(ctl), "rollback"], env=clean_env, capture_output=True, text=True, check=True)
    rb_json = json.loads(rb_ok.stdout)
    assert rb_json["rolled_back"] is True and rb_json["active_release"] == "0.1.0-r1"
    assert subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip() == "desktop-release-v1"

    # 7. A23 Schema-downgrade guard: switch back to v2, simulate schema migration to SCHEMA_VERSION + 1,
    # and prove rollback to v1 fails closed until --restore-backup is explicitly supplied!
    subprocess.run(["/bin/sh", str(ctl), "rollback"], env=clean_env, capture_output=True, text=True, check=True)
    assert subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip() == "desktop-release-v2"

    with sqlite3.connect(state_dir / "canonical.sqlite") as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        conn.commit()

    rb_refused = subprocess.run(["/bin/sh", str(ctl), "rollback"], env=clean_env, capture_output=True, text=True)
    assert rb_refused.returncode == 20
    assert "A23 schema-downgrade guard" in rb_refused.stderr
    # Active release was NOT switched on refused rollback!
    assert subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip() == "desktop-release-v2"

    # Explicit --restore-backup parks the newer DB safely (0600) and completes rollback to 0.1.0-r1!
    rb_restored = subprocess.run(
        ["/bin/sh", str(ctl), "rollback", "--restore-backup", str(pre_backups[0])],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    rb_restored_json = json.loads(rb_restored.stdout)
    assert rb_restored_json["rolled_back"] is True
    assert rb_restored_json["active_release"] == "0.1.0-r1"
    assert subprocess.check_output([str(prefix / "bin/personal-assistant")], env=clean_env, text=True).strip() == "desktop-release-v1"

    parked_dbs = list(state_dir.glob("canonical.sqlite.parked-before-rollback-*"))
    assert len(parked_dbs) == 1
    assert (parked_dbs[0].stat().st_mode & 0o777) == 0o600
    assert ( (state_dir / "canonical.sqlite").stat().st_mode & 0o777 ) == 0o600

    restored_store = Store(state_dir / "canonical.sqlite")
    assert restored_store.setting("assistant_name") == "B903PreservedAssistant"
    restored_store.close()

    # 8. Clean uninstall preserves user profile data by default, and purges only with --purge-data.
    uninst_keep = subprocess.run(["/bin/sh", str(ctl), "uninstall"], env=clean_env, capture_output=True, text=True, check=True)
    uninst_keep_json = json.loads(uninst_keep.stdout)
    assert uninst_keep_json["uninstalled"] is True and uninst_keep_json["user_data_purged"] is False
    assert not (prefix / "bin/personal-assistant").exists()
    assert not (prefix / "lib/personal-assistant").exists()
    assert not (xdg_data / "applications/personal-assistant.desktop").exists()
    assert not (xdg_cfg / "systemd/user/personal-assistant-supervisor.service").exists()
    assert (state_dir / "canonical.sqlite").is_file()

    # Reinstall and verify --purge-data removes state_dir when requested by the owner.
    subprocess.run(
        [
            "/bin/sh",
            str(inst_v1),
            "install",
            "--prefix",
            str(prefix),
            "--state-dir",
            str(state_dir),
            "--xdg-data-home",
            str(xdg_data),
            "--xdg-config-home",
            str(xdg_cfg),
            "--glibc-override",
            "2.43",
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    uninst_purge = subprocess.run(
        ["/bin/sh", str(prefix / "bin/personal-assistant-ctl"), "uninstall", "--purge-data"],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(uninst_purge.stdout)["user_data_purged"] is True
    assert not state_dir.exists()
