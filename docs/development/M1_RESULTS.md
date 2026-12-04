# M1 product foundation results

Verified: 9 November 2026, Asia/Karachi. Backlog: B101–B105. Run: `run_20261108T200659Z_codex_m1` (interrupted at a usage limit during reporting); independently re-verified and closed by `run_20261108T205136Z_antigravity_m1_recovery`.

The first product foundation is implemented: a React/Tauri desktop owns a frozen Python supervisor, authenticated loopback requests, canonical SQLite state, scoped permissions, and durable bounded local checks. These checks deliberately use no model, so their results measure application behavior independently of model quality. All R01–R16 requirements remain in scope.

## Implemented behavior

| Task | Result |
| --- | --- |
| B101 | Separate product packages; exact Python/Node/npm/frontend/service locks; private environments; repeatable bootstrap/check; independent fresh-source verification. |
| B102 | Real native desktop and bundled FastAPI/Uvicorn service; one owner process per profile; private per-launch credential; authenticated HTTP and replayable WebSocket events; restart and cleanup. |
| B103 | Strict versioned Pydantic contracts, generated JSON Schema/TypeScript, stable owner/machine identities, canonical sessions/commands/jobs/grants/events/outbox/artifacts tables, checked SQLite migration and backup/restore behavior. |
| B104 | Direct authenticated user command boundary, job/capability/location/expiry/revocation-scoped grants, deterministic default denial, and a transactionally audited synthetic execution gateway. |
| B105 | Durable acknowledgement after commit, idempotent submission, checkpoint recovery, progress and model-independent cancellation, event delivery acknowledgement/replay, and a basic working activity screen. |

The UI can run a local check, show queued/running/completed/cancelled/failed state, restart the owned service, cancel a check, and revoke its permission. Other navigation is visibly unavailable until its phase is implemented. The browser-only preview has no service credential or connection.

## State, authority and recovery

The desktop's Rust process holds the service credential and exposes a small fixed operation list to React. It validates job identifiers before constructing paths; the renderer cannot supply a generic service URL or arbitrary endpoint. The service binds numeric loopback on an ephemeral port, rejects missing/incorrect credentials and unexpected origins/hosts, and writes a private connection descriptor. Secrets are absent from renderer responses and public evidence. This protects the product transport; it does not claim isolation from malicious software already running as the same OS user.

Only the authenticated command route constructs owner provenance. A request body, model response, retrieved text or tool output cannot supply a trusted caller or mint a grant. M1 enables only `synthetic.run` in `local_process`; model, shell, file and remote capabilities remain denied. The gateway checks each checkpoint within the transaction that records its decision and result. The allowed internal action is bounded SQLite work; this transaction pattern is not permission to run arbitrary external tools inside a database transaction.

A command, scoped grant, session, queued job, first event and outbox record commit before acknowledgement. Repeated input with the same idempotency key returns the existing job; changed input with that key is refused. A worker commits each checkpoint and its events/outbox together. Restart changes interrupted running work to queued while preserving the committed counter. The synthetic counter resumes without repeating committed steps. This is not a general exactly-once guarantee for external side effects; those require later tool-specific reconciliation.

Cancellation records a request independently of a model and stops at the next bounded checkpoint. A queued check cancels immediately. Revocation denies the next step and records the reason; an already requested cancel remains cancelled if its grant is later denied. Limits are ten active checks, 1–100 steps, 20–500 ms between steps, and a five-minute grant. Queued grants that expire fail closed. One worker runs at a time.

Events have stable IDs, global replay cursors and per-session ordering. HTTP and WebSocket pages contain up to 256 events. The desktop advances its cursor after receiving and acknowledging a page, deduplicates displayed milestones, and can replay after reconnect. M1 has one activity outbox consumer: acknowledgement marks delivery state and retains canonical history. Multiple independent consumers will need separate delivery cursors. Event history and job retention are not implemented yet; the screen shows the latest 50 jobs and a bounded milestone list.

## Verification

The final [fresh-source check](evidence/fresh-source-check.json) independently installed the locked dependencies and passed:

- **23 foundation tests:** strict contracts; transactional rollback/outbox; stable identity; migration checksum/newer-schema refusal and closed-client backup restore; provenance/scope/expiry/revocation denial before execution; HTTP/WebSocket credential/host/origin checks; descriptor permissions, duplicate-profile rejection and secret rotation; durable acknowledgement/deduplication; queue limits; bounded live cancellation; revocation before execution; actual process kill/restart with checkpoints 1–30 committed once; and replay beyond the first 256-event page.
- **32 existing regressions:** cloud serving, catalog/download/import, routing/delegation contracts and recovery behavior.
- Canonical JSON Schema and generated TypeScript drift checks, TypeScript typecheck and Vite production build.

The [native extracted desktop smoke](evidence/m1-desktop-smoke.json) passed using the actual bundled React/Rust/frozen-service path: authenticated health/events, durable submission, service restart, stable identity, credential rotation, job recovery/completion, cancellation, delivery acknowledgement and descriptor removal on exit. The archive was freshly extracted and all 34 manifest entries were hash-checked. Home/project source and development Python were hidden, and external networking was unavailable (`ENETUNREACH`). The harness preserves normal GTK/display permissions; it is not the future tool sandbox.

**Recovery re-verification.** The first archive (`a0bfcf39…d490`) passed once in the original run, but an independent rerun of the identical archive timed out after 70 seconds: the profile database showed restart/recovery, completion, cancellation and acknowledgement of all 96 events had finished within about 6 seconds, yet no report was written and the descriptor remained until the service's parent watch stopped it. The only unbounded step left was the smoke script's final double `requestAnimationFrame` wait, which WebKit does not service while a window is not being presented. That wait is now bounded to 1.5 seconds and reported as informational `frame_presented`, not a pass condition. The rebuilt archive passed two consecutive smoke runs ([run 1](evidence/m1-desktop-smoke-recovery-run1.json), [run 2](evidence/m1-desktop-smoke-recovery-run2.json)), both with frames presented, so the fallback path itself was not exercised; the timeout root cause is the best supported explanation rather than a reproduced one. The [failed attempt](evidence/m1-desktop-smoke-recovery-attempt01-timeout.json) and [original pass](evidence/m1-desktop-smoke-codex-final.json) are preserved. No service, job or policy code changed. After the fix, the in-place check and a further fresh-source bootstrap/check passed again (23 foundation tests, 32 regressions).

The unsigned archive is approximately **25.0 MiB**, at `.local/product/personal-assistant-m1-linux-x86_64.tar.gz`. Tested SHA-256: `c73f3bee2c09161665a39551460692848f68a03115ca968790d078b2d12bf724` (26,222,325 bytes). This is a development preview with a debug Rust carrier, not a signed release installer.

The Impeccable source detector returned no findings. A bounded browser layout pass inspected the disconnected empty state at desktop and narrow widths; service controls correctly stayed disabled and measured document width did not exceed the viewport. The capture adapter clipped images under the existing 110% browser zoom, so [saved captures](evidence/ui/) are diagnostic attempts, not mobile visual acceptance. Native interaction was verified by the packaged smoke. Connected-state visual, keyboard, accessibility and clean-machine acceptance remain later work.

## Limitations and next phase

M1 does not yet provide real conversation, managed model install/import/switching, personal/folder memory, general file/shell/browser tools, persistent responsibilities, external intelligence, remote workers, or a supported installer. No Colab session, Drive mount or VPS resource was created in this run. The existing VPS authorization/credential reference remains in the shared handoff; credentials remain outside this project.

Native packaging currently uses the private Linux SDK/cache established by M0. The fast source bootstrap/check is independent of M0; the native compiler/build environment is not yet independently provisioned or byte-reproducible. The host must supply compatible GTK/WebKit/system libraries. PyInstaller startup passed with its own Python; the fast development bootstrap can use an existing exact-version Python or privately download a managed interpreter through uv. The test client emits a Starlette/httpx deprecation warning; all assertions passed.

**Next: B201**, managed local runtime ownership, hardware/resource inspection, readiness versus usable inference, and safe existing-runtime detection. Then B202/B203 connect plug-and-play verified model versions/quantizations and real streamed conversations. Reuse the measured local/Colab model profiles and model-store engineering core while preserving official sources, offline imports and explicit execution location. Keep application checks separate from model-quality evaluations.

See [development commands](DEVELOPMENT.md), [the live tracker](../../.progress_tracker), [the plan](../product/DEVELOPMENT_PLAN.md) and [full requirements](../product/PRODUCT_REQUIREMENTS.md).
