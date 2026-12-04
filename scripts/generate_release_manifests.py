"""Generate deterministic dependency, attribution, ABI, confinement, and model manifests (B903).

Reads locked repository manifests (`vendor/*.provenance.json`, `uv.lock`,
`apps/desktop/package-lock.json`, `apps/desktop/src-tauri/Cargo.lock`,
`toolchains.json`, and `services/supervisor/src/fyp_supervisor/catalog.json`)
plus optional built ELF bundle binaries to emit byte-reproducible release
manifests and third-party license notices.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]

# Verified SPDX license expressions for all packages locked in uv.lock.
PYTHON_PACKAGE_LICENSES: dict[str, tuple[str, str]] = {
    "altgraph": ("MIT", "build_tool"),
    "annotated-doc": ("MIT", "runtime"),
    "annotated-types": ("MIT", "runtime"),
    "anyio": ("MIT", "runtime"),
    "certifi": ("MPL-2.0", "dev_test"),
    "click": ("BSD-3-Clause", "runtime"),
    "colorama": ("BSD-3-Clause", "platform_unused_linux"),
    "fastapi": ("MIT", "runtime"),
    "fyp-contracts": ("First-party workspace package", "first_party"),
    "fyp-supervisor": ("First-party workspace package", "first_party"),
    "fyp-workspace": ("First-party workspace package", "first_party"),
    "h11": ("MIT", "runtime"),
    "httpcore": ("BSD-3-Clause", "dev_test"),
    "httpx": ("BSD-3-Clause", "dev_test"),
    "idna": ("BSD-3-Clause", "runtime"),
    "iniconfig": ("MIT", "dev_test"),
    "macholib": ("MIT", "platform_unused_linux"),
    "opentelemetry-api": ("Apache-2.0", "runtime"),
    "packaging": ("Apache-2.0 OR BSD-2-Clause", "build_tool"),
    "pefile": ("MIT", "platform_unused_linux"),
    "pluggy": ("MIT", "dev_test"),
    "pydantic": ("MIT", "runtime"),
    "pydantic-core": ("MIT", "runtime"),
    "pygments": ("BSD-2-Clause", "dev_test"),
    "pyinstaller": ("GPL-2.0-or-later WITH Bootloader-exception", "build_tool_bootloader"),
    "pyinstaller-hooks-contrib": ("Apache-2.0 OR GPL-2.0-only", "build_tool"),
    "pytest": ("MIT", "dev_test"),
    "pywin32-ctypes": ("BSD-3-Clause", "platform_unused_linux"),
    "setuptools": ("MIT", "build_tool"),
    "starlette": ("BSD-3-Clause", "runtime"),
    "typing-extensions": ("PSF-2.0", "runtime"),
    "typing-inspection": ("MIT", "runtime"),
    "uvicorn": ("BSD-3-Clause", "runtime"),
    "websockets": ("BSD-3-Clause", "runtime"),
    "zstandard": ("BSD-3-Clause", "dev_test"),
}

DIRECT_RUST_CRATE_LICENSES: dict[str, str] = {
    "tauri": "Apache-2.0 OR MIT",
    "tauri-build": "Apache-2.0 OR MIT",
    "reqwest": "Apache-2.0 OR MIT",
    "serde": "Apache-2.0 OR MIT",
    "serde_json": "Apache-2.0 OR MIT",
}

ROUTING_TIERS: dict[str, dict[str, object]] = {
    "qwen3:0.6b": {"tier": "format_only_unqualified", "task_qualified": False},
    "qwen3:1.7b": {"tier": "qualified", "task_qualified": True},
    "qwen3:4b": {"tier": "unverified", "task_qualified": False},
    "qwen3:8b": {"tier": "unverified", "task_qualified": False},
    "qwen3-coder-next:q4_K_M": {"tier": "qualified", "task_qualified": True},
    "qwen3-coder-next:q8_0": {"tier": "unverified", "task_qualified": False},
}

BUNDLED_NOTICE_SOURCES: tuple[tuple[str, str], ...] = (
    ("vendor/llama.cpp/LICENSE", "LICENSE.llama.cpp"),
    ("vendor/LICENSE.nlohmann", "LICENSE.nlohmann"),
    ("vendor/llama.cpp/vendor/nlohmann/json.hpp", "NOTICE.json.hpp"),
    ("vendor/model-templates/LICENSE.Qwen", "LICENSE.Qwen"),
    ("vendor/patches/LICENSE.Ollama", "LICENSE.registry-compat"),
    ("vendor/deepseek-acp/LICENSE", "LICENSE.deepseek-acp"),
    ("vendor/deepseek-acp/SAFETY.md", "SAFETY.deepseek-acp.md"),
)


def _version_tuple(ver: str) -> tuple[int, ...]:
    return tuple(int(part) for part in ver.split(".") if part.isdigit())


def _max_symbol_version(versions: list[str]) -> str | None:
    if not versions:
        return None
    return max(set(versions), key=_version_tuple)


def inspect_bundle_elf_abi(bundle_dir: Path) -> dict[str, object]:
    """Inspect ELF DT_NEEDED and GLIBC/GLIBCXX/CXXABI symbol floors across a built bundle (FLG-020)."""
    bundle_dir = Path(bundle_dir)
    binaries: dict[str, dict[str, object]] = {}
    bundled_basenames = {
        p.name for p in bundle_dir.rglob("*") if p.is_file() and not p.is_symlink()
    }
    for path in sorted(bundle_dir.rglob("*"), key=lambda p: p.relative_to(bundle_dir).as_posix()):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as fh:
            magic = fh.read(4)
        if magic != b"\x7fELF":
            continue
        rel = path.relative_to(bundle_dir).as_posix()
        dyn = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True, check=True)
        ver = subprocess.run(["readelf", "-V", str(path)], capture_output=True, text=True, check=True)
        needed = sorted(set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn.stdout)))
        glibc_vers = re.findall(r"GLIBC_([0-9]+(?:\.[0-9]+)*)", ver.stdout)
        glibcxx_vers = re.findall(r"GLIBCXX_([0-9]+(?:\.[0-9]+)*)", ver.stdout)
        cxxabi_vers = re.findall(r"CXXABI_([0-9]+(?:\.[0-9]+)*)", ver.stdout)
        binaries[rel] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "needed_shared_libraries": needed,
            "external_shared_libraries": [lib for lib in needed if lib not in bundled_basenames],
            "glibc_floor": _max_symbol_version(glibc_vers),
            "glibcxx_floor": _max_symbol_version(glibcxx_vers),
            "cxxabi_floor": _max_symbol_version(cxxabi_vers),
        }

    bundled_libgcc = sorted(rel for rel in binaries if Path(rel).name == "libgcc_s.so.1")
    all_glibc = [str(v["glibc_floor"]) for v in binaries.values() if v.get("glibc_floor")]
    all_glibcxx = [str(v["glibcxx_floor"]) for v in binaries.values() if v.get("glibcxx_floor")]
    all_cxxabi = [str(v["cxxabi_floor"]) for v in binaries.values() if v.get("cxxabi_floor")]
    external_needed = sorted(
        {
            lib
            for info in binaries.values()
            for lib in info["external_shared_libraries"]  # type: ignore[index]
        }
    )

    desktop_entry = binaries.get("bin/fyp-desktop", {})
    supervisor_entry = binaries.get("lib/Personal Assistant/service/fyp-supervisor", {})
    py_entry = binaries.get("lib/Personal Assistant/service/_internal/libpython3.11.so.1.0", {})
    worker_entry = binaries.get("lib/Personal Assistant/service/native/fyp-inference", {})
    sup_floors = [
        str(x)
        for x in (supervisor_entry.get("glibc_floor"), py_entry.get("glibc_floor"))
        if x
    ]

    return {
        "architecture": "x86_64",
        "elf_binary_count": len(binaries),
        "artifact_glibc_floor": _max_symbol_version(all_glibc),
        "artifact_glibcxx_floor": _max_symbol_version(all_glibcxx),
        "artifact_cxxabi_floor": _max_symbol_version(all_cxxabi),
        "component_glibc_floors": {
            "desktop_carrier": desktop_entry.get("glibc_floor"),
            "frozen_supervisor": _max_symbol_version(sup_floors),
            "native_inference_worker": worker_entry.get("glibc_floor"),
        },
        "bundled_libgcc_s": bundled_libgcc,
        "libgcc_s_excluded": len(bundled_libgcc) == 0,
        "external_shared_libraries_needed": external_needed,
        "target_compatibility_note": (
            "Artifact ABI floor is determined by the C++ native inference worker built on the current "
            "host toolchain (FLG-020). The Linux installer checks the target host's GNU libc version "
            "against artifact_glibc_floor before activation and refuses incompatible older-glibc hosts "
            "with actionable rebuild/target guidance rather than failing at dynamic-link time."
        ),
        "binaries": binaries,
    }


def build_dependency_manifest(root: Path = ROOT, bundle_dir: Path | None = None) -> dict[str, object]:
    """Assemble deterministic dependency, provenance, ABI, and host-confinement manifest."""
    root = Path(root)
    tauri_conf = json.loads((root / "apps/desktop/src-tauri/tauri.conf.json").read_text())
    toolchains = json.loads((root / "toolchains.json").read_text())
    llama_prov = json.loads((root / "vendor/llama.cpp.provenance.json").read_text())
    tmpl_prov = json.loads((root / "vendor/model-templates/provenance.json").read_text())
    acp_prov = json.loads((root / "vendor/deepseek-acp/provenance.json").read_text())

    uv_lock = tomllib.loads((root / "uv.lock").read_text())
    python_packages = []
    for pkg in sorted(uv_lock.get("package", []), key=lambda item: item["name"]):
        name = pkg["name"]
        lic, role = PYTHON_PACKAGE_LICENSES.get(name, ("Declared in upstream package metadata", "dependency"))
        wheel_hashes = sorted(
            {
                w["hash"]
                for w in pkg.get("wheels", [])
                if isinstance(w, dict) and "hash" in w
            }
        )
        sdist_hash = pkg.get("sdist", {}).get("hash") if isinstance(pkg.get("sdist"), dict) else None
        python_packages.append(
            {
                "name": name,
                "version": pkg.get("version"),
                "role": role,
                "license": lic,
                "source": pkg.get("source"),
                "sdist_hash": sdist_hash,
                "wheel_hashes": wheel_hashes,
            }
        )

    pkg_lock = json.loads((root / "apps/desktop/package-lock.json").read_text())
    frontend_packages = []
    for pkg_path, info in sorted(pkg_lock.get("packages", {}).items()):
        if not pkg_path:
            continue
        pkg_name = info.get("name") or pkg_path.removeprefix("node_modules/")
        frontend_packages.append(
            {
                "path": pkg_path,
                "name": pkg_name,
                "version": info.get("version"),
                "role": "dev_build" if info.get("dev") else "bundled_ui",
                "license": info.get("license") or "Declared in package metadata",
                "integrity": info.get("integrity"),
            }
        )

    cargo_lock = tomllib.loads((root / "apps/desktop/src-tauri/Cargo.lock").read_text())
    rust_crates = []
    for crate in sorted(cargo_lock.get("package", []), key=lambda item: (item["name"], item["version"])):
        cname = crate["name"]
        entry: dict[str, object] = {
            "name": cname,
            "version": crate["version"],
            "source": crate.get("source", "workspace"),
            "checksum": crate.get("checksum"),
        }
        if cname in DIRECT_RUST_CRATE_LICENSES:
            entry["direct_dependency"] = True
            entry["license"] = DIRECT_RUST_CRATE_LICENSES[cname]
        rust_crates.append(entry)

    vendored_sources = [
        {
            "id": "llama_cpp_selected",
            "upstream": "ggml-org/llama.cpp",
            "revision": llama_prov["revision"],
            "license": "MIT",
            "selected_files_count": len(llama_prov["unmodified_files"]),
            "local_patches": llama_prov.get("local_patches", []),
            "provenance_manifest": "vendor/llama.cpp.provenance.json",
            "bundled_notices": ["NOTICES/LICENSE.llama.cpp", "NOTICES/LICENSE.registry-compat"],
            "companion_runtime_required": False,
        },
        {
            "id": "nlohmann_json",
            "upstream": "nlohmann/json (header embedded in selected llama.cpp source)",
            "revision": llama_prov["revision"],
            "license": "MIT",
            "sha256": hashlib.sha256((root / "vendor/llama.cpp/vendor/nlohmann/json.hpp").read_bytes()).hexdigest(),
            "bundled_notices": ["NOTICES/LICENSE.nlohmann", "NOTICES/NOTICE.json.hpp"],
            "companion_runtime_required": False,
        },
        {
            "id": "qwen_model_templates",
            "upstream": "Qwen/Qwen3-Coder-Next & Qwen/Qwen3 chat/tool templates",
            "revision": tmpl_prov["revision"],
            "license": "Apache-2.0",
            "sha256": tmpl_prov["sha256"],
            "additional_templates": [
                {"file": t["file"], "sha256": t["sha256"], "license": "Apache-2.0"}
                for t in tmpl_prov.get("additional_templates", [])
            ],
            "provenance_manifest": "vendor/model-templates/provenance.json",
            "bundled_notices": ["NOTICES/LICENSE.Qwen"],
            "companion_runtime_required": False,
        },
        {
            "id": "deepseek_acp_selected",
            "upstream": acp_prov["upstream"],
            "revision": acp_prov["revision"],
            "license": acp_prov["license"],
            "selected_files_count": len(acp_prov["unmodified_files"]),
            "provenance_manifest": "vendor/deepseek-acp/provenance.json",
            "adapted_into": [
                "services/supervisor/src/fyp_supervisor/acp_worker.mjs",
                "services/supervisor/src/fyp_supervisor/harness.py",
            ],
            "bundled_notices": ["NOTICES/LICENSE.deepseek-acp", "NOTICES/SAFETY.deepseek-acp.md"],
            "companion_runtime_required": False,
        },
    ]

    host_runtime_contracts = {
        "bubblewrap_confinement": {
            "tracking_id": "FLG-048",
            "binary_path": "/usr/bin/bwrap",
            "ownership_requirement": "root-owned / non-user-writable system binary",
            "kernel_requirement": "unprivileged user namespaces enabled (`--unshare-all` confinement probe)",
            "distro_packages": {
                "fedora": "bubblewrap",
                "ubuntu_debian": "bubblewrap",
            },
            "ubuntu_24_04_apparmor_guidance": (
                "Ubuntu 24.04+ sets kernel.apparmor_restrict_unprivileged_userns=1 by default. "
                "Provide an AppArmor profile granting userns to /usr/bin/bwrap (as shipped by Ubuntu's "
                "bubblewrap package when enabled) or set kernel.apparmor_restrict_unprivileged_userns=0."
            ),
            "fail_closed_behavior": (
                "If /usr/bin/bwrap is absent or unprivileged user namespaces are blocked, confined "
                "shell/web/browser/ACP tools report unavailable (missing_capability) and refuse execution; "
                "local chat, memory, and link-free in-process file tools remain functional."
            ),
        },
        "firefox_webdriver_bidi": {
            "tracking_id": "F404-1",
            "binary_path": "/usr/bin/firefox",
            "license": "MPL-2.0 (host OS package; never bundled or modified)",
            "protocol": "W3C WebDriver BiDi (--headless --remote-debugging-port 0, direct WebSocket session)",
            "min_major_version": 128,
            "profile_isolation": "Private 0700 <profile>/browser/profile directory; never touches ~/.mozilla",
            "distro_packages": {
                "fedora": "firefox (>= 128)",
                "ubuntu_debian": "firefox or firefox-esr (>= 128, non-confined deb/system binary at /usr/bin/firefox)",
            },
            "fail_closed_behavior": (
                "If /usr/bin/firefox is missing, user-writable, or older than Firefox 128, interactive "
                "browser tools report unavailable with the exact version/remediation reason."
            ),
        },
        "https_web_reader": {
            "binary_path": "/usr/bin/curl",
            "distro_packages": {"fedora": "curl", "ubuntu_debian": "curl"},
            "fail_closed_behavior": "web.read reports unavailable if /usr/bin/curl or bubblewrap is absent.",
        },
        "remote_worker_ssh": {
            "binary_path": "/usr/bin/ssh",
            "distro_packages": {"fedora": "openssh-clients", "ubuntu_debian": "openssh-client"},
            "fail_closed_behavior": "SSH remote-worker transport requires /usr/bin/ssh; pinned HTTPS transport uses Python stdlib ssl.",
        },
        "confined_acp_nodejs_optional": {
            "binary_path": "/usr/bin/node",
            "min_major_version": 22,
            "distro_packages": {"fedora": "nodejs (>= 22)", "ubuntu_debian": "nodejs (>= 22)"},
            "fail_closed_behavior": (
                "Optional: used only for the confined DeepSeek ACP delegated-harness worker inside bubblewrap. "
                "Native skills, customizations, chat, tools, and persistent agents require no Node.js runtime."
            ),
        },
    }

    manifest: dict[str, object] = {
        "schema_version": 1,
        "product": {
            "name": tauri_conf["productName"],
            "identifier": tauri_conf["identifier"],
            "version": tauri_conf["version"],
            "platform": "linux-x86_64",
            "developer_toolchain_required_on_target": False,
            "companion_assistant_runtime_required": False,
        },
        "build_toolchains_locked": toolchains,
        "vendored_sources": vendored_sources,
        "python_packages": {
            "lockfile": "uv.lock",
            "lockfile_sha256": hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest(),
            "package_count": len(python_packages),
            "packages": python_packages,
        },
        "frontend_packages": {
            "lockfile": "apps/desktop/package-lock.json",
            "lockfile_sha256": hashlib.sha256((root / "apps/desktop/package-lock.json").read_bytes()).hexdigest(),
            "package_count": len(frontend_packages),
            "packages": frontend_packages,
        },
        "rust_crates": {
            "lockfile": "apps/desktop/src-tauri/Cargo.lock",
            "lockfile_sha256": hashlib.sha256((root / "apps/desktop/src-tauri/Cargo.lock").read_bytes()).hexdigest(),
            "direct_dependencies": DIRECT_RUST_CRATE_LICENSES,
            "crate_count": len(rust_crates),
            "crates": rust_crates,
        },
        "host_runtime_contracts": host_runtime_contracts,
        "native_abi_qualification": (
            inspect_bundle_elf_abi(bundle_dir)
            if bundle_dir is not None and Path(bundle_dir).is_dir()
            else None
        ),
    }
    return manifest


def build_model_manifest(root: Path = ROOT) -> dict[str, object]:
    """Assemble deterministic model provenance, license, and qualification manifest."""
    root = Path(root)
    catalog_path = root / "services/supervisor/src/fyp_supervisor/catalog.json"
    llama_prov = json.loads((root / "vendor/llama.cpp.provenance.json").read_text())
    catalog = json.loads(catalog_path.read_text())
    models = []
    for entry in catalog.get("entries", []):
        routing_info = ROUTING_TIERS.get(entry["name"], {"tier": "unverified", "task_qualified": False})
        models.append(
            {
                "id": entry["id"],
                "name": entry["name"],
                "family": entry["family"],
                "parameters": entry["parameters"],
                "quantization": entry["quantization"],
                "format": entry["format"],
                "license": entry["license"],
                "manifest_sha256": entry["manifest_sha256"],
                "download_bytes": entry["download_bytes"],
                "memory_bytes": entry["memory_bytes"],
                "source": entry["source"],
                "routing_tier": routing_info["tier"],
                "task_qualified": routing_info["task_qualified"],
                "qualification": entry["qualification"],
            }
        )
    return {
        "schema_version": 1,
        "catalog_version": catalog["version"],
        "catalog_reviewed_at": catalog["reviewed_at"],
        "catalog_sha256": hashlib.sha256(catalog_path.read_bytes()).hexdigest(),
        "native_backend_engine": "fyp-native",
        "native_backend_revision": llama_prov["revision"],
        "weights_bundled_in_installer": False,
        "offline_provisioning": {
            "supported": True,
            "import_drop_directory": "<profile>/models/import",
            "read_only_shared_store_flag": "--models-dir <absolute_path>",
            "integrity_policy": (
                "All model manifests and GGUF blobs are SHA-256 verified before activation and before "
                "every native load. Corrupt or partial files are quarantined/refused; upstream tag drift "
                "is surfaced without silently replacing pinned manifests."
            ),
        },
        "models": models,
    }


def render_third_party_notices(dep_manifest: dict[str, object], model_manifest: dict[str, object]) -> str:
    """Render deterministic human-readable THIRD_PARTY_NOTICES.md."""
    py_pkgs = dep_manifest["python_packages"]["packages"]  # type: ignore[index]
    fe_pkgs = dep_manifest["frontend_packages"]["packages"]  # type: ignore[index]
    rust_info = dep_manifest["rust_crates"]  # type: ignore[assignment]
    models = model_manifest["models"]  # type: ignore[assignment]

    lines = [
        "# Third-Party Notices and Attribution Manifest",
        "",
        "This product (`Personal Assistant`, `dev.fyp.assistant`) adapts selected open-source components and "
        "links against locked Python, TypeScript/React, and Rust/Tauri libraries under the repository's "
        "source-reuse policy. No third-party assistant application or stock Ollama server is bundled or required.",
        "",
        "Verbatim upstream license and safety texts are distributed alongside installed binaries in `NOTICES/` "
        "and `lib/Personal Assistant/service/native/`.",
        "",
        "## 1. Selected Vendored Source Components",
        "",
        "| Component | Upstream Source | Pinned Revision | License | Bundled Notice Files |",
        "| --- | --- | --- | --- | --- |",
        "| `llama.cpp` / `ggml` (selected inference & GGUF/CPU/CUDA library files + `qwen3next-legacy-dt.patch`) | `ggml-org/llama.cpp` | `7d7f0287530bc8981690f361d8c1627dbae1c99a` | MIT | `NOTICES/LICENSE.llama.cpp`, `NOTICES/LICENSE.registry-compat` |",
        "| `nlohmann/json` (single-header C++ JSON parser) | `nlohmann/json` (via `llama.cpp`) | `7d7f0287530bc8981690f361d8c1627dbae1c99a` | MIT | `NOTICES/LICENSE.nlohmann`, `NOTICES/NOTICE.json.hpp` |",
        "| Qwen chat & tool-call reference templates (`qwen3-coder-next.jinja`, `qwen3.jinja`) | `Qwen/Qwen3-Coder-Next` & `Qwen/Qwen3` | `a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb` | Apache-2.0 | `NOTICES/LICENSE.Qwen` |",
        "| DeepSeek Harness Agent Client Protocol (`packages/acp/acp/` wire semantics adapted into `acp_worker.mjs` & `harness.py`) | `deepseek-ai/deepseek-harness` | `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159` | MIT | `NOTICES/LICENSE.deepseek-acp`, `NOTICES/SAFETY.deepseek-acp.md` |",
        "",
        "### Inspiration & Architectural Reference Acknowledgement (Non-Bundled)",
        "",
        "- `open-jarvis/OpenJarvis` (`d77e0f92776a01f51655eb95ca87751def34efee`, Apache-2.0), `ollama/ollama` (`d63b702609c4300a2ca07be2bdb0adb9834725e5`, MIT), and `openclaw/openclaw` (`5551bce7479a27abe4429ed8867373c9029f669f`, MIT) were inspected during Phase 0 architecture discovery (`docs/product/sources.json`). Only the recorded `qwen3next` GGUF tensor compatibility patch notice (`LICENSE.registry-compat`, MIT) and selected components listed above are used in the product.",
        "",
        "## 2. Locked Python Dependencies (`uv.lock` / Frozen Supervisor)",
        "",
        "| Package | Version | Role | License |",
        "| --- | --- | --- | --- |",
    ]
    for pkg in py_pkgs:
        if pkg["role"] == "first_party":
            continue
        lines.append(f"| `{pkg['name']}` | `{pkg['version']}` | `{pkg['role']}` | {pkg['license']} |")

    lines.extend(
        [
            "",
            "## 3. Locked Desktop Frontend Dependencies (`apps/desktop/package-lock.json`)",
            "",
            "Bundled production UI packages (`bundled_ui`) and build-time Vite/TypeScript packages (`dev_build`):",
            "",
            "| Package | Version | Role | License |",
            "| --- | --- | --- | --- |",
        ]
    )
    seen_fe: set[tuple[str, str, str]] = set()
    for pkg in fe_pkgs:
        key = (str(pkg["name"]), str(pkg["version"]), str(pkg["role"]))
        if key in seen_fe:
            continue
        seen_fe.add(key)
        lines.append(f"| `{pkg['name']}` | `{pkg['version']}` | `{pkg['role']}` | {pkg['license']} |")

    lines.extend(
        [
            "",
            "## 4. Locked Rust / Tauri Carrier Dependencies (`apps/desktop/src-tauri/Cargo.lock`)",
            "",
            f"Direct Rust crate dependencies (transitively locking `{rust_info['crate_count']}` crates in `Cargo.lock`, all recorded with SHA-256 checksums in `dependency-manifest.json`):",
            "",
            "| Crate | License |",
            "| --- | --- |",
        ]
    )
    for cname, clic in sorted(DIRECT_RUST_CRATE_LICENSES.items()):
        lines.append(f"| `{cname}` | {clic} |")

    lines.extend(
        [
            "",
            "## 5. Host Operating System Runtime Dependencies (Not Bundled)",
            "",
            "- **Linux system libraries**: GNU C Library (`glibc`), `libstdc++`, `libgcc_s`, GTK 3, WebKitGTK 4.1 (`libwebkit2gtk-4.1`), `libsoup-3.0`, Cairo, Pango, GLib/GIO, and D-Bus (`LGPL-2.0+` / `GPL-2.0+ with GCC Runtime Library Exception` / `BSD`, provided by the user's Linux distribution; `libgcc_s.so.1` is intentionally excluded from the frozen bundle).",
            "- **Confinement & optional host tools**: `bubblewrap` (`/usr/bin/bwrap`, LGPL-2.0+), `firefox` (`/usr/bin/firefox >= 128`, MPL-2.0, run headless in a dedicated private profile via W3C WebDriver BiDi), `curl` (`/usr/bin/curl`, curl/MIT), `openssh` (`/usr/bin/ssh`, BSD), and optional `nodejs` (`/usr/bin/node >= 22`, MIT, used only inside confined `bwrap` for the ACP harness worker).",
            "",
            "## 6. Pinned Local Model Catalog Licenses (`model-manifest.json`)",
            "",
            "Model weights are never bundled inside the installer archive; when downloaded or imported offline by the user, each pinned catalog entry carries the following upstream model license:",
            "",
            "| Model | Parameters | Quantization | Manifest SHA-256 | License |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for m in models:  # type: ignore[union-attr]
        lines.append(
            f"| `{m['name']}` | {m['parameters']} | `{m['quantization']}` | `{m['manifest_sha256'][:16]}…` | {m['license']} |"
        )
    lines.append("")
    return "\n".join(lines)


def populate_bundle_manifests(bundle_dir: Path, root: Path = ROOT) -> tuple[dict[str, object], dict[str, object], str]:
    """Write NOTICES/, dependency-manifest.json, and model-manifest.json into a built bundle directory."""
    bundle_dir = Path(bundle_dir)
    root = Path(root)
    notices_dir = bundle_dir / "NOTICES"
    notices_dir.mkdir(parents=True, exist_ok=True)
    for src_rel, dst_name in BUNDLED_NOTICE_SOURCES:
        dst_path = notices_dir / dst_name
        shutil.copyfile(root / src_rel, dst_path)
        dst_path.chmod(0o644)

    dep_manifest = build_dependency_manifest(root=root, bundle_dir=bundle_dir)
    model_manifest = build_model_manifest(root=root)
    notices_md = render_third_party_notices(dep_manifest, model_manifest)

    (notices_dir / "THIRD_PARTY_NOTICES.md").write_text(notices_md, encoding="utf-8")
    (notices_dir / "THIRD_PARTY_NOTICES.md").chmod(0o644)
    (bundle_dir / "dependency-manifest.json").write_text(json.dumps(dep_manifest, indent=2) + "\n", encoding="utf-8")
    (bundle_dir / "dependency-manifest.json").chmod(0o644)
    (bundle_dir / "model-manifest.json").write_text(json.dumps(model_manifest, indent=2) + "\n", encoding="utf-8")
    (bundle_dir / "model-manifest.json").chmod(0o644)
    return dep_manifest, model_manifest, notices_md


def write_repo_manifests(
    dep_manifest: dict[str, object],
    model_manifest: dict[str, object],
    notices_md: str,
    root: Path = ROOT,
) -> None:
    """Sync human-readable notices and JSON evidence into docs/ when docs/ exists."""
    root = Path(root)
    product_docs = root / "docs/product"
    evidence_dir = root / "docs/development/evidence"
    if product_docs.is_dir():
        (product_docs / "THIRD_PARTY_NOTICES.md").write_text(notices_md, encoding="utf-8")
    if evidence_dir.is_dir():
        (evidence_dir / "b903-dependency-manifest.json").write_text(
            json.dumps(dep_manifest, indent=2) + "\n", encoding="utf-8"
        )
        (evidence_dir / "b903-model-manifest.json").write_text(
            json.dumps(model_manifest, indent=2) + "\n", encoding="utf-8"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / ".local/product/bundle/personal-assistant")
    parser.add_argument("--sync-docs", action="store_true", help="Also write THIRD_PARTY_NOTICES.md and evidence JSONs under docs/")
    args = parser.parse_args()
    bundle = args.bundle if args.bundle.is_dir() else None
    if bundle is not None:
        dep_manifest, model_manifest, notices_md = populate_bundle_manifests(bundle, root=ROOT)
    else:
        dep_manifest = build_dependency_manifest(root=ROOT, bundle_dir=None)
        model_manifest = build_model_manifest(root=ROOT)
        notices_md = render_third_party_notices(dep_manifest, model_manifest)
    if args.sync_docs:
        write_repo_manifests(dep_manifest, model_manifest, notices_md, root=ROOT)
    abi = dep_manifest.get("native_abi_qualification") or {}
    print(
        json.dumps(
            {
                "bundle_populated": bundle is not None,
                "python_packages": dep_manifest["python_packages"]["package_count"],  # type: ignore[index]
                "frontend_packages": dep_manifest["frontend_packages"]["package_count"],  # type: ignore[index]
                "rust_crates": dep_manifest["rust_crates"]["crate_count"],  # type: ignore[index]
                "models": len(model_manifest["models"]),  # type: ignore[arg-type]
                "artifact_glibc_floor": abi.get("artifact_glibc_floor") if isinstance(abi, dict) else None,
                "libgcc_s_excluded": abi.get("libgcc_s_excluded") if isinstance(abi, dict) else None,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
