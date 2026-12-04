# B303 — Authorized retrieval and inspectable context

Implemented 10 November 2026, Asia/Karachi. Final verification and preview identity are recorded in [the evidence summary](evidence/b303-verification.json) and `.progress_tracker`. B304–B306 remain separate work.

## Behavior

Retrieval first selects canonical records with SQL ownership, exact project/folder scope, temporary-session and deletion filters. Only those candidates enter an independent, in-memory FTS5 index, which is destroyed after selection. The experimental unfiltered indexes are not used. Search terms are quoted data, not FTS/SQL instructions. No project is inferred from a path prefix. An unscoped query searches user-scope history, not every project; user facts do not flow into projects automatically. A folder query requires its project and does not expand a multi-folder session into one child's context. Cross-project unions are not silently supported.

Sources include completed or explicitly failed/cancelled historical messages, canonical events with owner-report status/results/errors, checked inline artifacts, canonical folder summaries, and already-active confirmed facts. B304 owns creating and managing those facts. Proposed, inferred, superseded, expired, deleted or tombstoned facts are excluded. Source IDs, full-record hashes/revisions, excerpt boundaries, sensitivity, source session, selection reason and local destination remain inspectable. Artifact bodies must match both their recorded SHA-256 and byte size. Imported/on-disk `.session` content is not ingested as authority.

Freshness is specific: canonical revisions are checked again before prompt assembly commits; changed selections rebuild, with a bounded refusal if they keep changing. Folder summaries without an attested source range are labeled stale. Owner reports and recorded artifacts are historical evidence and never attest today's file contents. B402's authorized file gateway must supply current file observations/revision checks; workspace registration still authorizes metadata coverage rather than blanket file ingestion. No file was read to imply such verification.

Search is bounded to 500 recent candidates per source class and 24 ranked matches before budgeting, deduplicated by content. Candidate/match truncation is disclosed. The owner can narrow scope for older records. Empty queries return no invented matches. Embeddings are optional and currently disabled: responses state `embeddings_used=false`, and explicitly requesting embeddings is refused. All retrieval stays local and uses built-in SQLite FTS5; no new dependency or network service was introduced.

## Token budgets and manifests

The product worker now supports `count_only` through its existing private JSON-line pipe. It applies exactly the same selected model template, control-token handling and native tokenizer as generation, without decoding a reply. Count operations do not reset the runtime's generation-recovery counter. Every native chat preserves the complete current request, reserves output against the effective context capacity, and includes only whole recent user/assistant pairs and matching sources that fit. It never cuts the current request by character count. Oversized requests fail before decode with instructions to shorten them or increase context. Actual allocation/OOM failures retain their separate existing handling.

Prompt construction releases the database lock before worker IO and rechecks canonical selections transactionally before saving a manifest, avoiding runtime/store lock inversion. Generation permission is evaluated again immediately before dispatch. The actual generation terminal token count must equal the saved manifest count. No retry or external fallback occurs on a mismatch.

SQLite v5 adds checked manifest-accounting metadata, with private before-upgrade backups and preservation of existing v4 records. Each reply's manifest includes selected model, system/prompt hashes, token accounting method, input limit and output reserve, request/history/retrieval/memory counts, trimmed turns, omissions, source entries and check time. System accounting includes trusted template scaffolding; component counts use marginal prompt costs, not independently additive raw text estimates. Retrieval-only queries without a loaded model explicitly use conservative UTF-8 accounting; product chat uses the native tokenizer. The old transport test doubles retain their labeled UTF-8 fallback.

Authenticated interfaces are `POST /v1/memory/query`, `GET /v1/messages/{message_id}/context`, and `latest_manifest` in conversation detail. Native operations are `memory_query` and `message_context`. The chat's collapsible inspector displays input capacity, reply reserve, omitted history, source excerpts, revision/hash, privacy and historical/stale labels. Dedicated project/memory management remains B305.

## Verification

The full source check passed **234 foundation tests, 3 frontend tests and 32 regressions**. After the final runtime counter correction, all **10 B303 focused tests** passed again, including actual native inference. Independent fresh-source bootstrap/check passed with **223 passes and 11 expected native/model-asset skips**, plus frontend/regression checks, with no private/M0 state copied. The final build typechecked the later smoke-only fixture correction and exercised it in the extracted package.

The rebuilt unsigned Linux preview passed the extracted native desktop with prepared read-only weights and without weights: 42 manifest files verified, source/development Python hidden, external networking blocked (`errno 101`) and descriptors removed at shutdown. The with-weights run verifies actual native token-budget/context lookup, scoped artifact retrieval, generation, cancellation and persistence; the without-weights run verifies scoped historical retrieval without starting a model. See [with weights](evidence/b303-desktop-smoke.json), [without weights](evidence/b303-desktop-smoke-no-model.json) and [fresh source](evidence/b303-fresh-source-check.json).

Two earlier packaged attempts are retained. The first isolation fixture used a hyphenated marker whose common `history` term legitimately matched unrelated in-scope records. A unique single-word marker made the intended assertion precise. The second retrieved and generated correctly but answered the cancellation prompt with `1,2,3,...,300` before cancellation could occur. A standalone conversation with an explicit no-skipping integer prompt exercised actual mid-stream cancellation. Neither attempt is represented as a pass.

## Verification boundaries

The focused cases cover sibling/global isolation, folder mismatch and multi-folder exclusion, model-origin/caller injection denial, FTS syntax as data, temporary/deleted/corrupt sources, fact lifecycle filters, stale summaries, excerpts, candidate caps, Unicode context limits, whole-pair trimming, a deletion during token counting, manifest lookup/persistence and private v4 migration backups. A prepared real Qwen3-1.7B native-worker case retrieves a synthetic failed report, generates with a matching manifest/token count, checks Unicode tokenization and reopens the saved record.

The UI review rendered the actual component with an actual saved synthetic native-test manifest at 1280×800 and 390×844, checked no horizontal overflow and keyboard disclosure, and inspected both screenshots. It is a browser fixture review; separate packaged smokes verify native bridge/API/runtime behavior. See [UI evidence](evidence/b303-context-ui-review.json).

Earlier failed/interrupted runs are retained under `.local/recovery/`. They exposed outdated native test doubles lacking the count-only protocol and the effective-context reply-reserve edge case. Both were corrected; proactive context rejection is now distinguished from allocation OOM. No cloud allocation, Drive access, external AI review or foreign inference application was used. Native tests finish before rebuilding (FLG-028).

Personal-fact extraction/trust/correction/forgetting (B304), dedicated scope/history management (B305), and full export/import/retention/derived-data erasure (B306) are not claimed complete. Historical manifests are retained until that explicit deletion workflow is implemented. Model answers remain model outputs; retrieval provenance alone is not proof that every answer is factually correct.

Current preview: `.local/product/personal-assistant-preview-linux-x86_64.tar.gz`, 29383733 bytes, SHA-256 `a8a02d2dbe6c2bfe2bca1d445d5fdf6d597074998324670b0f2f7279a3fa4210`.
