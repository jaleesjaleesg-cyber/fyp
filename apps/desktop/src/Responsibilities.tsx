import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {shortDate, shortHash} from './management';
import {RESPONSIBILITY_STATE_LABEL as STATE_LABEL, groupRunsByParent} from './agent_helpers';
import {
  describeDispatchCancelState,
  eligibleRemoteMoveWorkers,
  formatWorkerTargetOption,
  needsDispatchReconciliation,
  summarizeWorkerCleanup,
  workerLiveVerificationLabel,
} from './workers_helpers';
import type {
  AgentCommandResult,
  AgentNotificationRecord,
  AgentRunRecord,
  AgentSteeringRecord,
  AgentWakeupRecord,
  BackgroundServiceStatus,
  ExternalGrantRecord,
  ExternalGrantsOverview,
  FolderRecord,
  ProvidersOverview,
  RemoteDispatchRecord,
  ResponsibilitiesOverview,
  ResponsibilityDetail,
  ResponsibilityRecord,
  StopAllResult,
  ToolCatalog,
  ToolDescription,
  WorkersOverview,
  WorkspaceCoverage,
  WorkspacePage,
} from './generated/contracts';

function newKey(prefix: string) {
  return `${prefix}_${crypto.randomUUID().replaceAll('-', '')}`;
}

export function Responsibilities({onOpenTrace}: {onOpenTrace?: (sessionId: string) => void}) {
  const [overview, setOverview] = useState<ResponsibilitiesOverview | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ResponsibilityDetail | null>(null);
  const [tools, setTools] = useState<ToolDescription[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspacePage['workspaces']>([]);
  const [folders, setFolders] = useState<FolderRecord[]>([]);
  const [providers, setProviders] = useState<ProvidersOverview | null>(null);
  const [extGrants, setExtGrants] = useState<ExternalGrantRecord[]>([]);
  const [workersOverview, setWorkersOverview] = useState<WorkersOverview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create draft responsibility form state
  const [name, setName] = useState('');
  const [objective, setObjective] = useState('');
  const [completionCondition, setCompletionCondition] = useState('');
  const [projectId, setProjectId] = useState('');
  const [folderId, setFolderId] = useState('');
  const [allowedTools, setAllowedTools] = useState<string[]>([]);
  const [maxSteps, setMaxSteps] = useState(6);
  const [maxRuns, setMaxRuns] = useState(12);
  const [maxParallelChildren, setMaxParallelChildren] = useState(2);
  const [runOnStart, setRunOnStart] = useState(true);
  const [intervalSeconds, setIntervalSeconds] = useState('');
  const [minWakeupSeconds, setMinWakeupSeconds] = useState(30);
  const [watchFilesystem, setWatchFilesystem] = useState(false);
  const [executionTarget, setExecutionTarget] = useState<'local' | 'external_granted'>('local');
  const [externalProviderId, setExternalProviderId] = useState('');
  const [externalModel, setExternalModel] = useState('');

  // Steer form state
  const [steerInstruction, setSteerInstruction] = useState('');
  const [steerInvalidateGrants, setSteerInvalidateGrants] = useState(false);

  // Remote worker manual handoff state (B803)
  const [moveTargetWorkerId, setMoveTargetWorkerId] = useState('');
  const [moveAllowTools, setMoveAllowTools] = useState(true);
  const [moveAllowInference, setMoveAllowInference] = useState(false);

  // Wakeup form state
  const [wakeupReason, setWakeupReason] = useState('');
  const [wakeupDelay, setWakeupDelay] = useState(0);

  // Child delegation form state
  const [childParentRunId, setChildParentRunId] = useState('');
  const [childObjective, setChildObjective] = useState('');
  const [childTools, setChildTools] = useState<string[]>([]);
  const [childMaxSteps, setChildMaxSteps] = useState(3);
  const [childUseExternal, setChildUseExternal] = useState(false);

  const loadOverview = useCallback(async () => {
    try {
      const [ov, cat, ws, prov, eg, wk] = await Promise.all([
        request<ResponsibilitiesOverview>('agents'),
        request<ToolCatalog>('tools').catch(() => null),
        request<WorkspacePage>('workspaces').catch(() => null),
        request<ProvidersOverview>('providers').catch(() => null),
        request<ExternalGrantsOverview>('external_grants').catch(() => null),
        request<WorkersOverview>('workers').catch(() => null),
      ]);
      setOverview(ov);
      if (cat) setTools(cat.tools.filter(t => t.model_visible !== false));
      if (ws) setWorkspaces(ws.workspaces);
      if (prov) setProviders(prov);
      if (eg) setExtGrants(eg.grants);
      if (wk) setWorkersOverview(wk);
      setSelectedId(prev => {
        if (prev && ov.responsibilities.some(r => r.responsibility_id === prev)) return prev;
        return ov.responsibilities[0]?.responsibility_id ?? null;
      });
    } catch (failure) {
      setError(String(failure));
    }
  }, []);

  const loadDetail = useCallback(async (respId: string) => {
    try {
      const det = await request<ResponsibilityDetail>('agent_detail', {responsibility_id: respId});
      setDetail(det);
      const topRuns = det.runs.filter(r => !r.parent_run_id);
      setChildParentRunId(prev => (prev && topRuns.some(r => r.run_id === prev) ? prev : topRuns[0]?.run_id ?? ''));
      setChildTools(det.responsibility.allowed_tools);
    } catch (failure) {
      setError(String(failure));
    }
  }, []);

  useEffect(() => {
    void loadOverview();
    if (!native) return;
    const timer = setInterval(() => {
      void loadOverview();
    }, 2500);
    return () => clearInterval(timer);
  }, [loadOverview]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    void loadDetail(selectedId);
    if (!native) return;
    const timer = setInterval(() => {
      void loadDetail(selectedId);
    }, 2000);
    return () => clearInterval(timer);
  }, [selectedId, loadDetail]);

  useEffect(() => {
    if (!projectId) {
      setFolders([]);
      setFolderId('');
      return;
    }
    request<WorkspaceCoverage>('workspace_coverage', {project_id: projectId, offset: 0})
      .then(cov => setFolders((cov.folders ?? []).filter(f => !f.retired_at)))
      .catch(() => setFolders([]));
  }, [projectId]);

  async function refreshAll(targetId?: string | null) {
    await loadOverview();
    const idToLoad = targetId !== undefined ? targetId : selectedId;
    if (idToLoad) await loadDetail(idToLoad);
  }

  async function controlService(action: 'enable' | 'disable' | 'quit_service') {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const status = await request<BackgroundServiceStatus>('service_control', {
        idempotency_key: newKey('svc'),
        action,
      });
      if (action === 'quit_service') {
        setOverview(prev => (prev ? {...prev, service: status} : prev));
        setNotice('Background service stopped cleanly after saving committed checkpoints.');
      } else {
        setNotice(status.window_close_behavior);
        await refreshAll();
      }
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function stopAllNow() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<StopAllResult>('agent_stop_all', {
        idempotency_key: newKey('stopall'),
        reason: 'Stopped via Responsibilities Stop all button',
      });
      setNotice(res.summary);
      await refreshAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function createDraft(event: React.FormEvent) {
    event.preventDefault();
    if (!name.trim() || !objective.trim() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const parsedInterval = intervalSeconds.trim() ? Number(intervalSeconds) : null;
      const effMinWake = Math.max(1, Number(minWakeupSeconds) || 30);
      const created = await request<ResponsibilityRecord>('agent_create', {
        idempotency_key: newKey('create'),
        name: name.trim(),
        objective: objective.trim(),
        completion_condition: completionCondition.trim(),
        project_id: projectId || null,
        folder_id: folderId || null,
        allowed_tools: allowedTools,
        limits: {
          version: 1,
          max_steps_per_run: Math.max(1, Math.min(32, Number(maxSteps) || 6)),
          max_seconds_per_run: 120,
          max_tokens_per_run: 8192,
          max_runs: Math.max(1, Math.min(500, Number(maxRuns) || 12)),
          max_parallel_children: Math.max(0, Math.min(8, Number(maxParallelChildren) || 2)),
          max_external_calls: 0,
          max_external_spend_usd: 0,
        },
        trigger_config: {
          version: 1,
          run_on_start: runOnStart,
          interval_seconds: parsedInterval && parsedInterval >= effMinWake ? parsedInterval : null,
          watch_filesystem: watchFilesystem,
          min_wakeup_seconds: effMinWake,
        },
        execution_target: executionTarget,
        external_provider_id: executionTarget === 'external_granted' && externalProviderId ? externalProviderId : null,
        external_model: executionTarget === 'external_granted' && externalModel ? externalModel : null,
      });
      setName('');
      setObjective('');
      setCompletionCondition('');
      setSelectedId(created.responsibility_id);
      setNotice(`Saved '${created.name}' in draft state. It stays inactive until you click Start.`);
      await refreshAll(created.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function lifecycle(
    op: 'agent_start' | 'agent_pause' | 'agent_resume' | 'agent_stop',
    respId: string,
    extra?: Record<string, unknown>,
  ) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const rec = await request<ResponsibilityRecord>(op, {
        responsibility_id: respId,
        idempotency_key: newKey(op),
        ...(extra ?? {}),
      });
      setNotice(`${rec.name}: ${STATE_LABEL[rec.state] ?? rec.state}`);
      await refreshAll(respId);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function reclaimLocally(respId: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<AgentCommandResult>('agent_command', {
        idempotency_key: newKey('reclaim'),
        command: `/agent reclaim ${respId}`,
      });
      setNotice(res.summary);
      await refreshAll(respId);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function moveResponsibilityRemote(event: React.FormEvent, targetWorkerId: string) {
    event.preventDefault();
    if (!detail || !targetWorkerId || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const disp = await request<RemoteDispatchRecord>('worker_agent_move', {
        idempotency_key: newKey('wmove'),
        responsibility_id: detail.responsibility.responsibility_id,
        worker_id: targetWorkerId,
        allow_remote_tools: moveAllowTools,
        allow_remote_inference: moveAllowInference,
        lease_seconds: 1800,
      });
      setNotice(
        needsDispatchReconciliation(disp)
          ? `Remote handoff acknowledgement uncertain for '${detail.responsibility.name}' (fence #${disp.fencing_token}) — reconcile handoff or reclaim locally before resuming.`
          : `Checkpointed '${detail.responsibility.name}' and transferred single-writer ownership to remote worker (fence #${disp.fencing_token}).`,
      );
      await refreshAll(detail.responsibility.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function reconcileHandoffFromAgent(dispatchId: string, respId: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await request<RemoteDispatchRecord>('worker_dispatch_reconcile', {
        dispatch_id: dispatchId,
        idempotency_key: newKey('wreconcile'),
      });
      setNotice(
        `Reconciled remote handoff ${shortHash(updated.dispatch_id)}: submission=${updated.submission_state}, status=${updated.remote_status}.`,
      );
      await refreshAll(respId);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function submitSteering(event: React.FormEvent) {
    event.preventDefault();
    if (!detail || !steerInstruction.trim() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await request<ResponsibilityRecord>('agent_steer', {
        responsibility_id: detail.responsibility.responsibility_id,
        idempotency_key: newKey('steer'),
        instruction: steerInstruction.trim(),
        invalidate_grants: steerInvalidateGrants,
      });
      setSteerInstruction('');
      setSteerInvalidateGrants(false);
      setNotice(`Steering recorded for '${updated.name}' (applies at the next safe step boundary).`);
      await refreshAll(updated.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function submitWakeup(event: React.FormEvent) {
    event.preventDefault();
    if (!detail || !wakeupReason.trim() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const wake = await request<AgentWakeupRecord>('agent_schedule_wakeup', {
        responsibility_id: detail.responsibility.responsibility_id,
        idempotency_key: newKey('wake'),
        kind: wakeupDelay > 0 ? 'one_time' : 'manual',
        delay_seconds: Math.max(0, Number(wakeupDelay) || 0),
        reason: wakeupReason.trim(),
      });
      setWakeupReason('');
      setNotice(`Scheduled ${wake.kind} wakeup (${wake.state}).`);
      await refreshAll(detail.responsibility.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function submitChildRun(event: React.FormEvent) {
    event.preventDefault();
    if (!detail || !childParentRunId || !childObjective.trim() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const child = await request<AgentRunRecord>('agent_spawn_child', {
        responsibility_id: detail.responsibility.responsibility_id,
        idempotency_key: newKey('child'),
        parent_run_id: childParentRunId,
        objective: childObjective.trim(),
        allowed_tools: childTools,
        max_steps: Math.max(1, Math.min(detail.responsibility.limits.max_steps_per_run ?? 6, Number(childMaxSteps) || 2)),
        use_external: childUseExternal,
      });
      setChildObjective('');
      setNotice(`Delegated bounded child run ${child.run_id.slice(0, 8)} (${child.allowed_tools.length} tool(s), max ${child.max_steps} steps).`);
      await refreshAll(detail.responsibility.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function issueResponsibilityGrant(resp: ResponsibilityRecord) {
    const enabledProvs = (providers?.providers ?? []).filter(p => p.enabled);
    const chosenProv = enabledProvs.find(p => p.provider_id === resp.external_provider_id) ?? enabledProvs[0];
    if (!chosenProv) {
      setError('Configure an external provider in Models first.');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const chosenModel = resp.external_model || chosenProv.default_model;
      const grant = await request<ExternalGrantRecord>('external_grant_create', {
        idempotency_key: newKey('extgrant'),
        provider_id: chosenProv.provider_id,
        scope_type: 'responsibility',
        scope_id: resp.responsibility_id,
        session_id: resp.session_id,
        project_id: resp.project_id ?? undefined,
        folder_id: resp.folder_id ?? undefined,
        allowed_models: [chosenModel],
        max_calls: 6,
        minutes: 60,
        allow_tool_results: resp.allowed_tools.length > 0,
        allow_child_calls: false,
        task_summary: `Manual responsibility grant for ${resp.name}`,
      });
      await request<ResponsibilityRecord>('agent_update', {
        responsibility_id: resp.responsibility_id,
        idempotency_key: newKey('bindgrant'),
        execution_target: 'external_granted',
        external_provider_id: chosenProv.provider_id,
        external_model: chosenModel,
        external_grant_id: grant.grant_id,
      });
      setNotice(`Bound manual responsibility grant ${grant.grant_id.slice(0, 8)} (${chosenModel}, max ${grant.max_calls} calls).`);
      await refreshAll(resp.responsibility_id);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function markNotificationRead(notificationId: string) {
    try {
      await request<AgentNotificationRecord>('agent_notification_read', {
        notification_id: notificationId,
        idempotency_key: newKey('nread'),
      });
      await refreshAll();
    } catch (failure) {
      setError(String(failure));
    }
  }

  const svc = overview?.service;
  const responsibilities = overview?.responsibilities ?? [];
  const notifications = overview?.notifications ?? [];
  const resp = detail?.responsibility ?? null;
  const {topRuns, childrenByParent} = groupRunsByParent(detail?.runs ?? []);
  const enabledProvs = (providers?.providers ?? []).filter(p => p.enabled);
  const boundExtGrant = resp?.external_grant_id
    ? extGrants.find(g => g.grant_id === resp.external_grant_id) ?? null
    : null;
  const allWorkers = workersOverview?.workers ?? [];
  const strictLocalWorkers = workersOverview?.strict_local ?? false;
  const eligibleMoveWorkers = eligibleRemoteMoveWorkers(allWorkers, strictLocalWorkers).filter(
    w => !(resp?.execution_target === 'remote_worker' && resp.remote_worker_id === w.worker_id),
  );
  const effectiveMoveWorkerId = eligibleMoveWorkers.some(w => w.worker_id === moveTargetWorkerId)
    ? moveTargetWorkerId
    : eligibleMoveWorkers[0]?.worker_id ?? '';
  const selectedMoveWorker = eligibleMoveWorkers.find(w => w.worker_id === effectiveMoveWorkerId) ?? null;
  const activeRemoteWorker = resp?.remote_worker_id
    ? allWorkers.find(w => w.worker_id === resp.remote_worker_id) ?? null
    : null;
  const activeRemoteDispatch = resp?.remote_dispatch_id
    ? (workersOverview?.dispatches ?? []).find(d => d.dispatch_id === resp.remote_dispatch_id) ?? null
    : null;

  return (
    <div className="responsibilities-view" data-responsibilities-view>
      <section className="intro">
        <h1>Persistent responsibilities, bounded and under your control.</h1>
        <p>
          Save recurring or multi-step local objectives as drafts, start them explicitly under bounded tool and step
          limits, steer or pause them at safe boundaries, and stop everything at once whenever you need to.
        </p>
      </section>

      {!native ? (
        <div className="notice" role="status">
          This browser preview shows the interface. Open the desktop app to manage live local responsibilities.
        </div>
      ) : null}
      {error ? (
        <div className="error" role="alert" data-agent-error>
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="notice" role="status" data-agent-notice>
          {notice}
        </div>
      ) : null}

      <section className="work-area" aria-labelledby="bg-service-heading" data-agent-service-card>
        <div className="section-head">
          <h2 id="bg-service-heading">Background service &amp; emergency stop</h2>
          <div className="job-actions">
            <button
              type="button"
              className="secondary"
              data-service-toggle
              disabled={busy}
              onClick={() => void controlService(svc?.enabled ? 'disable' : 'enable')}
            >
              {svc?.enabled ? 'Disable background service' : 'Enable background service'}
            </button>
            {svc?.enabled || svc?.detached ? (
              <button
                type="button"
                className="secondary"
                data-service-quit
                disabled={busy}
                onClick={() => void controlService('quit_service')}
              >
                Quit background service
              </button>
            ) : null}
            <button
              type="button"
              className="primary danger-action"
              data-agent-stop-all
              disabled={busy}
              onClick={() => void stopAllNow()}
            >
              Stop all
            </button>
          </div>
        </div>
        {svc ? (
          <dl className="trace-facts" data-service-disclosures>
            <dt>Service mode</dt>
            <dd data-service-mode={svc.enabled ? 'enabled' : 'off'}>
              {svc.enabled ? 'Enabled (explicitly opted in)' : 'Off (stops when window closes)'} ·{' '}
              {svc.active_responsibilities} active · {svc.waiting_responsibilities} waiting · {svc.scheduled_wakeups}{' '}
              scheduled wakeups
            </dd>
            <dt>Closing window</dt>
            <dd>{svc.window_close_behavior}</dd>
            <dt>Stopping one</dt>
            <dd>{svc.responsibility_stop_behavior}</dd>
            <dt>Quitting service</dt>
            <dd>{svc.service_quit_behavior}</dd>
            <dt>Sleep / power off</dt>
            <dd>{svc.host_poweroff_notice}</dd>
          </dl>
        ) : (
          <p className="muted">Loading local service status…</p>
        )}
      </section>

      <section className="work-area" aria-labelledby="create-resp-heading">
        <div className="section-head">
          <h2 id="create-resp-heading">New responsibility (saved as draft)</h2>
        </div>
        <p className="muted">
          Saving creates an inactive <strong>draft</strong>. No runs, wakeups, or permissions take effect until you
          explicitly click <strong>Start</strong>.
        </p>
        <form className="agent-form" data-agent-create-form onSubmit={e => void createDraft(e)}>
          <div className="agent-form-grid">
            <label>
              Name
              <input
                data-agent-name-input
                value={name}
                maxLength={120}
                placeholder="e.g., Release notes watcher"
                onChange={e => setName(e.target.value)}
                required
              />
            </label>
            <label>
              Execution target
              <select
                data-agent-target-select
                value={executionTarget}
                onChange={e => {
                  const next = e.target.value as 'local' | 'external_granted';
                  setExecutionTarget(next);
                  if (next === 'external_granted' && !externalProviderId && enabledProvs[0]) {
                    setExternalProviderId(enabledProvs[0].provider_id);
                    setExternalModel(enabledProvs[0].default_model);
                  }
                }}
              >
                <option value="local">Local model only (default)</option>
                <option value="external_granted">External provider (requires manual responsibility grant)</option>
              </select>
            </label>
          </div>

          <label>
            Objective
            <textarea
              data-agent-objective-input
              rows={2}
              maxLength={4000}
              placeholder="Describe the bounded local objective…"
              value={objective}
              onChange={e => setObjective(e.target.value)}
              required
            />
          </label>

          <div className="agent-form-grid">
            <label>
              Completion condition (optional)
              <input
                data-agent-completion-input
                value={completionCondition}
                maxLength={1000}
                placeholder="When should this responsibility mark itself complete?"
                onChange={e => setCompletionCondition(e.target.value)}
              />
            </label>
            <label>
              Scoped workspace (optional)
              <select value={projectId} onChange={e => setProjectId(e.target.value)} data-agent-project-select>
                <option value="">No workspace access</option>
                {workspaces.map(w => (
                  <option key={w.project_id} value={w.project_id}>
                    {w.name} ({w.root_path})
                  </option>
                ))}
              </select>
            </label>
            {projectId && folders.length ? (
              <label>
                Scoped folder
                <select value={folderId} onChange={e => setFolderId(e.target.value)} data-agent-folder-select>
                  <option value="">Entire workspace root</option>
                  {folders.map(f => (
                    <option key={f.folder_id} value={f.folder_id}>
                      {f.relative_path || '.'}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
          </div>

          {executionTarget === 'external_granted' ? (
            <div className="agent-form-grid">
              <label>
                External provider
                <select
                  value={externalProviderId}
                  onChange={e => {
                    const pid = e.target.value;
                    setExternalProviderId(pid);
                    const found = enabledProvs.find(p => p.provider_id === pid);
                    if (found) setExternalModel(found.default_model);
                  }}
                >
                  <option value="">Select configured provider…</option>
                  {enabledProvs.map(p => (
                    <option key={p.provider_id} value={p.provider_id}>
                      {p.display_name} ({p.endpoint_host})
                    </option>
                  ))}
                </select>
              </label>
              <label>
                External model
                <input
                  value={externalModel}
                  maxLength={120}
                  placeholder="gemini-3.5-flash-lite"
                  onChange={e => setExternalModel(e.target.value)}
                />
              </label>
            </div>
          ) : null}

          <div className="agent-form-grid">
            <label>
              Max steps / run
              <input
                type="number"
                min={1}
                max={32}
                value={maxSteps}
                onChange={e => setMaxSteps(Number(e.target.value))}
              />
            </label>
            <label>
              Max total runs
              <input
                type="number"
                min={1}
                max={500}
                value={maxRuns}
                onChange={e => setMaxRuns(Number(e.target.value))}
              />
            </label>
            <label>
              Max parallel child runs
              <input
                type="number"
                min={0}
                max={8}
                value={maxParallelChildren}
                onChange={e => setMaxParallelChildren(Number(e.target.value))}
              />
            </label>
            <label>
              Recurring interval (seconds, optional)
              <input
                type="number"
                data-agent-interval-input
                min={1}
                max={604800}
                placeholder="None (manual / one-shot)"
                value={intervalSeconds}
                onChange={e => setIntervalSeconds(e.target.value)}
              />
            </label>
            <label>
              Min wakeup cooldown (seconds)
              <input
                type="number"
                min={1}
                max={86400}
                value={minWakeupSeconds}
                onChange={e => setMinWakeupSeconds(Number(e.target.value))}
              />
            </label>
          </div>

          <div className="job-actions">
            <label className="toggle">
              <input
                type="checkbox"
                data-agent-run-on-start
                checked={runOnStart}
                onChange={e => setRunOnStart(e.target.checked)}
              />
              Run immediately when started
            </label>
            <label className="toggle">
              <input
                type="checkbox"
                checked={watchFilesystem}
                disabled={!projectId}
                onChange={e => setWatchFilesystem(e.target.checked)}
              />
              Wake on scoped workspace file changes (ignores <code>.session</code> &amp; exclusions)
            </label>
          </div>

          {tools.length ? (
            <fieldset className="agent-tools-fieldset">
              <legend>Allowed tools ({allowedTools.length} selected — write tools still ask approval)</legend>
              <div className="agent-tools-checks">
                {tools.map(tool => {
                  const checked = allowedTools.includes(tool.name);
                  return (
                    <label key={tool.name} className="toggle">
                      <input
                        type="checkbox"
                        checked={checked}
                        data-agent-tool-check={tool.name}
                        onChange={e =>
                          setAllowedTools(prev =>
                            e.target.checked ? [...prev, tool.name] : prev.filter(n => n !== tool.name),
                          )
                        }
                      />
                      <code>{tool.name}</code> ({tool.side_effect})
                    </label>
                  );
                })}
              </div>
            </fieldset>
          ) : null}

          <div className="job-actions">
            <button
              type="submit"
              className="primary"
              data-agent-create-submit
              disabled={busy || !name.trim() || !objective.trim()}
            >
              Save draft responsibility
            </button>
          </div>
        </form>
      </section>

      <section className="work-area" aria-labelledby="resp-list-heading">
        <div className="section-head">
          <h2 id="resp-list-heading">Responsibilities ({responsibilities.length})</h2>
        </div>
        {responsibilities.length ? (
          <div className="trace-layout">
            <ul className="session-list" aria-label="Configured responsibilities" data-agent-list>
              {responsibilities.map(item => (
                <li key={item.responsibility_id}>
                  <button
                    type="button"
                    className={'session-link' + (selectedId === item.responsibility_id ? ' selected' : '')}
                    data-agent-item={item.responsibility_id}
                    data-agent-state={item.state}
                    onClick={() => setSelectedId(item.responsibility_id)}
                  >
                    <strong>{item.name}</strong>
                    <small>
                      {STATE_LABEL[item.state] ?? item.state} · {item.runs_completed}/{item.limits.max_runs} runs
                    </small>
                    <small>{item.next_action}</small>
                  </button>
                </li>
              ))}
            </ul>

            {resp ? (
              <div className="trace-panel" data-agent-inspector={resp.responsibility_id}>
                <div className="section-head">
                  <div>
                    <p className="eyebrow">
                      {STATE_LABEL[resp.state] ?? resp.state} ·{' '}
                      {resp.execution_target === 'remote_worker'
                        ? 'Remote worker'
                        : resp.execution_target === 'external_granted'
                          ? 'External (manual grant)'
                          : 'Local model only'}
                    </p>
                    <h3>{resp.name}</h3>
                  </div>
                  <div className="job-actions">
                    {activeRemoteDispatch && needsDispatchReconciliation(activeRemoteDispatch) ? (
                      <button
                        type="button"
                        className="primary"
                        data-agent-reconcile-handoff
                        disabled={busy}
                        onClick={() => void reconcileHandoffFromAgent(activeRemoteDispatch.dispatch_id, resp.responsibility_id)}
                      >
                        Reconcile handoff
                      </button>
                    ) : null}
                    {resp.execution_target === 'remote_worker' ||
                    (activeRemoteDispatch && needsDispatchReconciliation(activeRemoteDispatch)) ? (
                      <button
                        type="button"
                        className={
                          activeRemoteDispatch && needsDispatchReconciliation(activeRemoteDispatch)
                            ? 'secondary'
                            : 'primary'
                        }
                        data-agent-reclaim
                        disabled={busy}
                        onClick={() => void reclaimLocally(resp.responsibility_id)}
                      >
                        Reclaim locally
                      </button>
                    ) : (
                      <>
                        {['draft', 'needs_input', 'completed', 'stopped', 'failed'].includes(resp.state) ? (
                          <button
                            type="button"
                            className="primary"
                            data-agent-start
                            disabled={busy}
                            onClick={() => void lifecycle('agent_start', resp.responsibility_id)}
                          >
                            Start
                          </button>
                        ) : null}
                        {['active', 'waiting', 'needs_input'].includes(resp.state) ? (
                          <button
                            type="button"
                            className="secondary"
                            data-agent-pause
                            disabled={busy}
                            onClick={() => void lifecycle('agent_pause', resp.responsibility_id, {reason: 'Paused in UI'})}
                          >
                            Pause
                          </button>
                        ) : null}
                        {resp.state === 'paused' ? (
                          <button
                            type="button"
                            className="primary"
                            data-agent-resume
                            disabled={busy}
                            onClick={() => void lifecycle('agent_resume', resp.responsibility_id, {reason: 'Resumed in UI'})}
                          >
                            Resume
                          </button>
                        ) : null}
                      </>
                    )}
                    {!['stopped', 'completed'].includes(resp.state) ? (
                      <button
                        type="button"
                        className="secondary"
                        data-agent-stop
                        disabled={busy}
                        onClick={() => void lifecycle('agent_stop', resp.responsibility_id, {reason: 'Stopped in UI'})}
                      >
                        Stop
                      </button>
                    ) : null}
                    {onOpenTrace ? (
                      <button
                        type="button"
                        className="text-button"
                        data-agent-open-trace
                        onClick={() => onOpenTrace(String(resp.session_id))}
                      >
                        Open session trace
                      </button>
                    ) : null}
                  </div>
                </div>

                <dl className="trace-facts">
                  <dt>Objective</dt>
                  <dd>{resp.objective}</dd>
                  {resp.completion_condition ? (
                    <>
                      <dt>Done when</dt>
                      <dd>{resp.completion_condition}</dd>
                    </>
                  ) : null}
                  <dt>Next action</dt>
                  <dd data-agent-next-action>
                    <strong>{resp.next_action}</strong> — {resp.next_action_reason}
                    {resp.next_wakeup_at ? ` · next wakeup ${shortDate(resp.next_wakeup_at)}` : ''}
                  </dd>
                  <dt>Saved permissions</dt>
                  <dd>
                    Tools: {resp.allowed_tools.length ? resp.allowed_tools.join(', ') : 'none'} · Budgets:{' '}
                    {resp.limits.max_steps_per_run} steps/run, {resp.runs_completed}/{resp.limits.max_runs} runs, max{' '}
                    {resp.limits.max_parallel_children} child runs
                    {resp.saved_permissions.approved_at
                      ? ` · approved ${shortDate(resp.saved_permissions.approved_at)}`
                      : ' · not yet started'}
                  </dd>
                  <dt>Checkpoint</dt>
                  <dd>
                    Step {resp.checkpoint.step}
                    {resp.checkpoint.cursor_sha256 ? (
                      <>
                        {' '}
                        · cursor <code>{shortHash(resp.checkpoint.cursor_sha256)}</code>
                      </>
                    ) : null}
                    {resp.unchanged_streak ? ` · unchanged streak ${resp.unchanged_streak}` : ''}
                  </dd>
                  {resp.last_observation ? (
                    <>
                      <dt>Last summary</dt>
                      <dd>{resp.last_observation}</dd>
                    </>
                  ) : null}
                  {resp.last_error ? (
                    <>
                      <dt>Last error</dt>
                      <dd className="job-error">{resp.last_error}</dd>
                    </>
                  ) : null}
                  {resp.execution_target === 'remote_worker' ? (
                    <>
                      <dt>Remote worker</dt>
                      <dd data-agent-remote-ownership>
                        {activeRemoteWorker ? (
                          <>
                            <strong>{activeRemoteWorker.name}</strong> (
                            {activeRemoteWorker.profile_kind === 'gcp_vm'
                              ? 'GCP VM'
                              : activeRemoteWorker.profile_kind === 'azure_vm'
                                ? 'Azure VM'
                                : 'Linux VPS'}{' '}
                            · {workerLiveVerificationLabel(activeRemoteWorker)})
                          </>
                        ) : (
                          <code>{resp.remote_worker_id ?? 'remote worker'}</code>
                        )}
                        {activeRemoteDispatch ? (
                          <>
                            {' '}
                            · {describeDispatchCancelState(activeRemoteDispatch)} · fence #
                            {activeRemoteDispatch.fencing_token} · submission{' '}
                            <code>{activeRemoteDispatch.submission_state}</code>
                            {needsDispatchReconciliation(activeRemoteDispatch) ? (
                              <span className="job-error">
                                {' '}
                                · handoff acknowledgement uncertain — reconcile in Workers before retrying
                              </span>
                            ) : null}
                          </>
                        ) : null}
                        {activeRemoteWorker?.cleanup ? (
                          <div className="muted">{summarizeWorkerCleanup(activeRemoteWorker.cleanup)}</div>
                        ) : null}
                      </dd>
                    </>
                  ) : resp.execution_target === 'external_granted' ? (
                    <>
                      <dt>External grant</dt>
                      <dd>
                        {boundExtGrant ? (
                          <>
                            <code>{boundExtGrant.grant_id.slice(0, 8)}</code> ({boundExtGrant.status},{' '}
                            {boundExtGrant.calls_used}/{boundExtGrant.max_calls} calls, child calls:{' '}
                            {boundExtGrant.allow_child_calls ? 'allowed' : 'blocked'})
                          </>
                        ) : (
                          'No active responsibility grant bound'
                        )}{' '}
                        <button
                          type="button"
                          className="text-button"
                          data-agent-issue-ext-grant
                          disabled={busy}
                          onClick={() => void issueResponsibilityGrant(resp)}
                        >
                          Issue manual responsibility grant
                        </button>
                      </dd>
                    </>
                  ) : resp.suggested_external_model ? (
                    <>
                      <dt>External option</dt>
                      <dd>{resp.suggested_external_model}</dd>
                    </>
                  ) : null}
                </dl>

                {!['completed', 'stopped', 'failed'].includes(resp.state) ? (
                  <form
                    className="agent-inline-form"
                    data-agent-remote-handoff
                    onSubmit={e => void moveResponsibilityRemote(e, effectiveMoveWorkerId)}
                  >
                    <h4>
                      {resp.execution_target === 'remote_worker'
                        ? 'Retarget to another remote worker'
                        : 'Remote worker target & manual handoff'}
                    </h4>
                    <p className="muted">
                      Checkpoints local progress, stages a hash-verified input snapshot, and transfers single-writer
                      ownership under a monotonic fencing lease. Local and remote execution never run the same
                      responsibility concurrently.
                    </p>
                    {strictLocalWorkers ? (
                      <p className="muted" data-agent-remote-unavailable>
                        Strict local mode is active — remote worker handoff is refused until source access is switched
                        to on-request.
                      </p>
                    ) : eligibleMoveWorkers.length ? (
                      <div className="agent-form-grid">
                        <select
                          aria-label="Target remote worker"
                          data-agent-move-target
                          value={effectiveMoveWorkerId}
                          onChange={e => {
                            const wid = e.target.value;
                            setMoveTargetWorkerId(wid);
                            const chosen = eligibleMoveWorkers.find(w => w.worker_id === wid);
                            if (chosen) {
                              setMoveAllowTools(chosen.allow_remote_tools);
                              setMoveAllowInference(chosen.allow_remote_inference && !chosen.allow_remote_tools);
                            }
                          }}
                        >
                          {eligibleMoveWorkers.map(w => (
                            <option key={w.worker_id} value={w.worker_id}>
                              {formatWorkerTargetOption(w)}
                            </option>
                          ))}
                        </select>
                        <label className="toggle">
                          <input
                            type="checkbox"
                            data-agent-move-tools
                            checked={moveAllowTools && !!selectedMoveWorker?.allow_remote_tools}
                            disabled={!selectedMoveWorker?.allow_remote_tools}
                            onChange={e => setMoveAllowTools(e.target.checked)}
                          />
                          Grant remote tool execution
                        </label>
                        <label className="toggle">
                          <input
                            type="checkbox"
                            data-agent-move-inference
                            checked={moveAllowInference && !!selectedMoveWorker?.allow_remote_inference}
                            disabled={!selectedMoveWorker?.allow_remote_inference}
                            onChange={e => setMoveAllowInference(e.target.checked)}
                          />
                          Grant remote model inference
                        </label>
                        <button
                          type="submit"
                          className="secondary"
                          data-agent-move
                          disabled={
                            busy ||
                            !effectiveMoveWorkerId ||
                            (!(moveAllowTools && selectedMoveWorker?.allow_remote_tools) &&
                              !(moveAllowInference && selectedMoveWorker?.allow_remote_inference))
                          }
                        >
                          {resp.execution_target === 'remote_worker'
                            ? 'Retarget remote worker'
                            : 'Move to remote worker'}
                        </button>
                      </div>
                    ) : (
                      <p className="muted" data-agent-remote-unavailable>
                        {resp.execution_target === 'remote_worker'
                          ? 'No other enrolled remote worker with an enabled execution class is available for retargeting. Use Reclaim locally above to return single-writer ownership to this computer.'
                          : 'No enrolled remote worker with an enabled execution class is available. Configure, enroll, and enable remote tools or inference in Workers first.'}
                      </p>
                    )}
                  </form>
                ) : null}

                {!['completed', 'stopped'].includes(resp.state) ? (
                  <form className="agent-inline-form" data-agent-steer-form onSubmit={e => void submitSteering(e)}>
                    <h4>Steer future steps</h4>
                    <p className="muted">
                      Steering applies cleanly at the next safe step boundary without corrupting in-flight tool state.
                    </p>
                    <div className="agent-form-grid">
                      <input
                        data-agent-steer-input
                        value={steerInstruction}
                        maxLength={2000}
                        placeholder="Add guidance or narrow focus for subsequent steps…"
                        onChange={e => setSteerInstruction(e.target.value)}
                      />
                      <label className="toggle">
                        <input
                          type="checkbox"
                          data-agent-steer-invalidate
                          checked={steerInvalidateGrants}
                          onChange={e => setSteerInvalidateGrants(e.target.checked)}
                        />
                        Invalidate active run/external grants at boundary
                      </label>
                      <button
                        type="submit"
                        className="secondary"
                        data-agent-steer-submit
                        disabled={busy || !steerInstruction.trim()}
                      >
                        Send steering
                      </button>
                    </div>
                  </form>
                ) : null}

                <details className="trace-events">
                  <summary>Schedule wakeup or delegate bounded child run</summary>
                  <form className="agent-inline-form" onSubmit={e => void submitWakeup(e)}>
                    <h4>Schedule durable wakeup</h4>
                    <div className="agent-form-grid">
                      <input
                        value={wakeupReason}
                        maxLength={400}
                        placeholder="Wakeup reason…"
                        onChange={e => setWakeupReason(e.target.value)}
                      />
                      <input
                        type="number"
                        min={0}
                        max={604800}
                        value={wakeupDelay}
                        onChange={e => setWakeupDelay(Number(e.target.value))}
                        aria-label="Delay seconds"
                      />
                      <button type="submit" className="secondary" disabled={busy || !wakeupReason.trim()}>
                        Schedule wakeup
                      </button>
                    </div>
                  </form>

                  {topRuns.length && ['active', 'waiting'].includes(resp.state) ? (
                    <form className="agent-inline-form" data-agent-child-form onSubmit={e => void submitChildRun(e)}>
                      <h4>Delegate bounded child run (non-widening subset)</h4>
                      <div className="agent-form-grid">
                        <select value={childParentRunId} onChange={e => setChildParentRunId(e.target.value)}>
                          {topRuns.map(tr => (
                            <option key={tr.run_id} value={tr.run_id}>
                              Parent run {tr.run_id.slice(0, 8)} ({tr.status})
                            </option>
                          ))}
                        </select>
                        <input
                          data-agent-child-objective
                          value={childObjective}
                          maxLength={2000}
                          placeholder="Bounded child subtask objective…"
                          onChange={e => setChildObjective(e.target.value)}
                        />
                        <input
                          type="number"
                          min={1}
                          max={resp.limits.max_steps_per_run}
                          value={childMaxSteps}
                          onChange={e => setChildMaxSteps(Number(e.target.value))}
                          aria-label="Child max steps"
                        />
                        <label className="toggle">
                          <input
                            type="checkbox"
                            checked={childUseExternal}
                            disabled={resp.execution_target !== 'external_granted'}
                            onChange={e => setChildUseExternal(e.target.checked)}
                          />
                          Use external grant (requires allow_child_calls)
                        </label>
                        <button
                          type="submit"
                          className="secondary"
                          data-agent-child-submit
                          disabled={busy || !childObjective.trim()}
                        >
                          Spawn child run
                        </button>
                      </div>
                    </form>
                  ) : null}
                </details>

                <div className="trace-tools" data-agent-runs>
                  <h4>Bounded runs ({detail?.runs.length ?? 0})</h4>
                  {topRuns.length ? (
                    <ul className="plain-list">
                      {topRuns.map(run => {
                        const kids = childrenByParent.get(run.run_id) ?? [];
                        return (
                          <li key={run.run_id} data-agent-run={run.run_id}>
                            <strong>
                              Run <code>{run.run_id.slice(0, 8)}</code>
                            </strong>{' '}
                            · {run.status} · {run.trigger_kind} · attempt #{run.attempt_number} ·{' '}
                            {run.steps_completed}/{run.max_steps} steps · {run.tokens_used} tokens ·{' '}
                            {run.location_used === 'external_provider' ? 'External provider' : 'Local runtime'}
                            {run.steering_applied_seq ? ` · steered (#${run.steering_applied_seq})` : ''}
                            {run.output_summary ? <p className="muted">{run.output_summary}</p> : null}
                            {run.error ? <p className="job-error">{run.error}</p> : null}
                            {kids.length ? (
                              <ul className="plain-list agent-child-runs">
                                {kids.map(ch => (
                                  <li key={ch.run_id} data-agent-child-run={ch.run_id}>
                                    ↳ Child <code>{ch.run_id.slice(0, 8)}</code> · {ch.status} · {ch.steps_completed}/
                                    {ch.max_steps} steps · tools: [{ch.allowed_tools.join(', ') || 'none'}] —{' '}
                                    {ch.objective}
                                    {ch.output_summary ? <p className="muted">{ch.output_summary}</p> : null}
                                    {ch.error ? <p className="job-error">{ch.error}</p> : null}
                                  </li>
                                ))}
                              </ul>
                            ) : null}
                          </li>
                        );
                      })}
                    </ul>
                  ) : (
                    <p className="muted">No runs executed yet (drafts never execute until started).</p>
                  )}
                </div>

                {detail?.wakeups.length ? (
                  <details className="trace-events">
                    <summary>Wakeups &amp; trigger checks ({detail.wakeups.length})</summary>
                    <ol>
                      {detail.wakeups.map(w => (
                        <li key={w.wakeup_id}>
                          <code>{w.kind}</code> · <strong>{w.state}</strong> · coalesced {w.coalesced_count} · backoff{' '}
                          {w.backoff_attempt} · eligible {shortDate(w.eligible_at)} — {w.next_action_reason || w.reason}
                        </li>
                      ))}
                    </ol>
                  </details>
                ) : null}

                {detail?.steerings.length ? (
                  <details className="trace-events">
                    <summary>Steering updates ({detail.steerings.length})</summary>
                    <ol>
                      {detail.steerings.map((s: AgentSteeringRecord) => (
                        <li key={s.steering_id}>
                          #{s.seq} · <strong>{s.state}</strong>
                          {s.invalidate_grants ? ' (invalidated grants)' : ''} — {s.instruction}
                        </li>
                      ))}
                    </ol>
                  </details>
                ) : null}
              </div>
            ) : (
              <p className="muted">Select a responsibility to inspect its bounded runs, checkpoints, and controls.</p>
            )}
          </div>
        ) : (
          <div className="empty">
            <h3>No persistent responsibilities yet.</h3>
            <p>Create a draft above to define a bounded local objective and its allowed tools.</p>
          </div>
        )}
      </section>

      <section className="work-area" aria-labelledby="agent-notif-heading" data-agent-notifications>
        <div className="section-head">
          <h2 id="agent-notif-heading">
            Agent notifications ({overview?.unread_notifications ?? 0} unread)
          </h2>
        </div>
        <p className="muted">
          Notifications are emitted only for completed results, failures, needed owner decisions, or material changes —
          never for unchanged routine checks.
        </p>
        {notifications.length ? (
          <ul className="plain-list">
            {notifications.map(n => (
              <li key={n.notification_id} data-agent-notification={n.notification_id}>
                <strong>{n.title}</strong> · <code>{n.kind}</code> · {shortDate(n.created_at)}{' '}
                {!n.read_at ? (
                  <button
                    type="button"
                    className="text-button"
                    data-agent-notification-read={n.notification_id}
                    onClick={() => void markNotificationRead(n.notification_id)}
                  >
                    Mark read
                  </button>
                ) : (
                  <span className="muted">(read)</span>
                )}
                <p className="muted">{n.summary}</p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No agent notifications recorded.</p>
        )}
      </section>
    </div>
  );
}
