# Follow-up tasks

Follow-up tasks (`F<parent>-<n>`) address flagged findings or owner ideas that need a separately scoped obligation, whether discovered in new work or during review of an existing feature. Each one is tied to the backlog task it follows (for example `F201-1` is the first follow-up after B201) and has a file here with scope, dependencies, what it blocks, and its definition of done. Live status is in the tracker's "Follow-up tasks" table in [.progress_tracker](../../../.progress_tracker). Sources: [.flagged](../../../.flagged) and [.owner_random_ideas](../../../.owner_random_ideas). The process is defined in [.agent](../../../.agent).

Every turn includes a proportionate app/plan review and automatic important-finding capture in `.flagged`. A new F-task must identify its FLG/IDEA source, precise scope, dependencies, what it blocks and observable acceptance evidence; add its file, this index row and a live tracker row before yielding. If an existing task covers the finding, add the specific FLG-linked obligation/acceptance note there instead of creating duplicate work. Update milestone sequencing/acceptance in the development plan when affected. Deferred findings need a named trigger/reason; scheduled work is not a resolved finding. The turn's audit must record `findings_review`, even for no-new-findings outcomes.

| ID | Task | After | Blocks | Source |
| --- | --- | --- | --- | --- |
| [F201-1](F201-1.md) | Runtime provisioning with a verified per-file manifest | B201 (alongside B202) | B205 | FLG-001, FLG-002 |
| [F201-2](F201-2.md) | Native CUDA selection, hybrid memory and real NVIDIA qualification | B201, F201-3 | B205 | FLG-005, IDEA-003 |
| [F203-1](F203-1.md) | Local guided onboarding with recommendations, explanations and optional assistant name | B203 (needs B202) | B205 | IDEA-001 |
| [F203-2](F203-2.md) | ~~Optional external helper model during onboarding~~ — dropped by owner (onboarding stays offline) | — | — | IDEA-001 |
| [F404-1](F404-1.md) | Sandboxed interactive browser with a dedicated profile | B404 | B904 (decoupled from B406 per OPS021) | FLG-054 (owner decision b) |
| [F404-2](F404-2.md) | Authenticated app connector, built only if it passes a reliability gate | B501, B502 | B901 (if built) | FLG-054 (owner decision c) |

[F201-3](F201-3.md) implements the owner source-adaptation clarification: native components and our own inference worker replace the required stock Ollama application. F201-1 is retargeted to bundled native backend integrity.
