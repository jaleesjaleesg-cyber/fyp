import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {
  formatAgentNavBadge,
  groupRunsByParent,
  intersectAllowedTools,
  isAgentSlashCommand,
  isExternalSlashCommand,
  isSlashCommand,
  responsibilityStateLabel,
} from '../../apps/desktop/src/agent_helpers.ts';

test('slash command classifiers detect /agent and /stop all without misclassifying regular chat', () => {
  assert.equal(isAgentSlashCommand('/agent'), true);
  assert.equal(isAgentSlashCommand('  /agent status  '), true);
  assert.equal(isAgentSlashCommand('/agent start resp_123'), true);
  assert.equal(isAgentSlashCommand('/stop all'), true);
  assert.equal(isAgentSlashCommand(' /stop all now '), true);
  assert.equal(isAgentSlashCommand('/agents'), false);
  assert.equal(isAgentSlashCommand('/stop'), false);
  assert.equal(isAgentSlashCommand('Please run /agent status'), false);

  assert.equal(isExternalSlashCommand('/mode local'), true);
  assert.equal(isExternalSlashCommand('/external status'), true);
  assert.equal(isSlashCommand('/stop all'), true);
  assert.equal(isSlashCommand('/external'), true);
  assert.equal(isSlashCommand('hello world'), false);
});

test('groupRunsByParent separates top-level responsibility runs from bounded child jobs', () => {
  const runs = [
    {run_id: 'run_top_2', parent_run_id: null},
    {run_id: 'run_child_1a', parent_run_id: 'run_top_1'},
    {run_id: 'run_top_1', parent_run_id: null},
    {run_id: 'run_child_1b', parent_run_id: 'run_top_1'},
  ];
  const {topRuns, childrenByParent} = groupRunsByParent(runs);
  assert.deepEqual(topRuns.map(r => r.run_id), ['run_top_2', 'run_top_1']);
  assert.deepEqual(
    (childrenByParent.get('run_top_1') ?? []).map(r => r.run_id),
    ['run_child_1a', 'run_child_1b'],
  );
  assert.equal(childrenByParent.get('run_top_2'), undefined);
});

test('navigation badge prioritizes unread notifications, then active/waiting count, then total drafts', () => {
  assert.equal(
    formatAgentNavBadge({
      unread_notifications: 3,
      responsibilities: [{} as any],
      service: {active_responsibilities: 1, waiting_responsibilities: 1},
    }),
    '3 new',
  );
  assert.equal(
    formatAgentNavBadge({
      unread_notifications: 0,
      responsibilities: [{} as any, {} as any],
      service: {active_responsibilities: 1, waiting_responsibilities: 2},
    }),
    '3 on',
  );
  assert.equal(
    formatAgentNavBadge({
      unread_notifications: 0,
      responsibilities: [{} as any, {} as any],
      service: {active_responsibilities: 0, waiting_responsibilities: 0},
    }),
    '2',
  );
  assert.equal(
    formatAgentNavBadge({
      unread_notifications: 0,
      responsibilities: [],
      service: {active_responsibilities: 0, waiting_responsibilities: 0},
    }),
    '—',
  );
});

test('responsibility state labels and child tool intersection remain honest and non-widening', () => {
  assert.equal(responsibilityStateLabel('draft'), 'Draft (inactive)');
  assert.equal(responsibilityStateLabel('needs_input'), 'Needs owner input');
  assert.equal(responsibilityStateLabel('paused'), 'Paused');
  assert.equal(responsibilityStateLabel('custom_future'), 'custom_future');
  assert.deepEqual(
    intersectAllowedTools(['files.list', 'files.read'], ['files.read', 'shell.run', 'files.read']),
    ['files.read'],
  );
});
