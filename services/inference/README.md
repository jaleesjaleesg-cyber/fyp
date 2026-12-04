# Native inference worker

Our `fyp-inference` executable links selected llama.cpp/ggml libraries at `7d7f0287530bc8981690f361d8c1627dbae1c99a`. It builds no upstream assistant application, server, CLI, downloader or UI. The supervisor owns model storage, permissions, history, persistence and lifecycle. Generation uses inherited private JSON-line pipes; there is no inference HTTP listener.

## Builds

```sh
python3 scripts/build_inference.py
python3 scripts/build_inference.py --cuda --cuda-architectures native --jobs 8
```

CMake, a C/C++ compiler and Ninja or Make are development prerequisites. CUDA builds also need the target NVIDIA toolkit/driver. Build on the intended ABI host; the Fedora CPU binary requires GLIBC 2.43, while Colab is built separately on its Ubuntu host. CUDA architecture settings are target-specific, not a promise that one binary covers every NVIDIA generation.

CUDA builds bundle both the CUDA worker and a separately compiled `fyp-inference-cpu`. Missing CUDA runtime/driver support can therefore fall back to our CPU binary. Driver library lookup uses known root-owned OS paths, never arbitrary ambient loader paths. CUDA builds require the matching NVIDIA runtime libraries on the qualified host; complete target-specific redistribution/installers remain B903. CPU builds need no CUDA libraries. Both builds use the same model store and protocol.

Inputs are checked against recorded source hashes and explicit local patches before compilation. The selected legacy Qwen3-Next GGUF compatibility patch is in `vendor/patches/`: it normalizes the documented KV-head array and resolves the `ssm_dt` name alias without modifying model bytes. MIT notices and the exact source revision are retained.

## Protocol and execution

`--version` reports protocol/revision; `--hardware` reports actual native CUDA support and device free/total bytes. Generation startup receives model path, bounded thread count, parent PID and optional JSON allocation (`gpu_layers`, `context_tokens`, `device`). Ready frames report actual offloaded/total layers, context, architecture and device memory. Positive layer counts enable hybrid placement; zero selects CPU; minus one requests all layers. The supervisor's Auto policy can select a smaller layer count before starting.

Requests carry messages and bounded output length; `count_only: true` returns exact formatted `prompt_tokens` and the effective `context_tokens` without decode. The count path shares the generation formatter/tokenizer and does not reset generation-recovery attempts. Text pieces are hex-encoded to preserve partial UTF-8. Terminal frames report completion/cancellation and token counts. SIGUSR1 requests cancellation; the supervisor terminates an unresponsive worker within its cancellation bound. Parent-death cleanup and process groups prevent detached inference children. Tokenization enforces the configured context budget; maximum context and allocation remain model/device-specific.

The optional Qwen3-Coder-Next XML formatter/parser adapts its pinned public template format. Tool calls are structured proposals, never executable authority. The real GPU experiment dispatches one exact allowlisted synthetic lookup; general product tool execution/readiness/routing remains B401/B406. Other architectures must be qualified before advertising tool support.

`python3 scripts/build_desktop.py [--cuda --cuda-architectures native]` bundles the chosen backend and verifies every recorded file. See [results](../../docs/development/B202_CUDA_RESULTS.md), [source policy](../../docs/product/SOURCE_REUSE_POLICY.md) and [provenance](../../vendor/llama.cpp.provenance.json).
