# B304 — Local personal-fact extraction and lifecycle

Implementation date: 10 November 2026, Asia/Karachi. Final checks and preview identity are in [the verification summary](evidence/b304-verification.json) and `.progress_tracker`. Dedicated management UI remains B305; full source-history/backup erasure and portability remain B306.

## Durable local proposals

Eligible new direct-user chat messages enqueue extraction in the same canonical transaction as the message/command. No historical backfill is silently authorized. Assistant replies, temporary/disabled sessions, suppressed/deleted sources and messages containing recognized credential markers are not extraction sources. The scanner never reads workspace files for personal facts. Existing unbound draft queue rows are skipped rather than treated as permission to process old history.

The supervisor drains this queue only when a permitted local native model is already ready and chat is idle. It does not wake an idle-unloaded model, download weights, use an external provider, invoke a tool or treat a model response as authority. Each attempt uses an original committed direct-user command and a separate local-only `memory.extract` grant, bound to one queue item. The source hash, ownership, scope and session policy are rechecked before committing results. Grants are checked after token counting/before decode and before commit; explicit revocation halts/purges the durable item and survives automatic retries/restarts. Only a new authenticated owner retry can authorize a replacement attempt (FLG-035). The worker applies the selected native template/tokenizer and reserves bounded output.

The model may propose at most two short, exact contiguous quotes from that user message. Unknown fields, invented/rephrased quotes, invalid JSON, oversized responses, scope/authority injection and recognized credential material are refused. All extracted facts start `proposed` with trust `inferred`; only explicit authenticated owner confirmation makes them active/user-confirmed. Quote validation proves what the user wrote, not objective truth or semantic relevance. Original authorized history remains independently retrievable until lifecycle suppression applies; pending proposals are excluded as active personal-fact records.

Snapshots, state, attempt counts, source/command hashes, selected model, grant and errors are durable. Successful jobs clear their duplicate source snapshot. Transient local failures retry with bounded backoff, capped at three attempts; invalid proposals fail visibly instead of being guessed into facts. An interrupted claimed item is recovered and revalidated, without duplicating an atomically committed proposal batch. Explicit owner retry can start another bounded attempt batch; it cannot revive a suppressed source. Disabling learning cancels current extraction and skips/purges queued snapshots while keeping approved facts.

Foreground chat signals extraction cancellation and waits for the worker to release its native slot before admission. Cancellation can interrupt waiting for native IO, and preempted attempts remain pending without consuming a failure attempt. General multi-job/model/resource scheduling remains B406. Runtime/model shutdown or failure never changes the inference destination.

## Owner lifecycle and provenance

An authenticated owner can create an explicit assertion (active by default or a pending proposal), confirm a proposal, correct it with a linked replacement, or forget its entire correction chain. Every mutation has an idempotency key; stale revision edits and model-origin callers are refused. Corrections retain `supersedes`/`superseded_by` history and activate the new direct-owner assertion. Facts retain scope, trust, sensitivity, source message/session/command, source excerpt/hash and dates. A model cannot choose broader scope or confirm itself. User facts do not automatically enter projects; folder facts require their exact parent project/folder identity.

The optional correction reason participates in command identity; the current minimal audit stores operation/IDs and the correction chain rather than retaining a plaintext reason.

Idempotent responses resolve current records, not plaintext response snapshots: replaying an earlier create/correct command after forgetting returns erased/deleted metadata rather than the old value. Forgetting clears fact text, custom key, excerpt/hash and active FTS data across the linked chain. Metadata IDs and minimal mutation records remain for correction/idempotency integrity. Existing specified expiry is reconciled before future context selection and removes active index/context eligibility.

## Preventing old values returning through history

FLG-032 identified that changing only `memory_items` would allow original messages or derived replies to recall an obsolete/forgotten preference. Lifecycle changes now suppress the known original source message and fact ID from future context, walk saved manifest dependencies to suppress fact-derived assistant replies transitively, invalidate affected cached manifests, and prevent queued re-extraction. Same-conversation history assembly uses the same suppression filter. The native model clears its per-request context; source suppression survives reopening the canonical store.

This is provenance-based suppression of the selected fact chain and its known derivatives. It is not a semantic search-and-erase of every independently recorded assertion containing similar words. Raw detailed conversation records remain visible as history; full source-history, backup, projection/import and remote erasure surfaces remain B306. Its acceptance now explicitly requires carrying suppression/lineage into portable restores and validating imported extraction authority rather than trusting command/grant fields. B305 must explain that distinction rather than label memory forgetting as complete data erasure.

## Interfaces and migration

SQLite v6 adds extraction source/command/model/grant/scheduling fields, fact source provenance, minimal idempotent mutation records, suppression records and an expiry index. Existing facts and canonical data are preserved, with private before-v6 backups and checked migration ledgers. Legacy source origin is labeled imported/unvalidated rather than fabricated as a direct-owner assertion.

Authenticated routes:

- `GET/POST /v1/memory/facts`, `GET /v1/memory/facts/{fact_id}`; listing supports exact scope, state and pagination.
- `POST /v1/memory/facts/{fact_id}/confirm`, `/correct`, `/forget`, with expected revision and idempotency key.
- `GET/POST /v1/memory/extractions`, plus `POST /v1/memory/extractions/{extraction_id}/retry`.
- `GET/POST /v1/settings` exposes local learning on/off. Embeddings remain disabled/refused; retention remains B306.

Native operations are `memory_facts`, `memory_fact`, `memory_create`, `memory_confirm`, `memory_correct`, `memory_forget`, `memory_extractions`, `memory_extract`, `memory_retry`, plus existing query/context/settings operations. Path IDs and filter values are validated. Edits during an active chat reply return a recoverable conflict rather than claiming an in-flight prompt was forgotten. Listing/lookup does not issue grants or execute extraction.

These are backend/bridge capabilities. The existing chat context inspector is not a memory-approval/settings screen. FLG-034 is mapped to B305 with explicit ordinary-desktop-control acceptance: learning toggle, proposals, confirmation/rejection, scope/trust/provenance, correction history, failures/retry and forgetting/erasure limits.

## Verification

The new cases cover ownership, source-only extraction, untrusted model output, scope isolation, proposal confirmation, idempotence and stale revisions, correction chains, forgotten-key/text/index cleanup, source/derived context suppression, expiry, opt-out, retry bounds, sensitive-source exclusions, cancellable IO waiting, foreground preemption and idle-model preservation. A subprocess actually exits after committing a claimed extraction; reopening recovers its source and produces one pending proposal. A genuine v5 database upgrade preserves data and a private v5 backup.

The prepared native case performs actual Qwen3-1.7B extraction, owner confirmation, cross-session generation with the approved source in its manifest, recall of the preference, forgetting, source re-extraction denial and restart verification. Model assertions alone are not counted as lifecycle proof.

See [with-weights packaged evidence](evidence/b304-desktop-smoke.json), [without-weights packaged evidence](evidence/b304-desktop-smoke-no-model.json), [fresh-source evidence](evidence/b304-fresh-source-check.json) and [verification summary](evidence/b304-verification.json) for final outcomes. No dedicated B305 UI or complete M3 acceptance is claimed. Earlier failed fixture/check logs and original source/preview snapshots are retained under the run's ignored `.local/recovery/` paths. No new dependency/upstream code, cloud allocation, Drive access, GPU qualification or external AI review was used.

Final prepared check: **253 foundation + 3 frontend + 32 regression passes**. Final clean-source check: **241 foundation passes / 12 expected asset skips**, plus the frontend/regression checks. All **19 focused memory cases** passed after grant hardening. The rebuilt archive passed both extracted offline desktop runs (42 manifest files), with archive SHA-256 `43302dbab45d61d5aeff6c7bcff4d216ea12d410f8387c3e2a6d31d35dc4eb89` (29,416,286 bytes).

One final full-check attempt exposed an existing monitor-test timing assumption: it switched to strict-local after update checking but before the already-started discovery request reached the fixture. Waiting for the complete updates/discovery cycle fixes that test; the model-monitor runtime is unchanged. The failed log and earlier passing pre-hardening package evidence are retained privately. Both final smoke reports refer to the same rebuilt archive.
