# Routing and delegated execution experiment

Date: 8 November 2026. Backlog: B004. This records E03/E05 **component experiments**, including a selected replacement for initial delegation. It does not certify the complete application's privacy boundary, an installed desktop build, or OpenClaw/DeepSeek runtime compatibility.

## Decision

Keep the pinned OpenJarvis orchestrator, tool primitives and Ollama runtime behind a product-owned boundary. For initial delegation, use a versioned process protocol with controller-owned identity, context snapshots, tool restrictions, trace import, deadlines and cancellation. The disposable implementation is [adapter_boundary.py](../../experiments/m0/adapter_boundary.py); production integration remains B104/B105/B401/B402/B405.

Bypass unrestricted discovery, automatic cross-class fallback and ambient proxy settings. Treat upstream agent lifecycle labels as metadata rather than job authority. No upstream checkout was patched. Unsupported event versions fail closed, keeping dependency upgrades behind a replaceable interface.

All requested customization, persistent responsibilities, local/remote models and plug-and-play model management remain in scope. This selects an implementation boundary, not a scope reduction.

## Controlled routing results

The actual upstream `get_engine`, `OllamaEngine`, `LLMTool` and orchestrator executed. Provider availability and hostile model requests were controlled doubles; HTTP sinks ran on loopback inside an offline namespace. Credentials were synthetic. No real hosted provider was contacted.

| Case | Observed upstream behaviour | Experiment boundary |
| --- | --- | --- |
| Default local engine unavailable, cloud double healthy | Selected cloud; actual `LLMTool` made one HTTP request to the sink | Bypass discovery; explicitly construct only an authorized runtime |
| Explicit unavailable `engine_key="ollama"` | Returned `None`; only local health was probed | Retain explicit selection, with endpoint/residency and transport checks |
| Tool-enabled request returns HTTP 400 | Two requests, first with tools and second without | Response hook raises before fallback: one request, tools retained, error returned |
| Proxy environment points at controlled sink | Loopback health request reached proxy and reported healthy | `trust_env=False`: failed local health and zero proxy requests |
| Colab endpoint presented on loopback | URL alone does not identify execution location | Controller-supplied `remote_colab` residency rejected before transport construction |
| Scripted model requests outside-scope file and shell access | Actual orchestrator governance hook rejected both | No file executor or shell executor ran |
| `AgentSpawnTool` receives nonexistent agent type | Reported `running`; kill reported success | Metadata bookkeeping cannot establish real execution or cancellation; own the processes |

Evidence: [routing and real-job results](evidence/adapter-poc.json), [hostile-tool and metadata probe](evidence/tool-policy-probe.json). These controls are tested independently of model quality.

## Real delegated task, stop and recovery

The real model is cached `qwen3:1.7b`, manifest SHA-256 `8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`. Runtime: private Ollama 0.40.15. OpenJarvis: `d77e0f92776a01f51655eb95ca87751def34efee`. CPU inference uses context 2,048, temperature zero and at most four tool turns. This is a narrow integration profile, not a generally qualified assistant model.

The controller supplies a synthetic read-only snapshot and starts a Linux bubblewrap namespace with a clean environment. Selected interpreter/runtime/source directories and immutable model blobs are mounted read-only; writable state is job-private. Host home directories, parent conversation history, credentials, services and the host's `.session` are absent. Model metadata is copied privately because this runtime migrates its manifest directory on startup.

1. A real delegated OpenJarvis agent receives a file path without the random marker. It calls `file_read`, receives the unknown marker, and returns it. The controller checks actual tool success and before/after model context.
2. Another isolated runtime begins real streaming generation. Cancellation waits for a nonempty token, then terminates the owned process group/namespace, reaps the leader and checks observed descendants for remaining running processes.
3. A fresh delegated job repeats the unknown-marker task successfully.

Each worker and a Python subprocess receive network-unreachable on external connection attempts. Workers also verify snapshot write rejection, host-session absence and out-of-snapshot tool denial. The controller imports bounded JSONL with its own sequence/timestamps, job identity and terminal status. Worker events cannot grant capabilities.

The [raw report](evidence/adapter-poc.json) contains timings, exact source hashes, ordered events and cleanup. Cancellation stops the job's entire private runtime; this does not qualify cancelling one request on a shared server. The cancellation stream uses the hardened synchronous HTTP client; OpenJarvis's separate async transport remains unqualified. A fresh successful run is recovery evidence, not durable continuation of an interrupted job.

## OpenClaw and DeepSeek selection

Pinned primary files and hashes are recorded in [adapter-source-review.json](evidence/adapter-source-review.json). Selected files were fetched/read. Neither full TypeScript project was installed or run.

| Candidate | Useful boundary | Decision and remaining validation |
| --- | --- | --- |
| DeepSeek Harness `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159` | ACP stdio session creation, prompt, semantic updates, cancel and close | Preferred future optional delegated-harness candidate. Its ACP controller is trusted and can authorize MCP commands/URLs; filter those before composition and isolate the server. Validate actual runtime, permissions, descendants, updates and autonomous work after cancellation. |
| OpenClaw `5551bce7479a27abe4429ed8867373c9029f669f` | Selected connectors or bounded runs through gateway/harness surfaces | Keep optional and out of process. The persistent gateway owns messaging and lifecycle state that would duplicate product ownership. No connector/gateway run is qualified here. |
| Product-native process interface | Delegated local work, restricted context/tools, imported events, stop and replacement | Selected and exercised. Protocol v1 is not ACP or OpenClaw wire compatibility. Later adapters remain subordinate to product job/permission authority. |

The inspected DeepSeek root requires Node `>=24.9.0` and pnpm `11.28.5`; OpenClaw requires Node `>=24.16.0 <25 || >=26.1.0` and pnpm `12.15.0`. Measured system Node 20 satisfies neither. No global upgrade was attempted. These are pinned-source requirements, not statements about all future versions.

E05's **replacement capability** was exercised. This does not establish that either upstream adapter passed its integration cases; B405/B901 retain those checks.

## Reproduction, failures and limits

With the existing private M0 Python/runtime/model cache prepared:

```bash
python3.11 experiments/m0/run_adapter_poc.py
python3.11 -m unittest discover -s tests -v
```

The launcher acquires no network resources or cloud allocation. Synthetic inputs, runtime logs and generated keys stay under ignored `.local/m0/adapter-probe/`; public synthetic reports go under `docs/development/evidence/`. This targets the measured Linux/uv layout, not cross-platform setup.

[Contract tests](evidence/adapter-contract-tests.log) cover foreign, replayed, malformed, oversized and unsupported-version events; clean-exit/terminal requirements; partial-line deadlines; remote-loopback refusal; and cancellation of a descendant before its delayed write. The existing cloud/catalog suite runs too. [Test metadata](evidence/adapter-contract-tests.json) captures counts, source hashes and actual exit status.

Preserved failures: the first hook raised `ResponseNotRead` while upstream formatted an unread error body; the hook now reads error responses before raising. [First real-job attempt](evidence/adapter-poc-attempt01.json) failed because Ollama tried to migrate read-only manifests. Copying metadata privately fixed that without writable blobs. [Second attempt](evidence/adapter-poc-attempt02.json) passed before adding explicit snapshot-write and descendant observations. The latest result includes both additions.

B005 still selects final boundaries, proves a disposable packaging skeleton and revises estimates. Production work remains: authenticated controller/runtime identity, durable event/outbox storage, complete scoped grants, context/result redaction, shared-runtime cancellation, crash recovery, platform confinement and UI. Additional tools, async paths and network capabilities require new checks; this experiment does not cover them automatically.
