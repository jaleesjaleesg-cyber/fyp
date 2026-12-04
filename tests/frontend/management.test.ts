import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {folderState, needsDecision, reconcileChoices, parseReference, trustLabel, extractionLabel, canRetryExtraction, deletionSummary, fileSize,
  toolStatusLabel, toolEffectLabel, toolFacts, toolResultText, changesetLabel, errorGuidance, configurationSummary} from '../../apps/desktop/src/management.ts';

const base = {relative_path: 'docs', status: 'eligible', projection_status: 'current'};
const id = '01234567-89ab-7cde-8f01-23456789abcd';

test('a moved folder recommends keeping its history, a copy recommends a separate identity', () => {
  const moved = reconcileChoices({...base, relative_path: 'chapters', status: 'reconcile_needed', conflict_source_folder_id: id,
    conflict_source_relative_path: 'drafts', suggested_resolution: 'confirm_rename'});
  assert.equal(moved.choices[0].action, 'confirm_rename');
  assert.equal(moved.choices[0].recommended, true);
  assert.equal(moved.choices[0].source_folder_id, id);
  assert.match(moved.explanation, /renamed or moved/);
  const copied = reconcileChoices({...base, relative_path: 'copy', status: 'reconcile_needed', conflict_source_folder_id: id,
    conflict_source_relative_path: 'original', suggested_resolution: 'assign_new_identity'});
  assert.deepEqual(copied.choices.map(c => c.action), ['assign_new_identity', 'keep_shadow']);
  assert.ok(!copied.choices.some(c => c.action === 'confirm_rename'), 'a copy must not offer to move the original history');
  const replaced = reconcileChoices({...base, status: 'reconcile_needed', suggested_resolution: 'accept_identity'});
  assert.deepEqual(replaced.choices.map(c => c.action), ['accept_identity', 'split_history']);
  assert.equal(replaced.choices[1].recommended, false);
  const across = reconcileChoices({...base, relative_path: 'shared', status: 'reconcile_needed', conflict_source_folder_id: id,
    conflict_source_relative_path: 'shared', conflict_source_workspace: 'Alpha', suggested_resolution: 'assign_new_identity'});
  assert.deepEqual(across.choices.map(c => c.action), ['assign_new_identity', 'keep_shadow']);
  assert.match(across.explanation, /can’t move between workspaces/);
});

test('retired identities are history, never a pending decision', () => {
  const retired = {...base, status: 'retired', projection_status: 'shadow_only', retired_at: '2026-11-10T00:00:00Z'};
  assert.equal(needsDecision(retired), false);
  assert.match(folderState(retired).label, /Earlier folder/);
});

test('deletion summaries count what was erased without repeating any content', () => {
  const text = deletionSummary({target_type: 'conversation', reason: 'owner_request', erased: {messages: 4, events: 9},
    facts_forgotten: 1, facts_kept: 0, derived_replies_excluded: 2, folders_updating: 1, folders_not_rewritable: 1});
  assert.match(text, /^A conversation was deleted: 4 messages, 9 history records, 1 learned fact erased\./);
  assert.match(text, /2 replies elsewhere/); assert.match(text, /still being updated/); assert.match(text, /couldn’t be rewritten/);
  assert.match(deletionSummary({target_type: 'session', reason: 'retention', erased: {messages: 0, events: 2}}), /automatic deletion/);
  assert.equal(deletionSummary({target_type: 'backup', reason: 'owner_request'}), 'A backup file was deleted.');
  assert.equal(fileSize(2048), '2.0 KB');
});

test('folder states never call a decision-needed or failed folder up to date', () => {
  assert.equal(folderState(base).label, 'Up to date');
  assert.equal(folderState({...base, status: 'reconcile_needed'}).tone, 'attention');
  assert.equal(folderState({...base, conflict_source_folder_id: id}).tone, 'attention');
  assert.equal(folderState({...base, projection_status: 'failed'}).tone, 'attention');
  assert.equal(needsDecision({...base, status: 'excluded', projection_status: 'shadow_only'}), false);
  assert.match(folderState({...base, owner_resolution: 'keep_shadow', projection_status: 'shadow_only'}).label, /kept the existing file/);
  assert.equal(folderState({...base, status: 'missing', projection_status: 'shadow_only'}).label, 'No longer at this location');
});

test('references from .session files, bare ids and folder paths are parsed; others are refused', () => {
  assert.deepEqual(parseReference(' session_' + id.toUpperCase() + ' '), {session_id: 'session_' + id});
  assert.deepEqual(parseReference(id), {session_id: 'session_' + id});
  assert.deepEqual(parseReference('folder_' + id), {folder_id: 'folder_' + id});
  assert.deepEqual(parseReference('/home/me/work/docs/'), {session_file_path: '/home/me/work/docs/.session'});
  assert.deepEqual(parseReference('"/home/me/work/docs/.session"'), {session_file_path: '/home/me/work/docs/.session'});
  assert.ok('error' in parseReference('project_' + id));
  assert.ok('error' in parseReference('session_not-a-uuid'));
  assert.ok('error' in parseReference('   '));
});

test('trust and extraction labels distinguish suggestions from approved memory and bound retries', () => {
  assert.match(trustLabel({trust_state: 'inferred', source_type: 'user_message', status: 'proposed'}), /not used until you approve/);
  assert.match(trustLabel({trust_state: 'user_confirmed', source_type: 'user_message', status: 'active'}), /you approved/);
  assert.equal(trustLabel({trust_state: 'user_confirmed', source_type: 'direct_owner', status: 'active'}), 'You added this');
  assert.match(trustLabel({trust_state: 'imported_untrusted', source_type: 'imported_untrusted', status: 'active'}), /not verified/);
  assert.match(trustLabel({trust_state: 'imported_untrusted', source_type: 'user_message', status: 'proposed'}), /Restored from an export/);
  assert.match(extractionLabel({state: 'failed', attempts: 3}), /3 attempts/);
  assert.match(extractionLabel({state: 'pending', attempts: 1}), /attempt 2 of 3/);
  assert.equal(canRetryExtraction({state: 'failed'}, 'on'), true);
  assert.equal(canRetryExtraction({state: 'failed'}, 'off'), false);
  assert.equal(canRetryExtraction({state: 'completed'}, 'on'), false);
});

test('tool labels state the actual outcome, effect and declared access', () => {
  assert.equal(toolStatusLabel({status: 'succeeded'}), 'Done');
  assert.equal(toolStatusLabel({status: 'denied', error_kind: 'missing_capability'}), 'Not available');
  assert.equal(toolStatusLabel({status: 'denied', error_kind: 'denied'}), 'Not allowed');
  assert.equal(toolStatusLabel({status: 'uncertain'}), 'Needs checking');
  const call = {status: 'succeeded', side_effect: 'observe', side_effect_status: 'none'};
  assert.equal(toolEffectLabel(call), 'Only read; nothing was changed');
  assert.equal(toolEffectLabel({...call, side_effect: 'local_edit', side_effect_status: 'committed'}), 'A change was made');
  assert.match(toolEffectLabel({...call, side_effect: 'local_edit', side_effect_status: 'uncertain'}), /check what happened/);
  assert.equal(toolEffectLabel({...call, side_effect: 'local_edit', side_effect_status: 'uncertain', reconciled_at: '2026-11-10T00:00:00Z'}), 'Checked');
  const tool = {side_effect_label: 'Only reads', filesystem: 'none', network: [], timeout_ms: 2000, cancellation: 'cooperative', model_visible: false, owner_invocable: true, result_retention: 'summary'};
  assert.deepEqual(toolFacts(tool), ['Only reads', 'No file or network access', 'Stops after 2 s', 'Can be stopped', 'Only you can run it', 'Keeps only a summary of what it found']);
  assert.equal(toolResultText({...call, result: null, result_summary: {count: 1, fact_ids: ['x']}}), '1 result (details are not kept here)');
  assert.match(toolResultText({...call, result: {weekday: 'Tuesday'}}), /Tuesday/);
  assert.match(deletionSummary({target_type: 'session', reason: 'owner_request', erased: {messages: 0, events: 4, tool_calls: 1}}), /1 tool use/);
});

test('folder tools state their reach, approval and changeset outcome', () => {
  const tool = {side_effect_label: 'Makes local changes that can be undone', filesystem: 'folder_write', network: [], timeout_ms: 10000, cancellation: 'cooperative',
    model_visible: true, owner_invocable: true, result_retention: 'full', needs_approval_from_assistant: true};
  const facts = toolFacts(tool);
  assert.ok(facts.includes('Changes only the chosen folder; no network') && facts.includes('The assistant must ask you first'));
  assert.ok(toolFacts({...tool, filesystem: 'folder_read', needs_approval_from_assistant: false}).includes('Reads only the chosen folder; no network'));
  assert.equal(toolStatusLabel({status: 'needs_approval'}), 'Waiting for your approval');
  assert.equal(changesetLabel({state: 'applied', created_file: true}), 'new file written');
  assert.equal(changesetLabel({state: 'stale', created_file: false}), 'not written: the file changed first');
});

test('trace helpers explain error kinds and summarize configurations', () => {
  assert.match(errorGuidance('out_of_memory')!, /Context tokens/);
  assert.match(errorGuidance('missing_capability')!, /Nothing was guessed or sent online/);
  assert.equal(errorGuidance(null), null);
  assert.equal(errorGuidance('unknown_kind'), null);
  const reply = {kind: 'reply', runtime: {model: {name: 'qwen3:1.7b'}, compute: 'cpu'}, context: {total_budget_tokens: 4096}, tools_offered: [{name: 'time_now'}]};
  assert.equal(configurationSummary(reply), 'qwen3:1.7b · CPU on this device · 4,096 token context · 1 tools offered');
  const customized = {...reply, customization: {revision_number: 2, active_skills: [{id: 'structured_brief', name: 'Structured Brief'}]}};
  assert.match(configurationSummary(customized), /custom rev 2 · skills: Structured Brief/);
  const extReply = {kind: 'reply', runtime: {location: 'external_provider', display_name: 'Gemini Primary', model: {name: 'gemini-3.5-flash-lite'}}, context: {total_budget_tokens: 4096}, tools_offered: []};
  assert.equal(configurationSummary(extReply), 'gemini-3.5-flash-lite · external provider (Gemini Primary) · 4,096 token context · no tools');
  assert.equal(configurationSummary({kind: 'tool', tool: 'shell.run', tool_version: 1, sandbox: {engine: 'bubblewrap'}, timeout_ms: 120000}), 'shell.run v1 · sandboxed, no network · 120 s limit');
});

test('the web reader states its reach', () => {
  const tool = {side_effect_label: 'Only reads', filesystem: 'none', network: ['owner_allowed_sites'], timeout_ms: 30000, cancellation: 'cooperative',
    model_visible: true, owner_invocable: true, result_retention: 'summary', needs_approval_from_assistant: true};
  assert.ok(toolFacts(tool).includes('Only sites you allow (others need approval); no files, no cookies'));
});
