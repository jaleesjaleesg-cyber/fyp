# Milestone 9 (`B903`) Implementation & Verification Results

**Date:** 15 November 2026  
**Run ID:** `run_20261114T224845Z_antigravity_b903`  
**Completed Task:** `B903` (`Done`; `44/49` core B-tasks `Done`)  
**Schema Version:** `v19` (unchanged; read-only `--check-db-state` & atomic `0600` `--create-db-backup` added to `fyp-supervisor`)

---

## 1. Delivered Capabilities

### 1.1 Staged Atomic Native Backend Publication & `dir_fd` Snapshot Isolation (`FLG-028`, `FLG-093`)
- **[scripts/build_inference.py](../../scripts/build_inference.py)**:
  - Replaced direct in-place `copy2` into `.local/native/backend/` with `stage_and_publish_backend(...)`: stages `fyp-inference`, optional `fyp-inference-cpu`, upstream license/notice files, and `backend.json` inside a sibling `.stage-<pid>-<hex>` directory (`O_CREAT | O_EXCL | O_NOFOLLOW` + `os.fsync`), verifies every SHA-256 digest via `verify_staged_backend(...)` before touching `dest`, and publishes via Linux `renameat2(..., RENAME_EXCHANGE)` (`SYS_renameat2 = 316` on `x86_64`), retiring the old directory without unlinking or truncating active worker inodes (`0` symlinks, `0` `ETXTBSY`).
  - Pre-stages and `fsync`s all sibling `.tmp-*` files before running back-to-back `os.replace(...)` (`backend.json` last) when falling back to `os_replace_files` on filesystems lacking `RENAME_EXCHANGE`.
- **[services/supervisor/src/fyp_supervisor/native_runtime.py](../../services/supervisor/src/fyp_supervisor/native_runtime.py) (`FLG-093`)**:
  - Hardened `verify_backend(home)` to open `home` with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` (`dir_fd`) and open every backend file relative to `dir_fd` with `O_NOFOLLOW` + `S_ISREG` checks, eliminating symlink TOCTOU races and retrying cleanly if `os.lstat(home).st_ino` swapped (`RENAME_EXCHANGE` + concurrent `rmtree`) or `backend.json` settled during an `os_replace_files` fallback, while still failing closed immediately on genuine missing or tampered files.
  - Verified against a live `fyp-inference` worker holding `qwen3:1.7b` open (`errno.ETXTBSY` confirmed on `O_WRONLY | O_TRUNC`, `0` reader errors, active worker continues answering `count_only` requests after two consecutive replacements) plus `40` consecutive tight-loop alternating `RENAME_EXCHANGE` / `os_replace_files` swaps (`0` errors).

### 1.2 Reproducible Linux `x86_64` Portable & Rootless Installer Packages (`R01`, `A01`, `A02`, `A23`)
- **[scripts/build_desktop.py](../../scripts/build_desktop.py)** and **[scripts/build_installer.py](../../scripts/build_installer.py)**:
  - Deterministic `.tar.gz` writer (`SOURCE_DATE_EPOCH = 1794700800`, `PAX_FORMAT`, sorted archive members, `uid=0/gid=0/uname=""/gname=""`, `gzip.GzipFile(mtime=0)`).
  - `python3 scripts/build_installer.py --skip-desktop-build --verify-reproducible` builds `.local/product/personal-assistant-installer-linux-x86_64.tar.gz` (`33,842,942` bytes) twice in independent staging directories and verified **identical SHA-256** (`41b5943c296ba03afb1faa382d416997bea50e98f27e052d0ffe8bcea3de9311`).
- **[deploy/linux/install.sh](../../deploy/linux/install.sh)**, **[deploy/linux/README.md](../../deploy/linux/README.md)**, desktop entry, SVG icon, and user unit:
  - Pure POSIX `/bin/sh` rootless installer and lifecycle CLI (`personal-assistant-ctl`) requiring zero developer toolchains (`python`, `node`, `npm`, `rustc`, `cargo`, `cmake`, `g++`, `ollama`) on target hosts.
  - Supports `preflight`, `verify`, `install`, `status`, `rollback` (`--restore-backup <file>`), `enable-service`, `disable-service`, and `uninstall` (`--purge-data`).
  - Installs `personal-assistant-supervisor.service` **disabled by default** (`background_service_auto_enabled: false`, `R11`/`B603`).
  - Creates an atomic `0600` pre-upgrade SQLite snapshot (`fyp-supervisor --state <dir> --create-db-backup ...`) during version upgrades and refuses schema downgrades fail-closed (`exit 20`) during `rollback` unless `--restore-backup` restores a compatible `0600` pre-upgrade snapshot (`A23`).

### 1.3 Third-Party Attribution, Dependency/ABI (`FLG-020`), Bubblewrap (`FLG-048`), Firefox BiDi (`F404-1`) & Model Manifests (`R14`)
- **[scripts/generate_release_manifests.py](../../scripts/generate_release_manifests.py)**:
  - Generates and embeds `NOTICES/` ([THIRD_PARTY_NOTICES.md](../product/THIRD_PARTY_NOTICES.md) + verbatim upstream licenses), `dependency-manifest.json` ([b903-dependency-manifest.json](evidence/b903-dependency-manifest.json)), and `model-manifest.json` ([b903-model-manifest.json](evidence/b903-model-manifest.json)) across `35` Python packages (`uv.lock`), `81` frontend packages (`package-lock.json`), `450` Rust crates (`Cargo.lock`), `4` vendored source components (`llama.cpp`, `nlohmann/json`, `OpenJarvis`, `DeepSeek Harness`), and `6` Apache-2.0 GGUF catalog models.
  - Records exact `readelf --version-info` ELF symbol floors (`FLG-020`): `fyp-desktop` `GLIBC_2.39`, `fyp-supervisor` `GLIBC_2.14` (`libpython3.11.so.1.0` `GLIBC_2.17`), `fyp-inference` `GLIBC_2.43` / `GLIBCXX_3.4.32` / `CXXABI_1.3.15` (`artifact_glibc_floor = "2.43"` on Fedora 44; `libgcc_s.so.1` strictly excluded). Older-glibc hosts fail closed in `./install.sh preflight` (`exit 10`) before modifying any files; cross-distro baseline support is documented for the `B905` platform matrix.
- **[services/supervisor/src/fyp_supervisor/browser.py](../../services/supervisor/src/fyp_supervisor/browser.py)** & **[fileworks.py](../../services/supervisor/src/fyp_supervisor/fileworks.py)**:
  - Qualified host Firefox WebDriver BiDi floor (`MIN_FIREFOX_MAJOR = 128`; verified against Fedora 44 `Mozilla Firefox 156.0`) and exposed `firefox_version` + `min_firefox_major` on `BrowserStatus`.
  - Added Ubuntu 24.04+ AppArmor unprivileged user-namespace diagnostics (`/proc/sys/kernel/apparmor_restrict_unprivileged_userns` and `/proc/sys/kernel/unprivileged_userns_clone`, `FLG-048`) to both `fileworks.py` and `install.sh preflight`.

---

## 2. Verification Summary

Machine-readable summary: [m9-b903-verification.json](evidence/m9-b903-verification.json).

1. **Source-Reuse Boundary & Contract Parity**: `37` production Python files scanned, `0` findings; JSON Schema and generated TypeScript contracts in sync.
2. **Automated Suites**:
   - Foundation pytest: **`524 passed, 5 skipped, 0 failed`** (including `4/4` in [test_b903_installer_packaging.py](../../tests/foundation/test_b903_installer_packaging.py)).
   - Frontend Node 24 suite: **`30/30 passed`**; `tsc --noEmit && vite build`: **`0` errors**.
   - M0 regressions: **`32/32 passed`**.
   - Rust Tauri bridge (`cargo test --locked`): **`5/5 passed`**.
3. **Offline Packaged Smokes (`bwrap --unshare-net`, `PATH=/usr/bin:/bin`, source & `.local/dev` hidden)**:
   - Portable preview (`sha256: 8947a6f1d3390922e6e22911a23e8025713d6d8604ce6ac59d185bf45ba08d61`, `33,827,068` bytes, `58` verified files): **`passed: true`** ([m9-b903-desktop-smoke-no-model.json](evidence/m9-b903-desktop-smoke-no-model.json)).
   - Rootless installer (`--from-installer`, `sha256: 41b5943c296ba03afb1faa382d416997bea50e98f27e052d0ffe8bcea3de9311`, `33,842,942` bytes, `installed_via_rootless_installer: true`, real `qwen3:1.7b` weights): **`passed: true`** ([m9-b903-installer-smoke.json](evidence/m9-b903-installer-smoke.json) — `runtime_probe_seconds: 4.175`, `tool_probe_seconds: 4.671`, `chat_reply_seconds: 11.327`, all UI, encryption, and secret-absence assertions `true`).
4. **Clean Fresh-Source Verification**: `python3 scripts/check_fresh_source.py` -> **`passed: true`** (`507 passed, 22 skipped` foundation + `30/30` frontend + `32/32` M0; [fresh-source-check.json](evidence/fresh-source-check.json)).

---

## 3. Remaining Release Blockers (`B904` / `B905`)

- **`B801`–`B803` (Live Cloud VMs)**: Engineering, diagnostics, and deterministic suites are complete; awaiting existing SSH-reachable Google Cloud Compute Engine (`FYP_LIVE_GCP_ENV`) and Microsoft Azure (`FYP_LIVE_AZURE_ENV`, `IDEA-006`) Linux VMs before full `B904`/`B905` release acceptance.
- **`F404-1` (Interactive Browser Sign-In & `FLG-066`)**: Awaiting owner disposable `https://` test-account sign-in via `Tools → Browser → Open to sign in` plus `FLG-066` trace/approval-card account-label wiring.
- **`F404-2` (Optional Authenticated Connector)**: Awaiting owner selection of a target account service + disposable test account.
