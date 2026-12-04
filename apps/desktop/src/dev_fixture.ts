/** Development-only, in-memory stand-in for the desktop bridge, used to review
 * screen layout in a plain browser (`?fixture=1`). Never bundled in production
 * and never evidence that a backend operation works. All data is synthetic. */
const t = (minutes: number) => new Date(Date.now() - minutes * 60000).toISOString();
const ids = {
  user: '01900000-0000-7000-8000-000000000001', machine: '01900000-0000-7000-8000-000000000002',
  project: '01900000-0000-7000-8000-0000000000a1', root: '01900000-0000-7000-8000-0000000000f0',
  drafts: '01900000-0000-7000-8000-0000000000f1', chapters: '01900000-0000-7000-8000-0000000000f2',
  copy: '01900000-0000-7000-8000-0000000000f3', images: '01900000-0000-7000-8000-0000000000f4',
  s1: '01900000-0000-7000-8000-0000000000c1', s2: '01900000-0000-7000-8000-0000000000c2',
  conv: '01900000-0000-7000-8000-0000000000d1', m1: '01900000-0000-7000-8000-0000000000e1', m2: '01900000-0000-7000-8000-0000000000e2',
};
let learning = 'on';
const facts: Record<string, any>[] = [
  {fact_id: '01900000-0000-7000-8000-0000000000b1', fact_key: 'quote:a', text: 'I prefer concise answers with examples.', category: 'preference', scope_type: 'user', status: 'proposed', trust_state: 'inferred', sensitivity: 'user_private', source_type: 'user_message', source_session_id: ids.s1, source_message_id: ids.m1, source_excerpt: 'I prefer concise answers with examples.', revision: 1, created_at: t(30), updated_at: t(30)},
  {fact_id: '01900000-0000-7000-8000-0000000000b2', fact_key: 'owner:b', text: 'My garden is in a cool, rainy climate.', category: 'fact', scope_type: 'user', status: 'active', trust_state: 'user_confirmed', sensitivity: 'user_private', source_type: 'direct_owner', revision: 2, supersedes_id: '01900000-0000-7000-8000-0000000000b3', created_at: t(300), updated_at: t(200)},
  {fact_id: '01900000-0000-7000-8000-0000000000b3', fact_key: 'owner:b', text: 'My garden is in a warm climate.', category: 'fact', scope_type: 'user', status: 'superseded', trust_state: 'user_confirmed', sensitivity: 'user_private', source_type: 'direct_owner', revision: 1, superseded_by_id: '01900000-0000-7000-8000-0000000000b2', created_at: t(400), updated_at: t(200)},
  {fact_id: '01900000-0000-7000-8000-0000000000b4', fact_key: 'deleted:x', text: '', category: 'preference', scope_type: 'user', status: 'deleted', trust_state: 'user_confirmed', sensitivity: 'user_private', source_type: 'user_message', revision: 3, created_at: t(900), updated_at: t(800)},
];
const folder = (id: string, path: string, extra: Record<string, unknown> = {}) => ({version: 1, folder_id: id, prefixed_folder_id: 'folder_' + id, project_id: ids.project,
  prefixed_project_id: 'project_' + ids.project, relative_path: path, status: 'eligible', projection_revision: 3, projected_revision: 3, projection_status: 'current',
  summary: '', recent_session_count: 0, open_item_count: 0, location_history: [], updated_at: t(5), ...extra});
const folders = () => [
  folder(ids.root, '.', {summary: 'Edited chapter two', recent_session_count: 2}),
  folder(ids.chapters, 'chapters', {status: 'reconcile_needed', projection_status: 'conflict', conflict_source_folder_id: ids.drafts, conflict_source_relative_path: 'drafts', conflict_source_status: 'missing', suggested_resolution: 'confirm_rename'}),
  folder(ids.copy, 'chapters-backup', {status: 'reconcile_needed', projection_status: 'conflict', conflict_source_folder_id: ids.drafts, conflict_source_relative_path: 'drafts', conflict_source_status: 'missing', suggested_resolution: 'assign_new_identity'}),
  folder(ids.drafts, 'drafts', {status: 'missing', projection_status: 'shadow_only', summary: 'Edited chapter two', recent_session_count: 2, open_item_count: 1}),
  folder(ids.images, 'node_modules', {status: 'excluded', status_reason: 'Default dependency/cache/build exclusion', projection_status: 'shadow_only'}),
  folder('01900000-0000-7000-8000-0000000000f5', 'notes', {status: 'reconcile_needed', projection_status: 'pending', status_reason: 'Directory identity differs from the registered location', suggested_resolution: 'accept_identity'}),
  folder('01900000-0000-7000-8000-0000000000f6', 'notes', {status: 'retired', projection_status: 'shadow_only', retired_at: t(900), retired_reason: 'replaced_directory', recent_session_count: 1}),
];
let retentionMessages = 0, retentionEvents = 0;
let assistantTools = 'read_only';
let fixtureToolRouting = 'auto', fixtureReasoningMode = 'off';
const fixtureRevs: any[] = [{
  version: 1, revision_number: 1, action: 'initial', rolled_back_to_revision: null,
  summary: 'Default prompts, tool settings, and skills', effective_sha256: '1'.repeat(64), created_at: t(60),
  custom_instructions: '', tool_settings: {}, active_skills: [],
  skills: [{id: 'structured_brief', name: 'Structured Brief', description: 'Format responses with Summary, Key Points, and Next Step sections.', instructions: 'Use ## Summary, ## Key Points, and ## Next Step.', allowed_tools: ['time.now', 'memory.search', 'files.search', 'files.read'], restrict_to_allowed_tools: false, enabled: false, built_in: true, version: 1}],
}];
const tool = (name: string, title: string, description: string, properties: Record<string, unknown>, extra: Record<string, unknown> = {}) => ({version: 1, name, tool_version: 1, title, description,
  side_effect: 'observe', side_effect_label: 'Only reads', capability: 'tool.observe', location: 'local_supervisor', filesystem: 'none', network: [], timeout_ms: 5000,
  cancellation: 'cooperative', result_retention: 'full', model_visible: true, owner_invocable: true, available: true, unavailable_reason: null,
  input_schema: {type: 'object', properties, additionalProperties: false}, scope: 'none', needs_approval_from_assistant: false, ...extra});
const folderTool = {scope: 'folder', filesystem: 'folder_read'};
const tools = [
  tool('diagnostics.wait', 'Wait (check)', 'Wait for a number of milliseconds, to check time limits and stopping.', {milliseconds: {type: 'integer', minimum: 10, maximum: 30000, description: 'How long to wait'}}, {model_visible: false, timeout_ms: 10000}),
  tool('memory.search', 'Search remembered facts', 'Search facts the owner approved for the assistant to remember, within the current project or folder.',
    {query: {type: 'string', maxLength: 200, description: 'Words to look for'}, limit: {type: 'integer', minimum: 1, maximum: 10, description: 'Most facts to return'}}, {result_retention: 'summary'}),
  tool('web.read', 'Read a web page', 'Read the text of one public https web page with a dedicated reader (no cookies, no sign-in, no files).',
    {url: {type: 'string', maxLength: 2000, description: 'https web address'}}, {network: ['owner_allowed_sites'], timeout_ms: 30000, result_retention: 'summary', needs_approval_from_assistant: true}),
  tool('time.now', 'Current date and time', 'Get the current date, time, weekday and time zone of this computer.', {}, {timeout_ms: 2000}),
  tool('files.read', 'Read a file', 'Read lines of a text file in the current folder.', {path: {type: 'string', maxLength: 1000, description: 'Path relative to the folder'}}, {...folderTool, result_retention: 'summary'}),
  tool('shell.inspect', 'Run a read-only command', 'Run a shell command that can read the current folder but cannot change it or use the network.',
    {command: {type: 'string', maxLength: 2000, description: 'Shell command'}}, {...folderTool, timeout_ms: 30000}),
  tool('files.write', 'Write a file', 'Create or replace a text file in the current folder. Each write can be undone.',
    {path: {type: 'string', maxLength: 1000, description: 'Path relative to the folder'}, content: {type: 'string', maxLength: 32000, description: 'New file content'},
     mode: {type: 'string', enum: ['create', 'replace'], description: 'create a new file or replace one'}},
    {...folderTool, filesystem: 'folder_write', side_effect: 'local_edit', side_effect_label: 'Makes local changes that can be undone', capability: 'tool.local_edit', needs_approval_from_assistant: true}),
  tool('shell.run', 'Run a command', 'Run a shell command that can change files in the current folder (never the network or other folders).',
    {command: {type: 'string', maxLength: 2000, description: 'Shell command'}},
    {...folderTool, filesystem: 'folder_write', side_effect: 'deletion', side_effect_label: 'Can change or delete files', capability: 'tool.deletion', timeout_ms: 120000, needs_approval_from_assistant: true})];
const policy = (allowed: boolean, reason: string) => ({version: 1, allowed, reason, capability: 'tool.observe', location: 'local_supervisor', policy_version: 1});
const call = (id: string, toolName: string, title: string, status: string, minutes: number, extra: Record<string, unknown> = {}) => ({version: 1, call_id: id, session_id: ids.s1,
  message_id: ids.m2, source: 'model_proposal', tool: toolName, tool_version: 1, title, side_effect: 'observe', arguments: {}, status, error_kind: null, error: null,
  policy: policy(true, "Read-only product tool within the owner's command or chat"), result: null, result_summary: null, result_retention: 'full', side_effect_status: 'none',
  timeout_ms: 5000, created_at: t(minutes), started_at: t(minutes), ended_at: t(minutes), reconciliation: null, reconciled_at: null, ...extra});
const change = (state: string, diff: string) => ({version: 1, changeset_id: '01900000-0000-7000-8000-000000000601', path: 'notes/plan.md', state, created_file: false,
  before_sha256: 'b'.repeat(64), after_sha256: 'c'.repeat(64), diff, diff_truncated: false, can_undo: state === 'applied'});
const config = {version: 1, sha256: 'd'.repeat(64), kind: 'reply', created_at: t(31), body: {kind: 'reply', policy_version: 1,
  runtime: {engine: 'fyp-native', backend_revision: '7d7f0287530bc8981690f361d8c1627dbae1c99a', location: 'local_runtime', model: {name: 'qwen3:1.7b', sha256: '3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6'},
    architecture: 'qwen3', compute: 'cpu', context_tokens: 4096, offloaded_layers: 0, total_layers: 29, sampler: 'greedy', reasoning: 'off'},
  system_prompt: "Your name is Aria. You are the user's personal assistant…", context: {total_budget_tokens: 4096, reserved_output_tokens: 512, accounting_method: 'native_tokenizer'},
  tools_offered: [{name: 'memory_search', schema_sha256: 'e'.repeat(64)}, {name: 'time_now', schema_sha256: 'f'.repeat(64)}],
  settings: {assistant_tools: 'read_only', personal_fact_extraction: 'on', source_access: 'on_request', context_tokens: '4096'}}};
const calls = [
  call('01900000-0000-7000-8000-000000000508', 'browser.open', 'Open a page in the browser', 'succeeded', 3, {result_retention: 'summary', arguments: {url: 'https://example.com/search?q=pathlib'},
    result_summary: {title: 'Search — Python 3.15.2 documentation', url: 'https://example.com/search?q=pathlib', text_excerpt: 'Search results',
      elements: [{ref: 1, kind: 'link', label: 'pathlib — Object-oriented filesystem paths'}, {ref: 2, kind: 'field', label: 'Search'}],
      network: {contacted: [{host: 'docs.python.org', count: 3, address: '151.101.0.223'}, {host: 'analytics.python.org', count: 1, address: '151.101.0.223'}],
        refused: [{host: 'firefox.settings.services.mozilla.com', count: 1}]}}}),
  call('01900000-0000-7000-8000-000000000507', 'web.read', 'Read a web page', 'succeeded', 5, {result_retention: 'summary', arguments: {url: 'https://example.com/'},
    result_summary: {url: 'https://example.com/', final_url: 'https://example.com/', status: 200, title: 'Example Domain', bytes: 577, text_truncated: false, links: [],
      excerpt: 'This domain is for use in documentation examples without needing permission.',
      network: {destination: 'example.com', contacted: [{host: 'example.com', address: '104.20.23.154'}], redirects: [], encrypted: true, profile: 'Dedicated reader', cookies_sent: 0, files_visible: 'none'}}}),
  call('01900000-0000-7000-8000-000000000504', 'files.write', 'Write a file', 'needs_approval', 2, {side_effect: 'local_edit', ended_at: null, started_at: null,
    arguments: {path: 'notes/plan.md', content: 'line one\nline TWO\n'}, changeset: change('proposed', '--- a/notes/plan.md\n+++ b/notes/plan.md\n@@ -1,2 +1,2 @@\n line one\n-line two\n+line TWO\n')}),
  call('01900000-0000-7000-8000-000000000505', 'shell.inspect', 'Run a read-only command', 'succeeded', 10, {source: 'direct_ui', arguments: {command: 'ls; cat ../secret.txt'},
    result: {exit_code: 1, stdout: 'plan.md\ntodo.txt\n', stderr: 'cat: ../secret.txt: No such file or directory\n', command: 'ls; cat ../secret.txt',
      confinement: {network: 'none', visible_folder: '/home/you/Novel/notes', folder_access: 'read only', hidden_folders: ['credentials'], system_directories: 'read only'}}}),
  call('01900000-0000-7000-8000-000000000506', 'files.write', 'Write a file', 'succeeded', 20, {source: 'direct_ui', side_effect: 'local_edit', side_effect_status: 'committed',
    arguments: {path: 'notes/plan.md', content: 'x'}, changeset: change('applied', '--- a/notes/plan.md\n+++ b/notes/plan.md\n@@ -1 +1 @@\n-old\n+new\n')}),
  call('01900000-0000-7000-8000-000000000501', 'time.now', 'Current date and time', 'succeeded', 30,
    {result: {utc: '2026-11-10T16:00:00+00:00', local: '2026-11-10T21:00:00+05:00', timezone: 'PKT', utc_offset: '+0500', weekday: 'Tuesday'}}),
  call('01900000-0000-7000-8000-000000000502', 'memory.search', 'Search remembered facts', 'succeeded', 45,
    {result_retention: 'summary', result_summary: {count: 2, fact_ids: []}, arguments: {query: 'garden'}}),
  call('01900000-0000-7000-8000-000000000503', 'diagnostics.wait', 'Wait (check)', 'timed_out', 60,
    {source: 'direct_ui', error_kind: 'timeout', error: 'Stopped at its 10-second time limit', arguments: {milliseconds: 12000}, timeout_ms: 10000}),
];
const deletions = [
  {version: 1, deletion_id: '01900000-0000-7000-8000-000000000201', target_type: 'conversation', target_id: ids.s2, reason: 'owner_request', created_at: t(45),
   erased: {messages: 6, events: 14}, derived_replies_excluded: 1, facts_forgotten: 1, facts_kept: 0, folders_updating: 0, folders_not_rewritable: 0, remote_sync_state: 'not_applicable'},
  {version: 1, deletion_id: '01900000-0000-7000-8000-000000000202', target_type: 'session', target_id: ids.s1, reason: 'retention', created_at: t(3000),
   erased: {messages: 0, events: 3}, derived_replies_excluded: 0, facts_forgotten: 0, facts_kept: 1, folders_updating: 0, folders_not_rewritable: 1, remote_sync_state: 'not_applicable'},
];
const coverage = () => {const list = folders(); return {version: 1, project_id: ids.project, prefixed_project_id: 'project_' + ids.project, name: 'Novel', root_path: '/home/you/writing/novel',
  registration_state: 'ready', vcs_exclusion_configured: false, custom_exclusions: [], disabled_default_exclusions: [], total_discovered: list.length, eligible_count: 1,
  projected_current_count: 1, folder_offset: 0, folder_limit: 200, has_more_folders: false, pending_count: 0, excluded_count: 1, read_only_count: 0,
  conflict_or_foreign_count: 0, reconcile_needed_count: 3, missing_count: 1, retired_count: 1, scan_pending_count: 0, last_error: null, folders: list, updated_at: t(1)};};
const summary = (id: string, title: string, outcome: string, minutes: number) => ({version: 1, session_id: id, user_id: ids.user, project_id: ids.project, title, outcome,
  summary: '', started_at: t(minutes + 20), updated_at: t(minutes), ended_at: t(minutes), participants: ['user', 'assistant'], execution_locations: ['local_runtime'], event_count: 6});
const message = (id: string, role: string, content: string, minutes: number) => ({version: 1, message_id: id, conversation_id: ids.conv, role, content, status: 'complete', created_at: t(minutes), updated_at: t(minutes)});

export async function handle(operation: string, payload: any): Promise<unknown> {
  await new Promise(resolve => setTimeout(resolve, 60));
  switch (operation) {
    case 'health': return {version: 1, status: 'ready', identity: {version: 1, user_id: ids.user, machine_id: ids.machine}, mode: 'local_only', capabilities: [], model_ready: true};
    case 'events': return {version: 1, events: []};
    case 'events_pending': return {version: 1, consumer: payload?.consumer ?? 'desktop_ui', cursor: 0, events: []};
    case 'ack_events': return {through: payload?.through ?? 0, consumer: payload?.consumer ?? 'desktop_ui'};
    case 'jobs': return {version: 1, jobs: []};
    case 'smoke_mode': return {enabled: false};
    case 'settings': case 'settings_set':
      if (payload?.personal_fact_extraction) learning = payload.personal_fact_extraction;
      if (payload?.retention_days_messages !== undefined) retentionMessages = payload.retention_days_messages;
      if (payload?.retention_days_events !== undefined) retentionEvents = payload.retention_days_events;
      if (payload?.assistant_tools) assistantTools = payload.assistant_tools;
      if (payload?.tool_routing) fixtureToolRouting = payload.tool_routing;
      if (payload?.reasoning_mode) fixtureReasoningMode = payload.reasoning_mode;
      return {version: 1, source_access: 'on_request', assistant_name: 'Aria', onboarding_completed: true, personal_fact_extraction: learning, local_embeddings: 'off', assistant_tools: assistantTools,
        tool_routing: fixtureToolRouting, reasoning_mode: fixtureReasoningMode, background_service: payload?.background_service ?? 'off', retention_days_messages: retentionMessages, retention_days_events: retentionEvents};
    case 'data_overview': return {version: 1, retention_days_messages: retentionMessages, retention_days_events: retentionEvents, suggested_export_directory: '/home/you/Documents',
      database_bytes: 3_481_600, remote_copies: 'none', imports: [], deletions,
      backups: [{version: 1, name: 'canonical.sqlite.before-v8-01900000-0000-7000-8000-000000000301', byte_size: 2_211_840, created_at: t(1440), kind: 'before_upgrade'}]};
    case 'data_export': {
      const enc = Boolean(payload?.passphrase);
      const ext = enc ? '.enc.json' : '.json';
      return {version: 1, path: payload.directory + '/personal-assistant-export-20261110T210000Z-1a2b3c' + ext, file_sha256: 'a'.repeat(64), byte_size: 184_320,
        encrypted: enc, counts: {conversations: 12, sessions: 15, facts_active: 7}};
    }
    case 'data_inspect': return {version: 1, path: payload.path, file_sha256: 'a'.repeat(64), format_version: 1, exported_at: t(60), source_machine_id: ids.machine,
      same_profile: false, mode: 'restore', encrypted: Boolean(payload?.passphrase), counts: {conversations: 12, sessions: 15, facts_active: 7, workspaces: 1}, skipped_existing: 0, skipped_deleted_here: 0,
      confirmed_facts: 7, workspaces_to_locate: ['Novel']};
    case 'data_import': return {version: 1, record: {version: 1, import_id: '01900000-0000-7000-8000-000000000401', mode: 'restore', file_sha256: 'a'.repeat(64),
      source_machine_id: ids.machine, exported_at: t(60), fact_policy: payload.fact_policy, counts: {conversations: 12, sessions: 15, facts_for_review: 7, workspaces: 1}, created_at: t(0)},
      summary: {}};
    case 'backup_delete': return deletions[0];
    case 'tools': return {version: 1, tools, assistant_tools: assistantTools, model: 'qwen3:1.7b',
      model_support: assistantTools === 'off' ? null : {version: 1, model: 'qwen3:1.7b', format: 'qwen3_json', passed: true, seconds: 3.0, detail: 'Structured tool request verified', checked_at: t(5)}};
    case 'tool_calls': return {version: 1, calls};
    case 'browser_status': case 'browser_stop': case 'browser_clear': case 'browser_sign_in': return {version: 1, running: true, sign_in_window_open: false,
      profile: 'Dedicated browser profile', profile_bytes: 24_600_000, account_label: '', background_requests_refused: 15, available: true, unavailable_reason: null,
      firefox_version: '156.0', min_firefox_major: 128};
    case 'tool_sites': case 'tool_site_add': case 'tool_site_remove': return {version: 1, profile: {name: 'Dedicated reader', cookies: 'none'},
      sites: [{version: 1, host: 'example.com', added_at: t(90)}]};
    case 'customizations': case 'customizations_update': case 'customizations_rollback': {
      if (operation === 'customizations_update') {
        const prev = fixtureRevs[0];
        const nextSkills = (payload?.skills ?? prev.skills).map((s: any) => ({version: 1, built_in: s.id === 'structured_brief', ...s}));
        const nextRev = {version: 1, revision_number: prev.revision_number + 1, action: 'update', rolled_back_to_revision: null,
          summary: payload?.summary || 'Updated assistant customization', effective_sha256: String((prev.revision_number + 1) % 10).repeat(64), created_at: t(0),
          custom_instructions: payload?.custom_instructions ?? prev.custom_instructions, tool_settings: payload?.tool_settings ?? prev.tool_settings,
          active_skills: nextSkills.filter((s: any) => s.enabled).map((s: any) => ({id: s.id, name: s.name, version: s.version, allowed_tools: s.allowed_tools, restrict_to_allowed_tools: s.restrict_to_allowed_tools})),
          skills: nextSkills};
        fixtureRevs.unshift(nextRev);
      } else if (operation === 'customizations_rollback') {
        const target = fixtureRevs.find(r => r.revision_number === payload?.target_revision) ?? fixtureRevs.at(-1)!;
        const prev = fixtureRevs[0];
        fixtureRevs.unshift({...target, revision_number: prev.revision_number + 1, action: 'rollback', rolled_back_to_revision: target.revision_number,
          summary: `Rolled back to revision #${target.revision_number}`, created_at: t(0)});
      }
      return {version: 1, current: fixtureRevs[0], revisions: fixtureRevs.map(({version, revision_number, action, rolled_back_to_revision, summary: s, effective_sha256, created_at}) =>
        ({version, revision_number, action, rolled_back_to_revision, summary: s, effective_sha256, created_at})),
        configurable_tools: tools.filter(x => x.model_visible).map(x => ({name: x.name, title: x.title, side_effect: x.side_effect, default_timeout_ms: x.timeout_ms, mandatory_approval: Boolean(x.needs_approval_from_assistant)}))};
    }
    case 'harness': return {version: 1, status: {version: 1, adapter: 'adapted_acp', label: 'DeepSeek ACP (source-adapted)', upstream_revision: 'fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159',
      available: true, reason: null, node_version: '22.23.1', sandbox: 'bubblewrap_unshare_all', companion_app_required: false, mcp_servers_allowed: false, additional_directories_allowed: false, running_runs: 0}, runs: []};
    case 'routing': return {version: 1, active: {version: 1, model: 'qwen3:1.7b', tier: 'qualified', tool_format: 'qwen3_json', tool_format_ready: true, task_qualified: true, modalities: ['text'], reasoning_capable: true,
      summary: 'Qualified default local text, tool, and coding model.', recommended_alternatives: [], warning: null}, installed_qualifications: [], settings: {tool_routing: fixtureToolRouting, reasoning_mode: fixtureReasoningMode}, ignored_external_env: [], arbitration: null};
    case 'trace_message': return {version: 1, message_id: ids.m2, conversation_id: ids.conv, conversation_title: 'Garden plan', session_id: ids.s1, project_id: null, folder_id: null,
      status: 'complete', model: 'qwen3:1.7b', request_message_id: ids.m1, request_excerpt: 'What day is it?', output_characters: 180, error: null,
      timings: {version: 1, queued_at: t(31), started_at: t(31), finished_at: t(30), seconds: 6.2, prompt_tokens: 812, output_tokens: 41},
      location: 'local_runtime', configuration: config, grants: [
        {version: 1, grant_id: '01900000-0000-7000-8000-000000000701', capability: 'model.generate', location: 'local_runtime', created_at: t(31), expires_at: t(21), revoked_at: null, state: 'expired', policy_version: 1},
        {version: 1, grant_id: '01900000-0000-7000-8000-000000000702', capability: 'tool.observe', location: 'local_supervisor', created_at: t(31), expires_at: t(21), revoked_at: null, state: 'expired', policy_version: 1}],
      context: null, tool_calls: [{...calls[3], configuration: null}],
      events: [{version: 1, seq: 10, event_id: '01900000-0000-7000-8000-000000000801', kind: 'message.started', created_at: t(31), data: {}},
               {version: 1, seq: 12, event_id: '01900000-0000-7000-8000-000000000802', kind: 'message.completed', created_at: t(30), data: {}}]};
    case 'trace_session': return {version: 1, session_id: payload.session_id, title: 'Garden plan', outcome: 'succeeded', project_id: null, folder_id: null, folder_label: null,
      conversation_id: ids.conv, created_at: t(60), execution_locations: ['local_runtime', 'local_supervisor'], configurations: [config], event_count: 14, events: [],
      items: [{version: 1, kind: 'message', id: ids.m1, at: t(31), title: 'You', status: 'complete', excerpt: 'What day is it?', error_kind: null, configuration_sha256: null, detail: null},
        {version: 1, kind: 'message', id: ids.m2, at: t(30), title: 'Assistant reply', status: 'complete', excerpt: 'Understood. It is Tuesday evening here.', error_kind: null, configuration_sha256: config.sha256, detail: null},
        {version: 1, kind: 'tool_call', id: calls[3].call_id, at: t(30), title: 'Current date and time', status: 'succeeded', excerpt: '', error_kind: null, configuration_sha256: null, detail: null, parent_id: ids.m2}]};
    case 'tool_call': {const made = call(crypto.randomUUID(), payload.tool, tools.find(x => x.name === payload.tool)?.title ?? payload.tool, 'succeeded', 0,
      {source: 'direct_ui', arguments: payload.arguments, result: payload.tool === 'time.now' ? calls[0].result : {waited_ms: payload.arguments?.milliseconds}}); calls.unshift(made); return made;}
    case 'tool_cancel': case 'tool_effects': case 'tool_reconcile': return calls[0];
    case 'conversations': return {version: 1, conversations: [{version: 1, conversation_id: ids.conv, session_id: ids.s1, title: 'Garden plan', created_at: t(60), updated_at: t(30), message_count: 2}]};
    case 'conversation': return {version: 1, conversation: {version: 1, conversation_id: ids.conv, session_id: ids.s1, title: 'Garden plan', created_at: t(60), updated_at: t(30), message_count: 2},
      messages: [message(ids.m1, 'user', 'I prefer concise answers with examples.', 31), {...message(ids.m2, 'assistant', '## Plan\n\nUnderstood. It is **Tuesday** evening here.\n\n- Water the beds\n- Check `soil.md`\n\n```sh\nls notes/\n```\n\n<b>raw html stays text</b> and [a link](notes/plan.md)', 30),
        tools_used: [{version: 1, call_id: '01900000-0000-7000-8000-000000000501', tool: 'time.now', title: 'Current date and time', status: 'succeeded'}]}]};
    case 'send_message': {
      const cid = payload?.conversation_id ?? ids.conv;
      const u = {...message(crypto.randomUUID(), 'user', payload?.content ?? '', 0), conversation_id: cid};
      const hasMedia = Array.isArray(payload?.attachments) && payload.attachments.length > 0;
      const a = hasMedia
        ? {...message(crypto.randomUUID(), 'assistant', '', 0), conversation_id: cid, status: 'failed', error_kind: 'missing_capability',
           error: 'This request includes image/png input, which requires vision support not available in qwen3:1.7b. Installed local models (qwen3:1.7b) support text only, and no external service is called.'}
        : {...message(crypto.randomUUID(), 'assistant', 'Synthetic local preview reply.', 0), conversation_id: cid};
      return {version: 1, conversation_id: cid, user_message: u, assistant_message: a};
    }
    case 'memory_facts': {
      const list = facts.filter(f => !payload?.status || f.status === payload.status);
      return {version: 1, facts: list, proposals_waiting_total: facts.filter(f => f.status === 'proposed').length, extraction_queue_pending: 1, extraction_queue_failed: 1, offset: 0, limit: 100, has_more: false};
    }
    case 'memory_fact': return facts.find(f => f.fact_id === payload.fact_id);
    case 'memory_confirm': case 'memory_reject': case 'memory_forget': case 'memory_correct': {
      const fact = facts.find(f => f.fact_id === payload.fact_id)!;
      if (operation === 'memory_confirm') Object.assign(fact, {status: 'active', trust_state: 'user_confirmed'});
      else if (operation === 'memory_correct') Object.assign(fact, {text: payload.text, status: 'active', trust_state: 'user_confirmed'});
      else Object.assign(fact, {status: 'deleted', text: ''});
      fact.revision += 1; fact.updated_at = t(0); return fact;
    }
    case 'memory_create': {const fact = {...facts[1], fact_id: crypto.randomUUID(), text: payload.text, category: payload.category, revision: 1, supersedes_id: null, updated_at: t(0)}; facts.push(fact); return fact;}
    case 'memory_extractions': return {version: 1, offset: 0, limit: 100, has_more: false, extractions: [
      {version: 1, extraction_id: '01900000-0000-7000-8000-000000000101', session_id: ids.s1, message_id: ids.m1, state: 'pending', attempts: 0, error: null, model: null, created_at: t(2), updated_at: t(2)},
      {version: 1, extraction_id: '01900000-0000-7000-8000-000000000102', session_id: ids.s2, message_id: ids.m2, state: 'failed', attempts: 3, error: 'Extraction source does not fit the model context; increase Context tokens', model: 'qwen3-1.7b', created_at: t(90), updated_at: t(80)},
      {version: 1, extraction_id: '01900000-0000-7000-8000-000000000103', session_id: ids.s1, message_id: ids.m1, state: 'completed', attempts: 1, error: null, model: 'qwen3-1.7b', created_at: t(31), updated_at: t(30)}]};
    case 'memory_retry': return {};
    case 'workspaces': return {version: 1, workspaces: [coverage()]};
    case 'workspace_coverage': return coverage();
    case 'history_sessions': return {version: 1, sessions: [summary(ids.s1, 'Garden plan', 'succeeded', 30), summary(ids.s2, 'Edit chapter two', 'mixed', 120)]};
    case 'history_resolve':
      if (payload.folder_id) return {version: 1, status: 'resolved', kind: 'folder', folder: folders()[3], projection: {summary: 'Edited chapter two'},
        sessions: [{...summary(ids.s2, 'Edit chapter two', 'mixed', 120), prefixed_session_id: 'session_' + ids.s2, relationship: 'direct', folder_summary: 'Edited chapter two'}], folder_links: []};
      return {version: 1, status: 'resolved', kind: 'session', session: summary(ids.s2, 'Edit chapter two', 'mixed', 120), conversation_id: ids.conv,
        folder_links: [{version: 1, session_id: ids.s2, prefixed_session_id: 'session_' + ids.s2, project_id: ids.project, folder_id: ids.drafts, prefixed_folder_id: 'folder_' + ids.drafts,
          relative_path: 'drafts', relationship: 'direct', activity_kind: 'mixed', summary: 'Edited chapter two', outcome: 'mixed', attempt_count: 2, failure_count: 1, completed_count: 1, first_activity_at: t(140), last_activity_at: t(120)}],
        actions: [{id: 'a1', tool_identity: 'owner.report', operation_kind: 'modify', status: 'failed', result_summary: 'First attempt', error: 'File was locked'},
          {id: 'a2', tool_identity: 'owner.report', operation_kind: 'modify', status: 'succeeded', result_summary: 'Edited chapter two'}],
        decisions: [{id: 'd1', statement: 'Keep chapter two in first person'}], open_items: [{id: 'o1', text: 'Check the timeline in chapter three', status: 'open'}], artifacts: [],
        events: [], messages: [message(ids.m1, 'user', 'Tighten chapter two.', 130), message(ids.m2, 'assistant', 'Here is a tighter version…', 125)]};
    case 'providers': case 'provider_save': case 'provider_remove': case 'provider_test': case 'provider_call_cancel': {
      const tpl = {
        provider_kind: 'gemini', title: 'Google Gemini (AI Studio)', recommended: true,
        default_endpoint: 'https://example.com/v1beta/interactions', endpoint_host: 'example.com',
        api_version: 'v1beta-interactions', key_setup_host: 'aistudio.google.com/apikey',
        key_setup_instructions: 'Open aistudio.google.com/apikey in your browser, create a free API key, and paste it here.',
        residency_region: 'Google-managed global AI Studio endpoints',
        retention_free_quota: 'Requests send store=false by default so server-side interaction storage is off; free-tier prompts may still be reviewed by the provider.',
        retention_paid: 'Paid tier prompts are not used for model training; store=false disables server-side interaction storage.',
        store_remote: false, default_model: 'gemini-3.5-flash-lite',
        default_allowed_models: ['gemini-3.5-flash-lite', 'gemini-3.8-flash'],
        default_model_daily_call_limits: {'gemini-3.8-flash': 20, 'gemini-3.5-flash-lite': 500},
        default_daily_call_limit: 520, default_daily_token_limit: 500000,
        models: [
          {id: 'gemini-3.5-flash-lite', label: 'Gemini 3.5 Flash-Lite', free_daily_calls_preset: 500, free_rpm_preset: 15, free_tpm_preset: 250000, context_tokens: 1048576, max_output_tokens: 65536, modalities: ['text', 'image', 'audio', 'video'], supports_thinking: true, supports_tools: true, input_usd_per_1m: 0.1, output_usd_per_1m: 0.4, summary: 'High-volume free-quota default (15 RPM · 250K TPM · 500 RPD per key).'},
          {id: 'gemini-3.8-flash', label: 'Gemini 3.8 Flash', free_daily_calls_preset: 20, free_rpm_preset: 5, free_tpm_preset: 250000, context_tokens: 1048576, max_output_tokens: 65536, modalities: ['text', 'image', 'audio', 'video'], supports_thinking: true, supports_tools: true, input_usd_per_1m: 0.75, output_usd_per_1m: 3.75, summary: 'Stronger multimodal reasoning model (5 RPM · 250K TPM · 20 RPD per key).'},
        ],
      };
      if (operation === 'provider_remove') return {version: 1, removed: true, provider_id: payload?.provider_id ?? '01900000-0000-7000-8000-000000000901'};
      if (operation === 'provider_call_cancel') return {version: 1, cancelled: true};
      const rec = {
        version: 1, provider_id: '01900000-0000-7000-8000-000000000901', provider_kind: 'gemini',
        display_name: payload?.display_name || 'Google Gemini (AI Studio)',
        credential_ref: 'cred_01900000-0000-7000-8000-000000000902', credential_backend: 'os_keyring_secret_service',
        credential_fingerprint: '0123456789abcdef', endpoint_url: 'https://example.com/v1beta/interactions', endpoint_host: 'example.com',
        api_version: 'v1beta-interactions', residency_region: tpl.residency_region, retention_policy: tpl.retention_free_quota,
        store_remote: false, billing_tier: 'free_quota', timeout_ms: 30000,
        allowed_models: ['gemini-3.5-flash-lite', 'gemini-3.8-flash'], default_model: 'gemini-3.5-flash-lite',
        daily_call_limit: 520, daily_token_limit: 500000, daily_spend_usd_limit: 0,
        model_daily_call_limits: {'gemini-3.8-flash': 20, 'gemini-3.5-flash-lite': 500},
        enabled: true, last_tested_at: operation === 'provider_test' ? t(0) : null,
        last_test_status: operation === 'provider_test' ? 'passed' : null,
        last_test_detail: operation === 'provider_test' ? 'Synthetic fixture check passed.' : null,
        today_usage: {day_utc: '2026-11-12', calls_count: 0, succeeded_count: 0, failed_count: 0, input_tokens: 0, output_tokens: 0, thought_tokens: 0, cached_tokens: 0, total_tokens: 0, estimated_cost_usd: 0, by_model: {}},
        created_at: t(10), updated_at: t(0),
      };
      if (operation === 'provider_save') return rec;
      if (operation === 'provider_test') return {version: 1, provider: rec, call: null};
      return {version: 1, strict_local: false, templates: [tpl], providers: [], recent_calls: []};
    }
    case 'external_grants': return {version: 1, strict_local: false, grants: []};
    case 'external_grant_create': return {
      version: 1, grant_id: '01900000-0000-7000-8000-000000000911', provider_id: payload?.provider_id ?? '01900000-0000-7000-8000-000000000901',
      provider_display_name: 'Google Gemini (AI Studio)', provider_kind: 'gemini', endpoint_host: 'example.com',
      scope_type: payload?.scope_type ?? 'turn', scope_id: payload?.scope_id ?? 'turn_fixture1', session_id: payload?.session_id ?? null,
      project_id: null, folder_id: null, task_summary: payload?.task_summary ?? '',
      allowed_models: payload?.allowed_models ?? ['gemini-3.5-flash-lite'], allowed_sensitivities: ['shareable', 'project_private', 'user_private'],
      allow_local_only: false, allow_tool_results: false, allow_retries: false, allow_child_calls: false,
      max_calls: payload?.max_calls ?? 1, calls_used: 0, max_input_tokens: 16384, max_output_tokens: 2048,
      input_tokens_used: 0, output_tokens_used: 0, max_spend_usd: 0, spend_used_usd: 0, approved_manifest_sha256: null,
      status: 'active', created_at: t(0), expires_at: t(-10), revoked_at: null, revoke_reason: null,
    };
    case 'external_grant_revoke': return {version: 1, revoked: true, grant_ids: [payload?.grant_id ?? '01900000-0000-7000-8000-000000000911'], cancelled_inflight_calls: 0};
    case 'external_command': return {version: 1, action: 'mode_local', summary: 'Returned to local-only mode.', strict_local: true, grant: null, revoked_grant_ids: [], cancelled_inflight_calls: 0};
    case 'external_preview': return {
      version: 1, manifest_sha256: '7'.repeat(64), provider_id: payload?.provider_id ?? '01900000-0000-7000-8000-000000000901',
      provider_display_name: 'Google Gemini (AI Studio)', provider_kind: 'gemini',
      endpoint_url: 'https://example.com/v1beta/interactions', endpoint_host: 'example.com',
      residency_region: 'Google-managed global AI Studio endpoints',
      retention_policy: 'Requests send store=false by default so server-side interaction storage is off.',
      store_remote: false, model: payload?.model || 'gemini-3.5-flash-lite',
      project_id: null, folder_id: null, allow_local_only: false, tools_offered: [],
      total_budget_tokens: 4096, reserved_output_tokens: 512, estimated_input_tokens: 84,
      entries: [{
        version: 1, source_type: 'conversation_turn', source_id: 'pending_user_prompt', title_or_label: 'user message',
        revision_or_hash: '8'.repeat(64), reason: 'Current request', token_count: 24, byte_size: 48,
        sensitivity: 'user_private', destination_eligibility: ['local_runtime', 'external_provider'],
        freshness: 'fresh', freshness_basis: 'canonical_revision', excerpt: payload?.content ?? 'Preview request', excerpt_truncated: false,
      }],
      omitted_items: [], omitted_count: 0, matching_grant: null,
    };
    case 'external_send': {
      const cid = payload?.conversation_id ?? ids.conv;
      const u = {...message(crypto.randomUUID(), 'user', payload?.content ?? '', 0), conversation_id: cid};
      const a = {...message(crypto.randomUUID(), 'assistant', 'Synthetic external preview reply.', 0), conversation_id: cid, model: payload?.model || 'gemini-3.5-flash-lite'};
      return {version: 1, conversation_id: cid, grant_id: '01900000-0000-7000-8000-000000000911', manifest_id: '01900000-0000-7000-8000-000000000912', manifest_sha256: payload?.expected_manifest_sha256 ?? '7'.repeat(64), user_message: u, assistant_message: a, calls: []};
    }
    case 'service_status':
    case 'service_control': {
      const enabled = payload?.action === 'enable';
      return {
        version: 1, enabled, detached: enabled, supervisor_pid: 4242,
        active_responsibilities: 0, waiting_responsibilities: 0, scheduled_wakeups: 0,
        window_close_behavior: enabled ? 'Closing the desktop window keeps the local background service and active responsibilities running.' : 'Background service is off: closing or quitting the app stops local agent execution.',
        responsibility_stop_behavior: 'Stopping a responsibility cancels its active runs and scheduled wakeups without stopping other responsibilities.',
        service_quit_behavior: 'Quitting the background service checkpoints and stops all local agent execution until started again.',
        host_poweroff_notice: 'Local agents run on this computer only: sleeping or powering off the machine pauses local work until the host starts again.',
        consumer_cursors: {desktop_ui: 0, agent_scheduler: 0},
      };
    }
    case 'agents': {
      return {
        version: 1, responsibilities: [], recent_runs: [], upcoming_wakeups: [], notifications: [], unread_notifications: 0,
        service: {
          version: 1, enabled: false, detached: false, supervisor_pid: 4242,
          active_responsibilities: 0, waiting_responsibilities: 0, scheduled_wakeups: 0,
          window_close_behavior: 'Background service is off: closing or quitting the app stops local agent execution.',
          responsibility_stop_behavior: 'Stopping a responsibility cancels its active runs and scheduled wakeups without stopping other responsibilities.',
          service_quit_behavior: 'Quitting the background service checkpoints and stops all local agent execution until started again.',
          host_poweroff_notice: 'Local agents run on this computer only: sleeping or powering off the machine pauses local work until the host starts again.',
          consumer_cursors: {desktop_ui: 0, agent_scheduler: 0},
        },
      };
    }
    case 'agent_stop_all': return {
      version: 1, stopped_responsibilities: 0, cancelled_agent_runs: 0, cancelled_wakeups: 0, cancelled_jobs: 0,
      cancelled_harness_runs: 0, cancelled_tool_calls: 0, cancelled_external_calls: 0, cancelled_messages: 0,
      summary: 'Stopped 0 responsibilities, 0 agent runs, 0 wakeups, 0 jobs, 0 harness runs, 0 tool calls, 0 external calls, and 0 replies.',
    };
    case 'agent_command': return {version: 1, action: 'status', summary: '0 responsibilities configured.', responsibilities: []};
    case 'workers': return {
      version: 1,
      strict_local: false,
      workers: [],
      active_grants: [],
      recent_snapshots: [],
      dispatches: [],
      changesets: [],
      artifacts: [],
      recent_diagnostics: [],
      onboarding_guides: [
        {
          version: 1,
          profile_kind: 'vps',
          label: 'User-Owned Linux VPS (Ubuntu / Debian / Fedora)',
          qualification: 'verified_m7',
          profile_implemented: true,
          live_verification_status: 'verified_live_vps',
          qualification_summary: 'Verified in Milestone 7 on real Ubuntu 24.04 LTS VPS over pinned OpenSSH and TLS.',
          cost_ownership_summary: '100% user-owned host: billed directly by your VPS provider with zero assistant markup.',
          hosted_inference_separation_summary: 'Remote worker execution is separate from hosted model APIs; tool and model execution classes require distinct opt-ins.',
          non_destructive_lifecycle_summary: 'Revoking a worker disconnects it and purges assistant state without modifying foreign containers or OS packages.',
          recommended_transport: 'ssh',
          prerequisites: ['Linux x86_64/aarch64 with Python 3.10+', 'Pinned SSH known_hosts key'],
          steps: [{version: 1, step_number: 1, title: 'Pin SSH host key', detail: 'Paste exact known_hosts entry.'}],
        },
        {
          version: 1,
          profile_kind: 'gcp_vm',
          label: 'Google Cloud Compute Engine Linux VM',
          qualification: 'pending_m8_verification',
          profile_implemented: true,
          live_verification_status: 'pending_live_vm',
          qualification_summary: 'M8 GCE profile implemented and verified against local/simulated GCE DMI daemon; live cloud VM verification awaits an owner GCE VM target.',
          cost_ownership_summary: '100% user-owned Google Cloud billing project; acknowledge VM budget alerts before enrollment.',
          hosted_inference_separation_summary: 'Enrolling a GCE worker never enables Gemini API or Vertex AI hosted inference.',
          non_destructive_lifecycle_summary: 'preserve_existing_vm: revoking or stopping never deletes or terminates your Compute Engine instance.',
          recommended_transport: 'ssh',
          prerequisites: ['Existing GCE Linux VM (Ubuntu/Debian)', 'Zone + instance name + pinned SSH known_hosts key'],
          steps: [{version: 1, step_number: 1, title: 'Bootstrap GCE worker', detail: 'Run deploy/gcp/bootstrap_gcp_vm.sh on your VM and paste its SSH host key.'}],
        },
        {
          version: 1,
          profile_kind: 'azure_vm',
          label: 'Microsoft Azure Linux Virtual Machine',
          qualification: 'pending_m8_verification',
          profile_implemented: true,
          live_verification_status: 'pending_live_vm',
          qualification_summary: 'M8 Azure VM profile implemented and verified against local/simulated Azure DMI daemon; live cloud VM verification awaits an owner Azure VM target.',
          cost_ownership_summary: '100% user-owned Azure subscription/credits; acknowledge Azure Cost Management budget alerts before enrollment.',
          hosted_inference_separation_summary: 'Enrolling an Azure VM worker never enables Azure OpenAI or Azure AI Foundry hosted inference.',
          non_destructive_lifecycle_summary: 'preserve_existing_vm: revoking or stopping never deallocates or deletes your Azure VM or NICs.',
          recommended_transport: 'ssh',
          prerequisites: ['Existing Azure Linux VM (Ubuntu/Debian)', 'Region + VM name + pinned SSH known_hosts key'],
          steps: [{version: 1, step_number: 1, title: 'Bootstrap Azure worker', detail: 'Run deploy/azure/bootstrap_azure_vm.sh on your VM and paste its SSH host key.'}],
        },
      ],
    };
    case 'worker_diagnose': return {
      version: 1,
      diagnostic_id: '01900000-0000-7000-8000-000000000951',
      worker_id: payload?.worker_id ?? '01900000-0000-7000-8000-000000000950',
      worker_name: 'Fixture Worker',
      profile_kind: 'vps',
      transport_kind: 'ssh',
      overall_status: 'healthy',
      summary: 'All 6 worker diagnostic checks passed in browser fixture preview.',
      latency_ms: 12,
      checks: [],
      remediation_steps: [],
      cleanup: {
        version: 1,
        active_owned_tasks: 0,
        pending_transfers: 0,
        unmerged_changesets: 0,
        conflict_changesets: 0,
        pending_cancellations: 0,
        pending_deletion_purges: 0,
        failed_dispatches: 0,
      },
      created_at: t(0),
    };
    case 'worker_command': return {version: 1, action: 'list', summary: '0 remote worker(s) configured.', workers: []};
    default: return {};
  }
}
