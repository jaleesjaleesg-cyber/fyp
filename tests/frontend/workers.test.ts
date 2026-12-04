import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {
  canDispatchToWorker,
  describeDispatchCancelState,
  formatWorkerNavBadge,
  isWorkerSlashCommand,
  summarizeExecutionClasses,
  workerQualificationLabel,
  workerStatusLabel,
} from '../../apps/desktop/src/workers_helpers.ts';
import {isSlashCommand} from '../../apps/desktop/src/agent_helpers.ts';

test('worker slash command classifier recognizes /worker and /remote without misclassifying regular chat', () => {
  assert.equal(isWorkerSlashCommand('/worker'), true);
  assert.equal(isWorkerSlashCommand('  /worker list  '), true);
  assert.equal(isWorkerSlashCommand('/worker set vps1 --allow-tools true'), true);
  assert.equal(isWorkerSlashCommand('/remote status'), true);
  assert.equal(isWorkerSlashCommand('/workers'), false);
  assert.equal(isWorkerSlashCommand('Can we use /worker list?'), false);
  assert.equal(isSlashCommand('/worker status'), true);
  assert.equal(isSlashCommand('/remote sync vps1'), true);
});

test('worker nav badge prioritizes unresolved local-vs-remote conflicts, then active dispatches, then enrolled workers', () => {
  assert.equal(
    formatWorkerNavBadge({
      workers: [{status: 'enrolled'} as any],
      dispatches: [{remote_status: 'running'} as any],
      changesets: [{conflict_status: 'conflict_local_modified', resolution_state: 'pending_review'} as any],
    }),
    '1 conflict',
  );
  assert.equal(
    formatWorkerNavBadge({
      workers: [{status: 'enrolled'} as any],
      dispatches: [{remote_status: 'running'} as any, {remote_status: 'succeeded'} as any],
      changesets: [{conflict_status: 'clean', resolution_state: 'applied'} as any],
    }),
    '1 run',
  );
  assert.equal(
    formatWorkerNavBadge({
      workers: [{status: 'enrolled'} as any, {status: 'draft'} as any],
      dispatches: [],
      changesets: [],
    }),
    '1 on',
  );
  assert.equal(formatWorkerNavBadge({workers: [], dispatches: [], changesets: []}), '—');
});

test('execution class summaries and dispatch gating enforce R12, strict_local, impostor, incompatible, and revoked states', () => {
  assert.equal(
    summarizeExecutionClasses({allow_remote_inference: false, allow_remote_tools: false}),
    'Both execution classes off (observation/enroll only)',
  );
  assert.equal(
    summarizeExecutionClasses({allow_remote_inference: true, allow_remote_tools: false}),
    'Remote inference only (tools off)',
  );
  assert.equal(
    summarizeExecutionClasses({allow_remote_inference: false, allow_remote_tools: true}),
    'Remote tools only (inference off)',
  );
  assert.equal(
    summarizeExecutionClasses({allow_remote_inference: true, allow_remote_tools: true}),
    'Inference + tools enabled',
  );

  assert.equal(canDispatchToWorker({status: 'enrolled', qualification: 'verified_m7'}, false).ok, true);
  assert.equal(canDispatchToWorker({status: 'enrolled', qualification: 'pending_m8_verification'}, false).ok, false);
  assert.equal(canDispatchToWorker({status: 'enrolled'}, true).ok, false);
  assert.equal(canDispatchToWorker({status: 'revoked'}, false).ok, false);
  assert.equal(canDispatchToWorker({status: 'impostor_detected'}, false).ok, false);
  assert.equal(canDispatchToWorker({status: 'incompatible'}, false).ok, false);
  assert.equal(canDispatchToWorker({status: 'draft'}, false).ok, false);

  assert.equal(workerStatusLabel('impostor_detected'), 'Impostor / pin mismatch refused');
  assert.match(workerQualificationLabel('pending_m8_verification'), /M8/);
  assert.match(
    describeDispatchCancelState({cancel_state: 'cancel_requested_pending_ack', remote_status: 'running'}),
    /awaiting remote worker ack or lease expiry/,
  );
});

test('dispatch reconciliation gate and remote-copy deletion disclosures stay honest across offline states', async () => {
  const {needsDispatchReconciliation, remoteCopiesDisclosure} = await import('../../apps/desktop/src/workers_helpers.ts');
  const {deletionSummary} = await import('../../apps/desktop/src/management.ts');

  assert.equal(needsDispatchReconciliation({submission_state: 'ack_uncertain', remote_status: 'needs_reconciliation'}), true);
  assert.equal(needsDispatchReconciliation({submission_state: 'intent_committed', remote_status: 'queued'}), true);
  assert.equal(needsDispatchReconciliation({submission_state: 'acknowledged', remote_status: 'running'}), false);
  assert.equal(needsDispatchReconciliation({submission_state: 'acknowledged', remote_status: 'succeeded'}), false);

  assert.match(remoteCopiesDisclosure('none'), /only on this device/);
  assert.equal(remoteCopiesDisclosure('active').includes('only on this device'), false);
  assert.match(remoteCopiesDisclosure('active'), /queues remote worker erasure/);
  assert.equal(remoteCopiesDisclosure('pending_deletion_ack').includes('only on this device'), false);
  assert.match(remoteCopiesDisclosure('pending_deletion_ack'), /pending deletion purges queued/);

  assert.match(
    deletionSummary({
      target_type: 'session',
      reason: 'owner_request',
      erased: {messages: 1, events: 3},
      remote_sync_state: 'pending_remote_ack',
    }),
    /Remote worker purge is queued until the worker reconnects/,
  );
  assert.match(
    deletionSummary({
      target_type: 'conversation',
      reason: 'owner_request',
      erased: {messages: 2, events: 4},
      remote_sync_state: 'acknowledged',
    }),
    /Remote worker copies were also purged/,
  );
});

test('M8 cloud VM profile readiness, enrollment/dispatch gates, and live verification labels stay honest', async () => {
  const {
    canEnrollWorker,
    diagnosticStatusLabel,
    isWorkerProfileReady,
    workerLiveVerificationLabel,
  } = await import('../../apps/desktop/src/workers_helpers.ts');

  // Linux VPS is always profile-ready; cloud VM profiles require explicit M8 configuration
  assert.equal(isWorkerProfileReady({profile_kind: 'vps', qualification: 'verified_m7'}), true);
  assert.equal(
    isWorkerProfileReady({profile_kind: 'gcp_vm', qualification: 'pending_m8_verification', profile_configured: false}),
    false,
  );
  assert.equal(
    isWorkerProfileReady({profile_kind: 'gcp_vm', qualification: 'pending_m8_verification', profile_configured: true}),
    true,
  );
  assert.equal(
    isWorkerProfileReady({profile_kind: 'azure_vm', qualification: 'pending_m8_verification', profile_configured: true}),
    true,
  );

  // Enrollment gate blocks strict_local, revoked, and unconfigured M8 cloud profiles
  assert.equal(
    canEnrollWorker({status: 'draft', profile_kind: 'gcp_vm', qualification: 'pending_m8_verification', profile_configured: false}, false).ok,
    false,
  );
  assert.equal(
    canEnrollWorker({status: 'draft', profile_kind: 'gcp_vm', qualification: 'pending_m8_verification', profile_configured: true}, false).ok,
    true,
  );
  assert.equal(
    canEnrollWorker({status: 'draft', profile_kind: 'azure_vm', qualification: 'pending_m8_verification', profile_configured: true}, true).ok,
    false,
  );
  assert.equal(
    canEnrollWorker({status: 'revoked', profile_kind: 'vps', qualification: 'verified_m7', profile_configured: true}, false).ok,
    false,
  );

  // Dispatch gate permits enrolled + configured M8 cloud VM profiles while keeping live-VM status distinct
  assert.equal(
    canDispatchToWorker(
      {status: 'enrolled', profile_kind: 'azure_vm', qualification: 'pending_m8_verification', profile_configured: true},
      false,
    ).ok,
    true,
  );

  assert.equal(
    workerLiveVerificationLabel({profile_kind: 'gcp_vm', profile_configured: false, live_verification_status: 'pending_live_vm'}),
    'Cloud VM profile unconfigured',
  );
  assert.equal(
    workerLiveVerificationLabel({profile_kind: 'azure_vm', profile_configured: true, live_verification_status: 'pending_live_vm'}),
    'Profile configured · pending live cloud VM verification',
  );
  assert.equal(
    workerLiveVerificationLabel({profile_kind: 'azure_vm', profile_configured: true, live_verification_status: 'verified_live_cloud_vm'}),
    'Live cloud VM verified',
  );
  assert.equal(
    workerLiveVerificationLabel({profile_kind: 'vps', profile_configured: true, live_verification_status: 'verified_live_vps'}),
    'Live VPS verified',
  );

  assert.equal(diagnosticStatusLabel(null), 'Not diagnosed yet');
  assert.equal(diagnosticStatusLabel('healthy'), 'Healthy');
  assert.match(diagnosticStatusLabel('incompatible'), /hypervisor/);
});

test('M8 target selection options and cleanup summaries distinguish VPS vs cloud VMs and pending transfers', async () => {
  const {
    eligibleRemoteMoveWorkers,
    formatWorkerTargetOption,
    summarizeWorkerCleanup,
    workerNeedsCleanupAttention,
  } = await import('../../apps/desktop/src/workers_helpers.ts');

  const vpsEnrolledTools = {
    worker_id: 'w_vps',
    name: 'Ubuntu VPS',
    status: 'enrolled',
    profile_kind: 'vps',
    qualification: 'verified_m7',
    profile_configured: true,
    live_verification_status: 'verified_live_vps',
    allow_remote_tools: true,
    allow_remote_inference: false,
  } as any;
  const gcpConfiguredEnrolled = {
    worker_id: 'w_gcp',
    name: 'GCE Worker',
    status: 'enrolled',
    profile_kind: 'gcp_vm',
    qualification: 'pending_m8_verification',
    profile_configured: true,
    live_verification_status: 'pending_live_vm',
    allow_remote_tools: true,
    allow_remote_inference: true,
  } as any;
  const azureNoExecClass = {
    worker_id: 'w_az_off',
    name: 'Azure Observe Only',
    status: 'enrolled',
    profile_kind: 'azure_vm',
    qualification: 'pending_m8_verification',
    profile_configured: true,
    live_verification_status: 'pending_live_vm',
    allow_remote_tools: false,
    allow_remote_inference: false,
  } as any;
  const gcpUnconfigured = {
    worker_id: 'w_gcp_unconf',
    name: 'GCE Draft',
    status: 'enrolled',
    profile_kind: 'gcp_vm',
    qualification: 'pending_m8_verification',
    profile_configured: false,
    live_verification_status: 'pending_live_vm',
    allow_remote_tools: true,
    allow_remote_inference: false,
  } as any;

  const eligible = eligibleRemoteMoveWorkers(
    [vpsEnrolledTools, gcpConfiguredEnrolled, azureNoExecClass, gcpUnconfigured],
    false,
  );
  assert.deepEqual(eligible.map(w => w.worker_id), ['w_vps', 'w_gcp']);
  assert.deepEqual(eligibleRemoteMoveWorkers([vpsEnrolledTools, gcpConfiguredEnrolled], true), []);

  assert.match(formatWorkerTargetOption(vpsEnrolledTools), /Linux VPS · live VPS verified · Remote tools only/);
  assert.match(formatWorkerTargetOption(gcpConfiguredEnrolled), /GCP VM · pending live VM · Inference \+ tools enabled/);

  assert.equal(workerNeedsCleanupAttention(null), false);
  assert.equal(workerNeedsCleanupAttention({active_owned_tasks: 1, pending_transfers: 0}), false);
  assert.equal(workerNeedsCleanupAttention({active_owned_tasks: 0, pending_deletion_purges: 1}), true);
  assert.match(summarizeWorkerCleanup(null), /clean state/);
  assert.match(
    summarizeWorkerCleanup({
      active_owned_tasks: 2,
      pending_transfers: 1,
      conflict_changesets: 1,
      pending_cancellations: 1,
      pending_deletion_purges: 2,
      failed_dispatches: 1,
    }),
    /2 active owned · 1 pending transfer\(s\) · 1 conflict\(s\) · 1 cancel pending ack · 2 deletion purge\(s\) queued · 1 failed/,
  );
});

