# B001 Hardware and Development Baseline

Captured UTC: 2026-11-08T16:07:21Z. Status: inventory complete; inference and packaging validation remain separate experiments.

## Measured environment

| Item | Observed value |
| --- | --- |
| Initial prototype target | Fedora Linux 44, x86_64, on the current machine |
| Kernel | 7.2.7-200.fc44.x86_64 |
| Processor | AMD Ryzen 7 4700U with Radeon Graphics; 8 physical cores / 8 logical CPUs |
| Installed RAM | 14.97 GiB |
| Available RAM at capture | 5.70 GiB; changes with other applications |
| Swap configured | 12.00 GiB; not a substitute for inference RAM |
| Free workspace disk at capture | 47.72 GiB; available space changed during the inspection |
| Graphics | Integrated AMD Renoir/Radeon Vega; no NVIDIA device/CLI observed |
| GPU inference | Not tested; device presence does not prove ROCm/Vulkan compatibility |
| Python | System 3.14.7; additional 3.11.15 available |
| Node and npm | Node 20.20.2, npm 10.8.2 |
| Rust/Cargo | rustc 1.98.1 and cargo 1.98.1 available |
| Containers/isolation | Docker/Podman/bubblewrap CLIs available; daemon access and confinement not verified |
| Ollama before experiment | No CLI on PATH; default loopback API unreachable |
| Tauri-related development metadata | GTK 3, WebKitGTK 4.1, JavaScriptCoreGTK 4.1, and D-Bus pkg-config checks failed |
| Repository | The workspace is not yet a Git repository; initialization belongs to the implementation foundation |

The machine inventory is [environment-2026-11-08.json](environment-2026-11-08.json). Regenerate with:

```bash
python3.11 scripts/inspect_environment.py --probe-ollama --output docs/development/environment-2026-11-08.json
```

The collector reads local system/tool information and an explicit loopback API probe. It does not read credentials, enumerate personal accounts, or install anything.

## Initial engineering decisions

1. Use the current Linux/x86_64 machine for the first prototype and first packaging experiment. This is a development target, not a promise of Windows/macOS support or a permanent owner market choice.
2. Start with CPU inference and one loaded model. GPU acceleration remains unverified and is not required for the first proof.
3. Use Python 3.11.15 in a project-private virtual environment. The inspected OpenJarvis package declares Python >=3.10,<3.14, so the system Python 3.14 is outside that range. [Pinned package metadata](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/pyproject.toml).
4. Do not change global Node/npm settings. The inspected frontend requires Node >=22.22 and npm >=11.19.0,<12; the existing tools do not satisfy those ranges. Resolve a private frontend toolchain before a frontend build. [Pinned frontend metadata](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/frontend/package.json).
5. Missing native desktop build metadata is a packaging prerequisite, not a blocker for the initial Python/model experiment. No system packages have been installed by this inventory.

## Candidate model profiles

These are experiment choices, not measured capability or latency claims.

| Profile | Candidate | Initial limits | Purpose |
| --- | --- | --- | --- |
| Smoke test | qwen3:0.6b, listed as a 523 MB Q4_K_M model | CPU; one request/model; context 2,048; short bounded output; thinking disabled | Real generation and a small bounded file-read/tool loop |
| Follow-up capability check | A larger locally fitting tool-capable model selected after the smoke test | Download size and resident memory checked before use | Investigate quality failures; not an automatic cloud fallback |

The [official model page](https://ollama.com/library/qwen3:0.6b) advertises tools support. That is not proof of reliable agent behaviour on this machine. Save the actual downloaded digest and observed tool outcomes before treating a profile as verified.

## Access and resource readiness

- Public upstream repository reads succeeded through the existing GitHub CLI. No account identity, spending allowance, or unrelated repositories were inspected.
- Hosted-model accounts/credits are unverified and unnecessary for the local smoke test. Do not claim that an installed SDK proves access.
- Google Cloud CLI is absent from PATH. Azure CLI is present, but its version command timed out. Neither establishes authenticated cloud access.
- VPS, Google Cloud, and Azure hosts are not enrolled or verified. Treat those as later live-test prerequisites.
- A project-private Ollama runtime and model download are needed for B002; no global service or login is needed. Initial downloads require internet; later disconnected inference is a separate check.

## Next experiment

B002: create a disposable project-private OpenJarvis/Python/Ollama environment, pin runtime/model artifacts, run real generation and one permitted tool task, and record outputs, timings, selected configuration, and limitations. B003 can independently exercise the native retrieval packaging after this inventory.

No app UI, production memory, background agent, external-provider call, or remote worker was implemented by B001.

## Cloud experiment tier verified after owner clarification

The owner authorized Google Colab model experiments and reported access to 80/96 GB VRAM and approximately 176 GB host RAM. This supersedes treating laptop RAM as the experiment ceiling.

A fresh task-scoped **G4 session without `--high-mem`** was verified at 2026-11-08T16:16:26Z:

| Resource | Observed allocation |
| --- | --- |
| GPU | NVIDIA RTX PRO 6000 Blackwell Server Edition |
| CUDA-reported VRAM | 101,974,081,536 bytes, about 94.97 GiB |
| Host RAM | 189,928,583,168 bytes, about 176.88 GiB |
| CPU count | 48 |
| Available /content disk | Approximately 235 GiB at capture |
| CUDA execution | A real tensor multiplication returned the expected value 11.0 |

See [hardware evidence](evidence/colab-g4-default-resource-2026-11-08.json) and [the first 8B model/tool result](evidence/colab-qwen8b-poc-2026-11-08.json). Qwen3-8B ran in BF16, generated the requested response, selected the real pinned OpenJarvis file-read tool, returned an unknown synthetic marker after reading it, and denied a path outside the tool's allowed directory. This is a smoke test, not a general benchmark or a production remote-worker implementation.

The CLI used its existing authenticated account; account identifiers and credential values are intentionally excluded from these project reports. `whoami`, `sessions`, and `usage` were checked before allocation. Both successful sessions were terminated, and the follow-up session query reported no active server assignments.

Requests combining H100 or G4 with `--high-mem` were rejected. An A100 high-memory request returned service unavailable. These observations do not prove permanent entitlement limits; the plain G4 configuration is the confirmed working path. The 80 GB profile is not yet live-verified.

Keep the local 0.6B model for CPU/packaging/offline text checks: its subsequent agent/tool test failed and it is not an approved assistant profile. A 1.7B local comparison is recorded in [M0 results](M0_RESULTS.md). Use the verified Colab tier for larger model quality, context, harness, and memory experiments. Larger models remain candidates until their actual task outcomes are evaluated.

Drive was not accessed or mounted. The installed CLI's Drive-mount flow expects interactive consent. A future project-scoped cache/results layout can use a dedicated FYP folder after the connection is established; unrelated Drive content is outside the experiment scope. Colab VM lifetime remains ephemeral, so it is an experiment target rather than the promised always-on VPS worker.

The initial cloud model test did not record its Hugging Face commit hash. Its exact submitted script and result are archived; a later source query supplies an immutable revision for subsequent runs, without rewriting the original test's provenance.
