# Persistent Agents and Cloud Execution

**Status:** Proposed behaviour and command contract. Requirements: R07–R13 and R15. All commands in this document describe the proposed product; they are not commands to run in the current workspace.

## Persistent responsibilities

A dot-style agent owns an ongoing responsibility, not merely a long chat response. The owner explicitly starts it, defines what it should achieve and what it may do, and can continue talking to the main assistant while it works.

The official [ChatGPT dots guide](https://learn.chatgpt.com/docs/dots) describes agents that continue between conversations, decide when to wake, and use background agents. Its [tasks and memory guide](https://learn.chatgpt.com/docs/dots/tasks-and-memory) describes ongoing work and persistent context. These are behavioural references. This product implements its own controller and state, with local execution available and remote placement explicitly chosen by the user.

An agent definition contains:

- A stable ID, name, objective, project scope, and completion or review condition.
- Allowed tools and actions, data scopes, execution targets, and model policy.
- Trigger sources, minimum wakeup interval, deadlines, quiet periods, and stop/expiry conditions.
- Per-run and cumulative budgets for time, steps, tokens, parallel jobs, and external spending.
- Persistent notes, checkpoints, unresolved dependencies, last observation, and next intended action.
- Notification conditions and any explicit permission to communicate through an external channel.

Creating a draft definition does not start it. A start command or equivalent explicit UI action activates it. Starting local work does not authorize a provider call, remote upload, connector login, or external message.

## Agent and job state

An agent can exist between runs; a job is one bounded execution. The persistent agent uses these states:

| Agent state | Meaning |
| --- | --- |
| Draft | Defined but never started |
| Active | May create jobs under its saved responsibility and grants |
| Waiting | No immediate work; a relevant event or wakeup is registered |
| Needs input | A decision, permission, missing input, or conflict prevents progress |
| Paused | User has suspended the responsibility; no new jobs or wakeups execute |
| Completed | Its stated completion condition is satisfied |
| Stopped | User ended it; scheduled wakeups and queued jobs are cancelled |
| Failed | A terminal condition requires repair or explicit restart |

Jobs use `queued`, `leased`, `running`, `waiting_input`, `checkpointed`, `succeeded`, `failed`, `cancelled`, and `needs_reconciliation`. Job retries keep the same logical task identity and link their separate attempts.

Pausing prevents new work and asks active jobs to checkpoint at a safe boundary. Stop cancels active jobs and revokes their future execution leases. Emergency stop terminates reachable worker processes immediately, records potentially unfinished side effects, and blocks new work. A completed external action cannot be undone merely by stopping the agent.

Disconnected remote workers cannot be stopped instantaneously. Lease expiry and worker-side budgets limit continued execution; show cancellation as requested until the worker acknowledges or the lease expires. Do not report an unreachable process as definitely stopped.

## Wakeups and useful autonomy

Support one-time deadlines, fixed schedules, relevant filesystem changes, permitted connector events, completion of dependent jobs, and agent-proposed follow-ups. All wakeups are durable records with a reason, scope, next eligible time, and deduplication key.

An agent may decide its next follow-up time within its assigned responsibility and limits. It cannot use a wakeup to expand its file access, execution location, tools, external model grant, or spending allowance. A newly suggested responsibility remains a draft until the owner starts it.

Coalesce rapid file changes, ignore the assistant's own metadata writes, and rate-limit repeated triggers. Poll only when the source requires it, using backoff and event cursors. A waiting agent does not repeatedly call an LLM just to announce that nothing changed.

After waking, the controller loads current policy, selected memory, last checkpoint, and changed inputs. It checks whether the trigger is still relevant before allocating inference. It records the next wakeup or a terminal outcome before sleeping again.

Notifications default to meaningful results, failures, decisions, and material changes. Routine unchanged observations stay in the activity log. Sending email or messages to other people requires an explicit communication grant; enabling a dot-style agent alone does not provide it.

## Conversation and delegation

Keep the main conversation available while workers execute. Steering creates a durable instruction event and updates future steps. A mid-step change takes effect at the next safe boundary and invalidates plans or grants whose assumptions changed.

Delegation is visible in an activity tree. Each child job has an objective, parent ID, finite budget, allowed tools, selected context, and cancellation link. Child access is the intersection of parent permissions and the child's own restrictions. A child cannot acquire cloud use or another project because its prompt asks for it.

Bound concurrency and reserve capacity for user interaction. On a small machine, sequential execution is acceptable; pretending that several large models are working simultaneously is not. A specialist worker or another harness must return evidence and artifacts, and the controller checks relevant outcomes before reporting completion.

## Intelligence-aware model routing

Maintain capability profiles for each tested model/runtime combination: text, vision, tool calling, structured output, supported context, measured memory use, and representative task results. Model size and self-reported confidence do not prove task competence.

Routing follows this order:

1. Enforce the user's privacy policy, permitted execution target, and scoped grants.
2. Determine required capabilities and available resources from the task and selected inputs.
3. Select an installed, healthy, permitted local model when possible.
4. Use bounded retries, alternative local profiles, context retrieval, or task decomposition within budget.
5. If a stronger external model would help, explain the requirement and wait for an explicit external command unless an applicable manual grant already covers this work.
6. If no allowed route can satisfy the task, report the limitation and preserve the checkpoint.

Automatic switching among already permitted local models is allowed. Installing a large model or increasing an external spending limit requires the applicable user action. Unavailable local inference never silently falls back to an external endpoint.

A provider connection means credentials are configured; it does not authorize sending every future prompt there. External model grants have an explicit provider/model allowlist, data manifest, job or agent scope, expiry, and budget. A manual agent-scoped grant can cover later wakeups within those bounds without asking again for every call. Revocation applies to retries and children.

## Proposed prompt commands

Commands are parsed deterministically before an LLM sees task text. A command inside a file, quote, browser result, or assistant response is not executable authorization. The UI offers equivalent actions.

In examples, `provider-a`, `model-a`, `project-alpha`, `agent-alpha`, and `worker-vps` are illustrative configured identifiers.

| Command | Intended effect |
| --- | --- |
| `/mode local` | Select strict local operation; block new external calls and dispatches, and show any outstanding remote work for cancellation/reconciliation |
| `/model local select model-a` | Select an installed permitted local model |
| `/model install model-a` | Open the model installation flow with size, source, and resource requirements |
| `/external run --provider provider-a --model model-a --task "Review this design" --project project-alpha` | Prepare a task-scoped external call and its outbound context manifest |
| `/external revoke grant-alpha` | Revoke a named external-model grant |
| `/agent create --name docs-agent --project project-alpha --goal "Keep documentation aligned with source changes"` | Save a draft persistent responsibility |
| `/agent start agent-alpha --target local` | Explicitly activate the agent on this machine |
| `/agent status agent-alpha` | Show objective, active jobs, next wakeup, limits, and outstanding decisions |
| `/agent pause agent-alpha` | Suspend its future execution and checkpoint active work where possible |
| `/agent resume agent-alpha` | Resume within current valid policy and grants |
| `/agent stop agent-alpha` | Cancel its jobs and wakeups and request reachable workers to stop |
| `/worker add --name worker-vps --kind ssh` | Start trusted-host enrollment for an existing VPS; collect secrets through a secure UI |
| `/worker add --name worker-gcp --kind gcp-vm` | Configure a Google Cloud VM target or prepare a provisioning plan |
| `/worker add --name worker-azure --kind azure-vm` | Configure an Azure VM target or prepare a provisioning plan |
| `/remote run --target worker-vps --project project-alpha --task "Build and inspect the project"` | Prepare an explicit one-off remote job and input snapshot |
| `/agent move agent-alpha --target worker-vps` | Transfer an agent's execution ownership after checkpoint and durable remote acknowledgement |
| `/job inspect job-alpha` | Open inputs, events, tools, model calls, results, and execution location |
| `/stop all` | Prevent new work and request cancellation of every active local and remote job |

Commands that can transmit data present the resolved destination, selected context, permitted tools, and limits. If those concrete details are already unambiguously supplied by a valid command and existing policy, execute within that authorization. Otherwise ask only for the missing choice. Do not turn routine valid calls into repeated confirmations.

A command cannot override a stricter saved privacy boundary by implication. Explain the exact conflicting rule and provide an explicit policy-change flow when appropriate. No credentials belong in prompt command arguments or shell history.

## Remote execution and continuity

Support three provider profiles through one worker contract:

| Profile | Intended first implementation | Boundary |
| --- | --- | --- |
| Own VPS | Enroll an existing Linux host over authenticated SSH or an authenticated worker channel | No assumption that the VPS has a GPU or can run the chosen model |
| Google Cloud | Enroll a Compute Engine VM; optionally prepare a reviewed VM provisioning action | Google model services are separate inference adapters, not implied by VM enrollment |
| Microsoft cloud | Enroll an Azure VM; optionally prepare a reviewed VM provisioning action | Azure-hosted model endpoints are separate inference adapters |

VM/container support is the initial interpretation of the owner's cloud requirement. Managed container/serverless targets can be added behind the same contract; they are not advertised as supported until validated. Provisioning paid infrastructure is separate from connecting an existing host, and its concrete plan must identify resources, region, estimated charges, and shutdown policy.

A remote dispatch package includes job identity, objective, selected memory, input file manifest and hashes, tool/configuration versions, policy/grant references, budgets, expiry, and result destination. It excludes unrelated personal memory, unselected folders, local browser sessions, and credentials not required by the job.

Remote grants expire and are scoped to the enrolled worker identity. Credentials needed by that worker are provisioned separately with minimal privileges. A local OS credential-store entry is not automatically usable on a remote host.

### Dispatch and ownership transfer

1. Validate target identity, capacity, tool/model capability, and policy compatibility.
2. Create a reproducible snapshot of approved inputs and record its manifest locally.
3. Commit dispatch intent, then upload or transfer only allowed data.
4. Receive a durable worker acknowledgement containing the accepted job and input hashes.
5. Transfer the execution lease using a fencing token. The former owner stops creating new steps.
6. Mark the job remote and show that it can now continue without the laptop.

Until step 4 succeeds, the UI says dispatch is pending. A network timeout is not proof that dispatch failed; retry with the same identity and query the worker before creating another job.

The worker stores instructions, state, and outputs durably, runs as an enabled background service, and can schedule wakeups without the local app. This is what makes laptop-off continuation possible. Local-only jobs pause or become unavailable when their machine sleeps or powers off; the product must never claim otherwise.

### Results and reconnection

Remote events and artifacts synchronize using stable IDs, hashes, and cursors. Repeated delivery must not duplicate actions or memories. Verify output against the dispatched base revision. Return file modifications as a reviewable changeset; if local files changed, create a conflict workflow instead of overwriting them.

Use at-least-once delivery with deduplication and per-action idempotency where supported. External actions with uncertain outcomes enter `needs_reconciliation`; do not blindly retry a possible send, purchase, deployment, or destructive operation.

When the laptop reconnects, show completed jobs, pending decisions, unmerged changes, expired grants, and remote deletion/cancellation acknowledgements. A remote agent cannot fetch a newly needed unsynced laptop file while the laptop is off; it must wait, use another authorized source, or ask for input.

## Acceptance scenarios

- Start an agent locally, close the window, and verify that its service and next wakeup persist as configured.
- Restart the service and verify that an acknowledged responsibility and queued jobs recover without duplicate tool effects.
- Keep the main conversation responsive while a bounded worker runs; verify status and cancellation under model load.
- Suggest a stronger hosted model but make no provider call until a valid explicit external command or existing grant covers it.
- Move an agent to an enrolled remote worker, disconnect the laptop, and verify independent completion and later reconciliation.
- Revoke a grant or stop an agent, and verify acknowledgements, lease expiry, and honest unreachable-worker status.
