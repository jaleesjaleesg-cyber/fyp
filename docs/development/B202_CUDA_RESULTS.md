# Native CUDA (F201-2) and model library (B202) results

Date: 9 November 2026. Runs: `run_20261109T001736Z_codex_cuda_b202` (implementation and qualification), `run_20261109T010743Z_claude_cuda_b202_recovery` (throughput benchmark, adversarial review and hardening), and `run_20261109T014731Z_antigravity_m2_closeout` (post-review GPU recheck and closeout). Product engine: our own `fyp-inference` worker over selected vendored llama.cpp/ggml `7d7f0287530bc8981690f361d8c1627dbae1c99a`. No stock inference application, server or companion AI program was installed or run.

## What was built

**Native acceleration (F201-2).**

- `scripts/build_inference.py --cuda` compiles CUDA kernels into our worker. CUDA bundles also contain a separately compiled `fyp-inference-cpu`, so a host without a usable driver can still run on the processor. The build checks every vendored file's hash (including unexpected unpinned files across the full `vendor/` tree) and the one recorded local patch, and records the build in `backend.json`.
- `fyp-inference --hardware` reports actual CUDA support and each device's free and total memory. Ready frames report how many layers were really offloaded, the context size, device memory, and actual measured `gpu_weight_bytes`, `host_weight_bytes` and `weight_buffers` from `llama_get_memory_breakdown(ctx)`.
- Execution settings are Auto, GPU or CPU, plus device, GPU layers and context tokens. They are persisted, use the same contract in every layer, and appear in Engine. GPU layers accept −1 (all), 0 (processor) or a positive count (hybrid).
  - Auto plans full or partial offload from free VRAM, not total VRAM. If a CUDA allocation fails, it retries the same model on the CPU and reports the reason.
  - Explicit GPU mode refuses to run when no device or not enough VRAM is available. It never falls back silently, and nothing switches to an external provider.
  - The UI shows estimates separately from the measured weight bytes the worker confirms.
- The worker gets driver library paths only from known root-owned system locations. Ambient `LD_LIBRARY_PATH` and proxy settings are never inherited.
- The Qwen3-Coder-Next tool-call format comes from its pinned public template (`vendor/model-templates/`, Apache-2.0) and is reimplemented in our bounded C++ `tools.hpp` using `Segments` so ChatML control tokens (`<|im_start|>`, `<|im_end|>`) are parsed only in trusted scaffolding while untrusted message/tool content is tokenized literally (`parse_special=false`). Model output becomes structured tool *proposals* only. Undeclared tools, unknown or duplicate arguments, values that fail their type or enum, and malformed or trailing content are rejected. Running general product tools remains B401.
- One selected loader file, `vendor/llama.cpp/src/models/qwen3next.cpp`, carries a hashed, recorded patch (`vendor/patches/qwen3next-legacy-dt.patch`). Published registry Qwen3-Next GGUFs use a legacy `ssm_dt` tensor name and a KV-head array containing zeros. The patch adapts the documented migration contract, under its MIT license with the source revision retained. It applies only when the legacy tensor marker is present, and model bytes are never changed. The other 1,861 selected files are unchanged.

**Model library (B202).**

- **Official versions and quantizations.** Under *Choose an official version or quantization*, you pick a discovered variant or enter a repository and tag. Review fetches only the manifest and config, then shows the quantization, download size and the immutable manifest SHA-256. Pinning re-fetches the manifest and refuses if it changed since your preview. Pins are saved in `official-pins.json` (mode 0600), with pin IDs and storage tags derived from `repository:tag@sha256` so different tags sharing a manifest remain distinct. A newer upstream manifest therefore becomes a separate version beside the installed one, which gives you rollback by switching or deleting. Pins that fail validation are quarantined individually, not trusted, and an error is shown without dropping sibling valid pins.
- **Downloads.** Downloads are verified and resumable. Cancel shuts down the in-flight socket, so even a transfer that has stalled before its first byte stops within a bounded time. Switching `source_access` to `strict_local` through the desktop bridge runs on its own HTTP client with a short timeout so an in-flight source request cannot block it. Closing the manager is bounded the same way.
- **Imports.** The library accepts bare GGUF files and `.fypmodel` package folders. Packages must have exactly one GGUF and bounded, hashed ancillary files. Unsafe paths and symlinks are refused. Stable files are detected automatically, originals are preserved, and nobody writes a manifest by hand.
- **Truthful status.** Models show incomplete, corrupt, checking (large-file integrity runs in the background), incompatible (not exactly one valid GGUF) or verified.
- **Explicit actions.** Unload is a separate action. Deleting the active model unloads it first, and shared blobs are kept.
- **Source monitoring.** Optional source monitoring is off by default and runs every 1–168 hours. It only reports changes and never replaces an installed pin. It pauses in strict-local mode, where all review, pin, monitor and download traffic is refused and active transfers are interrupted.
- **Independent of hardware.** Model management does not depend on the compute backend. CPU and CUDA builds share the same store, protocol and UI.

## Qualification on the actual NVIDIA target

The target was a Colab G4 session owned by this run and authorized by the owner: NVIDIA RTX PRO 6000 Blackwell Server Edition (95.6 GiB VRAM), compute capability 12.0, driver 580.82.07, AMD EPYC 9B45 with 48 logical CPUs, 177 GiB RAM, Ubuntu with GLIBC 2.39.

- The worker was built on that host with `CMAKE_CUDA_ARCHITECTURES=120`. Both of its binaries require GLIBC ≤ 2.38. The post-review bundle is `.local/product/fyp-native-cuda-colab-sm120.tar.gz`: 51,028,318 bytes, sha256 `b5b9ad207cec6553204f6557f3ce35195338f666aa2de54ef5f176b7c1f6f509`, private and unsigned.
- Qualification ran through the product `NativeRuntime` and `Conversations` with the locked Python 3.11.15 environment. Prompts were synthetic only.
- The model was the pinned `qwen3-coder-next:q4_K_M`: manifest `ca06e9e4…2074`, a 51,741,599,936-byte weight blob, hash-verified before loading.
- After the adversarial review hardened `worker.cpp` (measured weight breakdown), `tools.hpp` (segmented control-token isolation), `CMakeLists.txt`, `native_runtime.py` and `compute.py`, [`native-cuda-recheck.json`](evidence/native-cuda-recheck.json) re-verified the exact post-review source hashes on the Colab G4 GPU: full GPU (`gpu_weight_bytes=1,178,298,368`, `host_weight_bytes=175,030,272`), 10-layer hybrid (`gpu_weight_bytes=556,817,408`, `host_weight_bytes=796,511,232`), CPU (`gpu_weight_bytes=0`, `host_weight_bytes=1,353,328,640`, `fyp-inference-cpu`), GPU streaming cancellation (0.097 ms) and worker reuse, literal tokenization of `<|im_end|>` inside user input, Auto CPU fallback when GPUs are hidden (`CUDA_VISIBLE_DEVICES=""`), and explicit GPU refusal.

### Readiness, streaming, cancellation and tools

Evidence: [`native-cuda-qualification.json`](evidence/native-cuda-qualification.json) and post-review [`native-cuda-recheck.json`](evidence/native-cuda-recheck.json), both of which passed.

| Phase | Allocation confirmed by the worker | Result |
| --- | --- | --- |
| Qwen3 1.7B, CPU | 0/29 layers (0 B GPU / 1.26 GiB host weights) | Answer `NATIVE_OK`; no GPU memory used by the worker |
| Qwen3 1.7B, 10-layer hybrid | 10/29 layers (531 MiB GPU / 760 MiB host weights) | Answer `NATIVE_OK`; worker used 1,648 MiB VRAM |
| Qwen3 1.7B, GPU | 29/29 layers (1.10 GiB GPU / 167 MiB host weights) | Answer `NATIVE_OK`; worker used 2,548 MiB VRAM |
| Next Q4, Auto, 16,384-token context | 49/49 layers | Worker used 50,624 MiB VRAM and 0.84 GiB host RSS. See the details below this table. |
| Next Q4, 12-layer hybrid, 4,096 tokens | 12/49 layers | Answer `HYBRID_OK`; 12,676 MiB VRAM; the remaining layers ran from system RAM |
| GPU hidden (`CUDA_VISIBLE_DEVICES=""`), Auto | 0/29 layers, `fyp-inference-cpu` | Ran on the CPU. Explicit GPU was refused with "explicit GPU mode cannot fall back". The loaded model stayed ready. |

Details of the Next Q4 Auto phase:

- A durable streamed conversation produced its first piece after 0.107 s, and a later turn recalled "Teal".
- Cancelling after 10 pieces took 0.17 ms from the request to the terminal cancelled frame. The worker was then reused: `REUSED_OK`.
- Tools:
  1. The model proposed `read_probe({"key":"verification"})`.
  2. Our parser validated the proposal against the declared schema. The experiment then performed only that exact allowlisted synthetic lookup.
  3. The model's final answer contained the random token the tool returned.
- The conversation snapshot was preserved after reopening.

The separate fallback evidence is in [`native-cuda-cpu-fallback.json`](evidence/native-cuda-cpu-fallback.json).

### Sustained throughput and memory

Evidence: [`native-cuda-throughput.json`](evidence/native-cuda-throughput.json). The prompt was a single explanatory request with a 4,096-token context. Decode speed excludes the first piece.

| Model | Layers on GPU | Tokens | First piece | Decode | Worker VRAM | Worker host RSS (of which private) |
| --- | --- | --- | --- | --- | --- | --- |
| Next Q4 (51.7 GB) | 49/49 | 256 | 0.023 s | 221.5 tok/s | 50,330 MiB | 0.83 GiB (0.49 GiB) |
| Next Q4 | 24/49 | 128 | 0.216 s | 36.4 tok/s | 24,950 MiB | 48.9 GiB (0.57 GiB) |
| Next Q4 | 12/49 | 128 | 0.309 s | 25.9 tok/s | 12,678 MiB | 49.0 GiB (0.61 GiB) |
| Qwen3 1.7B | 0/29 (CPU) | 128 | 0.114 s | 83.7 tok/s | — | 2.37 GiB (1.11 GiB) |
| Qwen3 1.7B | 29/29 | 256 | 0.007 s | 543.2 tok/s | 2,550 MiB | 0.66 GiB (0.32 GiB) |

Loading and checking Next Q4 took about 32 s with a warm page cache.

**How to read the hybrid host memory.** In both hybrid runs the worker's resident set is the whole memory-mapped weight file: about 48.3 GiB of clean, file-backed, reclaimable pages, including pages for layers already copied to the GPU. Private memory stays under 0.7 GiB. On a host with less RAM, the kernel can evict pages belonging to GPU-resident layers, but the processor layers must stay resident or the system will thrash. The planner's host estimate counts only the processor share of the weights, so it matches the steady-state working set rather than the first-load RSS. This is recorded as FLG-025 for B204/B904 resource admission.

### Failed attempts, kept as evidence

1. [`attempt01`](evidence/native-cuda-attempt01-driver-path.json): the sanitized worker environment hid Colab's `libcuda.so.1`, so detection reported no CUDA. Fixed with trusted driver paths and the CPU fallback binary.
2. [`attempt02`](evidence/native-cuda-attempt02-gguf-alias.json): the small model passed on CPU and GPU, but Next failed to load because the pinned loader expected `ssm_dt.bias`. Fixed with the name alias.
3. [`attempt03`](evidence/native-cuda-attempt03-gguf-heads.json): Next still failed because its KV-head array contained zeros. Fixed by the gated normalization in the same patch.

## B202 library verification

- **Live product API on the GPU host** ([`b202-live-native-library.json`](evidence/b202-live-native-library.json)): an authenticated `fyp_supervisor` service, driven over HTTP, completed:
  - an official preview of `qwen3:1.7b`
  - a real download, cancelled after more than 2 MiB in 0.027 s with a 4,620,288-byte partial file kept
  - a resumed, verified download of 1,359,293,444 bytes
  - a native readiness check (2.12 s)
  - a pinned second version that coexisted with the first
  - a switch, explicit unload and delete, with shared blobs kept
  - a strict-local bare-file import, readiness check and active delete, with the original file preserved
- **Local real weights, offline** ([`b202-real-native-lifecycle.json`](evidence/b202-real-native-lifecycle.json)): in a fresh writable profile with network access patched to fail, two imported identities shared bytes. The run completed four real native switches, an explicit unload, and an active delete that kept the shared blobs, and all originals were preserved.
- **Owner-supplied bare GGUF** ([`b202-real-import.json`](evidence/b202-real-import.json)): Qwen3 0.6B Q4_K_M registered with a content-based version and passed the real answer check, and the user's file was preserved.
- **Official variant preview** ([`b202-official-variant-preview.json`](evidence/b202-official-variant-preview.json)): Next Q4 showed its 51.7 GB size and manifest before download, and no weights were fetched.
- **UI** ([`b202-ui-review.json`](evidence/b202-ui-review.json)): recorded responses were replayed in a browser at 1,100 and 760 px. There was no horizontal overflow, every input was labelled, and the design detector reported no findings. This was not a native-window, screen-reader or contrast acceptance test; that remains B902.
- **Final `python3.11 scripts/dev.py check`** and Rust unit tests after the adversarial review fixes: **162 foundation and integration tests**, **2 Rust bridge tests**, **3 frontend tests** and **32 engineering regressions** passed, the source-reuse guard reported no findings, and the TypeScript build succeeded. New suites:
  - `test_compute.py`: planning, refusals, contract bounds, persistence, refusal during generation, loader-environment sanitizing
  - `test_model_variants.py`: preview, pin, download and restart, changed-preview refusal, unsupported bundles, monitor with strict-local, bounded stalled cancel and close, rejection of redirected pins, package import, re-import with no second copy, per-entry quarantine, distinct tag pin IDs
  - `test_native_tools.py`: parser and formatter accept and reject cases, segmented control-token injection isolation
  - `test_native_worker_placement.py`: real GGUF tensor breakdown and control-token literal tokenization in `fyp-inference`
  - `test_native_worker_provenance.py`: full `vendor/` tree verification and unexpected file rejection
  - the real writable-library lifecycle test and Rust non-blocking `settings_set` test

## Limits and what remains

- CUDA qualification covers one NVIDIA target, Blackwell sm_120, Ubuntu GLIBC 2.39, with a CUDA build made on that host. The Fedora development build is CPU-only, and this laptop has no NVIDIA GPU. Other NVIDIA generations, AMD/Intel acceleration, redistributable CUDA runtime packaging, installers and signing remain B903 (FLG-020).
- Large-model CPU-only speed was not measured; the CPU and GPU comparison used the 1.7B model. Tool behavior was proven once with a synthetic allowlisted tool. Model quality, routing and maximum usable context are not claimed (B406). General tool execution is B401.
- Automatic Auto-hybrid sizing, which picks a partial layer count because VRAM is short, is covered by unit tests. On real hardware only manual layer counts (12 and 24) were exercised, because the G4 had enough VRAM for full offload.
- Out-of-memory handling and engine-crash recovery during generation are B204. FLG-025 covers hybrid page-cache accounting.
- Adapters, multimodal projectors, split GGUF shards and non-GGUF formats are refused or marked incompatible; they are not supported.

Reproduce: `python3 scripts/native_colab.py --ttl 7200 --jobs 8`, followed by `experiments/cloud/native_throughput.py` on the prepared host. See [development commands](DEVELOPMENT.md) and the [native worker README](../../services/inference/README.md).
