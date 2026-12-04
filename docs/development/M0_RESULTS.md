# M0 Foundation Experiment Results

Date: 8 November 2026. Task ownership and current completion status live in [the tracker](../../.progress_tracker). These are component experiments, not an installed desktop product or completed feature acceptance. The [model evaluation plan](MODEL_EVALUATION_PLAN.md) covers larger cloud candidates and the evidence needed to select assistant profiles.

## Verified results

| Experiment | Observed result | Evidence |
| --- | --- | --- |
| B001 local environment | Fedora x86_64, Ryzen 7 4700U, approximately 15 GiB physical RAM; private Python 3.11 selected | [Baseline](HARDWARE_BASELINE.md), [raw inventory](environment-2026-11-08.json) |
| Colab resource probe | G4 without `--high-mem`: RTX PRO 6000 Blackwell, 94.97 GiB CUDA VRAM, 176.88 GiB host RAM; actual CUDA calculation passed | [Measured allocation](evidence/colab-g4-default-resource-2026-11-08.json) |
| Cloud model/tool smoke test | Qwen3-8B BF16 generated text, selected and executed the pinned OpenJarvis file-read tool, then returned the unknown marker; outside-directory access was denied | [Result](evidence/colab-qwen8b-poc-2026-11-08.json), [log](evidence/colab-qwen8b-poc-2026-11-08.log) |
| Private local runtime | Ollama 0.40.15 archive and imported model blobs verified by SHA-256 before execution; runtime and model state kept in ignored project storage | [Runtime integrity](evidence/runtime-integrity.json), [0.6B model integrity](evidence/local-model-integrity.json) |
| Offline local text generation | OpenJarvis/Ollama with qwen3:0.6b returned `LOCAL_MODEL_OK`; external connection failed with network unreachable in an isolated network namespace | [Third 0.6B attempt](evidence/local-model-poc-attempt03.json) |
| B002 offline local model/tool proof | qwen3:1.7b used native function calling through the OpenJarvis orchestrator, executed the permitted file read, and returned the unknown marker in two turns; outside-directory read denied and external networking unavailable | [1.7B result](evidence/local-model-poc-qwen3-1.7b.json), [model integrity](evidence/local-model-integrity-1.7b.json) |
| B003 native retrieval | Native extension built; real index/query/new-process/delete/new-process checks passed with two synthetic records | [Native retrieval result](evidence/native-retrieval-poc.json) |
| B004 routing/delegation | Controlled fallback/proxy/tool-error paths reproduced; a bounded process replacement ran real local tool tasks, imported traces, stopped generation and recovered | [Decision and limits](ADAPTER_BOUNDARY_RESULTS.md), [raw results](evidence/adapter-poc.json) |
| B005 packaging and selection | Tauri/frozen Python/native bundle launched after extraction with project/development environments hidden and external networking blocked; headless component passed bounded Ubuntu VPS restart/isolation checks | [Component decision](M0_COMPONENT_DECISION.md), [desktop result](evidence/packaging-desktop-probe.json), [VPS result](evidence/vps-packaging-probe.json) |

## Model selection and failed cases

The 0.6B profile passed text generation but **failed the tool task**. Across three attempts, both native function calling and the structured protocol produced invented marker values without executing the required file read. The test rejects those responses even when they resemble the expected format. Preserve [attempt 1](evidence/local-model-poc-attempt01.json), [attempt 2](evidence/local-model-poc-attempt02.json), and [attempt 3](evidence/local-model-poc-attempt03.json). This profile is useful for download/runtime/offline smoke checks; it is not approved as the assistant's agent model.

The qwen3:1.7b comparison **passed the narrow local smoke test** using native function calling; no structured fallback was needed. Text generation took 3.916 seconds including model loading, and the two-turn file-tool workflow took 10.307 seconds. The runtime reported approximately 1.54 GiB loaded model size and zero GPU allocation with a 2,048-token context. All three chat requests returned HTTP 200, including both tool-enabled requests; no silent retry without tools occurred. Its exact manifest is archived [here](evidence/qwen3-1.7b-manifest.json). This establishes a local integration baseline, not a generally qualified default assistant model.

The cloud 8B test passed a narrow synthetic workflow. It loaded 8,190,735,360 parameters and recorded approximately 15.36 GiB peak allocated GPU memory. Model loading took 59.083 seconds; the three short generation steps took 0.883, 0.503, and 0.354 seconds. These are individual observations on one allocation, not representative latency, throughput, context-length, or general agent-quality benchmarks.

The cloud test used Transformers for its loop and OpenJarvis for actual tool execution. It did not run the entire OpenJarvis orchestrator remotely. Its initial Hugging Face revision was not captured: retain that provenance limitation. The [exact submitted script](evidence/colab_model_poc-submitted-20261108.py) is hashed in the result. A [later source query](evidence/qwen3-8b-source.json) resolved revision `b968826d9c46dd6066d109eabc6255188de91218`; the current script pins it for future runs, and that revised script has not yet been run.

High-memory H100/G4 assignment combinations were rejected; the A100 high-memory request returned service unavailable. Those failures do not establish permanent device entitlement limits. The 80 GB allocation remains unverified; plain G4 is the confirmed working configuration.

## Retrieval decision

The native `openjarvis-rust` package is required for the reviewed SQLite retrieval wrapper; the base Python installation alone was insufficient. Building it into the private environment succeeded with two Cargo jobs and a project-private cache.

Passing `project_id="alpha"` to retrieval still returned records from both alpha and beta. The wrapper therefore does not establish the product's project access boundary. A product adapter must enforce authorized scopes before data reaches a model, with appropriate query/storage isolation and deletion checks. The native test's success covers persistence and retrieval behaviour, while explicitly identifying this missing policy work.

## Managed installation and local-only boundaries

- OpenJarvis is pinned to `d77e0f92776a01f51655eb95ca87751def34efee`; Python 3.11.15 and resolved packages are recorded in [the environment snapshot](../../experiments/m0/local-requirements.lock.txt).
- Ollama is a verified project-private binary, not a global installation or system service. Its official release archive is 1,543,547,172 bytes with SHA-256 `628c018404a4206493efd38e46251c154ede5141b8b8dc85c659b3b027c47379`.
- Model import verifies every blob's size and SHA-256 before publishing its manifest. Downloads resume through private partial files. Downloads need networking; subsequent local model/tool tests run disconnected.
- The private server uses `127.0.0.1:11539`, one loaded model, one request, CPU inference, a 2,048-token context, and `OLLAMA_NO_CLOUD=1`. The test also removes external networking at the process-namespace level.
- Bubblewrap masks the developer's home and redirects runtime-generated state into `.local/m0/`. It permits experiment workspace writes and uses a machine-specific uv interpreter path. This is not the product's complete per-tool sandbox or a cross-platform isolation implementation.
- The existing Node/npm versions and missing native desktop development metadata need a private toolchain/build solution before desktop packaging. No UI installer, automatic dependency provisioning, update/rollback flow, or supported desktop matrix has been validated.

These setup steps expose installer responsibilities instead of assuming the end user already configured Ollama. The [experiment guide](../../experiments/m0/README.md) records the actual commands and prerequisites. A fresh-machine product installation remains a later acceptance gate.

## Cloud, Drive, and remaining work

The owner authorized the existing Colab account for model experiments. The CLI identity and assignments were checked before allocation. Only synthetic prompts/fixtures and public code/model downloads were used. Successful task sessions were automatically terminated, and the subsequent session query showed no active assignments. Compute-unit balances can settle later; the experiment does not establish a universal cost estimate.

The [cleanup check](evidence/cleanup-check.json) confirmed that no private local runtime process remained, the experiment port was closed, and the host's global `.ollama` directory had not been created.

Drive was not mounted or accessed. A dedicated FYP cache/results folder is a future option once the interactive connection is established. Colab is an ephemeral experiment environment; this result does not prove laptop-off continuity, an always-on agent, remote-worker enrollment, or Google Cloud/Azure VM support.

Completed: B001–B005 component experiments and selection. The [B004 report](ADAPTER_BOUNDARY_RESULTS.md) distinguishes the tested process replacement from unqualified DeepSeek/OpenClaw runtime adapters. The [M0 decision](M0_COMPONENT_DECISION.md) records packaging results, target/pins, required work and revised estimates. B101 is next: implementation layout, isolated environments, locks and repeatable checks. Later product/installer/privacy acceptance remains pending.

Subsequent owner-directed testing infrastructure now provides a [reusable private Colab API](../../experiments/cloud/README.md), validated catalog core, and [real Next Q4/Devstral Q8 API results](CLOUD_TESTING_RESULTS.md). These supplement M0 evidence without completing the remaining adapter, application UI, or installed-product acceptance work.
