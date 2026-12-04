# Linux x86_64 Rootless Installer & Service Packaging (`B903`)

Reproducible rootless installer, desktop launcher, optional `systemd --user` background service, and versioned upgrade/rollback/uninstall controller for the local-first Personal Assistant on Linux `x86_64`.

## Building the Reproducible Installer

From the repository root (after private bootstrap via `python3 scripts/bootstrap_dev.py`):

```bash
# Full build: native inference worker (atomic RENAME_EXCHANGE), frontend, frozen supervisor,
# Tauri desktop binary, deterministic preview archive, and deterministic installer archive:
python3 scripts/build_installer.py --verify-reproducible
```

Outputs in `.local/product/`:

- `personal-assistant-preview-linux-x86_64.tar.gz` — deterministic portable application bundle (`SOURCE_DATE_EPOCH=1794700800`, normalized `uid=0/gid=0`, `gzip mtime=0`).
- `personal-assistant-installer-linux-x86_64.tar.gz` — deterministic rootless installer archive containing `install.sh`, `installer-manifest.json`, desktop/icon/`systemd --user` templates, and `payload/personal-assistant/`.
- `personal-assistant-installer-linux-x86_64.tar.gz.sha256` — SHA-256 checksum file.

Every archive embeds:

- `build-manifest.json` — SHA-256 digest of every shipped file in the bundle.
- `dependency-manifest.json` — locked Python (`uv.lock`), frontend (`package-lock.json`), Rust (`Cargo.lock`), and vendored native/harness provenance + measured ELF `GLIBC`/`GLIBCXX`/`CXXABI` symbol floors (`FLG-020`).
- `model-manifest.json` — curated GGUF catalog provenance, Apache-2.0 licensing, hardware tiers, and SHA-256 verification rules (`R14`).
- `NOTICES/` — `THIRD_PARTY_NOTICES.md` plus verbatim upstream license and safety texts (`llama.cpp`, `nlohmann/json`, `OpenJarvis`, `DeepSeek Harness`, `Ollama` reference notice).

## Target Host Requirements & ABI Boundaries

No root privileges, companion AI apps (`ollama`, `openclaw`, `deepseek-harness`), or developer toolchains (`python`, `node`, `npm`, `rustc`, `cargo`, `cmake`, `g++`) are required on the target machine.

| Surface | Requirement | Failure / Fallback Behavior |
| --- | --- | --- |
| CPU & OS | Linux `x86_64` | Refused fail-closed in `install.sh preflight` and `install`. |
| C/C++ ABI (`FLG-020`) | Host `glibc >= artifact_glibc_floor` (`2.43` when built on Fedora 44; `fyp-desktop` requires `2.39`, `fyp-supervisor` `2.17`, `fyp-inference` `2.43`), `libstdc++.so.6` (`GLIBCXX_3.4.32`, `CXXABI_1.3.15`); `libgcc_s.so.1` is never bundled (`bundled_libgcc_s = []`) | Checked in `install.sh preflight` and `install` before touching an existing installation. Distributions with older `glibc` (e.g., Ubuntu 24.04 LTS `glibc 2.39`) require building the artifact inside a matching older-glibc baseline container (`B905` platform matrix). |
| Desktop UI | `libgtk-3`, `libwebkit2gtk-4.1`, `libsoup-3.0`, `libcrypto.so.3` (OpenSSL 3 for `FLG-038` encrypted exports), Wayland or X11 session | Reported by `install.sh preflight`. |
| Command & File Confinement (`FLG-048`) | Host `bwrap` (`bubblewrap`) + unprivileged user namespaces (`CLONE_NEWUSER`) | Core chat/memory/models install without `bwrap`, while `shell.run`, `files.*`, and `harness.run` fail closed (`confinement_unavailable`) rather than executing unconfined. On Ubuntu 24.04+ where `/proc/sys/kernel/apparmor_restrict_unprivileged_userns=1` blocks `bwrap`, install the system `bubblewrap` AppArmor profile (`sudo apt install bubblewrap`) or configure an AppArmor profile for `bwrap`. |
| Web & Browser Tools (`F404-1`) | `curl` for `web.read`; `firefox >= 128` for `browser.*` WebDriver BiDi | Optional; `browser.*` refuses older or missing Firefox (`MIN_FIREFOX_MAJOR = 128`) with explicit version remediation. |
| Remote Workers (`M7`/`M8`) | `ssh` (`OpenSSH`) for SSH-tunneled user-owned workers | Optional; only used when the owner explicitly enrolls a remote worker. |

## Rootless Install, Upgrade, Rollback & Uninstall Lifecycle (`A23`)

Extract the installer archive and run `./install.sh` as an ordinary user:

```bash
tar -xzf personal-assistant-installer-linux-x86_64.tar.gz
cd personal-assistant-installer

# 1. Inspect host compatibility without writing any files:
./install.sh preflight

# 2. Install into ~/.local/lib/personal-assistant with launcher ~/.local/bin/personal-assistant:
./install.sh install
```

Default user-scoped paths (overridable via `--prefix`, `--state-dir`, `--xdg-data-home`, `--xdg-config-home`, `--release-id`, `--require-confinement`):

- Releases & active slot: `~/.local/lib/personal-assistant/releases/<release_id>/` (`current` & `previous` symlinks; symlinks are never placed inside `service/native/`).
- Executables: `~/.local/bin/personal-assistant` (GUI launcher), `~/.local/bin/personal-assistant-supervisor`, and `~/.local/bin/personal-assistant-ctl` (lifecycle CLI).
- Desktop entry & icon: `~/.local/share/applications/personal-assistant.desktop` and `~/.local/share/icons/hicolor/scalable/apps/personal-assistant.svg`.
- Disabled-by-default user unit: `~/.config/systemd/user/personal-assistant-supervisor.service`.
- Canonical profile & backups: `~/.local/share/dev.fyp.assistant/` (`canonical.sqlite`, `canonical.sqlite.pre-upgrade-*`).

### Background Service Policy (`R11`, `B603`)

Installation **never** enables or starts a background service automatically. Persistent agents run while the app is closed only if the owner explicitly opts in:

```bash
personal-assistant-ctl enable-service
personal-assistant-ctl status
personal-assistant-ctl disable-service
```

### Versioned Upgrade & Safe Rollback (`A23`)

Running `./install.sh install` from a newer release archive:

1. Verifies every payload file's SHA-256 digest and host `glibc` compatibility before touching the active installation.
2. Checks database schema compatibility (`fyp-supervisor --state <state_dir> --check-db-state`) and creates an atomic `0600` pre-upgrade SQLite snapshot (`fyp-supervisor --state <state_dir> --create-db-backup <state_dir>/canonical.sqlite.pre-upgrade-<old>-to-<new>-<timestamp>`) whenever `canonical.sqlite` exists.
3. Atomically switches `current` to the new release while preserving the prior release slot as `previous` alongside `install-config.env` (`0600`).

Rolling back to the previous release:

```bash
# Roll back when canonical.sqlite schema_version is still compatible with the previous binary:
personal-assistant-ctl rollback

# If a newer release already upgraded canonical.sqlite to a higher schema_version,
# `rollback` refuses fail-closed unless `--restore-backup <backup-file>` is passed to atomically
# restore a compatible 0600 pre-upgrade SQLite snapshot (parking the newer DB aside as
# canonical.sqlite.parked-before-rollback-*):
personal-assistant-ctl rollback --restore-backup ~/.local/share/dev.fyp.assistant/canonical.sqlite.pre-upgrade-0.1.0-to-0.2.0-20261115T000000Z
```

### Integrity Check & Clean Uninstall

```bash
# Re-verify every installed file against build-manifest.json:
personal-assistant-ctl verify

# Remove application binaries, launcher, icon, and systemd unit while preserving user profile data:
personal-assistant-ctl uninstall

# Remove application binaries AND permanently delete user profile data:
personal-assistant-ctl uninstall --purge-data
```
