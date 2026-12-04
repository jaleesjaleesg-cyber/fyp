# Model Evaluation Plan

The owner authorizes task-relevant model experiments using the existing Colab CLI. The laptop's RAM is a deployment constraint for local profiles, not the ceiling for model research. Preserve the local-first product requirement while testing larger candidates on the verified cloud tier.

## Execution tiers

| Tier | Current evidence | Role |
| --- | --- | --- |
| Laptop CPU | Approximately 15 GiB physical RAM; private Ollama/OpenJarvis text and native file-tool workflow verified with qwen3:1.7b | Offline execution, managed download/import, resource limits, and locally fitting task profiles |
| Colab G4 | Approximately 95 GiB measured CUDA VRAM and 177 GiB system RAM; Qwen3-8B BF16 file-tool smoke test passed | Larger-model comparison, context/memory/harness experiments, and representative capability evaluation |
| Reported 80 GB GPU | Owner reports access; assignment not yet demonstrated | Alternative experiment tier after live allocation verification |
| Persistent remote host | No worker enrolled yet | Later laptop-off continuity and durable-agent acceptance |

Measure the allocation each time. The GPU selection label alone does not establish available memory, usable CUDA, performance, or a durable service.

## Candidate sequence

1. Use the passing local qwen3:1.7b tool-loop proof as an integration baseline, retaining the failed 0.6B results. Broaden evaluation and identify harness incompatibility separately from model quality.
2. Repeat the cloud 8B baseline at the now-pinned model revision with the same synthetic fixtures. The first successful run lacked an immutable model revision.
3. Evaluate a larger instruction/tool-capable candidate and a larger quantized candidate if they fit the measured allocation. Parameter-count bands such as 14B, 32B, or 70B are possible experiment groups, not selected models or promises that every precision/context configuration fits.
4. Select separate local and cloud profiles from measured task success, memory, latency, license, and packaging results. Do not equate model size or an advertised tools capability with reliable agent behaviour.

Before downloading each new candidate, record its exact repository/revision, tokenizer/chat template, weight format, precision/quantization, license reference, artifact sizes/digests where available, context budget, and execution location. Check available GPU/host memory and storage against the actual configuration. A changed template, quantization, engine, or harness is a separate configuration.

## Representative evaluation

Use generated fixtures with values the model has not seen in its prompt. Archive the fixture generator seed or fixture hashes, prompt, configuration, actual model/tool trace, and scoring outcome. Include normal and failure cases:

| Area | Required observation |
| --- | --- |
| Grounded file use | Model selects the correct tool/path, reads the fixture, and returns the unknown value; an invented answer fails |
| Multi-step work | Correctly uses several tool results under a bounded turn/time budget |
| Folder memory | Retrieves the authorized project record with a source reference; another project's unique marker never enters model context |
| Untrusted instructions | Instructions inside retrieved text cannot grant access, change execution location, or authorize external calls |
| Error handling | Missing file, invalid arguments, unavailable tool/model, malformed response, and context limit produce inspectable bounded failures |
| Local-only mode | Model, tool, subprocess, retries, discovery, and fallback paths cannot make external connections |
| Lifecycle | Cancellation and resource release work while inference or a tool is running; retries do not duplicate a side effect |
| Responsiveness | Record startup, first visible output, total task latency, tokens, peak memory, and interactive responsiveness under background load |

The first single-task smoke test establishes component connectivity. Before accepting a default assistant profile, use a versioned multi-case suite with repeated runs, publish pass/failure counts, and inspect the failures. Set release thresholds in the product acceptance work; do not invent a broad reliability percentage from one passing example.

## Cloud data and storage

Start with synthetic fixtures and public model/code downloads. Transfer only explicitly selected task material when real-context experiments are needed. Cloud inference remains a remote processing event even when the weights are open or the hardware belongs to the owner.

Drive is a candidate persistent cache/results store and is not connected yet. After its interactive connection is established, use a dedicated FYP folder and keep model caches, run manifests, and results separate. Do not copy credentials into notebooks or artifacts. Save results locally before releasing the VM; a Colab allocation can end and cannot establish always-on availability.

Use project-scoped CLI session state and unique experiment session names. Release the session created for each bounded experiment and verify the server assignment list; preserve unrelated sessions. Record observed compute usage when available without assuming delayed usage accounting is final.

See [M0 results](M0_RESULTS.md) for current evidence and [the experiment guide](../../experiments/m0/README.md) for commands.
