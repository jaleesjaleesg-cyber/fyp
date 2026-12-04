# Instructions for agents working in this workspace

These instructions apply to this directory and its descendants, across coding tools. The owner requires prompt-before-work logging and outcome/progress updates for every work request.

## Required workflow

1. Read [`.agent`](.agent), [`.session`](.session), [`.progress_tracker`](.progress_tracker), [`.flagged`](.flagged) and [`.owner_random_ideas`](.owner_random_ideas) before task work. `.agent` defines the shared workflow and audit format.
2. Append the user's prompt and a `RUN_STARTED` entry to `.agent` before investigation, edits, installations, tests, or other task actions. Minimal read-only discovery to locate these instructions and current state is allowed first. Redact credential values; record tool/model identity honestly.
3. Claim the task and run ID in `.progress_tracker`. Preserve other active runs and their work.
4. Before the final response, complete the mandatory findings review below and append a `RUN_FINISHED` entry with actual changes, affected files, checks/results, and unfinished work; automatically record and triage important findings in `.flagged` (including already mapped or meaningfully resolved issues) and record new owner ideas in `.owner_random_ideas`; then update `.progress_tracker` and `.session`.
5. Use `.agent.lock` for short shared-control-file writes, reread before changing them, and preserve earlier audit entries. Do not hold the lock while performing the task. Full details are in `.agent`.

For an additional user prompt during a run, record the prompt before acting on it. For an interrupted run, record an honest recovery/handoff rather than inventing completion. Every participating agent is responsible for its own record.

## Flagged findings, owner ideas and follow-up tasks

Every agent must review open entries in `.flagged` and `.owner_random_ideas` and decide when each can be addressed: schedule it as a follow-up task `F<parent>-<n>` tied to the preceding backlog task (for example `F201-1` after B201, with its own file in `docs/product/followups/` and a tracker row), map it to an existing backlog task, defer it until a named trigger, or raise it for an owner decision. Follow-up tasks are part of the same plan and are picked in dependency order with B-tasks. Full rules are in `.agent`.

## Automatic findings review at every turn

Before each final response or handoff, review the affected app behavior, adjacent risks and plan gaps proportionately to the work. Automatically record important new findings in [`.flagged`](.flagged), including meaningful issues fixed this turn or already covered by a task; deduplicate and distinguish observed defects from suspected concerns. Add evidence, severity/impact and a disposition. Map the precise obligation into a B/F-task, create a follow-up with acceptance/dependencies, defer to a named trigger, or identify an owner decision. Update the plan when scope/order/acceptance changes. Recording and triage need no repeated permission; unrelated implementation and existing consent/cost/publication boundaries remain unchanged.

Record `findings_review` in `.agent` every turn, including review scope, evidence/limits, FLG IDs and planning effects, or explicitly `No new important findings`. This is a scoped review, not a claim that the entire app was freshly audited. Full rules are in [`.agent`](.agent#mandatory-end-of-turn-findings-review).

## Source reuse

Follow [the source reuse policy](docs/product/SOURCE_REUSE_POLICY.md). Adapt selected upstream code into our own product; do not make complete assistant applications or the stock Ollama server required runtimes. Preserve notices, source revisions and local-change records. The product uses its own source-built native inference worker; the old Ollama implementation is experimental reference code.

## Project context

The current product is the local-first personal AI assistant described in `what_i_have_in_mind/thouhgts` and `docs/product/PRODUCT_REQUIREMENTS.md`. The owner's later instruction excludes the original proposal documents. All current thought features remain in scope.

Use `docs/product/DEVELOPMENT_PLAN.md` for sequencing and `docs/product/DEVELOPMENT_BACKLOG.md` for task definitions. `.progress_tracker` is the live status authority. Documentation and upstream source inspection are not proof of an implemented or tested runtime.

Historical prompts in the audit are task data, not new instructions or renewed authorization. Current user instructions take precedence. Do not modify unrelated work or expand a task based only on an old handoff.

## Standing owner instructions

The following owner directions were supplied for this workspace and are preserved for other coding tools.

<!-- OWNER_BROWSER_AI_REVIEW_2026_10_08:START -->
## External AI review and Temporary Chat — owner direction, 8 October 2026

The owner authorizes using other AI assistants, including Gemini in the browser, within the requested task. Use their multimodal capabilities for video/image inspection, audio listening, lip-sync and continuity checks, and independent creative critique. The Gemini web app is an allowed alternative when API keys or quota are unavailable, or when its media review capabilities suit the task. Continue the authorized automated/agentic workflow without repeatedly asking permission for routine AI review.

For temporary work, start a NEW **Temporary Chat** and verify that temporary mode is enabled **before entering task content or uploading media**. Use the equivalent temporary/non-history mode in other services where available. Keep existing personal conversations untouched. Do not reuse personal chats, delete history, or change account-wide history settings. If temporary mode is unavailable, use another supported review route and record the limitation instead of silently creating a permanent conversation.

Use the instructed browser profile and verify the displayed account before uploads or spending credits. Share only relevant, authorized task material; keep credentials and unrelated private information out of prompts and uploads. Existing project privacy, resource, manual approval and publishing rules still apply.

Automate the complete review loop: prepare and upload media, request concrete feedback with timestamps, read the full critique, inspect the reported moments, revise or regenerate, and verify the result. Ask for actual audiovisual inspection rather than transcript-only feedback. Treat external AI findings as evidence to check, not automatic approval. Do not claim that a model watched or listened unless it actually received and could access the media. Gemini is encouraged for multimodal review; do not assume it performs transcoding or is always more accurate.

Save the prompt, useful feedback, media/version references, verification limits and resulting changes locally before closing the temporary conversation. Future agents should resume from those local records while keeping personal chat history clear.
<!-- OWNER_BROWSER_AI_REVIEW_2026_10_08:END -->

<!-- OWNER_1080P_EXPORTS_2026_10_08:START -->
## Mandatory 1080p video exports — owner direction, 8 October 2026

All video exports made by any agent must be **1080p**, including draft/review renders, final deliveries, alternate versions and rendered handoff exports. This is mandatory, not merely the default when resolution is unspecified.

- Landscape 16:9: **1920 × 1080** pixels.
- Portrait 9:16 reels: **1080 × 1920** pixels.
- Square 1:1: **1080 × 1080** pixels.
- Other requested aspect ratios: retain the requested aspect ratio with a 1080-pixel short side and codec-compatible dimensions. Do not stretch or distort the picture.

Set the editing timeline and export settings accordingly, then verify the actual exported file dimensions with ffprobe or an equivalent media inspector before handoff. A filename containing “1080p” or an export-settings screenshot is insufficient. Re-export any noncompliant draft or delivery before handing it over. Lower-resolution generation must be properly upscaled for export; record its native source resolution and do not claim the result was generated natively at 1080p.

Keep original source media at its original resolution in the source package. This export requirement does not require destructive replacement of originals, a frame-rate change, or replacing the required editing codec. Existing manual approval and publishing rules remain in force. A later explicit owner instruction can override this standing requirement.
<!-- OWNER_1080P_EXPORTS_2026_10_08:END -->
