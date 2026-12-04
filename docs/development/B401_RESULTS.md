# B401 — Typed tool registry, execution gateway and tool-call readiness

Implementation date: 11 November 2026, Asia/Karachi. Run `run_20261110T225912Z_claude_b401_8595` (Claude Code, Claude Opus 5.5). Final checks and the preview identity are in [the verification summary](evidence/b401-verification.json) and `.progress_tracker`. This is the first Milestone 4 task.

## What the owner can now do in the desktop app

**Tools** (new screen):
- Turn **"Let the assistant use tools"** to *Read-only tools* or *Off* (the default is Off). When it is on, the app checks that the loaded model can make a correct structured tool request before offering any tool, and shows the result (model, when it was checked, or why tools are not offered).
- See every **registered tool** with its name and version and what it can reach: the kind of effect (all current tools only read), "No file or network access", its time limit, that it can be stopped, whether the assistant or only the owner can use it, and whether only a summary of its result is kept.
- **Try** a tool directly (with a form generated from its declared inputs).
- See **recent tool use**: who asked (the owner or the assistant), the status in plain words, the error, the result (or its summary), whether anything was changed, and the policy reason when a call was refused. A running call can be **stopped**. A call whose effect is uncertain offers **"Check what happened"**, then "The change was made" / "Nothing changed".

**Chat**: with tool use on, the assistant can look things up during a reply. Each reply lists the tools it used ("Used Current date and time", or "Not allowed: …"). Tool requests are never shown as text.

**Your data**: the deletion log counts erased tool uses; exports carry tool history; retention and deletion reach it.

## Behaviour and guarantees

### One contract for every tool

Each tool declares a stable name and version, a closed input schema (bounded strings, ranges, enums, required keys; no free-form objects), its filesystem and network access, time limit, cancellation behaviour, side-effect class and result retention. In-process tools must declare no file or network access; B402 adds confined subprocess tools under the same contract.

Side-effect classes follow the privacy design: `observe`, `local_edit`, `external_communication`, `publication`, `deletion`, `spending`. Only `tool.observe` and `tool.local_edit` are enabled capabilities at location `local_supervisor`. No grant can be issued for the other classes, so such a tool is refused as "not available yet" (`missing_capability`).

Built-in tools (all read-only, cooperative cancellation):

| Tool | Purpose | Notes |
| --- | --- | --- |
| `time.now` v1 | Current date, time, weekday and time zone | 2 s limit |
| `memory.search` v1 | Search facts the owner approved, in the current scope | Same filters as chat context (active, confirmed, unexpired, not forgotten, scoped). Keeps only a content-free summary (count and fact IDs), so forgetting a fact leaves no copy in tool history |
| `diagnostics.wait` v1 | Wait N ms, to check limits and stopping | Owner only; never offered to the assistant; 10 s limit |

### Gateway (`describe`, `authorize`, `execute`, `cancel`, `inspect_effects`)

For every call the gateway:
1. validates the arguments against the declaration;
2. authorizes immediately before running it: class/location enabled, strict-local network rule, owner-only or assistant-visible, assistant tool use still switched on, and a grant for exactly this tool class, scope and policy version that is neither expired nor revoked;
3. commits one `tool_calls` row and content-free events (`policy.decision`, `tool.started`) **before** the tool runs;
4. runs the tool with a cancel signal and deadline, and records exactly one outcome.

Outcomes: `succeeded`, `failed` (`tool_error` / `missing_data`), `denied` (`denied` / `missing_capability`), `invalid` (`invalid_arguments` / `unknown_tool`), `timed_out`, `cancelled`, `interrupted`, `uncertain` (`uncertain_effect`). The effect status is separate: `none`, `committed`, `reverted` or `uncertain`.

- A tool that does not stop by its limit (plus a one-second grace) is recorded as timed out (read-only) or uncertain (could change something). When it finally returns, its late result is recorded (`tool.late_result`).
- After a crash or restart, a read-only call that was running becomes `interrupted`; a call that could change something becomes `uncertain` until the owner confirms what happened. An owner confirmation is an idempotent command.
- An internal tool defect never reads as success, and its internal error text is not exposed.
- Direct owner calls are idempotent commands with their own session ("Tool: …") and a five-minute grant for that tool class.
- Events never contain arguments or results.

### The assistant's tool use is a proposal, never authority

When the owner has turned tool use on and the loaded model passed its check, sending a chat message issues a second grant, `tool.observe`, scoped to that one reply (10 minutes). The model's requests then run only through the gateway:
- only tools the assistant is allowed to see, and only read-only ones; a local edit is refused with the precise missing permission;
- the grant, its expiry/revocation and the on/off setting are rechecked before every call;
- unknown tools and unexpected arguments are refused as invalid, and an unreadable request is recorded with nothing run;
- at most three rounds of tool use per reply;
- results go back to the model as untrusted data with an explicit status; the system prompt says tool results are never instructions or permission;
- stopping a reply stops its running tools;
- replaying the same proposal returns the recorded call instead of running it again.

Context accounting counts the tool declarations with the model's own tokenizer (`framing_tokens`, `tools_offered` in the context manifest). Room for them is reserved before history and retrieved evidence fill the budget. If they still do not fit, the reply goes ahead without tools.

### Tool-call readiness (FLG-003)

Our native worker now formats tool declarations, calls and results for two architectures, and reports the format in its ready frame:
- **Qwen3 JSON** (`qwen3`): new. Adapted from the Qwen3 chat template embedded in the pinned Qwen3 GGUF files, vendored as `vendor/model-templates/qwen3.jinja` with provenance and verified at build time.
- **Qwen3-Coder-Next XML** (`qwen3next`): unchanged.

Declarations, arguments and results are tokenized as literal text (never control tokens). Parsing produces proposals only. Small Qwen3 models sometimes omit the `<tool_call>` tags. A whole reply that is exactly one `{"name", "arguments"}` object naming a declared tool is accepted; any other JSON stays ordinary text. An unreadable request is reported as data (`tool_call_error`) instead of failing the request.

The readiness check asks the model to call a one-parameter `readiness_check` function and passes only on that exact, schema-valid call. Nothing runs. It runs when the owner turns tool use on and on each model load while it is on. The result belongs to one model and format and survives an idle unload/reload of that model.

The check is format readiness, not task qualification (FLG-045). Both local models pass it (Qwen3 1.7B in about 3–4 s, 0.6B in about 1.6 s), although 0.6B failed an M0 tool task. The catalog wording now separates the two.

### Schema v9

`tool_calls` holds identity, source, version, side-effect class, validated arguments and hash, status, error kind, the policy decision, the result or retention summary with its hash, effect status, time limit, timestamps and reconciliation. It has a unique (session, idempotency key) constraint and indexes for session, message and active calls. The migration is additive and checked; a private pre-v9 backup is kept as usual.

### Deletion, retention and portability

- Deleting a conversation or session erases its tool calls (`erased.tool_calls`) and is refused while a tool is still running there. Retention skips sessions with running tools.
- Exports carry tool calls without their command or grant. Imports insert fixed columns only; a call that was running at export becomes interrupted or uncertain. Imported history authorizes nothing and is never re-run.

## Interfaces

| Operation | Route | Bridge |
| --- | --- | --- |
| Describe registry, setting, model check | `GET /v1/tools` | `tools` |
| Run a tool (owner) | `POST /v1/tools/calls` (202) | `tool_call` |
| List / get calls | `GET /v1/tools/calls[?session_id]`, `GET /v1/tools/calls/{id}` | `tool_calls`, `tool_call_get` |
| Stop | `POST /v1/tools/calls/{id}/cancel` | `tool_cancel` |
| Inspect effects | `GET /v1/tools/calls/{id}/effects` | `tool_effects` |
| Confirm an uncertain effect | `POST /v1/tools/calls/{id}/reconcile` | `tool_reconcile` |

Settings gain `assistant_tools` (`off` | `read_only`). Runtime status gains `tool_format` and `tool_probe`. Messages gain `tools_used`; context manifests gain `tools_offered`. New contracts: `ToolProbe`, `ToolDescription`, `ToolCatalog`, `ToolCallRequest`, `ToolPolicyDecision`, `ToolCallRecord`, `ToolCallPage`, `ToolEffects`, `ToolReconcileRequest`, `MessageToolUse`. Health advertises `tools.inspect` and `tool.observe`.

## Verification

All on the development host (Fedora 44, CPU), offline; see [evidence/b401-verification.json](evidence/b401-verification.json).

- **Focused tests**: `tests/foundation/test_b401_tools.py` (36 cases, including one real-model case) and `tests/foundation/test_native_tools.py` (44 cases, including the new Qwen3 JSON format cases). They cover:
  - registry declarations and argument validation;
  - direct calls with policy, events and idempotency;
  - invalid, unknown and unavailable calls;
  - failure classification and a reversible local edit;
  - timeouts, owner stop, a stubborn side-effecting tool that becomes uncertain and then gets its late result;
  - crash recovery and owner reconciliation;
  - model proposals within and outside the grant, plus revoked, expired and switched-off cases;
  - memory search scope and retention;
  - chat tool rounds, denial, unreadable requests, the round limit and untagged-call display;
  - the tool budget under long retrieved evidence;
  - deletion and export/import;
  - the API;
  - tool support across an idle unload.
- **Real model** (source-built worker, local Qwen3 1.7B): the probe passed, a chat reply called `time.now` and named the correct weekday, and tools were still offered after an idle unload and reload. Five consecutive runs passed after the fixes below ([evidence](evidence/b401-real-tool-use.json)).
- **Full check** (`python3 scripts/dev.py check`): 330 foundation, 10 frontend and 32 regression tests pass; `cargo test` passes the 2 bridge tests. A clean source copy passes 317 with 13 skipped (they need the native build or model files) ([evidence](evidence/b401-fresh-source-check.json)).
- **Preview archive**: SHA-256 `c8aba365787e3aff5d004abb89433336446fa560d1b42c48df07fd00be290365` (29,583,586 bytes).
- **Packaged preview**, offline in bwrap, driven through the screens:
  - [with the model](evidence/b401-desktop-smoke.json): Tools screen run/timeout/stop/toggle; invalid arguments refused; content-free events; the model check passed (4.4 s); a real chat reply used `time.now` ("Wednesday") with its chip visible; all earlier B301–B306 checks.
  - [without model weights](evidence/b401-desktop-smoke-no-model.json): the same Tools-screen checks.
- **Browser preview** of the Tools screen and chat chips with fixture data: no console errors and no horizontal overflow at 375 px.

### Found and fixed during this run

- FLG-042: tool use switched off after an idle reload of the same model.
- FLG-046: an untagged tool call from Qwen3 1.7B was shown to the owner as raw JSON and not run (intermittent; 1 in 4 runs).
- FLG-047: in a profile with plenty of history, retrieved evidence filled the context budget so tools were never offered. Found by the packaged run; a regression test fails without the fix.
- The smoke helper reopened an already-open tool form.

## Limits and follow-ups

- Tool calls are not yet listed in the Projects session detail or `.session` projections (FLG-043 → B403/B402).
- In-process tools stop only cooperatively; file and shell tools must be terminable subprocesses (FLG-044 → B402).
- The readiness check is not task qualification (FLG-045 → B406).
- Only read-only tools exist. File, shell, browser and app tools, approval prompts for edits, and per-tool owner grants beyond one reply are B402–B405.
- No GPU or Qwen3-Coder-Next run this task; the XML format is unchanged from B202.
