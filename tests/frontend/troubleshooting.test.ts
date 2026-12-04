import test from 'node:test';
import assert from 'node:assert/strict';
import {safeLinkDisplay} from '../../apps/desktop/src/markdown.ts';
import {
  buildGlobalStatusSummary,
  buildTroubleshootingChecks,
} from '../../apps/desktop/src/troubleshooting_helpers.ts';

test('safeLinkDisplay blocks executable and local-file link schemes while preserving benign references', () => {
  assert.equal(safeLinkDisplay('notes/plan.md'), 'notes/plan.md');
  assert.equal(safeLinkDisplay('https://example.com/docs'), 'https://example.com/docs');
  assert.equal(safeLinkDisplay('javascript:alert(1)'), 'unsafe link scheme blocked');
  assert.equal(safeLinkDisplay('  JaVaScRiPt:alert(1)'), 'unsafe link scheme blocked');
  assert.equal(safeLinkDisplay('\u0000javascript:void(0)'), 'unsafe link scheme blocked');
  assert.equal(safeLinkDisplay('vbscript:msgbox("x")'), 'unsafe link scheme blocked');
  assert.equal(safeLinkDisplay('data:text/html,<script>alert(1)</script>'), 'unsafe link scheme blocked');
  assert.equal(safeLinkDisplay('file:///etc/passwd'), 'unsafe link scheme blocked');
});

test('buildGlobalStatusSummary reflects privacy mode, engine state, and pending attention counts coherently', () => {
  const onRequest = buildGlobalStatusSummary({
    sourceAccess: 'on_request',
    modelReady: true,
    serviceConnected: true,
    backgroundService: 'enabled',
    waitingProposals: 2,
    pendingToolApprovals: 1,
    uncertainToolCalls: 1,
    reconcileFolders: 3,
    activeExternalGrants: 1,
    workerAttention: 2,
  });
  assert.equal(onRequest.strictLocal, false);
  assert.equal(onRequest.privacyLabel, 'Local-first · External on request');
  assert.equal(onRequest.engineReady, true);
  assert.equal(onRequest.engineLabel, 'Local model ready');
  assert.equal(onRequest.backgroundService, true);
  assert.deepEqual(
    onRequest.attentionItems.map(i => [i.key, i.label, i.targetView]),
    [
      ['memory', '2 memory proposals', 'memory'],
      ['tools', '2 tool checks waiting', 'tools'],
      ['projects', '3 folder decisions', 'projects'],
      ['external', '1 external grant active', 'engine'],
      ['workers', '2 remote handoffs need review', 'workers'],
    ],
  );

  const strictOffline = buildGlobalStatusSummary({
    sourceAccess: 'strict_local',
    modelReady: false,
    serviceConnected: false,
    backgroundService: 'off',
    activeExternalGrants: 2,
  });
  assert.equal(strictOffline.strictLocal, true);
  assert.equal(strictOffline.privacyLabel, 'Strict local');
  assert.equal(strictOffline.engineReady, false);
  assert.equal(strictOffline.engineLabel, 'Service offline');
  assert.equal(strictOffline.backgroundService, false);
  assert.equal(strictOffline.attentionItems.length, 0);
});

test('buildTroubleshootingChecks classifies local engine, strict local, sandbox, quota, and worker recovery states', () => {
  const healthy = buildTroubleshootingChecks({
    serviceConnected: true,
    runtimeState: 'ready',
    activeModel: 'qwen3:1.7b',
    onboardingCompleted: true,
    sourceAccess: 'on_request',
    shellAvailable: true,
    harnessAvailable: true,
    browserAvailable: true,
    providerCount: 2,
    failedProviders: 0,
    nearCapProviders: 0,
    activeExternalGrants: 1,
    workerCount: 1,
    impostorOrIncompatibleWorkers: 0,
    uncertainDispatches: 0,
    heldConflicts: 0,
  });
  assert.equal(healthy.length, 5);
  assert.ok(healthy.every(c => c.status === 'ok'));

  const degraded = buildTroubleshootingChecks({
    serviceConnected: true,
    runtimeState: 'stopped',
    onboardingCompleted: false,
    sourceAccess: 'strict_local',
    shellAvailable: false,
    shellReason: 'bwrap missing',
    harnessAvailable: true,
    browserAvailable: false,
    providerCount: 1,
    workerCount: 1,
    impostorOrIncompatibleWorkers: 1,
    uncertainDispatches: 1,
    heldConflicts: 1,
  });
  const byId = Object.fromEntries(degraded.map(c => [c.id, c]));
  assert.equal(byId.local_engine.status, 'attention');
  assert.equal(byId.local_engine.targetView, 'setup');
  assert.equal(byId.privacy_mode.status, 'blocked');
  assert.equal(byId.linux_sandbox.status, 'attention');
  assert.match(byId.linux_sandbox.detail, /bwrap missing/);
  assert.equal(byId.external_providers.status, 'blocked');
  assert.equal(byId.cloud_workers.status, 'attention');
  assert.match(byId.cloud_workers.summary, /impostor|mismatch/);
  assert.match(byId.cloud_workers.summary, /uncertain dispatch/);
  assert.match(byId.cloud_workers.summary, /conflict/);
});
