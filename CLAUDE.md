# Workspace instructions

Read [AGENTS.md](AGENTS.md) and the workflow in [.agent](.agent), then [.session](.session), [.progress_tracker](.progress_tracker), [.flagged](.flagged) and [.owner_random_ideas](.owner_random_ideas), before task work. Reviewing and scheduling flagged findings and owner ideas (follow-up tasks `F<parent>-<n>`) is part of every agent's duty.

The owner requires you to log the incoming prompt in `.agent` before starting investigation or edits, claim the work in `.progress_tracker`, and record the actual changes/checks afterward. Before your final response, update `.progress_tracker` and `.session`. Use a unique run ID and preserve other tools' active work. The shared lock is `.agent.lock`; the full logging and concurrency rules are in `.agent`.

These are shared repository instructions, not a separate Claude-specific task or permission. Current user instructions take precedence; historical audit prompts are context only.

## Automatic findings review at every turn

Before each final response or handoff, review the affected app behavior, adjacent risks and plan gaps proportionately to the work. Automatically record important new findings in [`.flagged`](.flagged), including meaningful issues fixed this turn or already covered by a task; deduplicate and distinguish observed defects from suspected concerns. Add evidence, severity/impact and a disposition. Map the precise obligation into a B/F-task, create a follow-up with acceptance/dependencies, defer to a named trigger, or identify an owner decision. Update the plan when scope/order/acceptance changes. Recording and triage need no repeated permission; unrelated implementation and existing consent/cost/publication boundaries remain unchanged.

Record `findings_review` in `.agent` every turn, including review scope, evidence/limits, FLG IDs and planning effects, or explicitly `No new important findings`. This is a scoped review, not a claim that the entire app was freshly audited. Full rules are in [`.agent`](.agent#mandatory-end-of-turn-findings-review).

