# M0 component and packaging decision

Date: 9 November 2026, Asia/Karachi. Backlog: B005. Scope: foundation selection and disposable packaging proof. The full assistant, managed Models UI and installed-product acceptance remain future work.

## Selected baseline

| Boundary | Selected implementation/pin | Evidence and responsibility |
| --- | --- | --- |
| First desktop target | Fedora 44 Linux x86_64 | Measured host and real native Tauri launch. This selects the first release candidate platform; supported installer acceptance remains B205/B903/B904. |
| Desktop carrier | Tauri **2.12.1**, tauri-build **2.7.1**; complete Cargo graph in the [probe lockfile](../../experiments/packaging/desktop/Cargo.lock) | Rust carrier, embedded static assets, webview-to-Rust IPC and frozen Python execution passed after extraction with source/development Python hidden and networking blocked. Do not copy upstream updater endpoints or broad CSP. |
| Frontend implementation | React **19.3.0**, TypeScript **7.0.2**, Vite **8.3.4** as initial source pins; Node **24.16.0**, npm **11.19.0** as development candidates | Matches reviewed OpenJarvis source/lock where applicable. This packaging proof uses static assets. B101 must install/lock/test the isolated React toolchain; no React build is claimed here. |
| Supervisor | Product-owned Python **3.11.15** service and canonical SQLite migrations; FastAPI/event transport planned | The frozen interpreter and stdlib SQLite **3.53.1** worked locally and on the VPS. FastAPI/uvicorn are not installed or exercised by this proof: B101/B102 own their dependency pins and transport. |
| Local model runtime | Ollama **0.40.15**, archive SHA-256 recorded in [runtime integrity](evidence/runtime-integrity.json) | Existing B002 real local inference/tool evidence; product owns install/readiness, model artifacts, endpoint identity and runtime lifecycle. No model was loaded by the packaging probe. |
| Agent/model primitives | OpenJarvis **d77e0f92776a01f51655eb95ca87751def34efee** | Adopt selected engine/orchestrator/tool components behind adapters; retain upstream separately, not a wholesale application fork. B004 controls must precede product use. |
| Native retrieval | openjarvis-rust **0.1.0**, current private compiled module | Frozen bundle performed actual native store/retrieve/delete locally and on Ubuntu. Product-owned scope, provenance and deletion remain mandatory; native metadata filters are not access control. |
| Initial delegation | Product-owned bounded process interface, protocol **v1** | B004 real task/trace/cancellation/recovery and hostile-control evidence. This is not ACP/OpenClaw wire compatibility. |
| Optional harnesses | DeepSeek ACP at **fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159**; selected OpenClaw connectors at **5551bce7479a27abe4429ed8867373c9029f669f** | Source-inspected candidates; actual runtimes remain unqualified. B405/B901 retain tests and adoption decisions. |
| Development models | Local `qwen3:1.7b` narrow integration baseline; Colab Next Q4 and Devstral Q8 profiles | [Local results](M0_RESULTS.md), [cloud results](CLOUD_TESTING_RESULTS.md). These are qualification results for named tasks, not a universal default or ranking. Application controls are evaluated separately from model quality. |

Exact runtime/source/dependency pins and primary links are in [packaging-source-pins.json](evidence/packaging-source-pins.json). Revisit pins through a recorded upgrade check rather than automatic upstream replacement. The app will still download/import validated model versions and quantizations automatically; engineering scripts do not replace that user experience.

## Packaging proof

The [disposable skeleton](../../experiments/packaging/README.md) builds a frozen Python/native component with PyInstaller **6.17.0**, plus a Tauri carrier and embedded assets. The unsigned tar archive is about **20.4 MiB**. It contains its own Python interpreter and selected native module; it does not contain the complete OpenJarvis framework, model weights, owner data, VPS credentials or a production supervisor.

The desktop check verifies the archive manifest after fresh extraction, hides the host home/project source and development interpreter, blocks external networking, launches the actual webview, calls Rust from JavaScript and executes the bundled Python/native component. GTK display-runtime state remains writable for normal rendering; this is a packaging harness, not a production tool sandbox. No WebKit/glycin sandbox was disabled. DOM/IPC completion is recorded; a complete visual/accessibility review is not claimed.

Evidence: [desktop result](evidence/packaging-desktop-probe.json), [local frozen/restart result](evidence/packaging-local-service.json), [SDK manifest](evidence/packaging-sdk.json). The source SDK was extracted privately from signature-verified Fedora RPMs without executing installation scripts or installing host packages. It is host-specific; this is not a byte-reproducible build or fresh-machine installer.

Observed fixes establish build responsibilities:

- Tauri's Linux resource lookup uses the configured product name beneath `lib/<productName>` beside `bin/`; a flat archive and an assumed crate-name directory failed after relocation. The builder now uses the actual configuration.
- Fedora's copied `libgcc_s.so.1` required a glibc ABI unavailable on Ubuntu 24.04. The spec excludes that conflicting OS runtime and uses each tested host's system `libgcc`. The native module's observed GLIBC symbol requirements reach **2.39**; this is one ABI constraint, not proof of universal Linux support.
- The GTK/glycin display stack requires writable temporary/display-runtime state. Read-only-root attempts failed; the final harness preserves normal display permissions while isolating source/home and network.
- An explicit RGBA app icon is required by the pinned Tauri macro. A neutral probe icon was supplied; product branding remains undecided.
- Interrupted RPM downloads were rejected by signature/digest checks and discarded from the private cache. No verification bypass was used.

Preserved failed attempts live beside the successful reports. They are not counted as successful first launches.

## VPS test resource

The owner authorized task-relevant tests on the existing VPS. The verified credential reference is recorded in `.agent`; secret values remain outside this workspace. SSH used the existing pinned host key and a private password file descriptor. The other project's broken helper/interpreter was not modified.

Measured VPS: Ubuntu **24.04.5 LTS**, x86_64, **2 CPUs**, about **7.75 GiB RAM**, about **5.09 GiB available** and **80 GiB free disk** at inspection. Ten containers were already running. Use this as a shared test resource with explicit limits; Colab remains the resource for large-model evaluation.

The frozen component passed store/retrieve/delete and restart persistence on this host. The test process reported UID **65534**, a distinct network namespace with no default route, actual cgroup `memory.max=536870912` and `cpu.max=25000 100000`. It ran in unique transient units with a 45-second lease and private writable synthetic state. Existing container identity/start fingerprints stayed unchanged, and owned test files were removed. See [VPS readiness](evidence/vps-readiness-2026-11-09.json) and [bounded VPS result](evidence/vps-packaging-probe.json).

This validates a headless packaging component under those limits. It does not qualify an Ubuntu desktop, durable worker enrollment, laptop-off continuity, VPS model hosting, provider-specific Google/Azure deployment or M7 acceptance. No public port, permanent service, Drive mount or cloud model allocation was added.

## Required product work and build ownership

| Owner/layer | Required work before product acceptance |
| --- | --- |
| B101 development environment | Separate product layout from experiments, bootstrap exact Python/Node dependencies privately, produce locks and fresh-source fast checks; preserve shared cross-tool controls. |
| B102 desktop/service | Implement authenticated lifecycle/event transport and identity; package the real service; handle crash, readiness, stop and credential references. The current probe's one-shot IPC is not that API. |
| B103/B105 state/jobs | Own canonical IDs, migrations, transactions, event/outbox writes, recovery, acknowledged jobs and cancellation status. Upstream traces/schedulers do not replace these contracts. |
| B104/B204/B402 execution | Enforce residency, pre-discovery policy, proxy-free transport, fail-closed tool errors, context/tool/result checks and process confinement. Qualify async/shared-server cancellation separately. |
| B201/B202 models | Preserve plug-and-play runtime/model setup, official sources/monitoring, versions/quantizations, automatic bare-file imports, runtime compatibility and truthful UI readiness. |
| B303/B304/B306 memory | Add authorized retrieval scopes, durable extraction/provenance, correction, forgetting and crash-safe `.session` projections. |
| B701–B705 remote workers | Enroll a dedicated identity and least-privilege service; implement approved inputs, leases/fencing, persistence, laptop-off execution, cancellation and reconciliation. Operator root SSH is not the product protocol. |
| B903/B904 release | Produce supported-platform installers and native dependencies, notices/model licenses, update/rollback, clean-machine and full acceptance evidence. Recheck GLIBC, system libraries and signing per target. |

No upstream patch set is adopted yet: current adjustments are product-owned experimental wrappers and build specifications. Additional upstream changes require a versioned patch record. Preserve applicable upstream notices before distributing any real product; this experiment is not a completed license inventory.

## Revised forecast and next task

The original 24-week estimate preceded the measured routing, native packaging and lifecycle gaps. The revised forecast is **29 working weeks from M1 start, plus 4–6 weeks contingency**, assuming one full-time developer with coding assistance and the current single-desktop-platform scope. This is a planning estimate, not a promised completion date or an inference from a few fast experiments. The [development plan](../product/DEVELOPMENT_PLAN.md) contains milestone ranges and the next ten work packages.

B001–B005 settle the M0 component-selection gate. M0 experiments do not pass later installer/security/UI acceptance automatically. **B101 is next:** establish the product layout, isolated environments, dependency locks and repeatable checks before implementing the durable application foundation. All R01–R16 features remain required.
