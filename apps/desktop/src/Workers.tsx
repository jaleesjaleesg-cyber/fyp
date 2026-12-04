import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {shortDate, shortHash} from './management';
import {
  canDispatchToWorker,
  canEnrollWorker,
  describeDispatchCancelState,
  diagnosticStatusLabel,
  formatWorkerTargetOption,
  needsDispatchReconciliation,
  summarizeExecutionClasses,
  summarizeWorkerCleanup,
  workerLiveVerificationLabel,
  workerQualificationLabel,
  workerStatusLabel,
} from './workers_helpers';
import type {
  CloudProfileGuide,
  FolderRecord,
  IngressMode,
  RemoteChangesetRecord,
  RemoteDispatchRecord,
  RemoteSnapshotRecord,
  RemoteSyncResult,
  RemoteWorkerRecord,
  ResponsibilitiesOverview,
  ResponsibilityRecord,
  WorkerCommandResult,
  WorkerDiagnosticReport,
  WorkerProbeResult,
  WorkersOverview,
  WorkspaceCoverage,
  WorkspacePage,
} from './generated/contracts';

type WorkerProfileKind = RemoteWorkerRecord['profile_kind'];
type WorkerTransportKind = RemoteWorkerRecord['transport_kind'];
type WorkerSshAuthMode = NonNullable<RemoteWorkerRecord['ssh_auth_mode']>;

function newKey(prefix: string): string {
  return `${prefix}_${crypto.randomUUID().replaceAll('-', '')}`;
}

export function Workers({onOpenTrace}: {onOpenTrace?: (sessionId: string) => void}) {
  const [overview, setOverview] = useState<WorkersOverview | null>(null);
  const [responsibilities, setResponsibilities] = useState<ResponsibilityRecord[]>([]);
  const [workspaces, setWorkspaces] = useState<NonNullable<WorkspacePage['workspaces']>>([]);
  const [folders, setFolders] = useState<FolderRecord[]>([]);
  const [latestDiagnostics, setLatestDiagnostics] = useState<Record<string, WorkerDiagnosticReport>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Guided Cloud Onboarding (`IDEA-006`) + Worker Save form state (`B801`–`B803`)
  const [editingWorkerId, setEditingWorkerId] = useState<string | null>(null);
  const [selectedGuide, setSelectedGuide] = useState<WorkerProfileKind>('vps');
  const [workerName, setWorkerName] = useState('');
  const [transportKind, setTransportKind] = useState<WorkerTransportKind>('ssh');
  const [host, setHost] = useState('');
  const [port, setPort] = useState(22);
  const [sshUser, setSshUser] = useState('');
  const [sshAuthMode, setSshAuthMode] = useState<WorkerSshAuthMode>('private_key');
  const [sshSecret, setSshSecret] = useState('');
  const [sshKeyPath, setSshKeyPath] = useState('');
  const [pinnedHostKey, setPinnedHostKey] = useState('');
  const [endpointUrl, setEndpointUrl] = useState('');
  const [pinnedTlsSha256, setPinnedTlsSha256] = useState('');
  const [remoteStateDir, setRemoteStateDir] = useState('~/.local/share/fyp-worker');
  const [gcpProjectRef, setGcpProjectRef] = useState('');
  const [gcpZone, setGcpZone] = useState('');
  const [gcpInstanceName, setGcpInstanceName] = useState('');
  const [azureResourceGroupRef, setAzureResourceGroupRef] = useState('');
  const [azureRegion, setAzureRegion] = useState('');
  const [azureVmName, setAzureVmName] = useState('');
  const [ingressMode, setIngressMode] = useState<IngressMode>('ssh_direct');
  const [budgetAlertAck, setBudgetAlertAck] = useState(true);
  const [allowInference, setAllowInference] = useState(false);
  const [allowTools, setAllowTools] = useState(false);
  const [costNote, setCostNote] = useState('User-owned host; billed directly by your VPS/cloud provider.');

  // Snapshot & Dispatch form state (B702–B704)
  const [selectedWorkerId, setSelectedWorkerId] = useState('');
  const [dispatchObjective, setDispatchObjective] = useState('');
  const [dispatchProjectId, setDispatchProjectId] = useState('');
  const [dispatchFolderId, setDispatchFolderId] = useState('');
  const [excludedSources, setExcludedSources] = useState<string[]>([]);
  const [previewSnapshot, setPreviewSnapshot] = useState<RemoteSnapshotRecord | null>(null);
  const [dispatchUseTools, setDispatchUseTools] = useState(true);
  const [dispatchUseInference, setDispatchUseInference] = useState(false);
  const [dispatchLeaseSec, setDispatchLeaseSec] = useState(300);
  const [moveRespId, setMoveRespId] = useState('');

  const loadAll = useCallback(async () => {
    try {
      const [ov, ag, ws] = await Promise.all([
        request<WorkersOverview>('workers'),
        request<ResponsibilitiesOverview>('agents').catch(() => null),
        request<WorkspacePage>('workspaces').catch(() => null),
      ]);
      setOverview(ov);
      if (ag) setResponsibilities(ag.responsibilities ?? []);
      if (ws) setWorkspaces(ws.workspaces ?? []);
      const wkList = ov.workers ?? [];
      setSelectedWorkerId(prev => {
        if (prev && wkList.some(w => w.worker_id === prev)) return prev;
        const enrolled = wkList.find(w => w.status === 'enrolled');
        return enrolled?.worker_id ?? wkList[0]?.worker_id ?? '';
      });
    } catch (failure) {
      setError(String(failure));
    }
  }, []);

  useEffect(() => {
    if (!native) return;
    void loadAll();
    const timer = setInterval(() => void loadAll(), 5000);
    return () => clearInterval(timer);
  }, [loadAll]);

  useEffect(() => {
    if (!dispatchProjectId || !native) {
      setFolders([]);
      setDispatchFolderId('');
      return;
    }
    request<WorkspaceCoverage>('workspace_coverage', {project_id: dispatchProjectId})
      .then(cov => setFolders((cov.folders ?? []).filter(f => f.status === 'eligible')))
      .catch(() => setFolders([]));
  }, [dispatchProjectId]);

  const guides = overview?.onboarding_guides ?? [];
  const workersList = overview?.workers ?? [];
  const dispatchesList = overview?.dispatches ?? [];
  const changesetsList = overview?.changesets ?? [];
  const recentDiagnostics = overview?.recent_diagnostics ?? [];
  const activeGuide: CloudProfileGuide | undefined = guides.find(
    g => g.profile_kind === selectedGuide,
  );

  function beginEditWorker(w: RemoteWorkerRecord) {
    setEditingWorkerId(w.worker_id);
    setSelectedGuide(w.profile_kind);
    setWorkerName(w.name);
    setTransportKind(w.transport_kind);
    setHost(w.host);
    setPort(w.port);
    setSshUser(w.ssh_user ?? '');
    setSshAuthMode((w.ssh_auth_mode === 'none' ? 'private_key' : w.ssh_auth_mode) as WorkerSshAuthMode);
    setSshSecret('');
    setPinnedHostKey('');
    setEndpointUrl(w.endpoint_url ?? '');
    setPinnedTlsSha256(w.pinned_tls_cert_sha256 ?? '');
    setRemoteStateDir(w.remote_state_dir);
    setAllowInference(w.allow_remote_inference);
    setAllowTools(w.allow_remote_tools);
    setCostNote(w.cost_note || 'User-owned host; billed directly by your VPS/cloud provider.');
    if (w.cloud_profile) {
      setGcpProjectRef(w.cloud_profile.gcp_project_ref ?? '');
      setGcpZone(w.cloud_profile.gcp_zone ?? '');
      setGcpInstanceName(w.cloud_profile.gcp_instance_name ?? '');
      setAzureResourceGroupRef(w.cloud_profile.azure_resource_group_ref ?? '');
      setAzureRegion(w.cloud_profile.azure_region ?? '');
      setAzureVmName(w.cloud_profile.azure_vm_name ?? '');
      setIngressMode(w.cloud_profile.ingress_mode ?? 'ssh_direct');
      setBudgetAlertAck(w.cloud_profile.budget_alert_acknowledged ?? false);
    } else {
      setIngressMode(
        w.transport_kind === 'https_worker'
          ? 'pinned_https'
          : w.profile_kind === 'azure_vm'
            ? 'azure_nsg_ssh'
            : 'ssh_direct',
      );
      setBudgetAlertAck(true);
    }
  }

  async function saveWorker(ev: React.FormEvent) {
    ev.preventDefault();
    if (!workerName.trim() || !host.trim()) {
      setError('Enter a worker name and hostname/IP before saving.');
      return;
    }
    let cloudProfilePayload: Record<string, unknown> | undefined = undefined;
    if (selectedGuide === 'gcp_vm' && (gcpZone.trim() || gcpInstanceName.trim() || gcpProjectRef.trim())) {
      cloudProfilePayload = {
        version: 1,
        gcp_project_ref: gcpProjectRef.trim() || null,
        gcp_zone: gcpZone.trim(),
        gcp_instance_name: gcpInstanceName.trim(),
        ingress_mode: transportKind === 'https_worker' ? 'pinned_https' : ingressMode,
        service_unit_name: 'fyp-worker-gcp.service',
        vm_lifecycle_policy: 'preserve_existing_vm',
        hosted_inference_coupled: false,
        budget_alert_acknowledged: budgetAlertAck,
      };
    } else if (selectedGuide === 'azure_vm' && (azureRegion.trim() || azureVmName.trim() || azureResourceGroupRef.trim())) {
      cloudProfilePayload = {
        version: 1,
        azure_resource_group_ref: azureResourceGroupRef.trim() || null,
        azure_region: azureRegion.trim(),
        azure_vm_name: azureVmName.trim(),
        ingress_mode: transportKind === 'https_worker' ? 'pinned_https' : ingressMode,
        service_unit_name: 'fyp-worker-azure.service',
        vm_lifecycle_policy: 'preserve_existing_vm',
        hosted_inference_coupled: false,
        budget_alert_acknowledged: budgetAlertAck,
      };
    }

    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await request<RemoteWorkerRecord>('worker_save', {
        idempotency_key: newKey('wsave'),
        worker_id: editingWorkerId ?? undefined,
        name: workerName.trim(),
        profile_kind: selectedGuide,
        cloud_profile: cloudProfilePayload,
        transport_kind: transportKind,
        host: host.trim(),
        port,
        ssh_user: transportKind === 'ssh' ? sshUser.trim() || undefined : undefined,
        ssh_auth_mode: transportKind === 'ssh' ? sshAuthMode : 'none',
        ssh_secret: sshSecret.trim() || undefined,
        ssh_private_key_path: sshKeyPath.trim() || undefined,
        pinned_host_key: transportKind === 'ssh' ? pinnedHostKey.trim() || undefined : undefined,
        endpoint_url: transportKind === 'https_worker' ? endpointUrl.trim() || undefined : undefined,
        pinned_tls_cert_sha256: transportKind === 'https_worker' ? pinnedTlsSha256.trim() || undefined : undefined,
        remote_state_dir: remoteStateDir.trim(),
        allow_remote_inference: allowInference,
        allow_remote_tools: allowTools,
        cost_note: costNote.trim(),
      });
      setEditingWorkerId(null);
      setSshSecret('');
      setWorkerName('');
      setNotice(
        `Saved worker '${saved.name}' (${workerLiveVerificationLabel(saved)}). No execution grant was created.`,
      );
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function enrollOrProbe(worker: RemoteWorkerRecord, op: 'worker_enroll' | 'worker_probe', startDaemon = false) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<WorkerProbeResult>(op, {
        worker_id: worker.worker_id,
        idempotency_key: newKey(op),
        start_daemon: startDaemon,
        systemd_transient: startDaemon,
      });
      if (res.ok) {
        setNotice(res.summary);
      } else {
        setError(res.summary);
      }
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function diagnoseWorker(worker: RemoteWorkerRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const report = await request<WorkerDiagnosticReport>('worker_diagnose', {
        worker_id: worker.worker_id,
        idempotency_key: newKey('wdiag'),
      });
      setLatestDiagnostics(prev => ({...prev, [worker.worker_id]: report}));
      setNotice(report.summary);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function toggleClass(worker: RemoteWorkerRecord, field: 'inference' | 'tools') {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const flag = field === 'inference' ? !worker.allow_remote_inference : !worker.allow_remote_tools;
      const cmd =
        field === 'inference'
          ? `/worker set ${worker.worker_id} --allow-inference ${flag}`
          : `/worker set ${worker.worker_id} --allow-tools ${flag}`;
      const res = await request<WorkerCommandResult>('worker_command', {
        idempotency_key: newKey('wset'),
        command_text: cmd,
      });
      setNotice(res.summary);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function revokeWorker(worker: RemoteWorkerRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const revoked = await request<RemoteWorkerRecord>('worker_revoke', {
        worker_id: worker.worker_id,
        idempotency_key: newKey('wrev'),
        reason: 'owner_revoked_from_ui',
      });
      setNotice(`Revoked worker '${revoked.name}' and invalidated all active remote grants.`);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function buildSnapshotPreview(overrideExcluded?: string[]) {
    if (!selectedWorkerId || !dispatchObjective.trim()) {
      setError('Select an enrolled worker and enter a task objective to preview the outbound snapshot.');
      return;
    }
    const nextExcluded = overrideExcluded ?? excludedSources;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const snap = await request<RemoteSnapshotRecord>('worker_snapshot_preview', {
        idempotency_key: newKey('wsnap'),
        worker_id: selectedWorkerId,
        objective: dispatchObjective.trim(),
        project_id: dispatchProjectId || undefined,
        folder_id: dispatchFolderId || undefined,
        excluded_source_ids: nextExcluded,
      });
      setPreviewSnapshot(snap);
      const fileCount = (snap.files ?? []).length;
      const exCount = (snap.excluded_items ?? []).length;
      setNotice(`Prepared outbound snapshot (${fileCount} file(s), ${exCount} excluded item(s)). Review hashes before dispatch.`);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  function toggleExcludedSource(sourceId: string) {
    const next = excludedSources.includes(sourceId)
      ? excludedSources.filter(id => id !== sourceId)
      : [...excludedSources, sourceId];
    setExcludedSources(next);
    void buildSnapshotPreview(next);
  }

  async function approveAndDispatch() {
    if (!previewSnapshot) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const disp = await request<RemoteDispatchRecord>('worker_dispatch', {
        idempotency_key: newKey('wdisp'),
        worker_id: previewSnapshot.worker_id,
        snapshot_id: previewSnapshot.snapshot_id,
        expected_manifest_sha256: previewSnapshot.manifest_sha256,
        expected_snapshot_sha256: previewSnapshot.snapshot_sha256,
        objective: dispatchObjective.trim(),
        allow_remote_inference: dispatchUseInference,
        allow_remote_tools: dispatchUseTools,
        allowed_tools: dispatchUseTools ? ['workspace.list', 'workspace.read', 'workspace.search', 'workspace.write'] : [],
        lease_seconds: dispatchLeaseSec,
      });
      setPreviewSnapshot(null);
      setExcludedSources([]);
      setNotice(`Dispatched remote job ${shortHash(disp.dispatch_id)} (fence #${disp.fencing_token}, state=${disp.submission_state}).`);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function moveResponsibilityToWorker() {
    if (!moveRespId || !selectedWorkerId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const disp = await request<RemoteDispatchRecord>('worker_agent_move', {
        idempotency_key: newKey('wmove'),
        responsibility_id: moveRespId,
        worker_id: selectedWorkerId,
        allow_remote_inference: dispatchUseInference,
        allow_remote_tools: dispatchUseTools,
        lease_seconds: dispatchLeaseSec,
      });
      setNotice(
        needsDispatchReconciliation(disp)
          ? `Remote handoff acknowledgement uncertain (fence #${disp.fencing_token}) — click Reconcile handoff below before resuming.`
          : `Checkpointed local responsibility and transferred ownership to remote worker (fence #${disp.fencing_token}).`,
      );
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function syncWorker(workerId: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<RemoteSyncResult>('worker_sync', {
        worker_id: workerId,
        idempotency_key: newKey('wsync'),
      });
      setNotice(res.summary);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function reconcileDispatch(dispatch: RemoteDispatchRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await request<RemoteDispatchRecord>('worker_dispatch_reconcile', {
        dispatch_id: dispatch.dispatch_id,
        idempotency_key: newKey('wreconcile'),
      });
      setNotice(
        `Reconciled dispatch ${shortHash(updated.dispatch_id)}: submission=${updated.submission_state}, status=${updated.remote_status}.`,
      );
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function cancelDispatch(dispatch: RemoteDispatchRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await request<RemoteDispatchRecord>('worker_dispatch_cancel', {
        dispatch_id: dispatch.dispatch_id,
        idempotency_key: newKey('wcancel'),
        reason: 'owner_cancelled_remote_dispatch',
      });
      setNotice(describeDispatchCancelState(updated));
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function resolveChangeset(cs: RemoteChangesetRecord, resolution: 'apply_remote' | 'keep_local' | 'dismiss') {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await request<RemoteChangesetRecord>('worker_changeset_resolve', {
        changeset_id: cs.changeset_id,
        idempotency_key: newKey('wcs'),
        resolution,
      });
      setNotice(`Resolved remote changeset for '${cs.relative_path}' (${resolution}).`);
      await loadAll();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  const selectedWorker = workersList.find(w => w.worker_id === selectedWorkerId) ?? null;
  const dispatchGate = selectedWorker ? canDispatchToWorker(selectedWorker, !!overview?.strict_local) : {ok: false, reason: 'No worker selected'};
  const snapFiles = previewSnapshot?.files ?? [];
  const snapMem = previewSnapshot?.selected_memory ?? [];
  const snapEx = previewSnapshot?.excluded_items ?? [];

  return (
    <div data-workers-view>
      <section className="intro">
        <h1>Remote workers &amp; guided cloud setup.</h1>
        <p>
          Keep heavy or laptop-off tasks on user-owned infrastructure you control. Enrolling a worker never creates an automatic grant, and raw SSH/HMAC secrets never enter SQLite or exports.
        </p>
      </section>

      {overview?.strict_local ? (
        <div className="notice" role="status">
          <strong>Strict local mode is active.</strong> Remote worker enrollment, probing, and task dispatch are blocked until you switch source access to <em>On request</em> or run <code>/mode local --on-request</code>.
        </div>
      ) : null}
      {error ? <div className="error" role="alert">{error}</div> : null}
      {notice ? <div className="notice" role="status">{notice}</div> : null}

      <section className="work-area" aria-labelledby="cloud-guide-heading">
        <div className="section-head">
          <h2 id="cloud-guide-heading">Guided cloud onboarding</h2>
          <span className="muted">Cost ownership: 100% user-owned account</span>
        </div>
        <div className="job-actions" role="tablist" aria-label="Cloud host profiles">
          {guides.map(g => (
            <button
              key={g.profile_kind}
              type="button"
              role="tab"
              aria-selected={selectedGuide === g.profile_kind}
              data-onboarding-guide={g.profile_kind}
              className={selectedGuide === g.profile_kind ? 'primary' : 'secondary'}
              onClick={() => {
                setSelectedGuide(g.profile_kind);
                setTransportKind(g.recommended_transport);
                setIngressMode(
                  g.recommended_transport === 'https_worker'
                    ? 'pinned_https'
                    : g.profile_kind === 'azure_vm'
                      ? 'azure_nsg_ssh'
                      : 'ssh_direct',
                );
              }}
            >
              {g.profile_kind === 'vps' ? 'Linux VPS (M7 verified)' : g.profile_kind === 'gcp_vm' ? 'Google Cloud VM' : 'Azure VM'}
            </button>
          ))}
        </div>

        {activeGuide ? (
          <div className="job" style={{marginTop: '0.75rem'}}>
            <h3>{activeGuide.label}</h3>
            <p className="muted">{activeGuide.qualification_summary}</p>
            <p><strong>Cost &amp; billing:</strong> {activeGuide.cost_ownership_summary}</p>
            {activeGuide.separate_inference_boundary ? (
              <p className="muted"><strong>Hosted-inference separation:</strong> {activeGuide.separate_inference_boundary}</p>
            ) : null}
            {activeGuide.host_bootstrap_script ? (
              <p className="muted">
                Host bootstrap: <code>{activeGuide.host_bootstrap_script}</code> · systemd unit: <code>{activeGuide.systemd_unit_path}</code> · VM rule: <code>{activeGuide.vm_lifecycle_rule}</code>
              </p>
            ) : null}
            <p className="muted">Prerequisites: {(activeGuide.prerequisites ?? []).join(' · ')}</p>
            <ol>
              {(activeGuide.steps ?? []).map(st => (
                <li key={st.step_number}>
                  <strong>Step {st.step_number} — {st.title}:</strong> {st.detail}
                </li>
              ))}
            </ol>
          </div>
        ) : null}

        <form onSubmit={ev => void saveWorker(ev)} style={{marginTop: '1rem'}}>
          <div className="field-grid">
            <label htmlFor="worker-name">
              Worker name
              <input id="worker-name" value={workerName} onChange={e => setWorkerName(e.target.value)} placeholder="e.g. ubuntu-vps-01" required />
            </label>
            <label htmlFor="worker-transport">
              Transport
              <select
                id="worker-transport"
                value={transportKind}
                onChange={e => {
                  const next = e.target.value as WorkerTransportKind;
                  setTransportKind(next);
                  setPort(next === 'ssh' ? 22 : 8443);
                }}
              >
                <option value="ssh">Pinned OpenSSH (zero public daemon ports)</option>
                <option value="https_worker">Pinned TLS 1.2+ HTTPS worker</option>
              </select>
            </label>
            <label htmlFor="worker-host">
              Host / IP
              <input id="worker-host" value={host} onChange={e => setHost(e.target.value)} placeholder="example.com" required />
            </label>
            <label htmlFor="worker-port">
              Port
              <input id="worker-port" type="number" min={1} max={65535} value={port} onChange={e => setPort(Number(e.target.value) || 22)} />
            </label>
          </div>

          {selectedGuide === 'gcp_vm' ? (
            <div className="field-grid" style={{marginTop: '0.5rem'}} data-cloud-profile-fields="gcp_vm">
              <label htmlFor="worker-gcp-zone">
                GCE zone (e.g. us-central1-a)
                <input id="worker-gcp-zone" value={gcpZone} onChange={e => setGcpZone(e.target.value)} placeholder="us-central1-a" />
              </label>
              <label htmlFor="worker-gcp-instance">
                GCE instance name
                <input id="worker-gcp-instance" value={gcpInstanceName} onChange={e => setGcpInstanceName(e.target.value)} placeholder="fyp-worker-gce-01" />
              </label>
              <label htmlFor="worker-gcp-project">
                GCP project ID ref (optional, non-secret)
                <input id="worker-gcp-project" value={gcpProjectRef} onChange={e => setGcpProjectRef(e.target.value)} placeholder="my-gcp-project-id" />
              </label>
              <label htmlFor="worker-cloud-ingress">
                Cloud ingress path
                <select id="worker-cloud-ingress" value={ingressMode} onChange={e => setIngressMode(e.target.value as IngressMode)}>
                  <option value="ssh_direct">Restricted VPC SSH allowlist</option>
                  <option value="gcp_iap_tunnel">Identity-Aware Proxy (IAP) TCP tunnel</option>
                  <option value="vpn_or_tailscale">Private VPN / Tailscale overlay</option>
                  <option value="pinned_https">Pinned TLS 1.2+ HTTPS endpoint</option>
                </select>
              </label>
              <label style={{gridColumn: '1 / -1'}}>
                <input id="worker-budget-ack" type="checkbox" checked={budgetAlertAck} onChange={e => setBudgetAlertAck(e.target.checked)} /> I confirm Google Cloud Billing budget alerts are configured and understand VM compute/disk/egress costs belong to my GCP account (existing VMs are never auto-deleted).
              </label>
            </div>
          ) : null}

          {selectedGuide === 'azure_vm' ? (
            <div className="field-grid" style={{marginTop: '0.5rem'}} data-cloud-profile-fields="azure_vm">
              <label htmlFor="worker-azure-region">
                Azure region (e.g. eastus2)
                <input id="worker-azure-region" value={azureRegion} onChange={e => setAzureRegion(e.target.value)} placeholder="eastus2" />
              </label>
              <label htmlFor="worker-azure-vm">
                Azure VM name
                <input id="worker-azure-vm" value={azureVmName} onChange={e => setAzureVmName(e.target.value)} placeholder="fyp-worker-az-01" />
              </label>
              <label htmlFor="worker-azure-rg">
                Azure resource group ref (optional, non-secret)
                <input id="worker-azure-rg" value={azureResourceGroupRef} onChange={e => setAzureResourceGroupRef(e.target.value)} placeholder="rg-fyp-worker" />
              </label>
              <label htmlFor="worker-cloud-ingress">
                Cloud ingress path
                <select id="worker-cloud-ingress" value={ingressMode} onChange={e => setIngressMode(e.target.value as IngressMode)}>
                  <option value="azure_nsg_ssh">Restricted Azure NSG SSH allowlist</option>
                  <option value="azure_bastion_tunnel">Azure Bastion native tunnel</option>
                  <option value="ssh_direct">Direct pinned SSH</option>
                  <option value="vpn_or_tailscale">Private VPN / Tailscale overlay</option>
                  <option value="pinned_https">Pinned TLS 1.2+ HTTPS endpoint</option>
                </select>
              </label>
              <label style={{gridColumn: '1 / -1'}}>
                <input id="worker-budget-ack" type="checkbox" checked={budgetAlertAck} onChange={e => setBudgetAlertAck(e.target.checked)} /> I confirm Microsoft Cost Management budget alerts are configured on my Azure subscription/free credits and understand VM/disk/IP costs belong to my Azure account (existing VMs are never auto-deleted).
              </label>
            </div>
          ) : null}

          {transportKind === 'ssh' ? (
            <div className="field-grid" style={{marginTop: '0.5rem'}}>
              <label htmlFor="worker-ssh-user">
                SSH username
                <input id="worker-ssh-user" value={sshUser} onChange={e => setSshUser(e.target.value)} placeholder="ubuntu" required />
              </label>
              <label htmlFor="worker-ssh-auth">
                SSH authentication
                <select id="worker-ssh-auth" value={sshAuthMode} onChange={e => setSshAuthMode(e.target.value as WorkerSshAuthMode)}>
                  <option value="private_key">SSH private key (recommended)</option>
                  <option value="agent">Local SSH agent</option>
                  <option value="password">SSH password (vaulted, fd-only)</option>
                </select>
              </label>
              <label htmlFor="worker-key-path">
                Local private key path (optional)
                <input id="worker-key-path" value={sshKeyPath} onChange={e => setSshKeyPath(e.target.value)} placeholder="~/.ssh/id_ed25519" autoComplete="off" />
              </label>
              <label htmlFor="worker-ssh-secret">
                Vault secret (PEM key or password, optional)
                <input id="worker-ssh-secret" type="password" value={sshSecret} onChange={e => setSshSecret(e.target.value)} placeholder="Stored only in OS keyring / 0600 vault" autoComplete="new-password" />
              </label>
              <label htmlFor="worker-known-hosts" style={{gridColumn: '1 / -1'}}>
                Pinned SSH <code>known_hosts</code> line {editingWorkerId ? '(leave blank to keep existing pin)' : '(required — prevents MITM/impostor host)'}
                <textarea id="worker-known-hosts" rows={2} value={pinnedHostKey} onChange={e => setPinnedHostKey(e.target.value)} placeholder="example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI..." required={!editingWorkerId} />
              </label>
            </div>
          ) : (
            <div className="field-grid" style={{marginTop: '0.5rem'}}>
              <label htmlFor="worker-endpoint">
                HTTPS endpoint URL
                <input id="worker-endpoint" value={endpointUrl} onChange={e => setEndpointUrl(e.target.value)} placeholder="https://example.com/v1/worker/rpc" />
              </label>
              <label htmlFor="worker-tls-pin">
                Pinned leaf TLS certificate SHA-256 (64 hex chars)
                <input id="worker-tls-pin" value={pinnedTlsSha256} onChange={e => setPinnedTlsSha256(e.target.value)} placeholder="0123456789abcdef..." required={!editingWorkerId} />
              </label>
            </div>
          )}

          <div className="field-grid" style={{marginTop: '0.5rem'}}>
            <label htmlFor="worker-state-dir">
              Remote private state directory (<code>0700</code>)
              <input id="worker-state-dir" value={remoteStateDir} onChange={e => setRemoteStateDir(e.target.value)} />
            </label>
            <label htmlFor="worker-cost-note">
              Cost ownership note
              <input id="worker-cost-note" value={costNote} onChange={e => setCostNote(e.target.value)} />
            </label>
          </div>

          <div className="job-actions" style={{marginTop: '0.75rem'}}>
            <label>
              <input type="checkbox" checked={allowInference} onChange={e => setAllowInference(e.target.checked)} /> Allow remote model inference (<code>R12</code>)
            </label>
            <label>
              <input type="checkbox" checked={allowTools} onChange={e => setAllowTools(e.target.checked)} /> Allow remote confined tools (<code>R12</code>)
            </label>
            <button type="submit" className="primary" disabled={!native || busy}>
              {busy ? 'Saving…' : 'Save worker profile'}
            </button>
            {editingWorkerId ? (
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => {
                  setEditingWorkerId(null);
                  setWorkerName('');
                }}
              >
                Cancel edit
              </button>
            ) : null}
          </div>
        </form>
      </section>

      <section className="work-area" aria-labelledby="workers-list-heading">
        <div className="section-head">
          <h2 id="workers-list-heading">Configured remote workers</h2>
          <button type="button" className="secondary" disabled={!native || busy} onClick={() => void loadAll()}>
            Refresh
          </button>
        </div>
        {workersList.length ? (
          <ol className="jobs" aria-label="Configured remote workers">
            {workersList.map(w => {
              const caps = w.capabilities;
              const enrollGate = canEnrollWorker(w, !!overview?.strict_local);
              const workerDiag =
                latestDiagnostics[w.worker_id] ??
                recentDiagnostics.find(d => d.worker_id === w.worker_id) ??
                null;
              return (
                <li key={w.worker_id} className="job" data-worker-card={w.worker_id}>
                  <div className="job-top">
                    <div>
                      <h3>
                        {w.name} <span className="job-id">{shortHash(w.worker_id)}</span>
                      </h3>
                      <p className="job-status">
                        {workerStatusLabel(w.status)} · {w.profile_kind} / {w.transport_kind} · {workerLiveVerificationLabel(w)}
                      </p>
                      <p className="muted">
                        {summarizeExecutionClasses(w)} · Cost: {w.cost_note || 'User-owned'}
                      </p>
                      {w.cloud_profile ? (
                        <p className="muted">
                          Cloud target:{' '}
                          {w.profile_kind === 'gcp_vm'
                            ? `GCE ${w.cloud_profile.gcp_zone}/${w.cloud_profile.gcp_instance_name}`
                            : `Azure ${w.cloud_profile.azure_region}/${w.cloud_profile.azure_vm_name}`}{' '}
                          · ingress=<code>{w.cloud_profile.ingress_mode}</code> · unit=<code>{w.cloud_profile.service_unit_name}</code> · lifecycle=<code>{w.cloud_profile.vm_lifecycle_policy}</code>
                        </p>
                      ) : null}
                      <p className="muted" data-worker-cleanup={w.worker_id}>
                        Ownership &amp; cleanup: {summarizeWorkerCleanup(w.cleanup)}
                        {w.last_diagnostic_status
                          ? ` · Last diagnosis: ${diagnosticStatusLabel(w.last_diagnostic_status)}`
                          : ''}
                      </p>
                      {w.worker_identity_fingerprint ? (
                        <p className="muted">
                          Worker identity: <code>{w.worker_identity_fingerprint.slice(0, 16)}…</code> · Protocol: <code>{w.protocol_version}</code> · Host/TLS pin:{' '}
                          <code>{(w.pinned_host_key_fingerprint ?? w.pinned_tls_cert_sha256 ?? '').slice(0, 24)}</code>
                        </p>
                      ) : null}
                      {caps?.os_name ? (
                        <p className="muted">
                          Host: {caps.os_name} ({caps.arch}, {caps.libc_version || 'libc n/a'}, Python {caps.python_version}) ·{' '}
                          platform=<code>{caps.detected_platform ?? 'unknown'}</code> · {caps.cpu_count} CPU · {caps.ram_total_mb} MiB RAM ·{' '}
                          {caps.disk_free_mb} MiB free · mode={caps.service_mode}
                        </p>
                      ) : null}
                      {w.last_error ? <p className="job-error">{w.last_error}</p> : null}
                    </div>
                    <div className="job-actions">
                      <button
                        type="button"
                        className="secondary"
                        data-worker-diagnose={w.worker_id}
                        disabled={!native || busy}
                        onClick={() => void diagnoseWorker(w)}
                      >
                        Diagnose
                      </button>
                      {w.status !== 'revoked' ? (
                        <>
                          <button
                            type="button"
                            className="primary"
                            disabled={busy || !enrollGate.ok}
                            onClick={() => void enrollOrProbe(w, 'worker_enroll', true)}
                          >
                            {!w.profile_configured
                              ? 'Configure cloud fields first'
                              : w.worker_instance_id
                                ? 'Re-verify / Start daemon'
                                : 'Enroll worker'}
                          </button>
                          <button
                            type="button"
                            className="secondary"
                            disabled={busy || !enrollGate.ok}
                            onClick={() => void enrollOrProbe(w, 'worker_probe', false)}
                          >
                            Probe
                          </button>
                          <button
                            type="button"
                            className="secondary"
                            disabled={busy || w.status !== 'enrolled'}
                            onClick={() => void syncWorker(w.worker_id)}
                          >
                            Sync results
                          </button>
                          <button type="button" className="text-button" disabled={busy} onClick={() => beginEditWorker(w)}>
                            Edit profile
                          </button>
                          <button type="button" className="text-button" disabled={busy} onClick={() => void toggleClass(w, 'inference')}>
                            {w.allow_remote_inference ? 'Disable inference' : 'Enable inference'}
                          </button>
                          <button type="button" className="text-button" disabled={busy} onClick={() => void toggleClass(w, 'tools')}>
                            {w.allow_remote_tools ? 'Disable tools' : 'Enable tools'}
                          </button>
                          <button type="button" className="text-button" disabled={busy} onClick={() => void revokeWorker(w)}>
                            Revoke worker
                          </button>
                        </>
                      ) : null}
                    </div>
                  </div>

                  {workerDiag ? (
                    <details
                      className="trace-events"
                      open
                      data-worker-diagnostics={w.worker_id}
                      data-diagnostic-status={workerDiag.overall_status}
                      style={{marginTop: '0.75rem'}}
                    >
                      <summary>
                        Connection diagnostics: <strong>{diagnosticStatusLabel(workerDiag.overall_status)}</strong> · {shortDate(workerDiag.created_at)}
                        {workerDiag.latency_ms !== null && workerDiag.latency_ms !== undefined ? ` (${workerDiag.latency_ms} ms)` : ''}
                      </summary>
                      <p className="muted">{workerDiag.summary}</p>
                      <ul className="plain-list" aria-label={`Diagnostic checks for ${w.name}`}>
                        {(workerDiag.checks ?? []).map(chk => (
                          <li key={chk.check_id} data-diagnostic-check={chk.check_id} data-check-status={chk.status}>
                            <strong>[{chk.status.toUpperCase()}] {chk.label}:</strong> {chk.summary}
                            {chk.remediation ? <div className="muted">Remediation: {chk.remediation}</div> : null}
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}
                </li>
              );
            })}
          </ol>
        ) : (
          <div className="empty">
            <h3>No remote workers configured yet.</h3>
            <p>All work currently runs on this computer. Add a user-owned Linux VPS, Google Cloud VM, or Azure VM above when you want laptop-off background execution.</p>
          </div>
        )}
      </section>

      <section className="work-area" aria-labelledby="remote-dispatch-heading">
        <div className="section-head">
          <h2 id="remote-dispatch-heading">Snapshot preview, fenced dispatch &amp; responsibility move</h2>
        </div>
        <div className="field-grid">
          <label htmlFor="dispatch-worker">
            Target enrolled worker
            <select id="dispatch-worker" value={selectedWorkerId} onChange={e => {setSelectedWorkerId(e.target.value); setPreviewSnapshot(null); setExcludedSources([]);}}>
              <option value="">Choose worker…</option>
              {workersList.map(w => (
                <option key={w.worker_id} value={w.worker_id}>
                  {formatWorkerTargetOption(w)} — {workerStatusLabel(w.status)}
                </option>
              ))}
            </select>
          </label>
          <label htmlFor="dispatch-project">
            Workspace project (optional snapshot scope)
            <select id="dispatch-project" value={dispatchProjectId} onChange={e => {setDispatchProjectId(e.target.value); setPreviewSnapshot(null); setExcludedSources([]);}}>
              <option value="">No workspace files (objective + approved memory only)</option>
              {workspaces.map(ws => (
                <option key={ws.project_id} value={ws.project_id}>
                  {ws.name}
                </option>
              ))}
            </select>
          </label>
          {folders.length ? (
            <label htmlFor="dispatch-folder">
              Folder scope
              <select id="dispatch-folder" value={dispatchFolderId} onChange={e => {setDispatchFolderId(e.target.value); setPreviewSnapshot(null); setExcludedSources([]);}}>
                <option value="">Project root</option>
                {folders.map(f => (
                  <option key={f.folder_id} value={f.folder_id}>
                    {f.relative_path}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label htmlFor="dispatch-lease">
            Execution lease (seconds)
            <input id="dispatch-lease" type="number" min={10} max={86400} value={dispatchLeaseSec} onChange={e => setDispatchLeaseSec(Number(e.target.value) || 300)} />
          </label>
          <label htmlFor="dispatch-objective" style={{gridColumn: '1 / -1'}}>
            Remote task objective
            <textarea id="dispatch-objective" rows={2} value={dispatchObjective} onChange={e => {setDispatchObjective(e.target.value); setPreviewSnapshot(null);}} placeholder="Describe the bounded work to run on the verified remote worker…" />
          </label>
        </div>
        <div className="job-actions" style={{marginTop: '0.5rem'}}>
          <label>
            <input type="checkbox" checked={dispatchUseTools} onChange={e => setDispatchUseTools(e.target.checked)} /> Request remote tools grant
          </label>
          <label>
            <input type="checkbox" checked={dispatchUseInference} onChange={e => setDispatchUseInference(e.target.checked)} /> Request remote inference grant
          </label>
          <button type="button" className="secondary" disabled={!native || busy || !dispatchGate.ok} onClick={() => void buildSnapshotPreview()}>
            Preview outbound snapshot
          </button>
          {previewSnapshot ? (
            <button type="button" className="primary" disabled={!native || busy || !dispatchGate.ok} onClick={() => void approveAndDispatch()}>
              Approve manifest {shortHash(previewSnapshot.manifest_sha256)} &amp; dispatch
            </button>
          ) : null}
        </div>
        {!dispatchGate.ok && dispatchGate.reason ? <p className="muted">{dispatchGate.reason}</p> : null}

        {previewSnapshot ? (
          <div className="job" style={{marginTop: '0.75rem'}} data-snapshot-preview={previewSnapshot.snapshot_id}>
            <h3>Approved snapshot preview ({previewSnapshot.byte_size} bytes)</h3>
            <p className="muted">
              Manifest SHA-256: <code>{previewSnapshot.manifest_sha256}</code> · Snapshot SHA-256: <code>{previewSnapshot.snapshot_sha256}</code>
            </p>
            <p>
              Included files ({snapFiles.length}) · Included memory facts ({snapMem.length})
            </p>
            {snapFiles.length ? (
              <ul className="plain-list" aria-label="Snapshot included files">
                {snapFiles.map(f => (
                  <li key={f.source_id} data-snapshot-file={f.source_id}>
                    <code>{f.relative_path}</code> <span className="muted">({f.byte_size} B · {shortHash(f.sha256)})</span>{' '}
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      data-snapshot-exclude={f.source_id}
                      onClick={() => toggleExcludedSource(f.source_id)}
                    >
                      Exclude
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
            {snapMem.length ? (
              <ul className="plain-list" aria-label="Snapshot included memory facts">
                {snapMem.map(m => (
                  <li key={m.source_id} data-snapshot-memory={m.source_id}>
                    <span>{m.summary}</span> <span className="muted">({shortHash(m.sha256)})</span>{' '}
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      data-snapshot-exclude={m.source_id}
                      onClick={() => toggleExcludedSource(m.source_id)}
                    >
                      Exclude
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
            {snapEx.length ? (
              <div className="muted">
                <p>Excluded items ({snapEx.length}):</p>
                <ul className="plain-list" aria-label="Snapshot excluded items">
                  {snapEx.map(ex => (
                    <li key={ex.source_id} data-snapshot-excluded={ex.source_id}>
                      <span>{ex.label} [{ex.reason}]</span>{' '}
                      {ex.reason === 'owner_excluded' ? (
                        <button
                          type="button"
                          className="text-button"
                          disabled={busy}
                          data-snapshot-reinclude={ex.source_id}
                          onClick={() => toggleExcludedSource(ex.source_id)}
                        >
                          Include again
                        </button>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}

        {responsibilities.length ? (
          <div className="job-actions" style={{marginTop: '0.75rem'}}>
            <label htmlFor="move-resp">
              Move persistent responsibility to worker:{' '}
              <select id="move-resp" value={moveRespId} onChange={e => setMoveRespId(e.target.value)}>
                <option value="">Choose responsibility…</option>
                {responsibilities.map(r => (
                  <option key={r.responsibility_id} value={r.responsibility_id}>
                    {r.name} ({r.state} · {r.execution_target})
                  </option>
                ))}
              </select>
            </label>
            <button type="button" className="secondary" disabled={!native || busy || !moveRespId || !dispatchGate.ok} onClick={() => void moveResponsibilityToWorker()}>
              Checkpoint &amp; move to worker
            </button>
          </div>
        ) : null}
      </section>

      {dispatchesList.length ? (
        <section className="work-area" aria-labelledby="dispatches-heading">
          <div className="section-head">
            <h2 id="dispatches-heading">Remote dispatches &amp; fencing state</h2>
          </div>
          <ol className="jobs" aria-label="Remote dispatches">
            {dispatchesList.map(d => (
              <li key={d.dispatch_id} className="job">
                <div className="job-top">
                  <div>
                    <h3>
                      {d.objective.slice(0, 72)} <span className="job-id">fence #{d.fencing_token}</span>
                    </h3>
                    <p className="job-status">
                      {describeDispatchCancelState(d)} · submission={d.submission_state} · owner={d.owner_location} · {shortDate(d.updated_at)}
                    </p>
                    {d.output_summary ? <p>{d.output_summary}</p> : null}
                    {d.missing_dependency ? <p className="job-error">Waiting on laptop dependency: {d.missing_dependency}</p> : null}
                    {d.error ? <p className="job-error">{d.error}</p> : null}
                  </div>
                  <div className="job-actions">
                    {onOpenTrace ? (
                      <button type="button" className="text-button" onClick={() => onOpenTrace(d.session_id)}>
                        View trace
                      </button>
                    ) : null}
                    {needsDispatchReconciliation(d) ? (
                      <button
                        type="button"
                        className="secondary"
                        disabled={busy}
                        data-dispatch-reconcile={d.dispatch_id}
                        onClick={() => void reconcileDispatch(d)}
                      >
                        Reconcile handoff
                      </button>
                    ) : null}
                    {!['succeeded', 'failed', 'cancelled', 'lease_expired'].includes(d.remote_status) ? (
                      <button type="button" className="secondary" disabled={busy} onClick={() => void cancelDispatch(d)}>
                        Cancel remote work
                      </button>
                    ) : null}
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </section>
      ) : null}

      {changesetsList.length ? (
        <section className="work-area" aria-labelledby="changesets-heading">
          <div className="section-head">
            <h2 id="changesets-heading">Synced remote changesets &amp; conflict review</h2>
          </div>
          <ol className="jobs" aria-label="Remote changesets">
            {changesetsList.map(cs => (
              <li key={cs.changeset_id} className="job">
                <div className="job-top">
                  <div>
                    <h3>
                      <code>{cs.relative_path}</code>{' '}
                      <span className="job-id">{cs.conflict_status === 'conflict_local_modified' ? 'LOCAL CONFLICT' : 'clean'}</span>
                    </h3>
                    <p className="job-status">
                      Resolution: {cs.resolution_state} · base {shortHash(cs.base_sha256 ?? '')} → remote {shortHash(cs.remote_after_sha256)}
                    </p>
                    <pre style={{maxHeight: '10rem', overflow: 'auto', fontSize: '0.8rem'}}>{cs.diff}</pre>
                  </div>
                  {cs.resolution_state === 'pending_review' ? (
                    <div className="job-actions">
                      <button type="button" className="primary" disabled={busy} onClick={() => void resolveChangeset(cs, 'apply_remote')}>
                        Apply remote change
                      </button>
                      <button type="button" className="secondary" disabled={busy} onClick={() => void resolveChangeset(cs, 'keep_local')}>
                        Keep local file
                      </button>
                      <button type="button" className="text-button" disabled={busy} onClick={() => void resolveChangeset(cs, 'dismiss')}>
                        Dismiss
                      </button>
                    </div>
                  ) : null}
                </div>
              </li>
            ))}
          </ol>
        </section>
      ) : null}
    </div>
  );
}
