# Colab Model API and Catalog Testing

These scripts provide reusable remote inference for development tests. They are independent of an IDE or extension. The future desktop application can use the same provider interface while retaining its own local runtime, permissions, sessions, tools, and model manager.

## Run a model server

Local prerequisites: Python 3.11 or later, the authenticated `google-colab-cli` with G4 access, OpenSSH client and `ssh-keygen`. No Python packages are required locally. The worker uses the Colab CUDA environment and installs a pinned decompressor privately if the VM lacks `zstd`.

```bash
python3.11 scripts/cloud_models.py profiles
python3.11 scripts/cloud_models.py serve --profile coder-next-q4 --ttl 3600
```

The foreground launcher allocates a uniquely named G4 session, verifies resources, prepares the pinned runtime/model, warms the model, and opens an authenticated API through Colab's private SSH transport. No public tunnel service or inbound public port is used. The first connection records the ephemeral SSH host key in a project-private known-hosts file; later channels reuse that connection. Colab permits one SSH bridge, so the launcher multiplexes control and forwarding over it.

It prints a loopback base URL and a path to a private connection descriptor at `.local/cloud-models/connection.json`. That descriptor contains a credential. Do not commit it, upload it, paste it into reports, or include it in model prompts. The descriptor explicitly marks `location=remote_colab` and `local_only=false`; the URL does not make cloud inference local processing.

Stop with Ctrl+C in the foreground terminal. The launcher closes its tunnel, removes its own descriptor, and releases only its generated session. A remote process lease also bounds worker lifetime. The default lease is 1,800 seconds; `--ttl` allows 120–14,400 seconds and includes preparation time. Colab may terminate earlier. No Drive mount or always-on availability is assumed.

From another terminal, an owned connection can be stopped with:

```bash
python3.11 scripts/cloud_models.py stop
```

Use `--state`, `--connection`, and `--port` for a separately isolated run. An existing connection descriptor is not overwritten. If an allocation/stop has an ambiguous outcome, inspect the run's private logs and `colab --config .local/cloud-models/colab-sessions.json sessions`; stop only the matching `fyp-api-...` session. Never stop an unrelated assignment. A stale descriptor can be removed after its named session is confirmed gone.

## Call the API

The gateway implements authenticated `GET /v1/models`, `POST /v1/chat/completions`, and `GET /health`. Chat supports ordinary text, tool-call messages, and SSE streaming. Tools are executed by the caller's application, not by the model host. Images/URLs and arbitrary engine-management routes are disabled in this initial gateway.

An example using only the standard library:

```python
import json, sys
from pathlib import Path
sys.path.insert(0, 'scripts')
from cloud_models import request

connection = json.loads(Path('.local/cloud-models/connection.json').read_text())
with request(connection, '/v1/chat/completions', {
    'model': connection['model'],
    'messages': [{'role': 'user', 'content': 'Explain this test in one sentence.'}],
    'max_tokens': 128,
}) as response:
    print(json.load(response)['choices'][0]['message']['content'])
```

OpenAI-compatible clients can use the descriptor's `base_url`, `api_key`, and `model`. Compatibility is the supported chat subset, not the entire OpenAI API. The application must still enforce its own remote grants, approved input selection, and local-only policy. The provided request helper rejects `local_only=True` before connecting.

There is one active generation slot. Additional calls receive HTTP 429 with no implicit retry or fallback. Authentication errors return 401, invalid/disallowed requests 400, and engine unavailability 502. Context is server-controlled, not overridden through client options. The experimental gateway applies a conservative UTF-8 byte admission budget with output/template reserve; it is not an exact tokenizer budgeter. Large prompts can be rejected well below the advertised model maximum. Integrate a model-specific tokenizer budget in the production context assembler.

## Profiles and memory

Exact source manifests live in `manifests/`; `profiles.json` pins their hashes, expected download sizes, starting contexts, and conservative admission budgets. A changed official tag fails closed until the new manifest is reviewed. Runtime and model bytes are verified before execution/publication.

| Profile | Weight/download size | Starting context | Purpose |
| --- | --- | --- | --- |
| `coder-next-q4` | 51.7 GB | 16,384 | Main coding-agent candidate |
| `coder-next-q8` | 84.8 GB | 8,192 | Higher-precision comparison; tighter memory reserve |
| `coder-30b-fp16` | 61.1 GB | 16,384 | Unquantized coding comparison |
| `coder-30b-q8` | 32.5 GB | 16,384 | Smaller coding baseline |
| `devstral-24b-q8` | 25.9 GB | 16,384 | Independent model-family tool comparison |
| `devstral-24b-fp16` | 48.0 GB | 16,384 | FP16 comparison |
| `qwen38-27b-q8` | 30.0 GB | 16,384 | Newer general/tool candidate |
| `qwen38-27b-bf16` | 55.6 GB | 16,384 | Newer BF16 comparison |
| `reasoner-32b-fp16` | 65.5 GB | 8,192 | Optional reasoning comparison; native tools not qualified |
| `reasoner-70b-q8` | 75.0 GB | 8,192 | Optional larger reasoning comparison |
| `smoke-1.7b` | 1.4 GB | 4,096 | Transport debugging; not a quality baseline |

These are decimal artifact sizes, not complete GPU memory requirements. Profiles begin as candidates. Select defaults from actual evaluations. Qwen3-Coder-Next has 80B total parameters and needs roughly 160 GB for BF16 weights alone, so BF16 is not a GPU-only profile here. Neither Q8 nor 96 GB VRAM makes context unconstrained. Simultaneous models must budget weights, both context caches, runtime buffers, and concurrency separately.

Next Q4 and Devstral Q8 passed the recorded integration smoke tests; the remaining profiles are untested candidates. See [actual results](../../docs/development/CLOUD_TESTING_RESULTS.md), including the recovered Next download and the evaluation-suite difference. `profiles` displays that qualification status.

`--placement gpu` checks the profile's conservative minimum and rejects substantial unexpected CPU offloading after warmup. `--placement hybrid` checks a combined available-memory estimate and records actual residency. It permits a deliberate CPU/GPU experiment; it is not proof that any large model fits or performs well. The current reviewed profiles target single-GPU configurations; adding a larger hybrid profile needs a new pinned manifest and measured resource/latency checks. No 480B profile is silently selected.

Sources: [Qwen3-Coder-Next](https://huggingface.co/Qwen/Qwen3-Coder-Next), [Qwen3-Coder 30B variants](https://ollama.com/library/qwen3-coder/tags), [Devstral variants](https://ollama.com/library/devstral-small-2/tags), [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B), [Qwen3.8 variants](https://ollama.com/library/qwen3.8/tags), and [Ollama chat compatibility](https://docs.ollama.com/api/openai-compatibility).

## Evaluate the infrastructure and model separately

```bash
python3.11 -m unittest discover -s tests -v
python3.11 scripts/cloud_models.py verify --profile coder-next-q4 --ttl 1800
```

`verify` allocates, starts, evaluates, writes evidence, and releases its session. For an already running server:

```bash
python3.11 scripts/evaluate_models.py --output .local/cloud-models/evaluation.json
```

Reports separate deterministic API contracts from model-dependent instruction and actual file-tool outcomes. The fixture contains an unknown marker; answering without a permitted file read fails that task. A model failing the task does not change the API contract score. Conversely, a model passing cannot override authentication, request-validation, or transport failures. An overall `passed` field in launcher evidence means the tested infrastructure contracts passed and cleanup returned success; inspect the separate model-capability result too.

The local suite checks invalid credentials, model/context/output rejection before engine invocation, bounded busy behaviour, engine failure without fallback, remote-loopback denial in local-only mode, unsafe/corrupt/incomplete imports, immutable variants, and catalog verification caching. These are current module checks, not full product acceptance. Broader memory, recovery, persistent-agent and installed desktop tests remain in the development backlog.

## Manual imports and managed catalog downloads

The reusable catalog core is independent of Colab and runs offline:

```bash
python3.11 scripts/model_store.py --offline scan
python3.11 scripts/model_store.py --offline list
python3.11 scripts/model_store.py --offline watch --interval 3
```

The default import folder is `.local/model-store/incoming/`. Current engineering bundles use `incoming/<bundle>/model.json` and the referenced files. See `model-bundle.example.json` for the descriptor shape; its illustrative digest must be replaced with the actual artifact hash. A complete bundle is copied, verified, and atomically published in `packages/<id>/<version>/<quantization>/`. Partial or rejected sources remain in place with an error; they are not exposed as usable entries.

Installed catalog variants report `integrity_validated` separately from `runtime_ready=false`. Hash/size and basic format checks do not establish compatible architecture, complete tensor semantics, trusted origin, or actual inference. Verification caching uses file identity/size/mtime/ctime and invalidates changed files; it does not protect against a malicious administrator rewriting both data and trust records.

For online source operations:

```bash
python3.11 scripts/model_store.py discover qwen3.8
python3.11 scripts/model_store.py resolve qwen3.8:27b-q8_0
python3.11 scripts/model_store.py check-updates --profile coder-next-q4
python3.11 scripts/model_store.py download --profile coder-30b-q8
```

Discovery lists official variants, including ones incompatible with this machine; discovery alone never qualifies them. Resolve/pin the selected artifact and review compatibility before adding a serving profile. Source checks propose updates without changing the installed pin. `--offline` rejects discovery, resolution, checks and downloads before networking. Downloads resume through partial blobs, verify every artifact, and publish to the same catalog using shared immutable cache files. The current managed backend is Ollama's official registry; additional source/runtime adapters remain product work.

Large blobs use four bounded HTTP range transfers, verify the returned ranges, preserve complete pieces, and merge into the staged file before whole-artifact SHA-256 verification. Truncated sequential transfers retry from their preserved prefix. Interrupted merges have a recovery checkpoint. Disk admission reserves up to twice the missing artifact size plus working space for range staging; a RAM-fitting model can still be rejected for insufficient disk. Download cancellation/UI progress and cross-process recovery remain part of B202 integration.

The final product must generate metadata automatically for supported bare-file imports and expose these operations in the Models UI. Users will not be required to write JSON, configure API URLs, launch Colab, or run these engineering commands for local use. See [the lifecycle contract](../../docs/product/MODEL_LIFECYCLE_AND_TESTING.md) for that unchanged requirement.

## Storage and evidence

Private local keys, descriptors, logs and CLI state are under ignored `.local/cloud-models/`. Remote model caches are ephemeral under the generated `/content/fyp-api-...` directory. No Drive connection is established. A dedicated cache folder can be added after an interactive authorized Drive connection; the server does not mount personal storage itself.

Public evidence contains synthetic fixtures/results, source hashes, hardware, context and residency. It excludes API credentials, SSH private keys, account tokens, and unrelated files. Keep failed attempts with their explanations; do not relabel a startup failure or an untested profile as a passed model evaluation.
