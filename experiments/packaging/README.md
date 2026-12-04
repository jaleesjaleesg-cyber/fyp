# Disposable desktop/native packaging proof

This B005 experiment verifies Tauri 2, an embedded offline page and a frozen Python/native retrieval component. It is not the product desktop interface, real supervisor/API, model manager or installer. See the [component decision](../../docs/development/M0_COMPONENT_DECISION.md).

## Build on the measured Fedora 44 x86_64 host

The earlier M0 private Python/OpenJarvis/native environment must exist under `.local/m0/`. Rust/cargo, `dnf` download, `rpmkeys`, `rpm2cpio`, `cpio`, `pkg-config`, bubblewrap and the host GTK/WebKit runtime libraries are required. Commands run from the repository root. No root/system installation is performed.

```bash
uv venv --python 3.11 .local/packaging/venv
uv pip install --python .local/packaging/venv/bin/python -r experiments/packaging/build-requirements.lock.txt
dnf --repo=fedora --repo=updates --exclude='*.i686' download --resolve --destdir .local/packaging/rpms gtk3-devel webkit2gtk4.1-devel dbus-devel openssl-devel librsvg2-devel
python3.11 experiments/packaging/prepare_sdk.py
python3.11 experiments/packaging/build_probe.py all
python3.11 experiments/packaging/run_probe.py
```

The SDK extractor requires trusted RPM signatures, executes no package scripts, and confines extraction writes to its private SDK. Fedora repository contents can change: the evidence records exact acquired package hashes. Locks and private state aid repeatability; byte-reproducible release builds and a clean-machine bootstrap remain future work.

Build-only stages are `sidecar`, `desktop` and `bundle`. Cargo uses the committed lock and a private target/cache. Frozen Python/native dependencies are discovered from the existing M0 environment; this intentionally does not claim B101's fresh-checkout setup.

The archive is `.local/packaging/fyp-packaging-probe-linux-x86_64.tar.gz`. Its layout is:

```text
fyp-packaging-probe/
  bin/fyp-packaging-probe
  lib/FYP Packaging Probe/service/fyp-supervisor
  lib/FYP Packaging Probe/service/_internal/...
  build-manifest.json
```

After extraction, launch `bin/fyp-packaging-probe`. The small window runs the bundled native check. The operator harness adds `--probe-report` to verify JavaScript→Rust→Python completion and exit. It hides source/development environments and blocks networking; normal GTK display-runtime writes are allowed, so this is not the product execution sandbox. No model is downloaded or loaded.

## Bounded VPS compatibility probe

Owner authorization and the verified secret reference are in root `.agent`. The private operator module under ignored `.local/vps-probe/connect.py` reads credentials outside this repository and provides `execute(source, timeout)`. It uses pinned SSH host keys and a password descriptor; credentials are never embedded in the public scripts or bundle. That local module is deliberately not a product API or a credential template.

```bash
python3.11 experiments/packaging/run_vps_probe.py --transport .local/vps-probe/connect.py
```

The probe uploads only its own synthetic-code bundle, verifies its digest, creates a unique transient test area, and runs twice as `nobody`. Actual UID/network/cgroup observations verify no default route, 512 MiB memory and 25% CPU. A 45-second lease bounds the units. It compares existing Docker identities/start times and removes only owned test resources.

The first VPS artifact failed due to a copied Fedora `libgcc`; the spec now relies on each tested host's system copy. Ubuntu 24.04 headless compatibility passed. That result does not qualify all Linux distributions or the complete desktop on Ubuntu.

## Evidence and limits

Public synthetic reports are in `docs/development/evidence/packaging-*.json` and `vps-packaging-probe*.json`. Detailed build/display/SSH operator logs and artifacts stay ignored under `.local/`. Failed attempts are preserved separately. No public endpoint, persistent worker, owner data, model weights, cloud allocation or Drive connection is part of this experiment.
