import type {
  OverallStatus as WorkerDiagnosticOverallStatus,
  RemoteDispatchRecord,
  RemoteWorkerRecord,
  WorkerCleanupSummary,
  WorkersOverview,
} from './generated/contracts';

export const WORKER_STATUS_LABEL: Record<string, string> = {
  draft: 'Saved (not enrolled)',
  enrolled: 'Enrolled & verified',
  unreachable: 'Unreachable',
  incompatible: 'Incompatible protocol / provider',
  impostor_detected: 'Impostor / pin mismatch refused',
  revoked: 'Revoked',
};

export const WORKER_QUALIFICATION_LABEL: Record<string, string> = {
  verified_m7: 'Verified in M7 (Linux VPS)',
  pending_m8_verification: 'M8 cloud VM profile · pending live VM target',
};

export const WORKER_LIVE_VERIFICATION_LABEL: Record<string, string> = {
  verified_live_vps: 'Live VPS verified',
  verified_live_cloud_vm: 'Live cloud VM verified',
  pending_live_vm: 'Profile configured · pending live cloud VM verification',
};

export const DIAGNOSTIC_STATUS_LABEL: Record<WorkerDiagnosticOverallStatus, string> = {
  healthy: 'Healthy',
  degraded: 'Degraded (actionable warnings)',
  blocked: 'Blocked by local policy or missing profile config',
  unreachable: 'Unreachable over network/tunnel',
  impostor_detected: 'Impostor or pin mismatch refused',
  incompatible: 'Incompatible protocol or cloud hypervisor',
};

export const DISPATCH_STATUS_LABEL: Record<string, string> = {
  queued: 'Queued on worker',
  leased: 'Leased to worker',
  running: 'Running independently',
  waiting_input: 'Waiting on laptop/owner input',
  checkpointed: 'Checkpointed',
  succeeded: 'Succeeded',
  failed: 'Failed',
  cancelled: 'Cancelled',
  lease_expired: 'Lease expired (stopped)',
  needs_reconciliation: 'Needs reconciliation',
};

export function workerStatusLabel(status: string): string {
  return WORKER_STATUS_LABEL[status] ?? status;
}

export function workerQualificationLabel(qualification: string): string {
  return WORKER_QUALIFICATION_LABEL[qualification] ?? qualification;
}

export function workerLiveVerificationLabel(
  worker: Pick<RemoteWorkerRecord, 'live_verification_status' | 'profile_configured' | 'profile_kind'>,
): string {
  if (worker.profile_kind !== 'vps' && !worker.profile_configured) {
    return 'Cloud VM profile unconfigured';
  }
  const status = worker.live_verification_status ?? (worker.profile_kind === 'vps' ? 'verified_live_vps' : 'pending_live_vm');
  return WORKER_LIVE_VERIFICATION_LABEL[status] ?? status;
}

export function diagnosticStatusLabel(status: WorkerDiagnosticOverallStatus | string | null | undefined): string {
  if (!status) return 'Not diagnosed yet';
  return (DIAGNOSTIC_STATUS_LABEL as Record<string, string>)[status] ?? status;
}

export function dispatchStatusLabel(status: string): string {
  return DISPATCH_STATUS_LABEL[status] ?? status;
}

export function isWorkerSlashCommand(text: string): boolean {
  const s = text.trim();
  return s === '/worker' || s.startsWith('/worker ') || s === '/remote' || s.startsWith('/remote ');
}

export function formatWorkerNavBadge(
  overview: Pick<WorkersOverview, 'workers' | 'dispatches' | 'changesets'>,
): string {
  const changesets = overview.changesets ?? [];
  const dispatches = overview.dispatches ?? [];
  const workers = overview.workers ?? [];
  const unresolvedConflicts = changesets.filter(
    c => c.conflict_status === 'conflict_local_modified' && c.resolution_state === 'pending_review',
  ).length;
  if (unresolvedConflicts > 0) return `${unresolvedConflicts} conflict`;
  const activeDispatches = dispatches.filter(d =>
    ['queued', 'leased', 'running', 'waiting_input', 'checkpointed', 'needs_reconciliation'].includes(d.remote_status),
  ).length;
  if (activeDispatches > 0) return `${activeDispatches} run`;
  const enrolledCount = workers.filter(w => w.status === 'enrolled').length;
  if (enrolledCount > 0) return `${enrolledCount} on`;
  if (workers.length > 0) return String(workers.length);
  return '—';
}

export function summarizeExecutionClasses(
  worker: Pick<RemoteWorkerRecord, 'allow_remote_inference' | 'allow_remote_tools'>,
): string {
  if (worker.allow_remote_inference && worker.allow_remote_tools) {
    return 'Inference + tools enabled';
  }
  if (worker.allow_remote_inference) {
    return 'Remote inference only (tools off)';
  }
  if (worker.allow_remote_tools) {
    return 'Remote tools only (inference off)';
  }
  return 'Both execution classes off (observation/enroll only)';
}

export function isWorkerProfileReady(
  worker: {qualification?: string; profile_kind?: string; profile_configured?: boolean},
): boolean {
  if (worker.profile_kind === 'vps') return true;
  if (worker.qualification === 'pending_m8_verification') {
    return worker.profile_configured === true;
  }
  if (worker.profile_configured === false) return false;
  return true;
}

export function canEnrollWorker(
  worker: Pick<RemoteWorkerRecord, 'status'> & {
    qualification?: string;
    profile_kind?: string;
    profile_configured?: boolean;
  },
  strictLocal: boolean,
): {ok: boolean; reason: string | null} {
  if (strictLocal) {
    return {ok: false, reason: 'Strict local mode is active; switch source access to on-request before enrolling a worker.'};
  }
  if (worker.status === 'revoked') {
    return {ok: false, reason: 'Worker has been revoked by the owner.'};
  }
  if (!isWorkerProfileReady(worker)) {
    return {
      ok: false,
      reason: 'Complete required cloud VM provider fields (zone/instance or region/VM name + budget acknowledgement) before enrollment.',
    };
  }
  return {ok: true, reason: null};
}

export function canDispatchToWorker(
  worker: Pick<RemoteWorkerRecord, 'status'> & {
    qualification?: string;
    profile_kind?: string;
    profile_configured?: boolean;
  },
  strictLocal: boolean,
): {ok: boolean; reason: string | null} {
  if (strictLocal) {
    return {ok: false, reason: 'Strict local mode is active; switch source access to on-request before remote dispatch.'};
  }
  if (!isWorkerProfileReady(worker)) {
    return {
      ok: false,
      reason: 'Cloud VM profile requires Milestone 8 provider configuration (zone/instance or region/VM name and budget acknowledgement) before dispatch.',
    };
  }
  if (worker.status === 'revoked') {
    return {ok: false, reason: 'Worker has been revoked by the owner.'};
  }
  if (worker.status === 'impostor_detected') {
    return {ok: false, reason: 'Worker failed host/TLS or mutual HMAC identity verification and is quarantined.'};
  }
  if (worker.status === 'incompatible') {
    return {ok: false, reason: 'Worker protocol or attested cloud hypervisor is incompatible with this profile.'};
  }
  if (worker.status !== 'enrolled') {
    return {ok: false, reason: 'Enroll and verify the worker before dispatching remote work.'};
  }
  return {ok: true, reason: null};
}

export function eligibleRemoteMoveWorkers(
  workers: RemoteWorkerRecord[],
  strictLocal: boolean,
): RemoteWorkerRecord[] {
  return workers.filter(w => canDispatchToWorker(w, strictLocal).ok && (w.allow_remote_tools || w.allow_remote_inference));
}

export function formatWorkerTargetOption(worker: RemoteWorkerRecord): string {
  const kindLabel =
    worker.profile_kind === 'gcp_vm' ? 'GCP VM' : worker.profile_kind === 'azure_vm' ? 'Azure VM' : 'Linux VPS';
  const liveLabel =
    worker.live_verification_status === 'verified_live_vps'
      ? 'live VPS verified'
      : worker.live_verification_status === 'verified_live_cloud_vm'
        ? 'live cloud VM verified'
        : 'pending live VM';
  return `${worker.name} (${kindLabel} · ${liveLabel} · ${summarizeExecutionClasses(worker)})`;
}

export function workerNeedsCleanupAttention(cleanup?: Partial<WorkerCleanupSummary> | null): boolean {
  if (!cleanup) return false;
  return (
    (cleanup.pending_transfers ?? 0) > 0 ||
    (cleanup.conflict_changesets ?? 0) > 0 ||
    (cleanup.pending_cancellations ?? 0) > 0 ||
    (cleanup.pending_deletion_purges ?? 0) > 0 ||
    (cleanup.failed_dispatches ?? 0) > 0
  );
}

export function summarizeWorkerCleanup(cleanup?: Partial<WorkerCleanupSummary> | null): string {
  if (!cleanup) return '0 active tasks · clean state';
  const parts: string[] = [`${cleanup.active_owned_tasks ?? 0} active owned`];
  if ((cleanup.pending_transfers ?? 0) > 0) parts.push(`${cleanup.pending_transfers} pending transfer(s)`);
  if ((cleanup.conflict_changesets ?? 0) > 0) parts.push(`${cleanup.conflict_changesets} conflict(s)`);
  else if ((cleanup.unmerged_changesets ?? 0) > 0) parts.push(`${cleanup.unmerged_changesets} pending changeset(s)`);
  if ((cleanup.pending_cancellations ?? 0) > 0) parts.push(`${cleanup.pending_cancellations} cancel pending ack`);
  if ((cleanup.pending_deletion_purges ?? 0) > 0) parts.push(`${cleanup.pending_deletion_purges} deletion purge(s) queued`);
  if ((cleanup.failed_dispatches ?? 0) > 0) parts.push(`${cleanup.failed_dispatches} failed`);
  if (parts.length === 1) parts.push('0 pending transfers/conflicts/purges');
  return parts.join(' · ');
}

export function describeDispatchCancelState(dispatch: Pick<RemoteDispatchRecord, 'cancel_state' | 'remote_status'>): string {
  if (dispatch.cancel_state === 'cancel_requested_pending_ack') {
    return 'Cancel requested locally · awaiting remote worker ack or lease expiry';
  }
  if (dispatch.cancel_state === 'confirmed_cancelled') {
    return 'Cancellation confirmed by remote worker';
  }
  if (dispatch.cancel_state === 'lease_expired' || dispatch.remote_status === 'lease_expired') {
    return 'Execution lease expired on worker';
  }
  return dispatchStatusLabel(dispatch.remote_status);
}

export function needsDispatchReconciliation(
  dispatch: Pick<RemoteDispatchRecord, 'submission_state' | 'remote_status'>,
): boolean {
  return (
    dispatch.submission_state === 'ack_uncertain' ||
    dispatch.submission_state === 'intent_committed' ||
    dispatch.remote_status === 'needs_reconciliation'
  );
}

export function remoteCopiesDisclosure(
  remoteCopies: 'none' | 'active' | 'pending_deletion_ack' | string | null | undefined,
): string {
  if (remoteCopies === 'pending_deletion_ack') {
    return 'One or more user-owned remote workers still have pending deletion purges queued until they reconnect and acknowledge erasure.';
  }
  if (remoteCopies === 'active') {
    return 'Approved snapshots or dispatches exist on user-owned remote workers; deleting a session or conversation queues remote worker erasure.';
  }
  return 'Your data is kept only on this device, so no other copies are waiting to be deleted.';
}

