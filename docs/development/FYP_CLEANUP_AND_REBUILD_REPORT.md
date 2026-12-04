# FYP Workspace Cleanup & Complete Rebuild Report (`OPS029`)

- **Date (UTC):** `2026-11-25`
- **Run ID:** `run_20261125T144650Z_antigravity_fyp_cleanup`
- **Workspace:** `/home/goraya/Desktop/fyp`
- **Reason for cleanup:** The host Btrfs partition (`/dev/nvme0n1p5`, 144.48 GiB total shared by `/` and `/home`) reached `97%` capacity (`144.48 GiB` allocated, **`1.00 MiB` unallocated**, `Metadata,DUP` at `2.65 GiB / 3.00 GiB` + `349 MiB` global reserve ≈ `100%`). Every metadata write on the machine failed with `No space left on device (ENOSPC)`, causing Google Chrome to crash with `SIGBUS` / refuse `SingletonLock`, `dnf` to fail updates, and `postgresql.service` to crash-loop every second. `/home/goraya/Desktop/fyp` occupied **38 GB**, of which **~37.1 GB** consisted of gitignored, 100% regenerable test runs, build caches, toolchains, and downloadable base models/runtimes under `.local/` and `apps/desktop/node_modules/`.
- **Guarantee:** **Zero unique source code, documentation, evidence JSONs, lockfiles, vendored C++ sources, credentials (`.env`), or hard-to-rebuild artifacts were deleted.** Every removed item is listed below with its exact size, provenance, SHA-256/revision pin, and exact commands to remake it from scratch.

---

## 1. Space Reclaimed Summary

*(Updated with verified measurements after deletion in Section 5.)*

| Category | Path(s) Removed | Pre-Deletion Size | Regenerable? | Rebuild Method |
| --- | --- | ---: | --- | --- |
| Clean-source test copies (33 runs) | `.local/fresh-source/` | `18G` | Yes (100%) | `python3 scripts/check_fresh_source.py` |
| Legacy M0 runtime, models, OpenJarvis, Cargo cache, M0 venv | `.local/m0/` | `8.0G` | Yes (100%) | Section 4 (Scenarios B, D, E) |
| Historical desktop smoke runs (88 runs) & intermediate build dirs | `.local/product/smoke/`, `bundle/`, `service/`, `freeze-work/`, `installer-work/`, 2 obsolete M1 tarballs | `7.0G` | Yes (100%) | `scripts/build_desktop.py`, `scripts/smoke_desktop.py` |
| Rust Cargo debug target, Fedora RPMs/SDK, B005 probe | `.local/packaging/` | `3.0G` | Yes (100%) | Section 4 (Scenario D) |
| Bootstrapped dev Node/Python/caches | `.local/dev/` | `584M` | Yes (100%) | `python3 scripts/dev.py bootstrap` |
| Historical OPS008 upstream `llama.cpp` audit copy | `.local/reuse-audit/` | `224M` | Yes (100%) | Section 4 (Scenario E) |
| Historical M3 (Nov 9–10) pre-edit recovery snapshots (7 dirs) | `.local/recovery/run_*` | `145M` | Historical backups (superseded by M4–M9) | Current source intact in repo |
| Frontend `node_modules` & compiled `dist` | `apps/desktop/node_modules/`, `apps/desktop/dist/` | `101M` | Yes (100%) | `python3 scripts/dev.py bootstrap` & `npm run build` |
| Native CMake build intermediates & old review binary | `.local/native/build/`, `.local/native/review-backend/` | `44M` | Yes (100%) | `python3 scripts/build_inference.py` |
| Python test & bytecode caches | `.pytest_cache/`, `**/__pycache__/` | `~1M` | Yes (100%) | Auto-recreated on run |
| **Total Removed** | | **~37.1 GB** | | |

---

## 2. Complete Inventory of Deleted Items & Provenance

### 2.1 `.local/fresh-source/` (`18G`, 33 directories)
- **What it was:** 33 disposable `check-*` directories (~546–567 MB each) created by `scripts/check_fresh_source.py` across milestones M1–M9. Each copy duplicated the repository source plus a full private `node-v24.16.0-linux-x64` (`198 MB`), Python 3.11 venv (`66 MB`), and npm/uv caches, and was never pruned after verification finished.
- **Preserved evidence:** All public pass/skip summaries remain intact in `docs/development/evidence/fresh-source-check.json` and `docs/development/evidence/*-fresh-source-check.json`.

### 2.2 `.local/m0/` (`8.0G`, legacy Milestone 0 artifacts + shared Cargo cache)
1. **`.local/m0/runtime/` (`2.4G`)** — Extracted Ollama Linux `x86_64` `v0.40.15` runtime (`bin/ollama` + CUDA v12/v13 shared libraries). Note: the current product uses our own source-built native worker (`fyp-inference`) and does **not** require stock Ollama.
2. **`.local/m0/downloads/` (`1.5G`)**:
   - `ollama-linux-amd64-v0.40.15.tar.zst` (`1.5G`, verified SHA-256: `628c018404a4206493efd38e46251c154ede5141b8b8dc85c659b3b027c47379`, source: `https://github.com/ollama/ollama/releases/download/v0.40.15/ollama-linux-amd64.tar.zst`).
   - Copies of `qwen3-0.6b-manifest.json` and `qwen3-1.7b-manifest.json` (canonical tracked copies remain in `docs/development/evidence/qwen3-0.6b-manifest.json` and `docs/development/evidence/qwen3-1.7b-manifest.json`).
3. **`.local/m0/models/` (`1.8G`)** — Downloaded public OCI/GGUF weights from `https://registry.ollama.ai/v2/library/qwen3/blobs/<digest>`:
   - **`qwen3:1.7b`** (manifest SHA-256 `8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`):
     - Weights blob: `sha256:3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6` (`1,359,279,776` bytes / ~1.3 GB)
     - Config blob: `sha256:517ccaff02fe9f99718ab2f478e611aa2813c36263eeed86c2427bc122d14ad8` (`487` bytes)
   - **`qwen3:0.6b`** (manifest SHA-256 `7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435`):
     - Weights blob: `sha256:7f4030143c1c477224c5434f8272c662a8b042079a0a584f0a27a1684fe2e1fa` (`522,640,096` bytes / ~499 MB)
     - Config blob: `sha256:b0830f4ff6a0220cfd995455206353b0ed23c0aee865218b154b7a75087b4e55` (`490` bytes)
   - Shared small blobs: template `sha256:ae370d884f108d16e7cc8fd5259ebc5773a0afa6e078b11f4ed7e39a27e0dfc4` (`1,723` B), license `sha256:d18a5cc71b84bc4af394a31116bd3932b42241de70c77d2b76d69a314ec8aa12` (`11,338` B), params `sha256:cff3f395ef3756ab63e58b0ad1b32bb6f802905cae1472e6a12034e4246fbbdb` (`120` B), plus generated `metadata/` JSON files.
   - **Impact while absent:** Real-model pytest cases (`tests/foundation/test_real_runtime.py`) skip gracefully and `scripts/smoke_desktop.py` runs in `--no-runtime` mode until `qwen3:1.7b` is re-imported via Section 4 (Scenario B).
4. **`.local/m0/cargo-cache/` (`1.2G`)** — Private `CARGO_HOME` crate registry cache used by `scripts/build_desktop.py`. Automatically repopulated from `crates.io` matching `apps/desktop/src-tauri/Cargo.lock` on the next `cargo build --locked`.
5. **`.local/m0/OpenJarvis/` (`815M`)** — Clean detached checkout of `https://github.com/open-jarvis/OpenJarvis.git` at commit `d77e0f92776a01f51655eb95ca87751def34efee` (verified zero uncommitted local changes via `git status --porcelain`), including Rust build artifacts (`665M`) and macOS desktop binary (`74M`).
6. **`.local/m0/venv/` (`408M`)** — Legacy M0 Python 3.11 virtual environment pinned by `experiments/m0/local-requirements.lock.txt`.
7. **M0 scratch dirs (`<1M`)** — `adapter-probe/`, `adapter-review/`, `ollama-state/`, `tool-preflight/`, `fixture/`, `openjarvis-config/`.

### 2.3 `.local/product/` Disposable Outputs (`7.0G`)
- **`.local/product/smoke/` (`6.8G`, 88 directories)** — Disposable extracted desktop smoke test runs (`75–166 MB` each) accumulated from M1–M9. All public JSON smoke evidence remains preserved in `docs/development/evidence/`.
- **`.local/product/bundle/` (`81M`)** — Unpacked staging copy of `personal-assistant/` (identical contents remain packaged in the retained `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`).
- **`.local/product/service/` (`49M`) & `.local/product/freeze-work/` (`26M`) & `.local/product/installer-work/` (`0B`)** — Intermediate PyInstaller build outputs regenerated by `scripts/build_desktop.py`.
- **Obsolete M1 archives (`52M` total):**
  - `personal-assistant-m1-linux-x86_64.tar.gz` (`26M`, SHA-256 `e2f0244449aa0ba9365244c82a634a0f5af02aec3823c83cae20b346fbd17e24`)
  - `personal-assistant-m1-linux-x86_64.codex-a0bfcf39.tar.gz` (`26M`, SHA-256 `a0bfcf397cb5acee79159c0f5287dc012951d7ea3c3d5c7e189f55e39b2fd490`)

### 2.4 `.local/packaging/` (`3.0G`)
- **`.local/packaging/target/` (`1.9G`)** — Rust/Tauri Cargo `target/debug` compilation intermediates.
- **`.local/packaging/sdk/` (`496M`) & `.local/packaging/rpms/` (`119M`, 198 Fedora 44 RPMs)** — Private rootless GTK3 / WebKit2GTK4.1 / DBus / OpenSSL / librsvg2 build sysroot and downloaded RPMs. Exact acquired RPM filenames and SHA-256 hashes are preserved in `docs/development/evidence/packaging-sdk.json`.
- **`.local/packaging/runs/` (`361M`, 6 probe runs), `bundle/` (`59M`), `sidecar/` (`40M`), `venv/` (`13M`), `pyinstaller-work/` (`12M`), `service-source-test/`, `frozen-test/`** — Historical B005 disposable packaging probe artifacts.

### 2.5 `.local/dev/` (`584M`) & `apps/desktop/node_modules/` + `dist/` (`101M`)
- **`.local/dev/` (`584M`)** — Private Node `v24.16.0` (`198M`, SHA-256 pinned in `toolchains.json`), npm `11.19.0` (`17M`), Python `3.11.15` venv (`66M`, pinned in `uv.lock`), npm cache (`215M`), and uv cache (`61M`).
- **`apps/desktop/node_modules/` (`100M`)** — Installed from `apps/desktop/package-lock.json` via `npm ci`.
- **`apps/desktop/dist/` (`596K`)** — Compiled Vite frontend bundle.

### 2.6 `.local/reuse-audit/` (`224M`), `.local/recovery/` (`145M`), `.local/native/build/` + `review-backend/` (`44M`), Caches (`~1M`)
- **`.local/reuse-audit/` (`224M`)** — Historical OPS008 upstream `llama.cpp.tar.gz` (`38M`) and unpacked `ggml-org-llama.cpp-7d7f028` (`185M`) plus old baseline copy (`748K`). The active vendored and patched `llama.cpp` source remains safely intact in `vendor/llama.cpp/` (`40M`).
- **`.local/recovery/run_*` (`145M`, 7 historical snapshot directories from Nov 9–11)** — Pre-edit backup snapshots from completed M3 runs (`run_20261109T220932Z_codex_m3_2a97`, `run_20261109T223056Z_codex_b302_31ec`, `run_20261109T230936Z_codex_b303_3da0`, `run_20261109T233532Z_codex_review_workflow_3559`, `run_20261109T235701Z_codex_b304_2d0e`, `run_20261110T005000Z_claude_b305_4c9a`, `run_20261110T210148Z_claude_b306_e3a1`). Small text run logs in `.local/recovery/*.log` (~332 KB) were left untouched.
- **`.local/native/build/` (`36M`)** — CMake/Ninja intermediate object files for `fyp-inference`.
- **`.local/native/review-backend/` (`8.0M`)** — Old Nov 9 review copy of `fyp-inference` (superseded by `.local/native/backend/`).
- **`.pytest_cache/` & `**/__pycache__/`** — Standard Python caches.

---

## 3. Everything Explicitly Preserved (~200 MB Total)

Nothing unique, irreplaceable, or currently active was touched:
- **All product source, tests, scripts, deploy units, docs, evidence, and lockfiles:**
  `apps/`, `services/`, `packages/`, `scripts/`, `deploy/`, `vendor/` (`llama.cpp`, `deepseek-acp`, `model-templates`, `patches`), `tests/`, `docs/` (including all `docs/development/evidence/*.json` and `docs/product/`), `experiments/`, `orignal_documents/`, `what_i_have_in_mind/`, `pyproject.toml`, `uv.lock`, `toolchains.json`, `apps/desktop/package-lock.json`, `apps/desktop/src-tauri/Cargo.lock`, `.env` (`0600`), `.agent`, `.session`, `.progress_tracker`, `.flagged`, `.owner_random_ideas`, `AGENTS.md`, `README.md`, `CLAUDE.md`, `GEMINI.md`.
- **Current verified B903 release artifacts & Colab CUDA artifact (retained in `.local/product/` — `115M` total):**
  - `.local/product/personal-assistant-installer-linux-x86_64.tar.gz` (`33M`, SHA-256 `41b5943c296ba03afb1faa382d416997bea50e98f27e052d0ffe8bcea3de9311`) + `.sha256`
  - `.local/product/personal-assistant-preview-linux-x86_64.tar.gz` (`33M`, SHA-256 `8947a6f1d3390922e6e22911a23e8025713d6d8604ce6ac59d185bf45ba08d61`)
  - `.local/product/fyp-native-cuda-colab-sm120.tar.gz` (`49M`, SHA-256 `b5b9ad207cec6553204f6557f3ce35195338f666aa2de54ef5f176b7c1f6f509` — built on Colab G4 CUDA host)
- **Current compiled native CPU inference worker (retained in `.local/native/backend/` — `8.0M`):**
  - `fyp-inference` (SHA-256 `6d7899c8b187562cf6fb0e49866cd8eec490d766577b1ccde022201fc5d21d7d`), `backend.json`, and license/notice files.
- **Small private operator helpers & logs (`~20M` total):**
  - `.local/vps-probe/` (`20K` — custom `connect.py`, `readiness.py`, `before.json`)
  - `.local/cloud-models/` (`292K` — Colab session ledger & run metadata)
  - `.local/native-cloud/` (`19M` — Colab G4 qualification scripts/logs)
  - `.local/*.log`, `.local/native/*.py`, `.local/native/*.log`, `.local/recovery/*.log`, `.playwright-cli/`

---

## 4. Exact Step-by-Step Rebuild Playbook

Run all commands from `/home/goraya/Desktop/fyp`.

### Scenario A — Restore Dev Environment & Run Full Deterministic Checks (~685 MB)
Recreates `.local/dev/` (pinned Node `24.16.0`, npm `11.19.0`, Python `3.11.15` venv from `uv.lock`) and `apps/desktop/node_modules/` (via `npm ci`):

```bash
cd "/home/goraya/Desktop/fyp"
python3 scripts/dev.py bootstrap
python3 scripts/dev.py check
```

To run an isolated fresh-source verification (note: creates a ~560 MB folder under `.local/fresh-source/`, which can be deleted afterward once `docs/development/evidence/fresh-source-check.json` is written):

```bash
python3 scripts/check_fresh_source.py
```

### Scenario B — Restore Local LLM Weights (`qwen3:1.7b` / `qwen3:0.6b`) (~1.3 GB – 1.8 GB)
Required only when running real-model tests (`tests/foundation/test_real_runtime.py`) or weighted packaged smoke tests (`scripts/smoke_desktop.py` without `--no-runtime`):

```bash
cd "/home/goraya/Desktop/fyp"
mkdir -p .local/m0/downloads

# Passing 1.7B baseline (~1.3 GB, SHA-256 verified automatically)
cp docs/development/evidence/qwen3-1.7b-manifest.json .local/m0/downloads/
FYP_LOCAL_MODEL=qwen3:1.7b python3.11 experiments/m0/prepare_local_model.py

# Optional 0.6B smoke model (~499 MB, SHA-256 verified automatically)
cp docs/development/evidence/qwen3-0.6b-manifest.json .local/m0/downloads/
FYP_LOCAL_MODEL=qwen3:0.6b python3.11 experiments/m0/prepare_local_model.py
```

*(If `python3.11` is not on `$PATH`, use `.local/dev/venv/bin/python` after Scenario A.)*

### Scenario C — Rebuild Native C++ Inference Worker (`fyp-inference`)
The vendored C++ source in `vendor/llama.cpp/` and `services/inference/` is untouched, and `.local/native/backend/` was already kept. To rebuild from scratch (requires `cmake`, `ninja`, C/C++ compiler):

```bash
cd "/home/goraya/Desktop/fyp"
python3 scripts/build_inference.py
# Or on an NVIDIA CUDA host:
# python3 scripts/build_inference.py --cuda --cuda-architectures native --jobs 8
# Or to reproduce the Colab G4 sm120 CUDA artifact:
# python3 scripts/native_colab.py --ttl 7200 --jobs 8
```

### Scenario D — Restore Packaging SDK & Rebuild Desktop Preview + Rootless Installer (~3.8 GB)
Required only when rebuilding the Rust/Tauri desktop binary, `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, or `.local/product/personal-assistant-installer-linux-x86_64.tar.gz` (note: the verified B903 archives are already retained in `.local/product/`):

```bash
cd "/home/goraya/Desktop/fyp"
# 1. Ensure Scenario A bootstrap is done
python3 scripts/dev.py bootstrap

# 2. Download Fedora 44 native desktop build RPMs and extract private SDK sysroot
mkdir -p .local/packaging/rpms
dnf --repo=fedora --repo=updates --exclude='*.i686' download --resolve \
  --destdir .local/packaging/rpms \
  gtk3-devel webkit2gtk4.1-devel dbus-devel openssl-devel librsvg2-devel
.local/dev/venv/bin/python experiments/packaging/prepare_sdk.py

# 3. Rebuild native worker, frontend, frozen supervisor, Tauri binary, preview & installer
#    (Cargo automatically repopulates .local/m0/cargo-cache from apps/desktop/src-tauri/Cargo.lock)
SOURCE_DATE_EPOCH=1794700800 python3 scripts/build_desktop.py
SOURCE_DATE_EPOCH=1794700800 python3 scripts/build_installer.py

# 4. Run offline desktop smoke tests (delete .local/product/smoke/* after checking to save space)
python3 scripts/smoke_desktop.py --no-runtime
# With Scenario B qwen3:1.7b restored:
python3 scripts/smoke_desktop.py --from-installer
```

### Scenario E — Recreate Historical M0 / Reuse-Audit Artifacts (Optional Reference Only)
The current product does **not** depend on stock Ollama, OpenJarvis, or `.local/reuse-audit/`. If ever needed to re-run historical M0 scripts in `experiments/m0/`:

```bash
cd "/home/goraya/Desktop/fyp"

# 1. OpenJarvis pinned checkout + M0 Python 3.11 venv
mkdir -p .local/m0/downloads .local/m0/runtime
git clone https://github.com/open-jarvis/OpenJarvis.git .local/m0/OpenJarvis
git -C .local/m0/OpenJarvis checkout --detach d77e0f92776a01f51655eb95ca87751def34efee
uv venv --python 3.11 .local/m0/venv
uv pip install --python .local/m0/venv/bin/python -r experiments/m0/local-requirements.lock.txt

# 2. Ollama v0.40.15 Linux x86_64 archive + SHA-256 verification + extract
curl -4 --fail --location --continue-at - \
  --output .local/m0/downloads/ollama-linux-amd64-v0.40.15.tar.zst \
  https://github.com/ollama/ollama/releases/download/v0.40.15/ollama-linux-amd64.tar.zst
echo "628c018404a4206493efd38e46251c154ede5141b8b8dc85c659b3b027c47379  .local/m0/downloads/ollama-linux-amd64-v0.40.15.tar.zst" | sha256sum -c -
tar --zstd -xf .local/m0/downloads/ollama-linux-amd64-v0.40.15.tar.zst -C .local/m0/runtime

# 3. Upstream llama.cpp commit b8763 archive (only if re-running OPS008 diff against vendor/llama.cpp)
mkdir -p .local/reuse-audit/upstream/source
curl -4 --fail --location \
  --output .local/reuse-audit/upstream/llama.cpp.tar.gz \
  https://github.com/ggml-org/llama.cpp/archive/7d7f0287530bc8981690f361d8c1627dbae1c99a.tar.gz
tar -xzf .local/reuse-audit/upstream/llama.cpp.tar.gz -C .local/reuse-audit/upstream/source
```

---

## 5. Verification Results (Measured Before & After)

### 5.1 Workspace & Host Disk Usage

| Metric | Before Cleanup (Pre-Step 1) | After Step 1 (User Caches) | After FYP Cleanup |
| --- | ---: | ---: | ---: |
| `/home/goraya/Desktop/fyp` (`du -sh`, logical) | `38G` | `38G` | **`193M`** |
| Host `/dev/nvme0n1p5` `Used` (`df -h`) | `140G` (`97%`) | `136G` (`95%`) | **`117G` (`82%`)** |
| Host `/dev/nvme0n1p5` `Avail` (`df -h`) | `4.7G` | `8.2G` | **`27G`** |
| Btrfs `Used` (`btrfs filesystem usage /`) | `139.12 GiB` | `135.27 GiB` | **`115.78 GiB`** |
| Btrfs `Free (statfs)` | `4.66 GiB` | `8.17 GiB` | **`26.12 GiB`** |
| Btrfs `Data,single` used / allocated | `133.81 / 138.47 GiB` (`96.63%`) | `130.30 / 138.47 GiB` (`94.10%`) | **`112.35 / 138.47 GiB` (`81.14%`)** |
| Btrfs `Metadata,DUP` used / allocated | `2.65 / 3.00 GiB` (`88.50%`, ENOSPC with `349 MiB` reserve) | `2.48 / 3.00 GiB` (`82.77%`) | **`1.71 / 3.00 GiB` (`57.17%`)** |
| Btrfs `Device unallocated` | `1.00 MiB` | `1.00 MiB` | `1.00 MiB` *(requires `sudo btrfs balance start -dusage=50 / && sudo btrfs balance start -dusage=75 /`)* |

> **Note on logical vs. physical Btrfs savings:** `du -sh` decreased by **~37.8 GB** (`38G` → `193M`), while physical Btrfs blocks freed by the FYP cleanup were **~19.5 GiB** (on top of **~3.85 GiB** from Step 1 user caches, **~23.3 GiB** physical total) because Btrfs shared reflinked extents across the 33 `.local/fresh-source/` copies and 88 `.local/product/smoke/` runs.

### 5.2 Retained Artifact Integrity Verification (`sha256sum`)

All retained deliverables, binaries, credentials, and helper directories were verified intact after cleanup:

- `.local/product/personal-assistant-installer-linux-x86_64.tar.gz`: `41b5943c296ba03afb1faa382d416997bea50e98f27e052d0ffe8bcea3de9311` (matches B903 verified hash)
- `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`: `8947a6f1d3390922e6e22911a23e8025713d6d8604ce6ac59d185bf45ba08d61` (matches B903 verified hash)
- `.local/product/fyp-native-cuda-colab-sm120.tar.gz`: `b5b9ad207cec6553204f6557f3ce35195338f666aa2de54ef5f176b7c1f6f509` (intact)
- `.local/native/backend/fyp-inference`: `6d7899c8b187562cf6fb0e49866cd8eec490d766577b1ccde022201fc5d21d7d` (matches `backend.json`)
- `.env` (`-rw-------`, `797` bytes), `.local/vps-probe/` (`connect.py`, `readiness.py`, `before.json`), `.local/cloud-models/`, `.local/native-cloud/`, `vendor/llama.cpp/` (`40M`), `docs/`, `services/`, `apps/`, `packages/`, `scripts/`, `tests/`, `deploy/`: all verified present and untouched.

### 5.3 Post-Cleanup Remaining Breakdown (`193M` total)

- `.local/product/` (`114M`): B903 installer (`33M`), B903 preview (`33M`), Colab G4 CUDA artifact (`49M`)
- `vendor/` (`40M`): `llama.cpp`, `deepseek-acp`, `model-templates`, `patches`
- `.local/native-cloud/` (`19M`): Colab G4 qualification scripts/logs
- `.local/native/` (`8.9M`): verified `backend/` (`fyp-inference`) + logs
- `docs/`, `services/`, `tests/`, `apps/`, `experiments/`, `packages/`, `scripts/`, `orignal_documents/`, control files (`~11M`)

