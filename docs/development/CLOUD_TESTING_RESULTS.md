# Cloud Model API Test Results

Date: 8 November 2026. The reusable hosting and catalog modules support development testing independently of the desktop UI. The full application remains in development.

## Completed evidence

- [Local module checks](evidence/cloud-infrastructure-tests.log): 25 tests passed, covering authentication, request rejection before inference, engine failure without fallback, offline source denial, corrupt/incomplete/unsafe imports, variant coexistence, catalog verification caching, download recovery, and independent scoring of application/model failures.
- [Qwen3-Coder-Next Q4 API integration](evidence/cloud-api-coder-next-q4-attempt01.json): selected immutable model loaded on the G4 GPU, ordinary and streamed chat worked, and a native tool request led to a real permitted fixture read and the correct unknown marker. The seven recorded gateway contracts passed; this run predates the later streaming-cancellation check.
- Observed Next Q4 model residency was 52,339,492,780 bytes, approximately 48.74 GiB, entirely attributed to GPU residency by the runtime at a configured 16,384-token context. This is runtime-reported loaded residency, not a measured system-wide peak or a maximum-context benchmark.
- That model's short synthetic evaluation took 9.913 seconds after preparation/warmup. First-start download time is separate and was substantially longer.
- The owned Next session was released successfully (`session_stop_exit_code=0`). No Drive data was used.

[Devstral Small 2 Q8](evidence/cloud-api-devstral-24b-q8-attempt01.json) passed its eight gateway contracts, including streaming-cancellation slot recovery, and the actual fixture tool task. Runtime-reported loaded residency was 27,606,101,524 bytes, approximately 25.71 GiB, entirely on GPU at a configured 16,384-token context. The short post-warmup evaluation took 12.337 seconds; cancellation recovery took 0.611 seconds. Its owned session was released successfully. These individual probes do not establish a model ranking or representative coding-task performance.

The remaining configured profiles are candidates with pinned artifact manifests, not passed evaluations. Qwen3.8-27B Q8/BF16 is included as a newer comparison option; it was not run in this task.

[Final cleanup](evidence/cloud-api-cleanup.json) verified zero active Colab assignments, a zero reported usage rate, removal of the private connection descriptor, and a closed local API endpoint. No server is intentionally left billing after the tests; start a new bounded session when needed.

## Recovery and provenance

Two initial transport/setup attempts failed: a second SSH bridge was rejected by Colab, and the VM lacked the `zstd` executable. The launcher now multiplexes one SSH connection and provides a private pinned decompressor fallback. Both failed sessions were released; [attempt 1](evidence/cloud-api-smoke-attempt01.json) and [attempt 2](evidence/cloud-api-smoke-attempt02.json) remain recorded.

The large Next model transfer was truncated after about 33.2 GB. Its unpublished partial file was retained. The worker was restarted within the same owned allocation with bounded resume handling, then used parallel ranges for the remaining bytes. The entire runtime archive and model blobs passed their pinned hashes before loading. The successful Next evidence explicitly identifies the recovery; it is not an uninterrupted first-start result.

The [recovered worker source archive](evidence/cloud-api-worker-source-20261108.zip) was checked against the actual submitted recovery payload, with [source hashes](evidence/cloud-api-worker-source-20261108.json). Future runs record worker, launcher, and evaluator hashes automatically. The Next evaluator hash was not captured; its report preserves the actual checks and task trace. Changes to the evaluation suite must not be represented as identical benchmark runs.

## Preserved product requirements

[The lifecycle contract](../product/MODEL_LIFECYCLE_AND_TESTING.md) keeps managed official downloads, validated manual folder imports, coexisting versions/quantizations, UI visibility, runtime compatibility/readiness, and online update proposals in scope. Catalog discovery does not make every returned format compatible; MLX and CUDA variants, for example, require different runtime targets.

The current [catalog core](../../scripts/model_store.py) accepts engineering bundles, validates downloaded OCI artifacts, and exposes scan/watch/list operations. Automatic supported bare-file metadata extraction, complete container/tensor validation, runtime registration, and the Models UI remain B202 application work. Cloud tests do not replace clean-machine or fully disconnected product acceptance.

## Reuse

Use [the hosting guide](../../experiments/cloud/README.md) and [reviewed profiles](../../experiments/cloud/profiles.json). The defaults bound context, output, concurrency and lifetime; they do not promise 256K context or simultaneous large models. CPU/GPU hybrid placement is explicit and unqualified for larger-than-GPU profiles until tested. A loopback tunnel to Colab remains remote processing and is denied in local-only mode.
