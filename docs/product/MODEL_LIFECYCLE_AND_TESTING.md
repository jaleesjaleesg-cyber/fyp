# Model Lifecycle and Application Testing

Owner direction, 8 November 2026: preserve the complete application design while using capable models on the existing Colab account as explicit test inference endpoints. The application must manage models without requiring users to assemble a server or edit API configuration. A model's task quality and the application's reliability are measured separately.

## Application guarantees and model capability

The application owns permissions, context selection, tool validation, job state, cancellation, retries, session records, artifact validation, and truthful status. These must behave correctly with a weak model, a malformed response, a disconnected provider, or a strong model requesting a denied action. A model-generated success message is not proof that an operation succeeded.

Model evaluations measure instruction following, tool selection, reasoning, grounding, edit quality, and completion of representative tasks under the same application contracts. Reports retain model/version/quantization, runtime, context allocation, hardware, prompt/fixture version, actual actions, observed outputs, and timing. A stronger model cannot waive an application failure; a model failure must not be misreported as an infrastructure defect.

| Test layer | Method | Pass condition |
| --- | --- | --- |
| Deterministic application contracts | Controlled valid, invalid, malicious, delayed, and disconnected model/tool responses | Grants, path boundaries, state transitions, cancellation, persistence, and failures behave as specified |
| Real inference integration | The same client/adapter talks to a selected real model | Authentication, model identity, streaming, tool messages, errors, context limits, and cleanup work |
| Model capability | Versioned task fixtures across several permitted model profiles and repeated runs | Publish task outcomes and failure causes separately for each profile |
| Installed local product | Fresh setup, offline imports, local inference and memory, restart, and disconnected operation | Local acceptance passes without a Colab account or manually configured server |

Cloud tests supplement the installed local gates. Calling a Colab-hosted open model is remote processing, including when a private tunnel presents a loopback URL. Local-only mode denies that route and all source discovery/update traffic. Colab does not establish an always-on worker or laptop-off continuity.

## Model identity and catalog

A model family, artifact revision, quantization, and runtime configuration are distinct identities. Store immutable manifest and artifact hashes, source repository/tag/revision, format, architecture, tokenizer/chat-template identity, license references, advertised capabilities, runtime compatibility, artifact size, context requirements, and measured qualifications. A mutable tag such as `latest` is a discovery label; an installed model is pinned to the resolved artifact.

The model picker shows installed and available versions/quantizations. Installed variants can coexist. It distinguishes integrity validation, source provenance, runtime compatibility, model loading, and capability qualification. An unknown imported model is never silently labeled tool-capable or production-ready. An incompatible artifact remains inspectable with a reason and a supported alternative.

## Managed downloads and official sources

1. The Models screen discovers variants through supported official-source adapters. It shows version, quantization, architecture/format, download size, and estimated resource requirements before download.
2. Resolve the selected tag to an immutable manifest/revision. Validate the source and artifact plan before transferring weights. Monitoring an official link does not automatically authorize installing a changed artifact.
3. Download to staging with progress, interruption recovery, free-space checks, and cancellation. Keep partial files out of the usable-model catalog.
4. Verify all parts against pinned sizes and digests; validate container structure, architecture, tokenizer/template dependencies, and runtime support. Publish the catalog entry atomically.
5. Run a bounded load/inference check before marking a configuration runtime-ready. Record actual residency and context allocation, rather than inferring them from parameter count.
6. Expose switching, unload/delete, storage use, and failure recovery in the app. Removing a shared artifact requires reference accounting so another installed version remains usable.

Source monitoring is an explicitly enabled product preference with interval/backoff, cached results, and visible update proposals. It is disabled in strict-local mode. Existing versions remain pinned until an accepted update passes validation. Failed updates do not replace the working version; rollback selects the earlier installed identity.

## Manual folder imports

The supported user journey is to download a model or complete multipart package, place it in the application's displayed import folder, and let the application validate and register it. **Users must not be required to handwrite a manifest or run a terminal command.** The importer generates internal metadata from supported containers and available upstream metadata, asks only for genuinely missing identity/license information, and preserves the source files.

Detect incomplete or changing files before hashing; require all shards and dependent tokenizer/config files for the selected format. Reject traversal, symlinks into unrelated files, corrupted checksums, malformed containers, and incompatible executable code. Never execute repository code merely to inspect a model. A self-computed checksum proves a stable copy, not an official origin; label owner-supplied provenance honestly.

After integrity validation, the Models screen displays the imported variant and its compatibility/load status. A runtime probe is required for readiness. Revalidate changed bytes and withdraw corrupt entries. A cached verification record may avoid rereading tens of gigabytes on each UI refresh, but it must be invalidated when the file identity or metadata changes.

The product library now accepts bare GGUF files, validated `.fypmodel` directory packages with the engineering `model.json` format, and official registry data downloads. Bare imports require no handwritten manifest. Stable files are detected automatically; all versions share the Models UI and content-addressed storage. Hardware selection is independent, with real native readiness required before generation. See [B202/CUDA results](../development/B202_CUDA_RESULTS.md). Unsupported formats, split shards, adapters and multimodal bundles are refused or kept unavailable; full model-format coverage is not claimed.

## Resource and serving policy

An 80B model requires roughly 160 GB for 16-bit weights alone. Active MoE parameter counts reduce per-token computation, not total weight storage. Quantized files can fit the measured approximately 95 GiB GPU; context cache, compute buffers, runtime memory, and concurrent requests still consume capacity.

Start with one active model and bounded context/output. GPU+CPU offload is a separately selected configuration with admission checks and observed residency; combined RAM/VRAM is not unified GPU memory. Additional latency, storage, and quantization effects must be measured. Maximum advertised context and simultaneous multi-model hosting are evaluated configurations, not default guarantees.

## Current testing infrastructure

[The Colab guide](../../experiments/cloud/README.md) documents reusable private API hosting and evaluation commands. [Profiles](../../experiments/cloud/profiles.json) pin candidate model artifacts. The gateway supports text chat, tool-call messages, model listing, and streamed responses through an authenticated private connection; it does not expose arbitrary engine management or remote shell tools to the model.

Current tests exercise that infrastructure and the catalog core. The full desktop application, production permission system, complete lifecycle UI, and release acceptance matrix remain to be implemented. Follow [the development plan](DEVELOPMENT_PLAN.md) and [live tracker](../../.progress_tracker) for current ownership/status.
