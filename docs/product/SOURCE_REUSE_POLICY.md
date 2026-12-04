# Source reuse and product ownership

Owner clarification: 9 November 2026, Asia/Karachi. This policy supersedes earlier proposals to integrate complete upstream assistant applications or the stock Ollama server. It refines R14; all requested capability classes remain in scope.

Reuse means selecting upstream source, bringing it into this project, and adapting it to our product's contracts and behavior. A lifecycle wrapper, renamed executable, HTTP adapter or installer around another complete application does not make that application our own implementation.

The product owns its UI, state, identity, permissions, job and conversation lifecycle, agent execution loop, model registration, inference worker protocol, cancellation and remote-worker ownership. Candidate OpenJarvis, OpenClaw and DeepSeek code is source material for these modules. They must not become required companion applications, gateways or autonomous runtimes. Compatibility with a protocol does not require running its original application.

General libraries and frameworks remain appropriate dependencies: Python, React, Tauri, FastAPI, SQLite, native tensor kernels, tokenizers and model-format libraries. Their purpose, version and boundary must be recorded. Do not rewrite proven mathematical kernels simply to hide their origin. Copied and modified code retains its original license/notices and source provenance; our implementation is not a claim that we authored every component.

For every adopted source component, record the upstream URL and immutable revision, selected files and hashes, applicable notices, local modifications, build flags, product-owned interface and passing behavior tests. Keep unmodified component files distinguishable from adapted/product code. Build only required library targets; exclude upstream application servers, UI, downloaders, update daemons, telemetry, automatic providers and unbounded tool execution.

Current inference uses selected vendored llama.cpp/ggml source, statically linked into `fyp-inference`, with our own adapted generation loop and private-pipe protocol. The upstream server, CLI and unified application are excluded. The worker is built by this repository and bundled with the desktop; users do not install Ollama or another assistant. The previous Ollama lifecycle/installer lives under `experiments/legacy_ollama/` for historical comparisons and is excluded from the production import/build graph.

Model weights and public source catalogs are data. Reading an OCI-compatible model manifest or downloading hash-checked weights from an official registry does not require that registry's application. Bare GGUF imports are inspected and registered by our own store without an engine running. Existing model archives remain useful compatibility inputs. Model licenses and model/backend qualification remain separate from source-code provenance.

External model providers, user-selected app connectors and remote execution remain features with their original explicit authorization requirements. They are not mandatory companion applications for the local product. Cloud experiment infrastructure is test equipment and must not become an undocumented production requirement or fallback.

Before declaring a module ready: verify it with foreign applications absent, exercise its actual product interface, inspect the packaged dependency graph, and preserve failed attempts and limitations. `scripts/check_reuse_boundaries.py` catches known application imports/endpoints/build flags; it is a regression check, not a general security proof or a substitute for review.

See [the implementation audit](../development/SOURCE_REUSE_AUDIT.md), [component provenance](../../vendor/llama.cpp.provenance.json) and [the live tracker](../../.progress_tracker).
