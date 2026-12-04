# Historical Ollama comparison implementation

This preserves the previous B201/B203/B202 lifecycle and installer code after the owner's 9 November 2026 clarification. It starts the stock Ollama application and does not satisfy the current source-ownership requirement.

It is reference/test material, excluded from the shipped supervisor's import graph. Some transport/storage regression tests still exercise it explicitly; those results do not qualify the current native backend. Product startup always uses `fyp_supervisor.native_runtime.NativeRuntime`, the source-built `services/inference/worker.cpp`, and selected native libraries in `vendor/llama.cpp`.

Do not restore this path as a production fallback, auto-install it, or imply that renaming a stock runtime creates a product-owned implementation. See [source reuse policy](../../docs/product/SOURCE_REUSE_POLICY.md).
