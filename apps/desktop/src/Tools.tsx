import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {shortDate, shortHash, toolStatusLabel, toolEffectLabel, toolFacts, toolResultText, changesetLabel} from './management';
import {HarnessTracePanel} from './Trace';
import type {BrowserStatus, ToolImage, ConnectorSites, CustomizationState, HarnessRun, HarnessRunPage, RoutingOverview, Settings, ToolCallPage, ToolCallRecord, ToolCatalog, ToolDescription, ToolEffects, WorkspacePage} from './generated/contracts';

function newKey(prefix: string) {return prefix + '_' + crypto.randomUUID().replaceAll('-', '');}
type Field = {name: string; type: string; description?: string; minimum?: number; maximum?: number; maxLength?: number; enum?: unknown[]};
function fields(tool: ToolDescription): Field[] {
  const properties = (tool.input_schema as {properties?: Record<string, Omit<Field, 'name'>>}).properties ?? {};
  return Object.entries(properties).map(([name, spec]) => ({name, ...spec}));
}
const settled = new Set(['denied', 'invalid', 'succeeded', 'failed', 'timed_out', 'cancelled', 'interrupted', 'uncertain']);
const harnessSettled = new Set(['completed', 'cancelled', 'failed']);
type FolderChoice = {id: string; label: string};
type Command = {exit_code: number; stdout: string; stderr: string; command?: string; confinement?: {network: string; folder_access: string; hidden_folders: string[]}};

function CommandOutput({result}: {result: Command}) {
  return <div className="command-output">
    <p className="muted">Exit code {result.exit_code}{result.confinement ? ` · no network · folder ${result.confinement.folder_access}${result.confinement.hidden_folders.length ? ` · hidden: ${result.confinement.hidden_folders.join(', ')}` : ''}` : ''}</p>
    {result.stdout ? <pre className="tool-result" aria-label="Output">{result.stdout}</pre> : null}
    {result.stderr ? <pre className="tool-result tool-stderr" aria-label="Errors">{result.stderr}</pre> : null}
  </div>;
}

type WebSummary = {title: string; final_url: string; status: number; bytes: number; excerpt: string; text_truncated: boolean;
  network: {destination: string; contacted: {host: string; address: string}[]; redirects: string[]; encrypted: boolean; profile: string; cookies_sent: number}};

function WebResult({result}: {result: WebSummary}) {
  return <div className="command-output" data-web-result>
    <p><strong>{result.title || '(no title)'}</strong> · status {result.status} · {result.bytes.toLocaleString()} bytes</p>
    <p className="muted">Contacted {result.network.contacted.map(c => `${c.host} (${c.address})`).join(' → ')}{result.network.redirects.length ? ` · redirected to ${result.network.redirects.join(', ')}` : ''} · {result.network.encrypted ? 'encrypted' : 'not encrypted (test only)'} · {result.network.profile}, {result.network.cookies_sent} cookies sent</p>
    {result.excerpt ? <pre className="tool-result" aria-label="Page text (excerpt)">{result.excerpt}</pre> : null}
  </div>;
}

type PageSummary = {title: string; url: string; text_excerpt?: string; elements?: {ref: number; kind: string; label: string}[]; typed_characters?: number; pressed?: string;
  screenshot?: {sha256: string; bytes: number}; network?: {contacted: {host: string; count: number; address: string | null}[]; refused: {host: string; count: number}[]}};

function PageResult({call}: {call: ToolCallRecord}) {
  const page = call.result_summary as unknown as PageSummary;
  const [image, setImage] = useState<string | null>(null);
  return <div className="command-output" data-page-result>
    <p><strong>{page.title || '(no title)'}</strong> · <code>{page.url}</code></p>
    {page.typed_characters != null ? <p className="muted">Typed {page.typed_characters} characters</p> : null}
    {page.pressed ? <p className="muted">Pressed a {page.pressed}{(page as {in_form?: boolean}).in_form ? ' in a form' : ''}</p> : null}
    {page.network ? <p className="muted">Contacted {page.network.contacted.map(c => `${c.host} (${c.count})`).join(', ') || 'nothing'}{page.network.refused.length ? ` · refused ${page.network.refused.map(r => r.host).join(', ')}` : ''}</p> : null}
    {page.elements?.length ? <details><summary>{page.elements.length} links, buttons and fields</summary><ol className="trace-events">{page.elements.map(e => <li key={e.ref}>#{e.ref} {e.kind}: {e.label || '(no label)'}</li>)}</ol></details> : null}
    {page.screenshot ? (image ? <img className="browser-shot" alt={`Screenshot of ${page.title || page.url}`} src={image}/>
      : <button className="text-button" onClick={() => void request<ToolImage>('tool_image', {call_id: call.call_id}).then(v => setImage(`data:${v.media_type};base64,${v.data_base64}`))}>Show screenshot</button>) : null}
  </div>;
}

function Change({call}: {call: ToolCallRecord}) {
  const change = call.changeset!;
  return <details className="changeset" open={change.state === 'proposed'}>
    <summary><code>{change.path}</code> · {changesetLabel(change)}</summary>
    <pre className="tool-result diff" aria-label={`Changes to ${change.path}`}>{change.diff || '(no text changes)'}{change.diff_truncated ? '\n… (longer change shortened here)' : ''}</pre>
  </details>;
}

export function Tools() {
  const [catalog, setCatalog] = useState<ToolCatalog | null>(null);
  const [calls, setCalls] = useState<ToolCallRecord[]>([]);
  const [folders, setFolders] = useState<FolderChoice[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [trying, setTrying] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [folder, setFolder] = useState('');
  const [effects, setEffects] = useState<ToolEffects | null>(null);
  const [sites, setSites] = useState<ConnectorSites | null>(null);
  const [newSite, setNewSite] = useState('');
  const [browser, setBrowser] = useState<BrowserStatus | null>(null);
  const [accountLabel, setAccountLabel] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);
  const [assistantBrowser, setAssistantBrowser] = useState('off');
  const [toolRouting, setToolRouting] = useState<'auto' | 'all'>('auto');
  const [reasoningMode, setReasoningMode] = useState<'off' | 'auto' | 'on'>('off');
  const [routing, setRouting] = useState<RoutingOverview | null>(null);
  const [customizations, setCustomizations] = useState<CustomizationState | null>(null);
  const [instructionsDraft, setInstructionsDraft] = useState('');
  const [instructionsDirty, setInstructionsDirty] = useState(false);
  const [toolLimitsDraft, setToolLimitsDraft] = useState<Record<string, {enabled: boolean; timeout_ms: string; require_approval: boolean}>>({});
  const [toolLimitsDirty, setToolLimitsDirty] = useState(false);
  const emptySkillDraft = {editing: false, id: '', name: '', description: '', instructions: '', allowed_tools: ['memory.search'] as string[], restrict_to_allowed_tools: true, enabled: true};
  const [skillDraft, setSkillDraft] = useState(emptySkillDraft);
  const [harness, setHarness] = useState<HarnessRunPage | null>(null);
  const [harnessPrompt, setHarnessPrompt] = useState('');
  const [harnessFolder, setHarnessFolder] = useState('');
  const [harnessSkill, setHarnessSkill] = useState('');
  const [tracedRuns, setTracedRuns] = useState<string[]>([]);

  const syncToolLimits = useCallback((custom: CustomizationState) => {
    const nextLimits: Record<string, {enabled: boolean; timeout_ms: string; require_approval: boolean}> = {};
    for (const ct of custom.configurable_tools) {
      const cur = (custom.current.tool_settings?.[ct.name] ?? {}) as {enabled?: boolean; timeout_ms?: number; require_approval?: boolean};
      nextLimits[ct.name] = {
        enabled: cur.enabled !== false,
        timeout_ms: String(cur.timeout_ms ?? ct.default_timeout_ms),
        require_approval: ct.mandatory_approval || Boolean(cur.require_approval),
      };
    }
    setToolLimitsDraft(nextLimits);
  }, []);

  useEffect(() => {
    if (!native) return;
    void request<Settings>('settings').then(value => {
      setAssistantBrowser(value.assistant_browser ?? 'off');
      setToolRouting((value.tool_routing as 'auto' | 'all' | undefined) ?? 'auto');
      setReasoningMode((value.reasoning_mode as 'off' | 'auto' | 'on' | undefined) ?? 'off');
    }).catch(() => {});
  }, []);

  const refresh = useCallback(async () => {
    if (!native) return;
    try {
      const [next, page, allowed, browse, custom, harn, route] = await Promise.all([
        request<ToolCatalog>('tools'),
        request<ToolCallPage>('tool_calls'),
        request<ConnectorSites>('tool_sites'),
        request<BrowserStatus>('browser_status'),
        request<CustomizationState>('customizations'),
        request<HarnessRunPage>('harness'),
        request<RoutingOverview>('routing'),
      ]);
      setCatalog(next); setCalls(page.calls); setSites(allowed); setBrowser(browse);
      setCustomizations(custom); setHarness(harn); setRouting(route);
      if (!instructionsDirty) setInstructionsDraft(custom.current.custom_instructions ?? '');
      if (!toolLimitsDirty) syncToolLimits(custom);
      setError(null);
    } catch (failure) {setError(String(failure));}
  }, [instructionsDirty, toolLimitsDirty, syncToolLimits]);
  useEffect(() => {
    if (!native) return;
    void request<WorkspacePage>('workspaces').then(page => setFolders(page.workspaces.flatMap(w => (w.folders ?? [])
      .filter(f => ['eligible', 'read_only'].includes(f.status) && !f.retired_at)
      .map(f => ({id: f.folder_id, label: w.name + (f.relative_path === '.' ? '' : '/' + f.relative_path)}))))).catch(() => setFolders([]));
  }, []);
  useEffect(() => {
    let disposed = false; let timer: ReturnType<typeof setTimeout>;
    async function loop() {await refresh(); if (!disposed) timer = setTimeout(loop, 1500);}
    void loop();
    return () => {disposed = true; clearTimeout(timer);};
  }, [refresh]);

  async function run<T>(operation: string, payload: Record<string, unknown>, done: (value: T) => void) {
    setBusy(true); setError(null); setNotice(null);
    try {done(await request<T>(operation, payload)); void refresh();}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  function arguments_(tool: ToolDescription): Record<string, unknown> | null {
    const out: Record<string, unknown> = {};
    for (const field of fields(tool)) {
      const raw = values[tool.name + '.' + field.name] ?? '';
      if (!raw.trim()) continue;
      if (field.type === 'integer' || field.type === 'number') {
        const value = Number(raw);
        if (!Number.isFinite(value)) {setError(`${field.name} must be a number`); return null;}
        out[field.name] = value;
      } else out[field.name] = field.name === 'content' ? raw : raw.trim();
    }
    return out;
  }
  const support = catalog?.model_support;
  const supportText = catalog?.assistant_tools === 'off' ? 'Turned off. The assistant answers without tools.'
    : !support ? 'Checking whether the current model can make tool requests…'
    : support.passed ? `${support.model} made a correct structured tool request (format check ${shortDate(support.checked_at)}). Tools are offered in Chat.`
    : `${support.model} could not make a reliable tool request, so tools are not offered: ${support.detail}`;
  const waiting = calls.filter(call => call.status === 'needs_approval');
  const setValue = (key: string, value: string) => setValues(current => ({...current, [key]: value}));

  return <div className="tools">
    <section className="intro compact"><h1>Tools.</h1>
      <p>What the assistant can look up or change while it answers, what each tool can reach, and every time one was used.</p></section>
    {!native ? <div className="notice" role="status">This browser preview shows the interface. Open the desktop app to use tools.</div> : null}
    {error ? <div className="error" role="alert">{error}</div> : null}
    {notice ? <div className="notice" role="status">{notice}</div> : null}

    {waiting.length ? <section className="data-section approvals" aria-labelledby="approvals-heading">
      <h2 id="approvals-heading">Waiting for your approval</h2>
      <p className="muted">The assistant asked for these. Nothing has run or changed. Approving runs exactly what is shown, once.</p>
      <ul className="plain-list tool-calls">{waiting.map(call => <li key={call.call_id} data-call={call.call_id} data-status={call.status}>
        <div className="tool-head"><div><h3>{call.title}</h3><p className="muted">Requested by the assistant · {shortDate(call.created_at)}</p></div>
          <span className="pill status-needs_approval">{toolStatusLabel(call)}</span></div>
        {call.changeset ? <Change call={call}/> : <pre className="tool-result" aria-label="Request">{String((call.arguments as {command?: string}).command ?? (call.arguments as {url?: string}).url
          ?? ((call.arguments as {text?: string}).text != null ? `Type “${(call.arguments as {text: string}).text}” into field #${(call.arguments as {ref: number}).ref}` : null)
          ?? ((call.arguments as {ref?: number}).ref != null ? `Press button #${(call.arguments as {ref: number}).ref}` : null) ?? JSON.stringify(call.arguments))}</pre>}
        <div className="job-actions">
          <button className="primary" disabled={busy} onClick={() => void run('tool_approve', {call_id: call.call_id, idempotency_key: newKey('approve')}, () => setNotice(`${call.title} approved.`))}>Approve</button>
          <button className="secondary" disabled={busy} onClick={() => void run('tool_decline', {call_id: call.call_id, idempotency_key: newKey('decline')}, () => setNotice('Declined. Nothing was changed.'))}>Decline</button>
        </div>
      </li>)}</ul>
    </section> : null}

    <section className="data-section" aria-labelledby="assistant-tools-heading">
      <h2 id="assistant-tools-heading">Let the assistant use tools</h2>
      <p className="muted">When this is on, the assistant may run tools that only read: the time, facts you approved, and, in a chat about a project folder, that folder’s files and read-only commands. Writing a file or running a command that can change things is saved for your approval first. Commands never reach the network or other folders. A tool’s answer is treated as information, never as permission.</p>
      <div className="retention-grid">
        <label htmlFor="assistant-tools">In Chat</label>
        <select id="assistant-tools" disabled={busy || !catalog} value={catalog?.assistant_tools ?? 'off'}
          onChange={event => void run<Settings>('settings_set', {assistant_tools: event.target.value},
            value => setNotice(value.assistant_tools === 'read_only' ? 'Saved. Tools are offered once the model passes its check.' : 'Saved. The assistant answers without tools.'))}>
          <option value="off">Off</option><option value="read_only">Read-only tools; ask me before changes</option></select>
        <label htmlFor="tool-routing">Tool routing</label>
        <select id="tool-routing" disabled={busy || !catalog} value={toolRouting}
          onChange={event => {const nextMode = event.target.value as 'auto' | 'all'; void run<Settings>('settings_set', {tool_routing: nextMode},
            value => {setToolRouting((value.tool_routing as 'auto' | 'all') ?? nextMode); setNotice('Saved tool routing preference.');});}}>
          <option value="auto">Automatic relevant subset (saves context tokens)</option>
          <option value="all">Offer every eligible tool on each turn</option></select>
        <label htmlFor="reasoning-mode">Model reasoning</label>
        <select id="reasoning-mode" disabled={busy || !catalog} value={reasoningMode}
          onChange={event => {const nextMode = event.target.value as 'off' | 'auto' | 'on'; void run<Settings>('settings_set', {reasoning_mode: nextMode},
            value => {setReasoningMode((value.reasoning_mode as 'off' | 'auto' | 'on') ?? nextMode); setNotice('Saved model reasoning preference.');});}}>
          <option value="off">Off (fastest replies on CPU)</option>
          <option value="auto">Automatic on complex step-by-step questions</option>
          <option value="on">Always think before answering</option></select>
      </div>
      <p className="data-result" data-tool-support={support?.passed ? 'passed' : support ? 'failed' : 'none'}>{supportText}</p>
      {routing?.active.model ? <p className="muted" data-qualification-tier={routing.active.tier}>
        Qualification for <strong>{routing.active.model}</strong>: {routing.active.task_qualified ? 'task-qualified' : 'format-only (not task-qualified)'} · {routing.active.summary}
      </p> : null}
      {routing?.active.warning ? <div className="notice" role="status" data-qualification-warning>{routing.active.warning}</div> : null}
    </section>

    <section className="data-section" aria-labelledby="customizations-heading" data-customization-rev={customizations?.current.revision_number ?? 1}>
      <h2 id="customizations-heading">Customizations &amp; skills</h2>
      <p className="muted">Versioned instructions, reusable skills, and stricter tool limits. Every update creates a numbered revision you can roll back, running work keeps the revision it started with, and no skill or prompt can widen permissions.</p>
      {customizations ? <>
        <p className="data-result">Active revision <strong>#{customizations.current.revision_number}</strong> · <code>{shortHash(customizations.current.effective_sha256)}</code> · {customizations.current.summary}</p>
        <form onSubmit={event => {event.preventDefault();
          void run<CustomizationState>('customizations_update', {idempotency_key: newKey('cust'), summary: instructionsDraft.trim() ? 'Updated custom instructions' : 'Cleared custom instructions', custom_instructions: instructionsDraft},
            value => {setCustomizations(value); setInstructionsDirty(false); setInstructionsDraft(value.current.custom_instructions); setNotice(`Saved customization revision #${value.current.revision_number}.`);});}}>
          <label htmlFor="custom-instructions">Custom assistant instructions</label>
          <textarea id="custom-instructions" rows={3} maxLength={2000} placeholder="Optional standing style or workflow preferences (never overrides safety or approval rules)"
            value={instructionsDraft} onChange={event => {setInstructionsDraft(event.target.value); setInstructionsDirty(true);}}/>
          <div className="job-actions"><button className="secondary" disabled={busy}>Save instructions</button></div>
        </form>
        <h3>Skills</h3>
        <ul className="plain-list tool-list">{customizations.current.skills.map(skill => <li key={skill.id} data-skill={skill.id} data-enabled={skill.enabled ? 'true' : 'false'}>
          <div className="tool-head">
            <div><h4>{skill.name} <span className="muted">({skill.id} · v{skill.version}{skill.built_in ? ' · built-in' : ''})</span></h4><p>{skill.description}</p></div>
            <div className="job-actions">
              {!skill.built_in ? <button type="button" className="text-button" data-skill-edit={skill.id} disabled={busy}
                onClick={() => setSkillDraft({editing: true, id: skill.id, name: skill.name, description: skill.description, instructions: skill.instructions, allowed_tools: [...(skill.allowed_tools ?? [])], restrict_to_allowed_tools: Boolean(skill.restrict_to_allowed_tools), enabled: Boolean(skill.enabled)})}>Edit</button> : null}
              {!skill.built_in ? <button type="button" className="text-button" data-skill-remove={skill.id} disabled={busy}
                onClick={() => {
                  const updatedSkills = customizations.current.skills.filter(item => item.id !== skill.id);
                  void run<CustomizationState>('customizations_update', {idempotency_key: newKey('skillrm'), summary: `Removed custom skill ${skill.name}`, skills: updatedSkills},
                    value => {setCustomizations(value); if (skillDraft.id === skill.id) setSkillDraft(emptySkillDraft); setNotice(`Removed ${skill.name} (revision #${value.current.revision_number}).`);});
                }}>Remove</button> : null}
              <button type="button" className={skill.enabled ? 'secondary' : 'primary'} data-skill-toggle={skill.id} disabled={busy}
                onClick={() => {
                  const updatedSkills = customizations.current.skills.map(item => item.id === skill.id ? {...item, enabled: !item.enabled} : item);
                  void run<CustomizationState>('customizations_update', {idempotency_key: newKey('skill'), summary: `${!skill.enabled ? 'Enabled' : 'Disabled'} skill ${skill.name}`, skills: updatedSkills},
                    value => {setCustomizations(value); setNotice(`${!skill.enabled ? 'Enabled' : 'Disabled'} ${skill.name} (revision #${value.current.revision_number}).`);});
                }}>{skill.enabled ? 'Disable skill' : 'Enable skill'}</button>
            </div>
          </div>
          {skill.restrict_to_allowed_tools ? <p className="muted">Restricts assistant tools while active to: <code>{(skill.allowed_tools ?? []).join(', ') || 'none'}</code></p> : null}
        </li>)}</ul>
        {customizations.revisions.length > 1 ? <details data-revision-history><summary>Revision history ({customizations.revisions.length} revisions)</summary>
          <ol className="plain-list">{customizations.revisions.map(rev => <li key={rev.revision_number} data-revision={rev.revision_number}>
            <strong>#{rev.revision_number}</strong> ({rev.action}) · <code>{shortHash(rev.effective_sha256)}</code> · {rev.summary} · <span className="muted">{shortDate(rev.created_at)}</span>
            {rev.revision_number !== customizations.current.revision_number ? <> · <button type="button" className="text-button" disabled={busy}
              onClick={() => void run<CustomizationState>('customizations_rollback', {idempotency_key: newKey('rollback'), target_revision: rev.revision_number},
                value => {setCustomizations(value); setInstructionsDirty(false); setInstructionsDraft(value.current.custom_instructions); setToolLimitsDirty(false); syncToolLimits(value); setNotice(`Rolled back to #${rev.revision_number} as revision #${value.current.revision_number}.`);})}>Roll back</button></> : <span className="badge">Current</span>}
          </li>)}</ol></details> : null}
        <details data-custom-skill-editor open={skillDraft.editing}>
          <summary>{skillDraft.editing ? `Edit custom skill (${skillDraft.id})` : 'Add a custom skill'}</summary>
          <form className="tool-try" onSubmit={event => {
            event.preventDefault();
            const cleanId = skillDraft.id.trim();
            if (!/^[a-z0-9][a-z0-9_-]{1,47}$/.test(cleanId)) {setError('Skill ID must be 2–48 lowercase letters, digits, hyphens, or underscores.'); return;}
            if (!skillDraft.name.trim() || !skillDraft.description.trim() || !skillDraft.instructions.trim()) {setError('Fill in name, description, and instructions for the custom skill.'); return;}
            const entry = {id: cleanId, name: skillDraft.name.trim(), description: skillDraft.description.trim(), instructions: skillDraft.instructions.trim(), allowed_tools: skillDraft.allowed_tools, restrict_to_allowed_tools: skillDraft.restrict_to_allowed_tools, enabled: skillDraft.enabled};
            const exists = customizations.current.skills.some(s => s.id === cleanId);
            const nextSkills = exists ? customizations.current.skills.map(s => s.id === cleanId ? {...s, ...entry} : s) : [...customizations.current.skills, entry];
            void run<CustomizationState>('customizations_update', {idempotency_key: newKey('cskill'), summary: `${exists ? 'Updated' : 'Added'} custom skill ${entry.name}`, skills: nextSkills},
              value => {setCustomizations(value); setSkillDraft(emptySkillDraft); setNotice(`Saved custom skill ${entry.name} (revision #${value.current.revision_number}).`);});
          }}>
            <label>Skill ID (lowercase, e.g. <code>code_review</code>)
              <input value={skillDraft.id} readOnly={skillDraft.editing} maxLength={48} placeholder="code_review" onChange={event => setSkillDraft(cur => ({...cur, id: event.target.value}))}/></label>
            <label>Name
              <input value={skillDraft.name} maxLength={80} placeholder="Code Review" onChange={event => setSkillDraft(cur => ({...cur, name: event.target.value}))}/></label>
            <label>Description
              <input value={skillDraft.description} maxLength={240} placeholder="Inspect scoped files and summarize concrete risks." onChange={event => setSkillDraft(cur => ({...cur, description: event.target.value}))}/></label>
            <label>Instructions
              <textarea rows={3} maxLength={2000} placeholder="List findings with file paths and line numbers." value={skillDraft.instructions} onChange={event => setSkillDraft(cur => ({...cur, instructions: event.target.value}))}/></label>
            <fieldset className="plain-list">
              <legend className="muted">Allowed local read-only tools (never write, approval-gated, or network tools)</legend>
              {customizations.configurable_tools.filter(ct => ct.side_effect === 'observe' && !ct.mandatory_approval && !(catalog?.tools.find(t => t.name === ct.name)?.network.length) && !ct.name.startsWith('web.') && !ct.name.startsWith('browser.')).map(ct => (
                <label key={ct.name} className="toggle">
                  <input type="checkbox" checked={skillDraft.allowed_tools.includes(ct.name)}
                    onChange={event => setSkillDraft(cur => ({...cur, allowed_tools: event.target.checked ? [...cur.allowed_tools, ct.name] : cur.allowed_tools.filter(n => n !== ct.name)}))}/>
                  {ct.title} (<code>{ct.name}</code>)
                </label>
              ))}
            </fieldset>
            <label className="toggle"><input type="checkbox" checked={skillDraft.restrict_to_allowed_tools} onChange={event => setSkillDraft(cur => ({...cur, restrict_to_allowed_tools: event.target.checked}))}/>Restrict assistant to only the checked tools while active</label>
            <label className="toggle"><input type="checkbox" checked={skillDraft.enabled} onChange={event => setSkillDraft(cur => ({...cur, enabled: event.target.checked}))}/>Enable skill immediately</label>
            <div className="job-actions">
              <button className="secondary" disabled={busy}>Save custom skill</button>
              {skillDraft.editing ? <button type="button" className="text-button" onClick={() => setSkillDraft(emptySkillDraft)}>Cancel edit</button> : null}
            </div>
          </form>
        </details>
        {customizations.configurable_tools.length ? <details data-tool-limits>
          <summary>Tighten per-tool limits ({customizations.configurable_tools.length} tools)</summary>
          <p className="muted">You can disable individual tools, require your approval before a read-only tool runs, or lower a tool’s timeout ceiling (minimum 500 ms). Built-in safety ceilings and mandatory approvals can never be loosened.</p>
          <form className="tool-try" onSubmit={event => {
            event.preventDefault();
            const payloadMap: Record<string, {enabled: boolean; timeout_ms: number; require_approval: boolean}> = {};
            for (const ct of customizations.configurable_tools) {
              const entry = toolLimitsDraft[ct.name] ?? {enabled: true, timeout_ms: String(ct.default_timeout_ms), require_approval: ct.mandatory_approval};
              const ms = Number(entry.timeout_ms);
              if (!Number.isInteger(ms) || ms < 500 || ms > ct.default_timeout_ms) {
                setError(`Timeout for ${ct.name} must be an integer between 500 and ${ct.default_timeout_ms} ms.`);
                return;
              }
              payloadMap[ct.name] = {enabled: entry.enabled, timeout_ms: ms, require_approval: ct.mandatory_approval ? true : entry.require_approval};
            }
            void run<CustomizationState>('customizations_update', {idempotency_key: newKey('tlimits'), summary: 'Updated per-tool limits', tool_settings: payloadMap},
              value => {setCustomizations(value); setToolLimitsDirty(false); syncToolLimits(value); setNotice(`Saved per-tool limits (revision #${value.current.revision_number}).`);});
          }}>
            <ul className="plain-list">{customizations.configurable_tools.map(ct => {
              const entry = toolLimitsDraft[ct.name] ?? {enabled: true, timeout_ms: String(ct.default_timeout_ms), require_approval: ct.mandatory_approval};
              return <li key={ct.name} data-tool-limit={ct.name}>
                <strong>{ct.title}</strong> <span className="muted">(<code>{ct.name}</code> · ceiling {ct.default_timeout_ms} ms)</span>
                <div className="retention-grid">
                  <label className="toggle"><input type="checkbox" checked={entry.enabled} disabled={busy}
                    onChange={event => {setToolLimitsDirty(true); setToolLimitsDraft(cur => ({...cur, [ct.name]: {...entry, enabled: event.target.checked}}));}}/>Enabled for assistant</label>
                  <label className="toggle"><input type="checkbox" checked={ct.mandatory_approval || entry.require_approval} disabled={busy || ct.mandatory_approval}
                    onChange={event => {setToolLimitsDirty(true); setToolLimitsDraft(cur => ({...cur, [ct.name]: {...entry, require_approval: event.target.checked}}));}}/>Require approval{ct.mandatory_approval ? ' (mandatory)' : ''}</label>
                  <label>Timeout (500–{ct.default_timeout_ms} ms)
                    <input type="number" min={500} max={ct.default_timeout_ms} step={100} value={entry.timeout_ms} disabled={busy}
                      onChange={event => {setToolLimitsDirty(true); setToolLimitsDraft(cur => ({...cur, [ct.name]: {...entry, timeout_ms: event.target.value}}));}}/></label>
                </div>
              </li>;
            })}</ul>
            <div className="job-actions"><button className="secondary" disabled={busy}>Save tool limits</button></div>
          </form>
        </details> : null}
      </> : <p className="muted">Loading customizations…</p>}
    </section>

    <section className="data-section" aria-labelledby="harness-heading" data-harness-available={harness?.status.available ? 'true' : 'false'}>
      <h2 id="harness-heading">Delegated harness (DeepSeek ACP)</h2>
      <p className="muted">Runs multi-step delegated tasks inside a source-adapted ACP protocol worker confined with <code>bubblewrap --unshare-all</code> (no network, no files, no environment secrets, no external companion app). Context comes from canonical manifests and every tool proposal goes through the supervisor gateway.</p>
      {harness ? <>
        <p className="data-result">{harness.status.available ? `Ready (${harness.status.sandbox} · Node ${harness.status.node_version ?? '—'})` : `Unavailable: ${harness.status.reason ?? 'not available'}`} · upstream <code>{shortHash(harness.status.upstream_revision)}</code> · MCP servers &amp; extra directories refused</p>
        <form onSubmit={event => {event.preventDefault(); if (!harnessPrompt.trim()) return;
          void run<HarnessRun>('harness_start', {idempotency_key: newKey('acp'), prompt: harnessPrompt.trim(), ...(harnessFolder ? {folder_id: harnessFolder} : {}), ...(harnessSkill ? {skill_id: harnessSkill} : {})},
            value => {setHarnessPrompt(''); setNotice(`Delegated run ${value.run_id.slice(0, 8)} started.`);});}}>
          <label htmlFor="harness-prompt">Delegated task</label>
          <textarea id="harness-prompt" rows={2} maxLength={4000} placeholder="Describe a multi-step local inspection or drafting task…" value={harnessPrompt} onChange={event => setHarnessPrompt(event.target.value)}/>
          <div className="retention-grid">
            <label htmlFor="harness-folder">Scoped folder (optional)</label>
            <select id="harness-folder" value={harnessFolder} onChange={event => setHarnessFolder(event.target.value)}>
              <option value="">No folder</option>{folders.map(f => <option key={f.id} value={f.id}>{f.label}</option>)}</select>
            <label htmlFor="harness-skill">Skill (optional)</label>
            <select id="harness-skill" value={harnessSkill} onChange={event => setHarnessSkill(event.target.value)}>
              <option value="">Use active skills</option>{customizations?.current.skills.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          </div>
          <div className="job-actions"><button className="primary" disabled={busy || !harness.status.available || !harnessPrompt.trim()}>Run delegated task</button></div>
        </form>
        {harness.runs.length ? <ul className="plain-list tool-calls">{harness.runs.map(item => <li key={item.run_id} data-harness-run={item.run_id} data-status={item.status}>
          <div className="tool-head"><div><h3>{item.prompt.slice(0, 120)}{item.prompt.length > 120 ? '…' : ''}</h3>
            <p className="muted">ACP <code>{item.run_id.slice(0, 8)}</code> · {shortDate(item.created_at)}{item.customization_revision ? ` · pinned rev #${item.customization_revision}` : ''}</p></div>
            <span className={'pill status-' + item.status}>{item.status.replaceAll('_', ' ')}</span></div>
          {item.error ? <p className="job-error">{item.error}</p> : null}
          {item.response_text ? <pre className="tool-result">{item.response_text}</pre> : null}
          <div className="job-actions">
            {!harnessSettled.has(item.status) ? <button type="button" className="secondary" disabled={busy || item.status === 'cancel_requested'}
              onClick={() => void run('harness_cancel', {run_id: item.run_id}, () => setNotice('Stopping delegated task…'))}>Stop</button> : null}
            <button type="button" className="text-button" onClick={() => setTracedRuns(cur => cur.includes(item.run_id) ? cur.filter(id => id !== item.run_id) : [...cur, item.run_id])}>
              {tracedRuns.includes(item.run_id) ? 'Hide trace' : 'How this was made'}</button>
          </div>
          {tracedRuns.includes(item.run_id) ? <HarnessTracePanel runId={item.run_id}/> : null}
        </li>)}</ul> : null}
      </> : null}
    </section>

    <section className="data-section" aria-labelledby="sites-heading">
      <h2 id="sites-heading">Websites the assistant may read</h2>
      <p className="muted">Pages are read by a separate reader with no cookies, no sign-ins, no browser data and no access to your files. Only https pages. The assistant may read these sites (and their subdomains) by itself; reading any other site waits for your approval. Strict local mode turns web reading off.</p>
      {sites?.sites.length ? <ul className="plain-list sites">{sites.sites.map(site => <li key={site.host} data-site={site.host}>
        <code>{site.host}</code> <span className="muted">· allowed {shortDate(site.added_at)}</span>
        <button className="text-button" disabled={busy} onClick={() => void run<ConnectorSites>('tool_site_remove', {host: site.host, idempotency_key: newKey('site')}, value => {setSites(value); setNotice(`${site.host} removed.`);})}>Remove</button>
      </li>)}</ul> : <p className="muted">No sites allowed yet.</p>}
      <form className="add-row" onSubmit={event => {event.preventDefault(); if (!newSite.trim()) return;
        void run<ConnectorSites>('tool_site_add', {host: newSite.trim(), idempotency_key: newKey('site')}, value => {setSites(value); setNewSite(''); setNotice('Site allowed.');});}}>
        <label className="visually-hidden" htmlFor="new-site">Site name</label>
        <input id="new-site" placeholder="example.com" value={newSite} onChange={event => setNewSite(event.target.value)}/>
        <button className="secondary" disabled={busy || !newSite.trim()}>Allow site</button>
      </form>
    </section>

    <section className="data-section" aria-labelledby="browser-heading" data-browser={browser?.running ? 'running' : 'stopped'}>
      <h2 id="browser-heading">Browser</h2>
      <p className="muted">A separate browser with its own profile: never your own browser, cookies or saved passwords, and no access to your files. It only reaches the internet while a browser action runs, through the app, which refuses private addresses and lists every site contacted. Reading and following links happen on their own; typing into a site or pressing its buttons always waits for your approval when the assistant asks.</p>
      {browser && !browser.available ? <p className="job-error">{browser.unavailable_reason}</p> : null}
      <div className="retention-grid">
        <label htmlFor="assistant-browser">In Chat</label>
        <select id="assistant-browser" disabled={busy || !catalog} value={assistantBrowser}
          onChange={event => void run<Settings>('settings_set', {assistant_browser: event.target.value}, value => {setAssistantBrowser(value.assistant_browser ?? 'off');
            setNotice(value.assistant_browser === 'on' ? 'Saved. When tool use is on, the assistant may use the browser (about 800 tokens of each reply’s context).' : 'Saved. The assistant does not use the browser.');})}>
          <option value="off">The assistant does not use the browser</option><option value="on">The assistant may use the browser</option></select>
      </div>
      {browser ? <p className="data-result">{browser.running ? 'Running' : 'Stopped'} · profile {Math.round(browser.profile_bytes / 1024 / 1024)} MB · {browser.account_label ? `signed in as “${browser.account_label}”` : 'not signed in to anything'} · {browser.background_requests_refused} background requests refused{browser.sign_in_window_open ? ' · sign-in window open' : ''}</p> : null}
      <form className="add-row" onSubmit={event => {event.preventDefault();
        void run<BrowserStatus>('browser_sign_in', {idempotency_key: newKey('signin'), account_label: accountLabel.trim()}, value => {setBrowser(value); setNotice('A browser window opened. Sign in there, then close it. Nothing else can use the window.');});}}>
        <label className="visually-hidden" htmlFor="account-label">Account name</label>
        <input id="account-label" maxLength={200} placeholder="Which account? (e.g. test account)" value={accountLabel} onChange={event => setAccountLabel(event.target.value)}/>
        <button className="secondary" disabled={busy || !browser?.available || browser?.sign_in_window_open}>Open to sign in</button>
      </form>
      <div className="job-actions">
        <button className="secondary" disabled={busy || !browser?.running} onClick={() => void run<BrowserStatus>('browser_stop', {idempotency_key: newKey('stop')}, value => {setBrowser(value); setNotice('Browser stopped.');})}>Stop browser</button>
        {!confirmClear ? <button className="text-button" disabled={busy} onClick={() => setConfirmClear(true)}>Clear profile…</button>
          : <span className="confirm-box">Remove the browser's cookies, sign-ins and history? <button className="primary" disabled={busy} onClick={() => void run<BrowserStatus>('browser_clear', {idempotency_key: newKey('clear')}, value => {setBrowser(value); setConfirmClear(false); setNotice('Browser profile cleared.');})}>Clear</button>
            <button className="secondary" onClick={() => setConfirmClear(false)}>Keep</button></span>}
      </div>
    </section>

    <section className="data-section" aria-labelledby="registry-heading">
      <h2 id="registry-heading">Available tools</h2>
      <ul className="plain-list tool-list">{catalog?.tools.map(tool => <li key={tool.name} data-tool={tool.name}>
        <div className="tool-head"><div><h3>{tool.title}</h3><p className="muted"><code>{tool.name}</code> · version {tool.tool_version}</p></div>
          {tool.owner_invocable && tool.available ? <button className="secondary" disabled={busy} onClick={() => setTrying(trying === tool.name ? null : tool.name)}>{trying === tool.name ? 'Close' : 'Try it'}</button> : null}</div>
        <p>{tool.description}</p>
        <ul className="tool-facts" aria-label={`What ${tool.title} can do`}>{toolFacts(tool).map(fact => <li key={fact}>{fact}</li>)}</ul>
        {!tool.available ? <p className="job-error">{tool.unavailable_reason}</p> : null}
        {trying === tool.name ? <form className="tool-try" aria-label={`Run ${tool.title}`} onSubmit={event => {event.preventDefault();
          const args = arguments_(tool); if (!args) return;
          if (tool.scope === 'folder' && !folder) {setError('Choose a project folder first.'); return;}
          void run<ToolCallRecord>('tool_call', {idempotency_key: newKey('tool'), tool: tool.name, tool_version: tool.tool_version, arguments: args,
              ...(tool.scope === 'folder' ? {folder_id: folder} : {})},
            value => setNotice(value.status === 'running' ? `${tool.title} started.` : `${tool.title}: ${toolStatusLabel(value)}.`));}}>
          {tool.scope === 'folder' ? <label>Project folder
            <select name="folder" value={folder} onChange={event => setFolder(event.target.value)}>
              <option value="">Choose a folder…</option>{folders.map(f => <option key={f.id} value={f.id}>{f.label}</option>)}</select></label> : null}
          {fields(tool).map(field => <label key={field.name}>{field.description || field.name}
            {field.enum ? <select name={field.name} value={values[tool.name + '.' + field.name] ?? ''} onChange={event => setValue(tool.name + '.' + field.name, event.target.value)}>
                <option value="">(default)</option>{field.enum.map(option => <option key={String(option)} value={String(option)}>{String(option)}</option>)}</select>
              : ['content', 'command'].includes(field.name) ? <textarea name={field.name} rows={field.name === 'content' ? 6 : 2} maxLength={field.maxLength}
                value={values[tool.name + '.' + field.name] ?? ''} onChange={event => setValue(tool.name + '.' + field.name, event.target.value)}/>
              : <input name={field.name} inputMode={field.type === 'string' ? 'text' : 'numeric'} maxLength={field.maxLength}
                placeholder={field.minimum !== undefined ? `${field.minimum}–${field.maximum}` : ''}
                value={values[tool.name + '.' + field.name] ?? ''} onChange={event => setValue(tool.name + '.' + field.name, event.target.value)}/>}</label>)}
          <button className="primary" disabled={busy}>Run</button>
        </form> : null}
      </li>)}</ul>
    </section>

    <section className="data-section" aria-labelledby="tool-history-heading">
      <h2 id="tool-history-heading">Recent tool use</h2>
      {calls.length ? <ul className="plain-list tool-calls">{calls.filter(call => call.status !== 'needs_approval').map(call => <li key={call.call_id} data-call={call.call_id} data-status={call.status}>
        <div className="tool-head"><div><h3>{call.title}</h3>
          <p className="muted">{call.source === 'model_proposal' ? (call.approved_at ? 'Requested by the assistant, approved by you' : 'Requested by the assistant') : 'Run by you'} · {shortDate(call.created_at)}</p></div>
          <span className={'pill status-' + call.status}>{toolStatusLabel(call)}</span></div>
        {call.error ? <p className="job-error">{call.error}</p> : null}
        {call.changeset ? <Change call={call}/> : null}
        {call.status === 'succeeded' && call.tool.startsWith('browser.') && call.result_summary ? <PageResult call={call}/>
          : call.status === 'succeeded' && call.tool === 'web.read' && call.result_summary ? <WebResult result={call.result_summary as unknown as WebSummary}/>
          : call.status === 'succeeded' && call.result && typeof (call.result as Command).exit_code === 'number' ? <CommandOutput result={call.result as Command}/>
          : (call.status === 'succeeded' || call.status === 'uncertain') && !call.changeset ? <pre className="tool-result">{toolResultText(call)}</pre> : null}
        <p className="muted">{toolEffectLabel(call)}{call.policy.allowed ? '' : ` · ${call.policy.reason}`}{call.reconciliation ? ` · ${call.reconciliation}` : ''}</p>
        <div className="job-actions">
          {!settled.has(call.status) ? <button className="secondary" disabled={busy || call.status === 'cancel_requested'} onClick={() => void run('tool_cancel', {call_id: call.call_id}, () => setNotice('Stopping…'))}>Stop</button> : null}
          {call.changeset?.can_undo ? <button className="secondary" disabled={busy} onClick={() => void run('tool_revert', {changeset_id: call.changeset!.changeset_id, idempotency_key: newKey('undo')}, () => setNotice('Change undone.'))}>Undo this change</button> : null}
          {call.side_effect_status === 'uncertain' && !call.reconciled_at ? <button className="secondary" disabled={busy} onClick={() => void run<ToolEffects>('tool_effects', {call_id: call.call_id}, setEffects)}>Check what happened</button> : null}
        </div>
        {effects?.call_id === call.call_id ? <div className="confirm-box" role="group" aria-label="Confirm what happened">
          <p>{effects.evidence}</p>
          {effects.can_reconcile ? <div className="job-actions">
            <button className="secondary" disabled={busy} onClick={() => void run('tool_reconcile', {call_id: call.call_id, outcome: 'committed', idempotency_key: newKey('reconcile')}, () => setEffects(null))}>The change was made</button>
            <button className="secondary" disabled={busy} onClick={() => void run('tool_reconcile', {call_id: call.call_id, outcome: 'none', idempotency_key: newKey('reconcile')}, () => setEffects(null))}>Nothing changed</button></div> : null}
        </div> : null}
      </li>)}</ul> : <p className="muted">No tools have been used yet.</p>}
    </section>
  </div>;
}
