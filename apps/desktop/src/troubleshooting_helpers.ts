// Pure status-strip and troubleshooting helpers (B902, IDEA-005, IDEA-006).
// Kept free of React and external URLs so Node unit tests verify every branch offline.

export type TroubleshootingTargetView =
  | 'chat'
  | 'activity'
  | 'engine'
  | 'setup'
  | 'memory'
  | 'projects'
  | 'data'
  | 'tools'
  | 'responsibilities'
  | 'workers'
  | 'help';

export type AttentionPill = {
  key: string;
  label: string;
  targetView: TroubleshootingTargetView;
};

export type GlobalStatusSummary = {
  privacyLabel: string;
  strictLocal: boolean;
  engineLabel: string;
  engineReady: boolean;
  backgroundService: boolean;
  attentionItems: AttentionPill[];
};

export function buildGlobalStatusSummary(input: {
  sourceAccess?: string | null;
  modelReady?: boolean;
  serviceConnected?: boolean;
  backgroundService?: string | null;
  waitingProposals?: number;
  pendingToolApprovals?: number;
  uncertainToolCalls?: number;
  reconcileFolders?: number;
  activeExternalGrants?: number;
  workerAttention?: number;
}): GlobalStatusSummary {
  const strictLocal = input.sourceAccess === 'strict_local';
  const privacyLabel = strictLocal ? 'Strict local' : 'Local-first · External on request';
  const serviceConnected = Boolean(input.serviceConnected);
  const engineReady = serviceConnected && Boolean(input.modelReady);
  const engineLabel = !serviceConnected
    ? 'Service offline'
    : engineReady
      ? 'Local model ready'
      : 'No active model';
  const backgroundService = input.backgroundService === 'enabled';
  const attentionItems: AttentionPill[] = [];

  if ((input.waitingProposals ?? 0) > 0) {
    attentionItems.push({
      key: 'memory',
      label: `${input.waitingProposals} memory ${input.waitingProposals === 1 ? 'proposal' : 'proposals'}`,
      targetView: 'memory',
    });
  }
  const toolAttention = (input.pendingToolApprovals ?? 0) + (input.uncertainToolCalls ?? 0);
  if (toolAttention > 0) {
    attentionItems.push({
      key: 'tools',
      label: `${toolAttention} tool ${toolAttention === 1 ? 'check' : 'checks'} waiting`,
      targetView: 'tools',
    });
  }
  if ((input.reconcileFolders ?? 0) > 0) {
    attentionItems.push({
      key: 'projects',
      label: `${input.reconcileFolders} folder ${input.reconcileFolders === 1 ? 'decision' : 'decisions'}`,
      targetView: 'projects',
    });
  }
  if (!strictLocal && (input.activeExternalGrants ?? 0) > 0) {
    attentionItems.push({
      key: 'external',
      label: `${input.activeExternalGrants} external ${input.activeExternalGrants === 1 ? 'grant' : 'grants'} active`,
      targetView: 'engine',
    });
  }
  if ((input.workerAttention ?? 0) > 0) {
    attentionItems.push({
      key: 'workers',
      label: `${input.workerAttention} remote ${input.workerAttention === 1 ? 'handoff' : 'handoffs'} need review`,
      targetView: 'workers',
    });
  }
  return {
    privacyLabel,
    strictLocal,
    engineLabel,
    engineReady,
    backgroundService,
    attentionItems,
  };
}

export type DiagnosticCheck = {
  id: 'local_engine' | 'privacy_mode' | 'linux_sandbox' | 'external_providers' | 'cloud_workers';
  area: string;
  status: 'ok' | 'attention' | 'blocked';
  summary: string;
  detail: string;
  actionLabel: string;
  targetView: TroubleshootingTargetView;
};

export function buildTroubleshootingChecks(input: {
  serviceConnected: boolean;
  runtimeState?: string | null;
  runtimeDetail?: string | null;
  activeModel?: string | null;
  onboardingCompleted?: boolean;
  sourceAccess?: string | null;
  shellAvailable?: boolean;
  shellReason?: string | null;
  harnessAvailable?: boolean;
  harnessReason?: string | null;
  browserAvailable?: boolean;
  browserReason?: string | null;
  providerCount?: number;
  failedProviders?: number;
  nearCapProviders?: number;
  activeExternalGrants?: number;
  workerCount?: number;
  impostorOrIncompatibleWorkers?: number;
  uncertainDispatches?: number;
  heldConflicts?: number;
}): DiagnosticCheck[] {
  const strictLocal = input.sourceAccess === 'strict_local';
  const checks: DiagnosticCheck[] = [];

  // 1. Local engine & model readiness
  if (!input.serviceConnected) {
    checks.push({
      id: 'local_engine',
      area: 'Local engine & model',
      status: 'attention',
      summary: 'Local supervisor is not responding right now.',
      detail: 'Use Activity -> Restart service or reopen the desktop app so the private local supervisor reconnects.',
      actionLabel: 'Open Activity',
      targetView: 'activity',
    });
  } else if (input.runtimeState === 'ready' && input.activeModel) {
    checks.push({
      id: 'local_engine',
      area: 'Local engine & model',
      status: 'ok',
      summary: `${input.activeModel} passed the native local answer check.`,
      detail: 'Replies, memory proposals, and local tools run privately on this device.',
      actionLabel: 'Inspect Models',
      targetView: 'engine',
    });
  } else {
    checks.push({
      id: 'local_engine',
      area: 'Local engine & model',
      status: 'attention',
      summary: input.activeModel
        ? `Local engine is ${input.runtimeState ?? 'stopped'} (${input.activeModel}).`
        : 'No verified local model is active yet.',
      detail: input.runtimeDetail || 'Run Guided setup to verify a recommended model or import a .gguf file offline.',
      actionLabel: input.onboardingCompleted ? 'Open Models' : 'Open Guided setup',
      targetView: input.onboardingCompleted ? 'engine' : 'setup',
    });
  }

  // 2. Privacy & network boundary
  checks.push({
    id: 'privacy_mode',
    area: 'Privacy & network mode',
    status: strictLocal ? 'blocked' : 'ok',
    summary: strictLocal
      ? 'Strict local mode is ON — model downloads, web tools, external AI, and cloud workers are blocked.'
      : 'Local-first mode is active — external AI, allowed web sites, and cloud workers stay off unless explicitly granted.',
    detail: strictLocal
      ? 'Your chats, memory, and local files work completely offline. Switch back to On-request mode in Models whenever you want to download a model or authorize an external call.'
      : 'Use /mode local in Chat or the Emergency local-only button in Models at any time to revoke active external grants immediately.',
    actionLabel: 'Manage in Models',
    targetView: 'engine',
  });

  // 3. Linux sandbox, ACP harness & isolated browser
  const sandboxProblems: string[] = [];
  if (input.shellAvailable === false) sandboxProblems.push(input.shellReason || 'bubblewrap (bwrap) unavailable for confined shell tools');
  if (input.harnessAvailable === false) sandboxProblems.push(input.harnessReason || 'confined ACP harness unavailable');
  if (!strictLocal && input.browserAvailable === false) sandboxProblems.push(input.browserReason || 'sandboxed Firefox profile unavailable');
  checks.push({
    id: 'linux_sandbox',
    area: 'Linux bubblewrap sandbox & browser',
    status: sandboxProblems.length ? 'attention' : 'ok',
    summary: sandboxProblems.length
      ? `${sandboxProblems.length} local sandbox ${sandboxProblems.length === 1 ? 'capability needs' : 'capabilities need'} setup.`
      : 'Confined bubblewrap commands, ACP delegation, and isolated browser profile are ready.',
    detail: sandboxProblems.length
      ? sandboxProblems.join(' · ')
      : 'Shell inspection runs with unshared network and read-only host mounts; Firefox uses a dedicated profile separate from your personal browser.',
    actionLabel: 'Open Tools',
    targetView: 'tools',
  });

  // 4. External AI providers & quota health (IDEA-005)
  const provCount = input.providerCount ?? 0;
  const failedProvs = input.failedProviders ?? 0;
  const nearCap = input.nearCapProviders ?? 0;
  const extGrants = input.activeExternalGrants ?? 0;
  if (strictLocal && provCount > 0) {
    checks.push({
      id: 'external_providers',
      area: 'External AI connections & quotas',
      status: 'blocked',
      summary: `${provCount} external ${provCount === 1 ? 'connection is' : 'connections are'} saved but paused by Strict local mode.`,
      detail: 'No external requests can leave this computer until Strict local mode is turned off and a fresh grant is approved.',
      actionLabel: 'Open Models',
      targetView: 'engine',
    });
  } else if (failedProvs > 0 || nearCap > 0) {
    checks.push({
      id: 'external_providers',
      area: 'External AI connections & quotas',
      status: 'attention',
      summary: `${failedProvs ? `${failedProvs} connection check failed` : ''}${failedProvs && nearCap ? ' · ' : ''}${nearCap ? `${nearCap} provider at daily quota/spend cap` : ''}.`,
      detail: 'Inspect saved API keys in OS Secret Service, per-model daily call caps (such as Gemini Flash 20 RPD vs Flash-Lite 500 RPD), or USD spend limits in Models.',
      actionLabel: 'Review connections',
      targetView: 'engine',
    });
  } else {
    checks.push({
      id: 'external_providers',
      area: 'External AI connections & quotas',
      status: 'ok',
      summary: provCount
        ? `${provCount} external ${provCount === 1 ? 'provider' : 'providers'} configured · ${extGrants} active ${extGrants === 1 ? 'grant' : 'grants'}.`
        : 'No external AI providers configured (optional).',
      detail: 'Supports Google Gemini (AI Studio), Anthropic Claude, and OpenAI-compatible endpoints with per-turn outbound context previews and local spend/RPD guardrails.',
      actionLabel: 'Configure in Models',
      targetView: 'engine',
    });
  }

  // 5. Cloud & VPS remote workers (IDEA-006)
  const wkCount = input.workerCount ?? 0;
  const impostors = input.impostorOrIncompatibleWorkers ?? 0;
  const uncertain = input.uncertainDispatches ?? 0;
  const conflicts = input.heldConflicts ?? 0;
  if (impostors > 0 || uncertain > 0 || conflicts > 0) {
    const parts: string[] = [];
    if (impostors > 0) parts.push(`${impostors} worker host/identity mismatch`);
    if (uncertain > 0) parts.push(`${uncertain} uncertain dispatch to reconcile`);
    if (conflicts > 0) parts.push(`${conflicts} remote file conflict held for review`);
    checks.push({
      id: 'cloud_workers',
      area: 'Cloud & VPS remote workers',
      status: 'attention',
      summary: parts.join(' · ') + '.',
      detail: 'Remote work fails closed on host-key/TLS/chassis changes, never auto-retries uncertain dispatches without Reconcile, and keeps local Reclaim available when a VM is offline.',
      actionLabel: 'Open Workers',
      targetView: 'workers',
    });
  } else {
    checks.push({
      id: 'cloud_workers',
      area: 'Cloud & VPS remote workers',
      status: strictLocal && wkCount > 0 ? 'blocked' : 'ok',
      summary: wkCount
        ? `${wkCount} remote ${wkCount === 1 ? 'worker' : 'workers'} saved${strictLocal ? ' (paused by Strict local mode)' : ''}.`
        : 'No remote cloud/VPS workers enrolled (optional).',
      detail: 'Guided Linux VPS, Google Cloud Compute Engine, and Microsoft Azure VM setup uses SSH host-key pinning and mutual TLS.',
      actionLabel: 'Open Workers',
      targetView: 'workers',
    });
  }

  return checks;
}
