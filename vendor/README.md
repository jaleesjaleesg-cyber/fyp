# Selected upstream source components

`llama.cpp/` contains selected library source and component build files from the immutable revision in `llama.cpp.provenance.json`. Application/server/CLI/tools/common/example trees are excluded. Unmodified selected files have recorded SHA-256 values checked before build. The executable and protocol are in `services/inference/`, with its source adaptation described there.

Preserve original file headers, root/embedded component licenses, and `LICENSE.nlohmann`. Native build artifacts include the ggml/llama.cpp MIT notice and JSON component notice/license. This is not the complete product's release license inventory; B903 must also inventory Python, React/Tauri, OS dependencies and model licenses.

## Recorded adaptations

One selected llama.cpp file has an explicit local patch: `src/models/qwen3next.cpp`. `patches/qwen3next-legacy-dt.patch` adapts the published registry GGUF migration contract (legacy dt tensor alias and KV-head array normalization). The original 1,862-file hash inventory stays intact; builds validate 1,861 unchanged files and the recorded patched hash. The upstream migration source revision and MIT license are retained; no stock inference application or complete compatibility layer is copied or executed.

`model-templates/` retains the immutable official Qwen3-Coder-Next reference template and the Qwen3 chat template embedded in the pinned Qwen3 GGUF files, with their source/hash records and Apache-2.0 license. Selected format behavior is adapted in our `services/inference/tools.hpp`, with no Jinja execution or third-party tool dispatcher. Native bundles include both component notices.

`deepseek-acp/` retains the selected Agent Client Protocol (`packages/acp/acp/`) reference source, `SAFETY.md`, and `LICENSE` (MIT) from `deepseek-ai/deepseek-harness` at immutable revision `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159`, with SHA-256 verification in `deepseek-acp/provenance.json`. Selected JSON-RPC 2.0 NDJSON session/prompt/update/cancel/close wire semantics and workspace parameter guards are adapted into `services/supervisor/src/fyp_supervisor/acp_worker.mjs` and `harness.py`; whole-application Cordis/DSH agent runtime, MCP servers, and `additionalDirectories` are excluded, and frozen supervisor bundles retain `LICENSE` and `SAFETY.md`.
