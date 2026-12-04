# B403 — Traces, configuration versions, structured errors and safe Markdown

Implementation date: 11 November 2026, Asia/Karachi. Run `run_20261111T015231Z_claude_b403_b569` (Claude Code, Claude Opus 5.5). Final checks and the preview identity are in [the verification summary](evidence/b403-verification.json) and `.progress_tracker`.

## What the owner can now do in the desktop app

**Chat**
- Each finished reply has **How this was made**. It shows:
  - what was asked and the outcome (characters, or the error);
  - what to do about an error;
  - timing and token counts;
  - where it ran (on this device, which model);
  - the permissions that allowed it and whether they are still active;
  - the context used;
  - the **configuration version** that produced it: model and model file digest, engine revision, CPU/GPU placement and layers, context budget, sampler and reasoning mode, tools offered, settings, policy version, and the exact instructions given to the model;
  - every tool call with its arguments, result or summary, effect, and its own tool configuration;
  - the recorded events.
- Failed replies now say what kind of failure it was and what to do. The kinds are: out of memory, engine not ready, engine stopped, timeout, context did not fit, empty answer, unreadable tool request, permission ended, interrupted, or other engine error.
- Replies render **Markdown safely**: headings, lists, quotes, code blocks, bold, italics and inline code. Raw HTML is shown as text and never interpreted. Links are shown with their address but are not clickable. Your own messages are shown exactly as typed.

**Activity** has **Sessions and traces**: every conversation, tool session and check. Selecting one shows a time-ordered trace:
- messages, tool calls nested under the reply that requested them, checks, owner reports, and artifacts (stored artifacts and file changes with their hashes);
- the configuration versions used, outcome, where it ran, and event count;
- **Open in Chat** for conversations.

**Projects**: a session's detail view has **Open full trace**.

## Behaviour and guarantees

- **Configuration versions** are content-addressed: the SHA-256 of canonical JSON. A reply records one when generation starts. Every tool call records its tool configuration: name, version, schema hash, side-effect class, reach, sandbox, limits and policy version.
  - Identical settings share one version.
  - Changing anything that shapes output creates a new version: the assistant name or prompt, model, placement, context budget, offered tools or relevant settings.
  - The `message.started` event carries the configuration hash, so the event stream and the trace agree.
  - Configurations contain no conversation content.
- **Traces are read-only joins** over canonical records: messages, commands, grants, context manifests, tool calls, changesets, jobs, reports, artifacts and events. They never run or authorize anything.
- **Error kinds** are stored per reply (`message_traces`), including "interrupted" when the app stopped mid-reply. Older failed replies are classified from their text.
- **Deletion** removes a reply's trace records with the conversation. Configuration records are shared and hold no conversation content, so they remain.
- **Export/import** carries configurations and reply trace records. Imported configurations are kept only if their hash matches their content, so a tampered record (for example, one claiming a cloud location) is dropped and the reply shows "no configuration recorded".
- **Schema v11** adds `configurations`, `message_traces` and `tool_calls.configuration_sha256` (additive, checked, with the usual private backup).

### FLG-012 (polling) decision

Measured on this host: one chat-detail poll of a 200-message conversation takes a median of 3.1 ms (p95 3.4 ms). At the chat's 350 ms interval that is under 1% of one CPU core while a reply is shown. Push delivery is not needed now. Re-check with packaged measurements at B904.

## Interfaces

| Operation | Route | Bridge |
| --- | --- | --- |
| How a reply was made | `GET /v1/traces/messages/{id}` | `trace_message` |
| Session trace | `GET /v1/traces/sessions/{id}` | `trace_session` |
| One configuration version | `GET /v1/traces/configurations/{sha256}` | `trace_configuration` |

New contracts: `Configuration`, `GrantView`, `TraceEvent`, `TraceError`, `TraceTimings`, `TracedToolCall`, `MessageTrace`, `TraceItem` and `SessionTrace`. `Message` gains `error_kind` and `ToolCallRecord` gains `configuration_sha256`. Health advertises `trace.inspect`.

## Verification

All on the development host (Fedora 44, CPU), offline; see [evidence/b403-verification.json](evidence/b403-verification.json).

- **Focused tests**: `tests/foundation/test_b403_traces.py` (18 cases, including one real-model case). They cover:
  - a reply traced to its request, permissions, context, configuration (prompt, tools with schema hashes, settings) and tool call with matching schema hash, with no conversation content in the configuration;
  - versions shared until the prompt changes;
  - ten error classifications;
  - failed and interrupted replies carrying their kind in Chat and the trace;
  - session trace ordering with nested tool calls and both configuration kinds, and a direct tool session;
  - deletion removing traces;
  - export/import keeping verified configurations, and a tampered configuration being rejected;
  - API routes;
  - with the real Qwen3 1.7B model: the recorded model file digest equals the installed file's, with measured CPU placement and context, and prompt tokens equal to the context manifest.
- **Frontend tests**: three Markdown parser cases (structure, raw HTML kept literal and links as data, an unfinished code block while streaming) and trace helper labels. 15 frontend tests in total.
- **Full check**: 377 foundation, 15 frontend and 32 regression tests pass, plus 2 Rust bridge tests. A clean source copy passes 363 with 14 skipped (they need model or native assets) ([evidence](evidence/b403-fresh-source-check.json)).
- **Packaged preview**, offline:
  - [without model weights](evidence/b403-desktop-smoke-no-model.json): the Activity trace of a file-write session shows the tool call, the file-change artifact and the tool configuration.
  - [with the model](evidence/b403-desktop-smoke.json): "How this was made" on a real reply shows:
    - qwen3:1.7b with file digest `3d0b7905…`, CPU, a 4,096-token context;
    - grants `model.generate` and `tool.observe`;
    - the `time.now` call with its own configuration;
    - prompt tokens equal to the manifest's (3,318).

  All earlier B301–B402 checks still pass in both runs.
- **Browser preview** of the chat Markdown, reply trace and Activity trace: no console errors and no horizontal overflow at 375 px.

### Found and fixed during this run

- The browser fixture contained an external example URL, which the existing no-external-URL asset test caught. It now uses a relative link.
- A smoke flag name collided with a B305 one, and session-list entries were cramped in the narrow column.

## Limits and follow-ups

- Owner-edited prompts and tools with validation and rollback are B405. It must build on these content-addressed configuration records, so a trace always names the exact version used.
- Replies made before this change have no configuration record ("no configuration was recorded").
- The Activity list shows the 40 most recent sessions, with no search or paging yet (B902 surfaces).
- Links in replies are not clickable by design. Opening them would need an explicit, permission-checked action (B404/B902).
- No keyboard or screen-reader review beyond labelled controls (B902).
