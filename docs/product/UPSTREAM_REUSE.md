# Upstream Reuse Assessment

**Owner correction, 9 November 2026:** [Source reuse policy](SOURCE_REUSE_POLICY.md) takes precedence. Source-inspected applications below are donors of selected code and design, not required companion runtimes. Earlier adapter/package-integration suggestions are superseded for whole applications. Current native source adoption and the removed stock-Ollama boundary are documented in [the audit](../development/SOURCE_REUSE_AUDIT.md).


**Review date:** 8 November 2026. **Status:** Source assessment with subsequent M0 component experiments; full product integration remains unverified. Exact revisions and source paths are recorded in [the source manifest](sources.json), and runtime outcomes in [M0 results](../development/M0_RESULTS.md).

## Reuse decision

Use **OpenJarvis as the primary foundation candidate**, **Ollama as the initial managed inference runtime**, and **OpenClaw/DeepSeek Harness through selected adapters where they add needed capabilities**. The product owns the unified experience, memory hierarchy, permissions, jobs, and continuity contract.

The [B004 boundary experiment](../development/ADAPTER_BOUNDARY_RESULTS.md) selected a product-owned process interface for initial delegation. Actual local model/tool work, trace import, cancellation/recovery, controlled fallback/proxy/tool-error paths and isolation probes were exercised. DeepSeek ACP and OpenClaw connectors remain optional future adapters; neither harness runtime was installed or qualified. Full product integration is pending.

These projects are independent software systems. Being listed in Ollama integrations establishes a supported way to connect them; it does not establish a unified product, shared memory, consistent privacy enforcement, or tested end-to-end behaviour for this idea.

The owner's request is to reuse what has been proven. For this assessment, source and existing tests establish a candidate implementation, not proof that it works in the new stack. Before adopting a module, demonstrate its required behaviour at a pinned version under this product's acceptance tests.

## Evidence levels

| Level | Meaning | Current status |
| --- | --- | --- |
| Documented | A project describes the capability in its primary documentation | Reviewed for all four projects |
| Source inspected | Relevant implementation/configuration exists and was inspected | Selected OpenJarvis modules and DeepSeek architecture; selected OpenClaw/Ollama repository documentation |
| Tests present | Relevant upstream test files exist | Identified for selected OpenJarvis modules; not run |
| Reproduced upstream | The module was installed, exercised, and its result checked | Selected OpenJarvis inference/file-tool/native-retrieval components and private Ollama exercised; model-specific successes and failures recorded in M0 results |
| Integrated and verified | The capability passed this product's tests, including failure/privacy paths | Not performed |

Do not substitute stars, a README claim, a benchmark headline, or passing upstream unit tests for product-level evidence.

## OpenJarvis as the primary foundation candidate

Reviewed revision: [`d77e0f92776a01f51655eb95ca87751def34efee`](https://github.com/open-jarvis/OpenJarvis/tree/d77e0f92776a01f51655eb95ca87751def34efee).

The inspected [architecture](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/docs/architecture/overview.md) separates model/runtime, agent, memory, and learning concerns. The repository also contains a desktop frontend, scheduling, and traces. Its package metadata classifies the Python project as alpha. Adopt individual components through adapters and validate the installation as a whole.

| Capability | Inspected upstream location | Proposed use | Product work still required |
| --- | --- | --- | --- |
| Local inference | [`engine/ollama.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/engine/ollama.py) | Reuse an engine adapter | Managed runtime lifecycle, model readiness profiles, actual-destination checks, and strict routing |
| Other inference backends | [`engine/_discovery.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/engine/_discovery.py) | Reuse interfaces and selected backend implementations | Policy-filter discovery and disable ungranted fallback |
| Full-text retrieval | [`tools/storage/sqlite.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/tools/storage/sqlite.py) | Candidate retrieval backend | Bundle required native components; enforce scope/deletion semantics |
| Personal fact extraction | [`memory/service.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/memory/service.py) | Adapt extraction/service ideas | Durable extraction queue, provenance, correction, retention, and explicit scope |
| Persistent agent behaviour | [`agents/operative.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/agents/operative.py) and [`monitor_operative.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/agents/monitor_operative.py) | Evaluate bounded execution for responsibilities | Product-owned lifecycle, wakeups, leases, budgets, steering, and notification rules |
| Scheduling | [`scheduler/scheduler.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/scheduler/scheduler.py) and [`store.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/scheduler/store.py) | Reuse schedule calculations/store patterns if compatible | Durable product integration, event triggers, ownership, catch-up rules, and remote operation |
| Traces | [`traces/store.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/traces/store.py) | Adapt trace persistence and diagnostics | Link product event IDs; apply redaction, scope, retention, and deletion |
| Security scanning | [`security/guardrails.py`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/security/guardrails.py) | Additional scanning layer | Mandatory product authorization and process/network isolation |
| Desktop shell | [`frontend/src-tauri/tauri.conf.json`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/frontend/src-tauri/tauri.conf.json) and [`Cargo.toml`](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/frontend/src-tauri/Cargo.toml) | Evaluate carrier, tray, notifications, and keyring integration | Product UI, lifecycle semantics, offline assets, update policy, and installer QA |

### Specific adoption checks

1. **Fallback can cross the privacy boundary.** The inspected `get_engine` implementation prefers same-class alternatives but can select another available class. An explicitly requested unavailable engine returns no substitute. Product policy must filter discovery and call paths before either behaviour can affect routing. Do not depend on a warning log to enforce local mode. [Source](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/engine/_discovery.py).
2. **Retrieval packaging differs from a simple Python-only reading of the docs.** The inspected SQLite backend requires the Rust bridge and raises an unavailable-backend error if it is missing. Native runtime packaging is an installer acceptance item. [Source](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/tools/storage/sqlite.py).
3. **Fact extraction is best-effort in the inspected service.** Its queue is process-local and submission can be dropped when full. This does not satisfy durable memory extraction after an acknowledged session; add a product outbox or replacement queue. [Source](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/memory/service.py).
4. **Scheduling requires lifecycle integration.** The inspected scheduler uses a daemon polling thread; the user guide says it is not wired into default startup. Product responsibilities need an enabled background service and recovery contract. [Implementation](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/scheduler/scheduler.py), [guide](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/docs/user-guide/scheduler.md).
5. **Local metrics and external analytics differ.** The inspected configuration defines external PostHog analytics separately and defaults it to disabled. Preserve that distinction and verify no external analytics/updater traffic in strict mode. Do not describe all telemetry as local. [Configuration](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/core/config.py), [analytics implementation](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/src/openjarvis/analytics/client.py).
6. **Scanning is not isolation.** The security architecture describes optional wrappers and post-stream output checking. Mandatory destination/path grants and process controls remain product responsibilities. [Security architecture](https://github.com/open-jarvis/OpenJarvis/blob/d77e0f92776a01f51655eb95ca87751def34efee/docs/architecture/security.md).

Relevant test files identified include `tests/engine/test_ollama.py`, `tests/engine/test_discovery.py`, `tests/memory/test_memory_service.py`, `tests/memory/test_sqlite.py`, `tests/scheduler/test_scheduler.py`, `tests/scheduler/test_store.py`, and `tests/security/test_guardrails.py`. Their presence is recorded; their results were not evaluated in this documentation task.

## Ollama for managed inference

Reviewed revision: [`d63b702609c4300a2ca07be2bdb0adb9834725e5`](https://github.com/ollama/ollama/tree/d63b702609c4300a2ca07be2bdb0adb9834725e5).

Reuse the runtime rather than rebuilding model execution. Product installation and lifecycle management should hide server/API setup in ordinary use while keeping advanced configuration accessible. The inspected [README](https://github.com/ollama/ollama/blob/d63b702609c4300a2ca07be2bdb0adb9834725e5/README.md) and [FAQ](https://github.com/ollama/ollama/blob/d63b702609c4300a2ca07be2bdb0adb9834725e5/docs/faq.mdx) supply setup and configuration references.

The [OpenClaw integration](https://docs.ollama.com/integrations/openclaw) and [DeepSeek Harness integration](https://docs.ollama.com/integrations/deepseek-harness) establish connection paths. These launch paths may enable network services. Evaluate each effective configuration before using it in a strict-local product profile.

Own runtime updates, artifact integrity, model provenance, process ownership, accelerator compatibility, download recovery, and offline installation. Bundling a runtime does not grant redistribution rights for every model weight; record model-specific terms separately.

## OpenClaw for selected assistant integrations

Reviewed revision: [`5551bce7479a27abe4429ed8867373c9029f669f`](https://github.com/openclaw/openclaw/tree/5551bce7479a27abe4429ed8867373c9029f669f).

The inspected [gateway architecture](https://github.com/openclaw/openclaw/blob/5551bce7479a27abe4429ed8867373c9029f669f/docs/concepts/architecture.md) describes a persistent gateway, clients, nodes, and events. Its [workspace guide](https://github.com/openclaw/openclaw/blob/5551bce7479a27abe4429ed8867373c9029f669f/docs/concepts/agent-workspace.md) describes file-backed context. Its [cloud-worker guide](https://github.com/openclaw/openclaw/blob/5551bce7479a27abe4429ed8867373c9029f669f/docs/gateway/cloud-workers.md) provides another candidate reference for remote work, but is not validation of this product's VPS/Google/Azure continuity.

Evaluate specific connectors or bounded delegated jobs behind an adapter. Normalize events into product sessions, filter available capabilities, and prevent a separate upstream scheduler from continuing after the product stops a responsibility. Do not synchronize a second unrestricted personal memory store by default.

The product requires assistant capabilities; it does not require shipping every OpenClaw channel or inheriting all its administrative surfaces. Each shipped connector needs identity, privacy, permission, failure, and cancellation tests.

## DeepSeek Harness for extensibility and visibility

Reviewed revision: [`fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159`](https://github.com/deepseek-ai/deepseek-harness/tree/fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159).

The inspected [architecture](https://github.com/deepseek-ai/deepseek-harness/blob/fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159/docs/architecture.md) describes plugin composition, profiles, durable session events, and SDK/ACP entry points. These are candidates for an optional harness adapter and references for the product's inspectable configuration.

Its [README](https://github.com/deepseek-ai/deepseek-harness/blob/fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159/README.md) identifies developer-preview status. Its [safety notice](https://github.com/deepseek-ai/deepseek-harness/blob/fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159/SAFETY.md) says the project is experimental and unaudited. Keep an adapter version-pinned, isolated, and replaceable rather than making its changing internals the product's sole data or permission authority.

**B405 implementation:** Selected ACP files (`packages/acp/acp/src/{index.ts,session.ts,updates.ts}`, `packages/acp/acp/README.md`, `SAFETY.md`, and `LICENSE`) at [`fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159`](https://github.com/deepseek-ai/deepseek-harness/tree/fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159) are preserved unmodified with SHA-256 verification in [`vendor/deepseek-acp/provenance.json`](../../vendor/deepseek-acp/provenance.json). Their JSON-RPC 2.0 NDJSON session/prompt/update/cancel/close semantics and workspace parameter checks are adapted into [`acp_worker.mjs`](../../services/supervisor/src/fyp_supervisor/acp_worker.mjs) and [`harness.py`](../../services/supervisor/src/fyp_supervisor/harness.py) inside a `bwrap --unshare-all` sandbox, without adopting the upstream Cordis/DSH whole-application runtime, MCP servers, or `additionalDirectories`.

The requested visibility/customization remains a product requirement even if the adapter is deferred or a compatible product-native plugin interface proves simpler. Do not present “raw access” as a dependency on a particular upstream UI.

## Build versus reuse

| Capability | Strategy |
| --- | --- |
| Inference kernels and model serving | Reuse Ollama and selected established backends |
| Model/runtime interfaces and basic agent tools | Reuse selected OpenJarvis primitives behind adapters |
| Desktop packaging and local credential access | Evaluate OpenJarvis carrier code; adapt and verify per platform |
| Search, chunking, local embedding, traces, schedule calculations | Reuse where tests meet product semantics |
| Folder `.session` hierarchy and detailed record resolver | Build product-owned layer |
| Personal memory scope, provenance, correction, and deletion | Build product-owned contract; adapt extraction/retrieval modules |
| Strict local enforcement and bounded manual grants | Build mandatory product policy and isolation layer |
| Dot-style responsibilities, visible lifecycle, and durable ownership | Build product controller; reuse bounded execution/scheduling primitives |
| Remote dispatch, laptop-off independence, and result reconciliation | Build product protocol and provider profiles; reuse transport/deployment tools |
| OpenClaw connectors and DeepSeek-style delegation | Selected source-adapted capabilities behind our contracts; no required upstream assistant processes |
| One coherent user experience | Build and adapt around the product requirements |

## Version and attribution controls

The reviewed root licenses are Apache 2.0 for OpenJarvis and MIT for Ollama, OpenClaw, and DeepSeek Harness. OpenJarvis's desktop Cargo package separately declares MIT. These declarations are evidence about inspected files, not a completed license inventory. Preserve applicable copyright and license notices and inspect bundled dependencies, assets, model weights, and any module-specific terms before redistribution.

Record the upstream revision, integration patch set, local changes, dependency lockfiles, model manifests, and passed acceptance cases in each build. Keep attribution in an accessible third-party notices view. Do not imply endorsement or reuse upstream branding as the new product identity.

Adopt a component only after its capability is reproduced, product tests pass, privacy/stop semantics hold, and a maintainable upgrade boundary exists. If a module fails those tests, replace its implementation while retaining the requested feature in the product contract.
