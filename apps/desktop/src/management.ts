/** Plain-language labels and input parsing for the Memory and Projects screens.
 * Pure functions only, so they can be unit-tested without the desktop bridge. */

export type FolderLike = {
  relative_path: string;
  status: string;
  status_reason?: string | null;
  projection_status: string;
  conflict_source_folder_id?: string | null;
  conflict_source_relative_path?: string | null;
  conflict_source_status?: string | null;
  suggested_resolution?: string | null;
  owner_resolution?: string | null;
  conflict_source_workspace?: string | null;
  retired_at?: string | null;
};

export type Tone = 'ok' | 'busy' | 'muted' | 'attention';

export function folderState(folder: FolderLike): {label: string; tone: Tone} {
  if (folder.status === 'retired') return {label: 'Earlier folder at this location · history kept in the app', tone: 'muted'};
  if (needsDecision(folder)) return {label: 'Needs your decision', tone: 'attention'};
  switch (folder.status) {
    case 'excluded': return {label: 'Excluded', tone: 'muted'};
    case 'read_only': return {label: 'Read-only · history kept in the app', tone: 'muted'};
    case 'foreign_conflict': return {label: 'Another .session file is here · left untouched', tone: 'muted'};
    case 'missing': return {label: 'No longer at this location', tone: 'muted'};
  }
  if (folder.owner_resolution === 'keep_shadow' && folder.projection_status === 'shadow_only')
    return {label: 'You kept the existing file · history kept in the app', tone: 'muted'};
  switch (folder.projection_status) {
    case 'current': return {label: 'Up to date', tone: 'ok'};
    case 'pending': return {label: 'Updating…', tone: 'busy'};
    case 'failed': return {label: 'Could not write .session', tone: 'attention'};
    case 'conflict': return {label: 'Needs your decision', tone: 'attention'};
    default: return {label: 'History kept in the app', tone: 'muted'};
  }
}

export function needsDecision(folder: FolderLike): boolean {
  if (folder.status === 'retired') return false;
  return folder.status === 'reconcile_needed' || !!folder.conflict_source_folder_id
    || (folder.status === 'eligible' && (folder.projection_status === 'failed' || folder.projection_status === 'conflict'));
}

export type Choice = {action: 'confirm_rename' | 'assign_new_identity' | 'accept_identity' | 'split_history' | 'keep_shadow' | 'rebuild_projection';
  label: string; detail: string; recommended: boolean; source_folder_id?: string};

/** The explicit choices offered for one folder, recommended first. Nothing is applied automatically. */
export function reconcileChoices(folder: FolderLike): {explanation: string; choices: Choice[]} {
  const source = folder.conflict_source_relative_path ?? 'another folder';
  if (folder.conflict_source_folder_id) {
    const moved = folder.suggested_resolution === 'confirm_rename';
    const rename: Choice = {action: 'confirm_rename', source_folder_id: folder.conflict_source_folder_id, recommended: moved,
      label: `It was moved or renamed from “${source}”`, detail: 'Keep its history and move it, with its subfolders, to this location.'};
    const copy: Choice = {action: 'assign_new_identity', recommended: !moved, label: 'It’s a copy — keep it separate',
      detail: `Start this folder with its own empty history and replace the copied .session file. “${source}” keeps its history.`};
    const keep: Choice = {action: 'keep_shadow', recommended: false, label: 'Leave the file as it is',
      detail: 'Don’t change the copied .session file. This folder’s history stays in the app only.'};
    const gone = folder.conflict_source_status === 'missing' || folder.conflict_source_status === 'reconcile_needed';
    if (folder.conflict_source_workspace) {
      // History never moves between workspaces: its sessions and memory belong there.
      return {
        explanation: `The .session file here came from “${source}” in your “${folder.conflict_source_workspace}” workspace. History can’t move between workspaces, so that folder’s sessions and memory stay in “${folder.conflict_source_workspace}”.`,
        choices: [copy, keep],
      };
    }
    return {
      explanation: moved
        ? `The .session file here belongs to “${source}”, which is no longer at its old location. This usually means the folder was renamed or moved.`
        : gone ? `The .session file here belongs to “${source}”, which is no longer at its old location, but another folder looks like the moved original. This one is probably a copy.`
        : `The .session file here belongs to “${source}”, which still exists. This usually means the folder was copied.`,
      choices: moved ? [rename, copy, keep] : [copy, keep],
    };
  }
  if (folder.suggested_resolution === 'accept_identity') {
    return {
      explanation: 'The directory at this location was replaced (for example deleted and recreated, or restored from a backup).',
      choices: [{action: 'accept_identity', recommended: true, label: 'It’s the same folder', detail: 'Keep this location’s history and continue updating its .session file.'},
        {action: 'split_history', recommended: false, label: 'It’s a different folder', detail: 'Start this folder with its own empty history. The earlier folder’s sessions and memory are kept in the app under its old identity.'}],
    };
  }
  return {
    explanation: folder.status_reason || 'The app could not write this folder’s .session file.',
    choices: [{action: 'rebuild_projection', recommended: true, label: 'Try again', detail: 'Write the .session file again from the app’s history.'},
      {action: 'keep_shadow', recommended: false, label: 'Leave the file as it is', detail: 'Keep the existing file unchanged; history stays in the app.'}],
  };
}

export type Reference = {session_id: string} | {folder_id: string} | {session_file_path: string};
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Accept a pasted session_…/folder_… reference, a bare session UUID, or an absolute .session path. */
export function parseReference(input: string): Reference | {error: string} {
  const value = input.trim().replace(/^["']|["']$/g, '');
  if (!value) return {error: 'Paste a session reference or the path of a .session file.'};
  if (value.startsWith('/')) {
    const path = value.endsWith('/.session') ? value : value.replace(/\/+$/, '') + '/.session';
    return {session_file_path: path};
  }
  const [prefix, rest] = value.includes('_') ? [value.slice(0, value.indexOf('_')), value.slice(value.indexOf('_') + 1)] : ['session', value];
  if (!UUID.test(rest)) return {error: 'That doesn’t look like a session reference (session_…) or a folder path.'};
  if (prefix === 'session') return {session_id: 'session_' + rest.toLowerCase()};
  if (prefix === 'folder') return {folder_id: 'folder_' + rest.toLowerCase()};
  return {error: 'Use a session_… or folder_… reference, or a folder path.'};
}

export const categoryLabels: Record<string, string> = {preference: 'Preference', decision: 'Decision', ongoing_work: 'Ongoing work', fact: 'Fact'};

export function trustLabel(fact: {trust_state: string; source_type: string; status: string}): string {
  if (fact.status === 'proposed' && fact.trust_state === 'imported_untrusted') return 'Restored from an export · not used until you approve it';
  if (fact.status === 'proposed') return 'Suggested from your message · not used until you approve it';
  if (fact.trust_state === 'imported_untrusted' || fact.source_type === 'imported_untrusted') return 'Imported · not verified';
  if (fact.source_type === 'user_message') return 'From your message · you approved it';
  return 'You added this';
}

export function statusLabel(status: string): string {
  return ({proposed: 'Waiting for approval', active: 'Remembered', superseded: 'Replaced by a correction',
    expired: 'Expired', deleted: 'Forgotten · text erased'} as Record<string, string>)[status] ?? status;
}

export function extractionLabel(item: {state: string; attempts: number; error?: string | null}): string {
  switch (item.state) {
    case 'pending': return item.attempts ? `Waiting to try again (attempt ${item.attempts + 1} of 3)` : 'Waiting for the local model';
    case 'processing': return 'Reading your message…';
    case 'completed': return 'Done';
    case 'failed': return `Couldn’t finish after ${item.attempts} ${item.attempts === 1 ? 'attempt' : 'attempts'}`;
    case 'skipped': return 'Skipped';
    default: return item.state;
  }
}

export function canRetryExtraction(item: {state: string}, learning: string | null | undefined): boolean {
  return learning === 'on' && (item.state === 'failed' || item.state === 'skipped');
}

export function outcomeLabel(outcome: string): string {
  return ({in_progress: 'In progress', succeeded: 'Succeeded', failed: 'Failed', interrupted: 'Interrupted',
    cancelled: 'Cancelled', mixed: 'Mixed results'} as Record<string, string>)[outcome] ?? outcome;
}

/** One plain sentence describing what a deletion removed, with no deleted content. */
export function deletionSummary(record: {target_type: string; reason: string; erased?: Record<string, number> | null;
  facts_forgotten?: number; facts_kept?: number; derived_replies_excluded?: number; folders_updating?: number; folders_not_rewritable?: number;
  remote_sync_state?: string}): string {
  if (record.target_type === 'backup') return 'A backup file was deleted.';
  const erased = record.erased ?? {};
  const what = record.target_type === 'conversation' ? 'A conversation' : 'A history session';
  const why = record.reason === 'retention' ? ' (automatic deletion)' : record.reason === 'import_tombstone' ? ' (deleted on another device before export)' : '';
  const parts = [`${erased.messages ?? 0} messages`, `${erased.events ?? 0} history records`];
  if (erased.tool_calls) parts.push(`${erased.tool_calls} tool ${erased.tool_calls === 1 ? 'use' : 'uses'}`);
  if (record.facts_forgotten) parts.push(`${record.facts_forgotten} learned ${record.facts_forgotten === 1 ? 'fact' : 'facts'}`);
  let text = `${what} was deleted${why}: ${parts.join(', ')} erased.`;
  if (record.facts_kept) text += ` ${record.facts_kept} approved ${record.facts_kept === 1 ? 'fact was' : 'facts were'} kept.`;
  if (record.derived_replies_excluded) text += ` ${record.derived_replies_excluded} ${record.derived_replies_excluded === 1 ? 'reply' : 'replies'} elsewhere that used it won’t be used as context again.`;
  if (record.folders_updating) text += ` ${record.folders_updating} folder .session ${record.folders_updating === 1 ? 'file is' : 'files are'} still being updated.`;
  if (record.folders_not_rewritable) text += ` ${record.folders_not_rewritable} folder .session ${record.folders_not_rewritable === 1 ? 'file' : 'files'} couldn’t be rewritten (read-only or kept as is) and may still mention it.`;
  if (record.remote_sync_state === 'pending_remote_ack') text += ' Remote worker purge is queued until the worker reconnects.';
  if (record.remote_sync_state === 'acknowledged') text += ' Remote worker copies were also purged.';
  return text;
}

export function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} bytes`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

export function shortDate(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString(undefined, {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
}

// ----- B401 tools -----
type ToolCallLike = {status: string; error_kind?: string | null; side_effect: string; side_effect_status: string; reconciled_at?: string | null;
  result?: unknown; result_summary?: Record<string, unknown> | null};
const TOOL_STATUS: Record<string, string> = {needs_approval: 'Waiting for your approval', running: 'Running', cancel_requested: 'Stopping', succeeded: 'Done', failed: 'Failed', denied: 'Not allowed',
  invalid: 'Not run', timed_out: 'Took too long', cancelled: 'Stopped', interrupted: 'Interrupted', uncertain: 'Needs checking'};
export function toolStatusLabel(call: {status: string; error_kind?: string | null}): string {
  if (call.status === 'denied' && call.error_kind === 'missing_capability') return 'Not available';
  return TOOL_STATUS[call.status] ?? call.status.replaceAll('_', ' ');
}
export function toolEffectLabel(call: ToolCallLike): string {
  if (call.side_effect === 'observe') return 'Only read; nothing was changed';
  if (call.side_effect_status === 'committed') return 'A change was made';
  if (call.side_effect_status === 'reverted') return 'The change was undone';
  if (call.side_effect_status === 'uncertain') return call.reconciled_at ? 'Checked' : 'It may have made a change — check what happened';
  return 'Nothing was changed';
}
export function toolFacts(tool: {side_effect_label: string; filesystem: string; network: string[]; timeout_ms: number; cancellation: string;
  model_visible: boolean; owner_invocable: boolean; result_retention: string; needs_approval_from_assistant?: boolean; side_effect?: string}): string[] {
  const facts = [tool.side_effect_label];
  const access: Record<string, string> = {none: 'No file or network access', folder_read: 'Reads only the chosen folder; no network',
    folder_write: 'Changes only the chosen folder; no network'};
  facts.push(tool.network.length ? 'Only sites you allow (others need approval); no files, no cookies' : access[tool.filesystem] ?? 'Declared file access');
  facts.push(`Stops after ${tool.timeout_ms >= 1000 ? `${tool.timeout_ms / 1000} s` : `${tool.timeout_ms} ms`}`);
  if (tool.cancellation === 'cooperative') facts.push('Can be stopped');
  facts.push(tool.model_visible ? (tool.owner_invocable ? 'The assistant or you can use it' : 'Only the assistant uses it') : 'Only you can run it');
  if (tool.needs_approval_from_assistant && (!tool.network.length || (tool.side_effect && tool.side_effect !== 'observe'))) facts.push('The assistant must ask you first');
  if (tool.result_retention === 'summary') facts.push('Keeps only a summary of what it found');
  return facts;
}
export function toolResultText(call: ToolCallLike): string {
  if (call.result !== null && call.result !== undefined) return JSON.stringify(call.result, null, 2).slice(0, 1200);
  if (call.result_summary) {
    const count = call.result_summary['count'];
    return typeof count === 'number' ? `${count} ${count === 1 ? 'result' : 'results'} (details are not kept here)` : 'Summary kept';
  }
  return 'No result kept';
}

const CHANGESET: Record<string, string> = {proposed: 'waiting for your approval', applied: 'written', reverted: 'undone', declined: 'declined',
  stale: 'not written: the file changed first', failed: 'not written'};
export function changesetLabel(change: {state: string; created_file: boolean}): string {
  if (change.state === 'applied' && change.created_file) return 'new file written';
  return CHANGESET[change.state] ?? change.state;
}

// ----- B403 traces -----
const ERROR_GUIDANCE: Record<string, string> = {
  permission: 'The permission for this reply had ended or was withdrawn. Send the message again.',
  engine_not_ready: 'The local engine was not ready or the model changed. Check Models, then send again.',
  engine_stopped: 'The local engine stopped while answering. It restarts automatically; send again, or check Models.',
  engine_error: 'The local engine reported an error. Send again; if it repeats, check the model in Models.',
  out_of_memory: 'The model ran out of memory. Lower Context tokens or GPU layers in Models, or choose a smaller model.',
  timeout: 'The local engine did not respond in time. Send again, or choose a smaller model.',
  context_budget: 'The message and its context did not fit. Shorten the message or raise Context tokens in Models.',
  empty_answer: 'The model returned nothing. Try rephrasing the message.',
  tool_request_unreadable: 'The model made a tool request the app could not read, so nothing ran. Try again or turn tools off in Tools.',
  missing_capability: 'The active local model does not support this capability (such as images or audio). Nothing was guessed or sent online; switch to a capable local model in Models or send text.',
  interrupted: 'The app stopped while this reply was being written; the partial reply was kept.',
};
export function errorGuidance(kind: string | null | undefined): string | null {
  return kind ? ERROR_GUIDANCE[kind] ?? null : null;
}
export function configurationSummary(body: Record<string, any>): string {
  if (body.kind === 'tool') return `${body.tool} v${body.tool_version} · ${body.sandbox ? 'sandboxed, no network' : 'in the app'} · ${Math.round(body.timeout_ms / 1000)} s limit`;
  const runtime = body.runtime ?? {};
  const where = runtime.location === 'external_provider'
    ? `external provider (${runtime.display_name ?? runtime.endpoint_host ?? 'remote'})`
    : runtime.compute ? (runtime.compute === 'gpu' ? 'GPU' : 'CPU') + ' on this device' : 'this device';
  const tools = (body.tools_offered ?? []).length;
  const base = `${runtime.model?.name ?? 'model'} · ${where} · ${body.context?.total_budget_tokens?.toLocaleString?.() ?? '?'} token context · ${tools ? `${tools} tools offered` : 'no tools'}`;
  const custom = body.customization;
  if (!custom) return base;
  const activeSkills = (custom.active_skills ?? []).map((s: any) => s.name || s.id);
  const extra: string[] = [];
  if (custom.revision_number && (custom.revision_number > 1 || custom.has_custom_instructions || activeSkills.length)) {
    extra.push(`custom rev ${custom.revision_number}`);
  }
  if (activeSkills.length) extra.push(`skills: ${activeSkills.join(', ')}`);
  return extra.length ? `${base} · ${extra.join(' · ')}` : base;
}
export function shortHash(value: string | null | undefined): string {
  return value ? value.slice(0, 10) : '—';
}
