# Source ownership and implementation audit

Date: 9 November 2026, Asia/Karachi. Run: `run_20261108T231930Z_codex_reuse_audit`. Scope: the current application, the interrupted Antigravity B202/F201-1 work, product dependencies, build graph and source-reuse proposals.

The owner's clarification exposed a real architectural mismatch: the application installed and ran the stock Ollama server. Owning its lifecycle and calling it through a private endpoint did not turn that application into our implementation. That boundary has been replaced with selected native source compiled into our own inference worker. The UI, canonical state, permissions, jobs and conversation orchestration were already product code; the audit did not find required OpenJarvis, OpenClaw or DeepSeek applications in the product.

This is an implementation/dependency audit with focused fixes and runtime evidence, not a full security, accessibility or release acceptance review. The entire product vision remains in scope. The [source reuse policy](../product/SOURCE_REUSE_POLICY.md) now controls future adoption.

## Boundary inventory

| Area | Before the correction | Current implementation and assessment |
| --- | --- | --- |
| Desktop/UI | React/Tauri product screens and fixed Rust bridge | Our application code using ordinary framework libraries; retained. The bridge keeps the supervisor credential outside React. |
| Supervisor and API | Our frozen Python/FastAPI service | Retained. It owns authentication, identity, policy, jobs, events and lifecycle. FastAPI/Uvicorn are libraries, not a separate assistant product. |
| State and permissions | Our checked SQLite migrations, direct-user provenance, scoped grants and transactional events | Retained and regression-tested. A model response/tool output cannot issue an owner grant. |
| Conversation lifecycle | Our durable acknowledgement, incremental persistence, stop and restart handling; direct Ollama HTTP streaming inside the class | Lifecycle retained; generation now calls the owned native runtime interface. No inference HTTP endpoint or stock engine API remains in production conversation code. |
| Inference runtime | `bin/ollama serve`, official whole-application archive, `/api/chat` and `/api/generate` | Replaced by our `fyp-inference` executable and private inherited pipes. Its adapted generation loop links selected vendored native libraries; upstream server/CLI/application targets are excluded. |
| Model registry/imports | Our partial catalog/download logic, but GGUF registration depended on Ollama `/api/blobs` and `/api/create` | Own GGUF inspection, hashing, copied immutable blobs and content-based version manifests. Import works before an engine starts. Stable files are watched automatically; originals are retained. |
| Official model source | Registry manifests, blobs, tags and model licenses | These remain data sources, independent of the source's application. Strict-local mode blocks source requests; manual prepared GGUF imports stay available. |
| OpenJarvis | Installed/exercised in M0 experiments; candidate primitives in planning | No product package import/dependency or shipped application. Future memory/agent primitives must be source-adapted with provenance. M0 evidence does not mean those product features exist. |
| OpenClaw / DeepSeek Harness | Source-inspected candidates and optional adapter proposals | No product application/runtime dependency. Old whole-application integration proposals are superseded. Source-adapt selected features into our loop/contracts. |
| Native retrieval | M0 frozen native retrieval experiment | Not current product memory. M3 still owns scoped/provenance-aware memory and folder history. |
| Colab/model API experiments | Separate engineering model hosts and transport tests | Preserved as test equipment. They are not local-app requirements or an automatic fallback. |
| VPS/remote workers | Historical bounded compatibility probe and authorized resource | No production remote worker yet. Earlier Ubuntu results do not qualify the new native executable. No VPS/cloud allocation was made during this run. |

Ordinary libraries, the Python interpreter and OS runtime dependencies remain. Source reuse does not mean claiming authorship of third-party kernels or rewriting React/SQLite. The distinction is recorded explicitly rather than hidden behind the phrase “product-owned.”

## Findings and corrections

| Finding | Action and evidence |
| --- | --- |
| **Required stock application contradicted source ownership** (FLG-017) | Replaced the runtime, stream transport and model registration boundary. Legacy lifecycle/installer moved to `experiments/legacy_ollama/`, excluded from production startup/import/frozen module graphs. Current source guard and actual offline desktop pass without the foreign runtime. |
| **Matching-size corrupt weights could be labelled verified** (FLG-018) | Validate SHA-256; cache against size/mtime/ctime; detect same-size mutation; repair downloads replace bad content. Native load independently hashes the selected weights and inspects GGUF. Regression passed. |
| **Frozen build omitted catalog.json** (FLG-019) | Added explicit data packaging. The extracted desktop starts and chats with the real frozen service. Source-only tests would not catch this omission. |
| **Retry keys survived a changed payload; acknowledgements could erase new typing** (FLG-021) | Reuse a key only for the same conversation/text, keep text typed while awaiting acknowledgement, and deduplicate acknowledged messages. Three frontend regression checks pass. |
| **Refused deletion could first stop the active model** (FLG-023) | Check for an in-progress model task before unload/delete. Regression confirms a refused operation never calls unload. |
| **Restored backend files could leave status stuck invalid** (FLG-024) | Successful re-verification restores a stopped/verified state; the UI re-check invokes verification. Tests corrupt and restore matching files. |
| **Old model qualification/ranking labels could imply native-backend proof** | Keep historical qualification separate. Only the measured native CPU 1.7B profile has current qualification; untested combinations are labelled accordingly. Removed unsupported comparative quality claims. |
| **New worker ABI differs from the older VPS proof** (FLG-020) | Measured GLIBC **2.43** requirement. Current binary is qualified on the Fedora target only; GPU/Ubuntu/Colab builds must be compiled and tested for their own hosts. |
| **Official variant selection remains incomplete** (FLG-022) | Explicitly retained under B202 before Done/B205. Current UI offers a small pinned catalog, manual source checks and native imports; discovered variants are not yet a full preview/pin/download flow. |

The command retry path also defensively refuses an unexpected command type rather than assuming two message rows. This is hardening; the audit does not claim a demonstrated cross-type hash collision or exploit.

## Native source adaptation

Upstream: [llama.cpp at the immutable selected revision](https://github.com/ggml-org/llama.cpp/tree/7d7f0287530bc8981690f361d8c1627dbae1c99a). Selected source lives in `vendor/llama.cpp`; **1,862 unmodified files** have pinned hashes in [the provenance manifest](../../vendor/llama.cpp.provenance.json). The application/server/CLI/tools/common/example trees are excluded. CMake disables upstream applications, networking/download helpers, subprocess support and RPC. The build targets only the libraries needed by our executable.

Our [worker](../../services/inference/worker.cpp) adapts the upstream simple-chat template/tokenization/batch/decode calls into a bounded private-pipe protocol: context/output limits, cancellation, UTF-8-safe incremental frames, explicit failures and parent-death cleanup. The supervisor owns model identity, readiness, lifecycle, input history, authority and persistence. No provider discovery, external fallback, shell endpoint or HTTP inference server is added.

The [native build guide](../../services/inference/README.md) records the boundary. Native components retain their MIT notices; the JSON component's [license](../../vendor/LICENSE.nlohmann) and notices are bundled. Unmodified kernel files remain upstream work; the product-specific protocol and integration are ours. This is not the complete product's license inventory; B903 still owns that release gate.

Current test profile: CPU, 4,096-token context, bounded output, Qwen3 1.7B Q4_K_M. Actual token count is checked before decode; excessive input fails explicitly. These limits are not claims about the full model family or future cloud/GPU performance. GPU support/selection, larger contexts, richer templates and tool-call qualification remain named tasks.

## Verification

The final in-place check passed **73 foundation/integration tests**, **3 frontend retry/draft tests**, and **32 existing engineering regressions**: **108 checks** in total. Contract projection drift, TypeScript typecheck, production frontend build and the application-boundary guard passed. Some foundation tests explicitly retain the historical Ollama transport as comparison fixtures; the native tests are distinct. Do not treat the aggregate count as 108 native-model quality tests.

The final clean-source copy independently bootstrapped and passed **68 foundation tests, 3 frontend checks and 32 regressions**, with **5 prepared real-engine tests skipped** because the private runtime/weights were deliberately absent. It copied the vendored source, not `.local`, another project's environment or model weights. See [fresh-source evidence](evidence/fresh-source-check.json).

The separate [real native model proof](evidence/native-reuse-real-conversation.json) verified a completed conversation, recall of a prior fact, cancellation with partial text preserved, and identical saved messages after reopening. Measured cancellation was **0.103 s** in that recorded run. The final suite exercised the same native path again. This demonstrates named tasks on the measured small CPU model, not broad model-quality certification.

The [final extracted desktop smoke](evidence/native-reuse-desktop.json) passed using the actual React → Rust → frozen supervisor → our native worker path. It verified authentication, durable job restart/recovery, model readiness, real chat, chat cancellation/persistence, owned stop and credential/descriptor cleanup. Only model weights were supplied read-only; no Ollama executable/runtime directory was supplied. Project source and development Python were hidden and external networking was unavailable. It verified all **40** archive manifest files. The measured chat reply took **1.946 s** in this run.

A [second final packaged run without model weights](evidence/native-reuse-desktop-no-model.json) also passed: the backend was present, `model_ready` remained false, no model was invented/downloaded, and the app truthfully reported that it could not answer. Both runs exited cleanly. The normal GTK/display environment remains available; this is a packaging test, not the future tool sandbox.

The production import/frozen module graphs exclude `experiments.legacy_ollama`, OpenJarvis, OpenClaw and DeepSeek application packages. The native executable has no observed undefined socket/connect/getaddrinfo symbols; runtime isolation is independently exercised by the offline packaged test. These checks have specific scope and do not prove resistance to arbitrary same-user malware or replace a security review.

Final unsigned preview: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, **29,116,464 bytes**, SHA-256 `d32a0d8a7ded261736e7ec0ecf351e2c2dd767dfc9bea711b336eb6465ec3614`. It contains no model weights and is not a signed release installer. Use a matching frontend/service/backend bundle; release upgrade/rollback acceptance remains B903.

One final clean-copy attempt failed after qualification labels changed: a legacy fixture still assumed 0.6B was the default qualified model. The fixture now requests its advertised model explicitly; current native qualification was not weakened to satisfy it. The failed attempt is [preserved](evidence/native-reuse-fresh-source-attempt02.json), alongside the successful final run. Earlier development failures and private logs remain available. Starlette/httpx still emits the tracked deprecation warning.

## Current status and remaining work

OPS008 source audit and F201-3 native source adaptation are complete. F201-1 is retargeted from installing another application to bundled native backend provisioning/integrity. B202 has substantial implemented, tested work but remains unfinished: broader official versions/quantizations in the UI, explicit monitoring behavior, long-transfer/shutdown bounds, full native model lifecycle qualification and final installed-state review. Do not mark B202 or M2 complete yet.

Before B205: finish B202, B204 recovery/resource/offline cases, F201-2 actual GPU/target builds and F203-1 fully offline onboarding. Prior model tests tied to Ollama remain historical and must not be transferred automatically to a different native backend. Memory, tools, responsibilities, external intelligence and remote workers remain in their original milestones, now governed by source adaptation rather than required companion apps.

The [live tracker](../../.progress_tracker), [handoff](../../.session), [owner source policy](../product/SOURCE_REUSE_POLICY.md) and [follow-up definitions](../product/followups/README.md) carry this forward for other coding tools.


## Subsequent implementation — native CUDA and B202

The unfinished state above records the OPS008 closeout. The subsequent owner-requested work is in [B202/CUDA results](B202_CUDA_RESULTS.md): native CUDA and separate CPU fallback workers, actual Next Q4 full-GPU/hybrid/tool qualification, and the complete official variant/model library workflow. The current dependency policy remains unchanged. One selected loader file now has an explicitly hashed patch for legacy Next GGUF naming/KV-head metadata; 1,861 selected library files remain unchanged. Historical stock-runtime tests remain labelled experiments.
