# Third-Party Notices and Attribution Manifest

This product (`Personal Assistant`, `dev.fyp.assistant`) adapts selected open-source components and links against locked Python, TypeScript/React, and Rust/Tauri libraries under the repository's source-reuse policy. No third-party assistant application or stock Ollama server is bundled or required.

Verbatim upstream license and safety texts are distributed alongside installed binaries in `NOTICES/` and `lib/Personal Assistant/service/native/`.

## 1. Selected Vendored Source Components

| Component | Upstream Source | Pinned Revision | License | Bundled Notice Files |
| --- | --- | --- | --- | --- |
| `llama.cpp` / `ggml` (selected inference & GGUF/CPU/CUDA library files + `qwen3next-legacy-dt.patch`) | `ggml-org/llama.cpp` | `7d7f0287530bc8981690f361d8c1627dbae1c99a` | MIT | `NOTICES/LICENSE.llama.cpp`, `NOTICES/LICENSE.registry-compat` |
| `nlohmann/json` (single-header C++ JSON parser) | `nlohmann/json` (via `llama.cpp`) | `7d7f0287530bc8981690f361d8c1627dbae1c99a` | MIT | `NOTICES/LICENSE.nlohmann`, `NOTICES/NOTICE.json.hpp` |
| Qwen chat & tool-call reference templates (`qwen3-coder-next.jinja`, `qwen3.jinja`) | `Qwen/Qwen3-Coder-Next` & `Qwen/Qwen3` | `a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb` | Apache-2.0 | `NOTICES/LICENSE.Qwen` |
| DeepSeek Harness Agent Client Protocol (`packages/acp/acp/` wire semantics adapted into `acp_worker.mjs` & `harness.py`) | `deepseek-ai/deepseek-harness` | `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159` | MIT | `NOTICES/LICENSE.deepseek-acp`, `NOTICES/SAFETY.deepseek-acp.md` |

### Inspiration & Architectural Reference Acknowledgement (Non-Bundled)

- `open-jarvis/OpenJarvis` (`d77e0f92776a01f51655eb95ca87751def34efee`, Apache-2.0), `ollama/ollama` (`d63b702609c4300a2ca07be2bdb0adb9834725e5`, MIT), and `openclaw/openclaw` (`5551bce7479a27abe4429ed8867373c9029f669f`, MIT) were inspected during Phase 0 architecture discovery (`docs/product/sources.json`). Only the recorded `qwen3next` GGUF tensor compatibility patch notice (`LICENSE.registry-compat`, MIT) and selected components listed above are used in the product.

## 2. Locked Python Dependencies (`uv.lock` / Frozen Supervisor)

| Package | Version | Role | License |
| --- | --- | --- | --- |
| `altgraph` | `0.17.5` | `build_tool` | MIT |
| `annotated-doc` | `0.0.5` | `runtime` | MIT |
| `annotated-types` | `0.8.0` | `runtime` | MIT |
| `anyio` | `4.16.0` | `runtime` | MIT |
| `certifi` | `2026.10.23` | `dev_test` | MPL-2.0 |
| `click` | `8.5.1` | `runtime` | BSD-3-Clause |
| `colorama` | `0.4.6` | `platform_unused_linux` | BSD-3-Clause |
| `fastapi` | `0.162.2` | `runtime` | MIT |
| `h11` | `0.16.0` | `runtime` | MIT |
| `httpcore` | `1.0.9` | `dev_test` | BSD-3-Clause |
| `httpx` | `0.28.1` | `dev_test` | BSD-3-Clause |
| `idna` | `3.20` | `runtime` | BSD-3-Clause |
| `iniconfig` | `2.3.1` | `dev_test` | MIT |
| `macholib` | `1.16.4` | `platform_unused_linux` | MIT |
| `opentelemetry-api` | `1.45.2` | `runtime` | Apache-2.0 |
| `packaging` | `26.3` | `build_tool` | Apache-2.0 OR BSD-2-Clause |
| `pefile` | `2024.8.26` | `platform_unused_linux` | MIT |
| `pluggy` | `1.7.0` | `dev_test` | MIT |
| `pydantic` | `2.14.3` | `runtime` | MIT |
| `pydantic-core` | `2.50.4` | `runtime` | MIT |
| `pygments` | `2.21.0` | `dev_test` | BSD-2-Clause |
| `pyinstaller` | `6.17.0` | `build_tool_bootloader` | GPL-2.0-or-later WITH Bootloader-exception |
| `pyinstaller-hooks-contrib` | `2026.9` | `build_tool` | Apache-2.0 OR GPL-2.0-only |
| `pytest` | `9.0.1` | `dev_test` | MIT |
| `pywin32-ctypes` | `0.2.3` | `platform_unused_linux` | BSD-3-Clause |
| `setuptools` | `84.2.1` | `build_tool` | MIT |
| `starlette` | `1.10.0` | `runtime` | BSD-3-Clause |
| `typing-extensions` | `4.16.0` | `runtime` | PSF-2.0 |
| `typing-inspection` | `0.4.5` | `runtime` | MIT |
| `uvicorn` | `0.54.0` | `runtime` | BSD-3-Clause |
| `websockets` | `15.0.1` | `runtime` | BSD-3-Clause |
| `zstandard` | `0.25.0` | `dev_test` | BSD-3-Clause |

## 3. Locked Desktop Frontend Dependencies (`apps/desktop/package-lock.json`)

Bundled production UI packages (`bundled_ui`) and build-time Vite/TypeScript packages (`dev_build`):

| Package | Version | Role | License |
| --- | --- | --- | --- |
| `@apidevtools/json-schema-ref-parser` | `11.9.3` | `dev_build` | MIT |
| `@jsdevtools/ono` | `7.1.3` | `dev_build` | MIT |
| `@oxc-project/types` | `0.156.0` | `dev_build` | MIT |
| `@rolldown/binding-android-arm-eabi` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-android-arm64` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-darwin-arm64` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-darwin-x64` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-freebsd-x64` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-arm-gnueabihf` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-arm64-gnu` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-arm64-musl` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-ppc64-gnu` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-s390x-gnu` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-x64-gnu` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-linux-x64-musl` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-openharmony-arm64` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-win32-arm64-msvc` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/binding-win32-x64-msvc` | `1.2.16` | `dev_build` | MIT |
| `@rolldown/pluginutils` | `1.0.1` | `dev_build` | MIT |
| `@tauri-apps/api` | `2.12.1` | `bundled_ui` | Apache-2.0 OR MIT |
| `@types/json-schema` | `7.0.15` | `dev_build` | MIT |
| `@types/lodash` | `4.17.27` | `dev_build` | MIT |
| `@types/react` | `19.3.0` | `dev_build` | MIT |
| `@types/react-dom` | `19.3.0` | `dev_build` | MIT |
| `@typescript/typescript-aix-ppc64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-darwin-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-darwin-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-freebsd-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-freebsd-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-arm` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-loong64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-mips64el` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-ppc64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-riscv64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-s390x` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-linux-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-netbsd-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-netbsd-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-openbsd-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-openbsd-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-sunos-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-win32-arm64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@typescript/typescript-win32-x64` | `7.0.2` | `dev_build` | Apache-2.0 |
| `@vitejs/plugin-react` | `6.1.2` | `dev_build` | MIT |
| `argparse` | `2.0.1` | `dev_build` | Python-2.0 |
| `csstype` | `3.2.3` | `dev_build` | MIT |
| `detect-libc` | `2.1.2` | `dev_build` | Apache-2.0 |
| `fdir` | `6.5.0` | `dev_build` | MIT |
| `fsevents` | `2.3.3` | `dev_build` | MIT |
| `is-extglob` | `2.1.1` | `dev_build` | MIT |
| `is-glob` | `4.0.3` | `dev_build` | MIT |
| `js-yaml` | `4.3.2` | `dev_build` | MIT |
| `json-schema-to-typescript` | `15.0.4` | `dev_build` | MIT |
| `lightningcss` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-android-arm64` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-darwin-arm64` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-darwin-x64` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-freebsd-x64` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-linux-arm-gnueabihf` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-linux-arm64-gnu` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-linux-arm64-musl` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-linux-x64-gnu` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-linux-x64-musl` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-win32-arm64-msvc` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lightningcss-win32-x64-msvc` | `1.33.0` | `dev_build` | MPL-2.0 |
| `lodash` | `4.18.1` | `dev_build` | MIT |
| `minimist` | `1.2.8` | `dev_build` | MIT |
| `nanoid` | `3.3.20` | `dev_build` | MIT |
| `picocolors` | `1.1.1` | `dev_build` | ISC |
| `picomatch` | `4.0.7` | `dev_build` | MIT |
| `postcss` | `8.5.32` | `dev_build` | MIT |
| `prettier` | `3.9.10` | `dev_build` | MIT |
| `react` | `19.3.0` | `bundled_ui` | MIT |
| `react-dom` | `19.3.0` | `bundled_ui` | MIT |
| `rolldown` | `1.2.16` | `dev_build` | MIT |
| `scheduler` | `0.28.0` | `bundled_ui` | MIT |
| `source-map-js` | `1.2.2` | `dev_build` | BSD-3-Clause |
| `tinyglobby` | `0.2.17` | `dev_build` | MIT |
| `typescript` | `7.0.2` | `dev_build` | Apache-2.0 |
| `vite` | `8.3.4` | `dev_build` | MIT |

## 4. Locked Rust / Tauri Carrier Dependencies (`apps/desktop/src-tauri/Cargo.lock`)

Direct Rust crate dependencies (transitively locking `450` crates in `Cargo.lock`, all recorded with SHA-256 checksums in `dependency-manifest.json`):

| Crate | License |
| --- | --- |
| `reqwest` | Apache-2.0 OR MIT |
| `serde` | Apache-2.0 OR MIT |
| `serde_json` | Apache-2.0 OR MIT |
| `tauri` | Apache-2.0 OR MIT |
| `tauri-build` | Apache-2.0 OR MIT |

## 5. Host Operating System Runtime Dependencies (Not Bundled)

- **Linux system libraries**: GNU C Library (`glibc`), `libstdc++`, `libgcc_s`, GTK 3, WebKitGTK 4.1 (`libwebkit2gtk-4.1`), `libsoup-3.0`, Cairo, Pango, GLib/GIO, and D-Bus (`LGPL-2.0+` / `GPL-2.0+ with GCC Runtime Library Exception` / `BSD`, provided by the user's Linux distribution; `libgcc_s.so.1` is intentionally excluded from the frozen bundle).
- **Confinement & optional host tools**: `bubblewrap` (`/usr/bin/bwrap`, LGPL-2.0+), `firefox` (`/usr/bin/firefox >= 128`, MPL-2.0, run headless in a dedicated private profile via W3C WebDriver BiDi), `curl` (`/usr/bin/curl`, curl/MIT), `openssh` (`/usr/bin/ssh`, BSD), and optional `nodejs` (`/usr/bin/node >= 22`, MIT, used only inside confined `bwrap` for the ACP harness worker).

## 6. Pinned Local Model Catalog Licenses (`model-manifest.json`)

Model weights are never bundled inside the installer archive; when downloaded or imported offline by the user, each pinned catalog entry carries the following upstream model license:

| Model | Parameters | Quantization | Manifest SHA-256 | License |
| --- | --- | --- | --- | --- |
| `qwen3:0.6b` | 0.6B | `Q4_K_M` | `7df6b6e09427a769…` | Apache-2.0 |
| `qwen3:1.7b` | 1.7B | `Q4_K_M` | `8f68893c685c3ddf…` | Apache-2.0 |
| `qwen3:4b` | 4B | `Q4_K_M` | `359d7dd4bcdab3d8…` | Apache-2.0 |
| `qwen3:8b` | 8B | `Q4_K_M` | `500a1f067a9f7826…` | Apache-2.0 |
| `qwen3-coder-next:q4_K_M` | 80B total / 3B active | `Q4_K_M` | `ca06e9e4087c714d…` | Apache-2.0 |
| `qwen3-coder-next:q8_0` | 80B total / 3B active | `Q8_0` | `3f68e12b44eea7c1…` | Apache-2.0 |
