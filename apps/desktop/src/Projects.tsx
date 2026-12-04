import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {folderState, needsDecision, reconcileChoices, parseReference, outcomeLabel, shortDate, deletionSummary} from './management';
import type {Choice} from './management';
import type {WorkspacePage, WorkspaceCoverage, FolderRecord, ResolvedSessionView, HistorySessionPage} from './generated/contracts';

type Reference = {session_id?: string; folder_id?: string; session_file_path?: string};

function SessionDetail({view, onOpenConversation, onOpen, onDeleted, onOpenTrace}: {view: ResolvedSessionView; onOpenConversation: (id: string) => void; onOpen: (ref: Reference) => void; onDeleted: (message: string) => void; onOpenTrace?: (sessionId: string) => void}) {
  const session = view.session!;
  const messages = view.messages ?? [];
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true); setError(null);
    try {
      const record = await request<Parameters<typeof deletionSummary>[0]>('history_delete', {session_id: session.session_id, idempotency_key: 'del_' + crypto.randomUUID().replaceAll('-', ''), keep_confirmed_facts: false});
      onDeleted(deletionSummary(record));
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  return <article className="resolved" aria-labelledby="session-title">
    <p className="eyebrow">SESSION · <code>session_{session.session_id}</code></p>
    <h3 id="session-title">{session.title || 'Untitled session'}</h3>
    <p className="muted">{outcomeLabel(session.outcome)} · started {shortDate(session.started_at)} · updated {shortDate(session.updated_at)} · {session.event_count} recorded events</p>
    <div className="job-actions">{view.conversation_id ? <button className="secondary" onClick={() => onOpenConversation(view.conversation_id!)}>Open in Chat</button> : null}
      {onOpenTrace ? <button className="secondary" onClick={() => onOpenTrace(String(session.session_id))}>Open full trace</button> : null}
      {!confirming ? <button className="text-button" onClick={() => setConfirming(true)}>Delete this session…</button> : null}</div>
    {confirming ? <div className="confirm-box" role="group" aria-label="Confirm deleting this session">
      <p>Delete this session? Its records, reports, saved artifacts, open items and anything learned from it are erased from this device, and the folders’ .session files are rewritten without it. This can’t be undone.</p>
      <div className="job-actions"><button className="primary" disabled={busy} onClick={() => void remove()}>Delete session</button>
        <button className="secondary" onClick={() => setConfirming(false)}>Keep it</button></div></div> : null}
    {error ? <p className="job-error" role="alert">{error}</p> : null}
    {view.folder_links?.length ? <><h4>Folders</h4><ul className="plain-list">{view.folder_links.map(link => <li key={link.folder_id}>
      <button className="text-button" onClick={() => onOpen({folder_id: link.prefixed_folder_id})}>{link.relative_path}</button>
      <span className="muted"> · {link.relationship === 'direct' ? 'worked here' : 'activity in a subfolder'} · {outcomeLabel(link.outcome)}{link.failure_count ? ` · ${link.failure_count} failed` : ''}</span>
      {link.relationship === 'direct' && link.summary ? <p className="muted">{link.summary}</p> : null}</li>)}</ul></> : null}
    {view.actions?.length ? <><h4>Reported actions</h4><p className="muted">Recorded reports. The app did not run or verify these itself.</p>
      <ul className="plain-list">{view.actions.map((action, index) => <li key={String(action.id ?? index)}>
        <strong>{String(action.tool_identity ?? 'Action')}</strong> · {String(action.operation_kind ?? '')} · {String(action.status ?? '')} {action.result_summary ? <span className="muted">· {String(action.result_summary)}</span> : null}
        {action.error ? <p className="job-error">{String(action.error)}</p> : null}</li>)}</ul></> : null}
    {view.decisions?.length ? <><h4>Decisions</h4><ul className="plain-list">{view.decisions.map((item, index) => <li key={String(item.id ?? index)}>{String(item.statement ?? '')}</li>)}</ul></> : null}
    {view.open_items?.length ? <><h4>Open items</h4><ul className="plain-list">{view.open_items.map((item, index) => <li key={String(item.id ?? index)}>{String(item.text ?? '')} <span className="muted">· {String(item.status ?? '')}</span></li>)}</ul></> : null}
    {view.artifacts?.length ? <><h4>Saved artifacts</h4><ul className="plain-list">{view.artifacts.map((item, index) => <li key={String(item.id ?? index)}>{String(item.relative_name ?? 'Artifact')} <span className="muted">· {String(item.byte_size ?? '')} bytes</span></li>)}</ul></> : null}
    {messages.length ? <><h4>Conversation ({messages.length} messages)</h4><ol className="history-messages">{messages.slice(0, 40).map(message =>
      <li key={message.message_id}><span className="message-role">{message.role === 'user' ? 'You' : 'Assistant'} · {shortDate(message.created_at)}</span>
        <p>{message.content.length > 600 ? message.content.slice(0, 600) + '…' : message.content}</p></li>)}</ol>
      {messages.length > 40 ? <p className="muted">Showing the first 40 messages. Open in Chat to read the rest.</p> : null}</> : null}
  </article>;
}

function FolderDetail({view, onOpen}: {view: ResolvedSessionView; onOpen: (ref: Reference) => void}) {
  const folder = view.folder!;
  const projection = view.projection as {summary?: string; recent_sessions?: {session_id: string; summary: string}[]} | null | undefined;
  return <article className="resolved" aria-labelledby="folder-title">
    <p className="eyebrow">FOLDER · <code>{folder.prefixed_folder_id}</code></p>
    <h3 id="folder-title">{folder.relative_path === '.' ? 'Workspace root' : folder.relative_path}</h3>
    <p className="muted">{folderState(folder).label}{folder.open_item_count ? ` · ${folder.open_item_count} open ${folder.open_item_count === 1 ? 'item' : 'items'}` : ''}</p>
    {folder.status === 'retired' ? <p className="muted">You said the directory now at this location is a different folder. This earlier folder’s history stays here; it no longer has a .session file.</p> : null}
    {view.detail_message ? <div className="notice" role="status">{view.detail_message}</div> : null}
    {projection?.summary ? <p className="folder-summary">“{projection.summary}”</p> : <p className="muted">No activity recorded in this folder yet.</p>}
    {view.projection_matches_canonical === false ? <p className="muted">The .session file you opened doesn’t match what the app wrote. The sessions below come from the app’s own history.</p> : null}
    <h4>Sessions that worked here ({view.sessions?.length ?? 0})</h4>
    {view.sessions?.length ? <ul className="session-list">{view.sessions.map(session => <li key={String(session.session_id)}>
      <button className="session-link" onClick={() => onOpen({session_id: String(session.prefixed_session_id)})}>
        <span>{String(session.title || 'Untitled session')}</span>
        <small>{outcomeLabel(String(session.outcome))} · {shortDate(String(session.updated_at))} · {session.relationship === 'direct' ? 'here' : 'in a subfolder'}</small>
      </button>
      {session.folder_summary && session.relationship === 'direct' ? <p className="muted">{String(session.folder_summary)}</p> : null}</li>)}</ul>
      : <p className="muted">No sessions are linked to this folder.</p>}
    {folder.location_history?.length ? <details><summary>Location history</summary><ul className="plain-list">{folder.location_history.map((entry, index) =>
      <li key={index}>{String(entry.reason ?? '').replaceAll('_', ' ')} · {String(entry.relative_path ?? '')}{entry.moved_to ? ` → ${String(entry.moved_to)}` : ''} · {shortDate(String(entry.changed_at ?? ''))}</li>)}</ul></details> : null}
  </article>;
}

function DecisionCard({workspace, folder, onDone}: {workspace: WorkspaceCoverage; folder: FolderRecord; onDone: (message: string) => void}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const {explanation, choices} = reconcileChoices(folder);
  async function choose(choice: Choice) {
    setBusy(true); setError(null);
    try {
      await request('workspace_reconcile', {project_id: workspace.project_id, folder_id: folder.folder_id, action: choice.action, source_folder_id: choice.source_folder_id ?? null});
      onDone(`“${folder.relative_path}”: ${choice.label.replace(/^It’s |^It was /, '')} — done.`);
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  return <li className="decision" data-folder-path={folder.relative_path}>
    <h3>{folder.relative_path === '.' ? 'Workspace root' : folder.relative_path}</h3>
    <p>{explanation}</p>
    <div className="choices">{choices.map(choice => <div key={choice.action} className="choice">
      <button className={choice.recommended ? 'primary' : 'secondary'} disabled={busy} data-action={choice.action} onClick={() => void choose(choice)}>{choice.label}</button>
      <p className="muted">{choice.recommended ? 'Suggested. ' : ''}{choice.detail}</p></div>)}</div>
    <p className="muted">You can also leave this for later; nothing changes until you choose.</p>
    {error ? <p className="job-error" role="alert">{error}</p> : null}
  </li>;
}

function Locate({workspace, onDone, restored = false}: {workspace: WorkspaceCoverage; onDone: (message: string) => void; restored?: boolean}) {
  const [path, setPath] = useState(workspace.root_path);
  const [accept, setAccept] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit() {
    setBusy(true); setError(null);
    try {await request('workspace_relocate', {project_id: workspace.project_id, root_path: path.trim(), accept_new_identity: accept}); onDone('Workspace location updated. Scanning again…');}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  return <form className="locate" onSubmit={event => {event.preventDefault(); void submit();}}>
    <p>{restored ? 'This workspace came from an export. Confirm where it is on this computer; until then no .session files are written.' : 'If you renamed or moved this folder, tell the app where it is now. Its history is kept.'}</p>
    <label htmlFor="locate-path">Current location</label>
    <div className="add-row"><input id="locate-path" value={path} onChange={event => setPath(event.target.value)}/>
      <button className="primary" disabled={busy || !path.trim() || (restored && !accept)}>{restored ? 'Confirm location' : 'Update location'}</button></div>
    <label className="toggle"><input type="checkbox" checked={accept} onChange={event => setAccept(event.target.checked)}/>
      {restored ? 'This is the same workspace that was exported' : 'This is the same workspace, even though the folder itself was replaced (for example restored from a backup)'}</label>
    {error ? <p className="job-error" role="alert">{error}</p> : null}
  </form>;
}

export function Projects({initialReference, onOpenConversation, onOpenTrace}: {initialReference?: Reference | null; onOpenConversation: (conversationId: string) => void; onOpenTrace?: (sessionId: string) => void}) {
  const [workspaces, setWorkspaces] = useState<WorkspaceCoverage[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [coverage, setCoverage] = useState<WorkspaceCoverage | null>(null);
  const [offset, setOffset] = useState(0);
  const [resolved, setResolved] = useState<ResolvedSessionView | null>(null);
  const [sessions, setSessions] = useState<HistorySessionPage['sessions']>([]);
  const [lookup, setLookup] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({name: '', root_path: '', configure_vcs_exclude: false});
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    if (!native) return;
    try {
      const [page, recent] = await Promise.all([request<WorkspacePage>('workspaces'), request<HistorySessionPage>('history_sessions', {project_id: selected})]);
      setWorkspaces(page.workspaces); setSessions(recent.sessions);
      if (selected) setCoverage(await request<WorkspaceCoverage>('workspace_coverage', {project_id: selected, offset}));
      else setCoverage(null);
      setError(null);
    } catch (failure) {setError(String(failure));}
  }, [selected, offset]);

  useEffect(() => {
    let disposed = false; let timer: ReturnType<typeof setTimeout>;
    async function loop() {await refresh(); if (!disposed) timer = setTimeout(loop, 2500);}
    void loop();
    return () => {disposed = true; clearTimeout(timer);};
  }, [refresh]);

  const open = useCallback(async (reference: Reference) => {
    setError(null);
    try {
      const view = await request<ResolvedSessionView>('history_resolve', reference);
      setResolved(view);
      if (view.status !== 'resolved') setNotice(view.detail_message ?? 'That reference could not be opened.');
      else setNotice(null);
    } catch (failure) {setError(String(failure));}
  }, []);

  useEffect(() => {if (initialReference) void open(initialReference);}, [initialReference, open]);

  async function register() {
    setBusy(true); setError(null);
    try {
      const result = await request<WorkspaceCoverage>('workspace_register', {name: form.name.trim(), root_path: form.root_path.trim(), configure_vcs_exclude: form.configure_vcs_exclude});
      setAdding(false); setForm({name: '', root_path: '', configure_vcs_exclude: false}); setSelected(result.project_id); setOffset(0);
      setNotice('Folder added. The app is looking through its subfolders; file contents are not read.');
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  async function control(operation: string, payload: Record<string, unknown>, message: string) {
    setBusy(true); setError(null);
    try {await request(operation, {project_id: selected, ...payload}); setNotice(message); void refresh();}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  function find() {
    const reference = parseReference(lookup);
    if ('error' in reference) {setNotice(reference.error); return;}
    void open(reference);
  }

  const decisions = (coverage?.folders ?? []).filter(needsDecision);
  const rootBroken = coverage && coverage.registration_state === 'error' && coverage.last_error;
  const restored = !!coverage && coverage.registration_state === 'paused' && !!coverage.last_error?.startsWith('Restored from an export');
  return <div className="projects">
    <section className="intro compact"><h1>Projects and history.</h1>
      <p>See what happened in each folder, open the exact sessions behind it, and sort out folders that were moved, renamed or copied.</p></section>
    {!native ? <div className="notice" role="status">This browser preview shows the interface. Open the desktop app to see your projects.</div> : null}
    {error ? <div className="error" role="alert">{error}</div> : null}
    {notice ? <div className="notice" role="status">{notice}</div> : null}

    <form className="lookup" onSubmit={event => {event.preventDefault(); find();}}>
      <label htmlFor="lookup-input">Find a session</label>
      <div className="add-row"><input id="lookup-input" value={lookup} placeholder="session_… from a .session file, or a folder path" onChange={event => setLookup(event.target.value)}/>
        <button className="secondary" disabled={!lookup.trim()}>Open</button></div>
    </form>

    <div className="projects-grid">
      <section className="project-list" aria-labelledby="projects-heading">
        <div className="section-head"><h2 id="projects-heading">Folders</h2><button className="secondary" onClick={() => setAdding(value => !value)}>{adding ? 'Cancel' : 'Add'}</button></div>
        {adding ? <form className="add-workspace" onSubmit={event => {event.preventDefault(); void register();}}>
          <label htmlFor="ws-name">Name</label><input id="ws-name" value={form.name} maxLength={200} onChange={event => setForm({...form, name: event.target.value})}/>
          <label htmlFor="ws-path">Folder location</label><input id="ws-path" value={form.root_path} placeholder="/home/you/projects/garden" onChange={event => setForm({...form, root_path: event.target.value})}/>
          <label className="toggle"><input type="checkbox" checked={form.configure_vcs_exclude} onChange={event => setForm({...form, configure_vcs_exclude: event.target.checked})}/>Keep .session files out of Git in this folder</label>
          <p className="muted">The app records folder names and writes a small .session file in each subfolder. It doesn’t read your files’ contents.</p>
          <button className="primary" disabled={busy || !form.name.trim() || !form.root_path.trim()}>Add folder</button>
        </form> : null}
        <ul>
          <li><button className={selected === null ? 'selected' : ''} onClick={() => {setSelected(null); setCoverage(null); setOffset(0); setResolved(null);}}>All sessions</button></li>
          {workspaces.map(item => <li key={item.project_id}><button className={item.project_id === selected ? 'selected' : ''} onClick={() => {if (item.project_id !== selected) setCoverage(null); setSelected(item.project_id); setOffset(0); setResolved(null);}}>
            <span className="conversation-title">{item.name}</span>
            <small>{item.reconcile_needed_count || item.registration_state === 'error' ? 'check' : item.registration_state === 'scanning' ? '…' : item.registration_state === 'paused' ? 'paused' : ''}</small></button></li>)}
        </ul>
      </section>

      <section className="project-main" aria-label="Project details">
        {resolved && resolved.status === 'resolved' ? <div className="resolved-wrap">
          <button className="text-button" onClick={() => setResolved(null)}>← Back</button>
          {resolved.kind === 'session' ? <SessionDetail view={resolved} onOpen={reference => void open(reference)} onOpenConversation={onOpenConversation} onOpenTrace={onOpenTrace}
              onDeleted={message => {setResolved(null); setNotice(message); void refresh();}}/>
            : <FolderDetail view={resolved} onOpen={reference => void open(reference)}/>}
        </div> : coverage ? <>
          <div className="section-head"><div><h2>{coverage.name}</h2><p className="muted"><code>{coverage.root_path}</code></p></div>
            <div className="job-actions">
              <button className="secondary" disabled={busy} onClick={() => void control('workspace_rescan', {}, 'Looking for changes…')}>Check for changes</button>
              <button className="secondary" disabled={busy} onClick={() => void control('workspace_control', {paused: coverage.registration_state !== 'paused'}, coverage.registration_state === 'paused' ? 'Resumed.' : 'Paused. No .session files will be written until you resume.')}>
                {coverage.registration_state === 'paused' ? 'Resume' : 'Pause'}</button></div></div>
          <p className="coverage-line">{coverage.registration_state === 'scanning' ? 'Scanning… ' : ''}{coverage.projected_current_count} of {coverage.eligible_count} folders up to date
            {coverage.pending_count ? ` · ${coverage.pending_count} updating` : ''}{coverage.excluded_count ? ` · ${coverage.excluded_count} excluded` : ''}
            {coverage.read_only_count ? ` · ${coverage.read_only_count} read-only` : ''}{coverage.conflict_or_foreign_count ? ` · ${coverage.conflict_or_foreign_count} with other .session files` : ''}
            {coverage.missing_count ? ` · ${coverage.missing_count} missing` : ''}{coverage.retired_count ? ` · ${coverage.retired_count} earlier ${coverage.retired_count === 1 ? 'folder' : 'folders'} kept` : ''}</p>
          {rootBroken ? <div className="error" role="alert"><p>{coverage.last_error}</p><Locate workspace={coverage} onDone={message => {setNotice(message); void refresh();}}/></div>
            : restored ? <div className="notice" role="status"><Locate restored workspace={coverage} onDone={message => {setNotice(message); void refresh();}}/></div>
            : coverage.last_error ? <div className="notice" role="status">{coverage.last_error}</div> : null}
          {decisions.length ? <section aria-labelledby="decisions-heading"><h2 id="decisions-heading" className="decisions-heading">Needs your decision ({decisions.length})</h2>
            <ul className="decisions">{decisions.map(folder => <DecisionCard key={folder.folder_id + folder.status + (folder.conflict_source_folder_id ?? '')} workspace={coverage} folder={folder}
              onDone={message => {setNotice(message); void refresh();}}/>)}</ul></section> : null}
          <table className="folders"><thead><tr><th scope="col">Folder</th><th scope="col">State</th><th scope="col">Sessions</th><th scope="col">Latest summary</th></tr></thead>
            <tbody>{(coverage.folders ?? []).map(folder => {const state = folderState(folder); return <tr key={folder.folder_id}>
              <td><button className="text-button folder-link" onClick={() => void open({folder_id: folder.prefixed_folder_id})}>{folder.relative_path === '.' ? '(root)' : folder.relative_path}</button></td>
              <td><span className={'tone tone-' + state.tone}>{state.label}</span>{folder.status === 'excluded' && folder.status_reason ? <small className="muted"> · {folder.status_reason}</small> : null}</td>
              <td>{folder.recent_session_count || ''}{folder.open_item_count ? <small className="muted"> · {folder.open_item_count} open</small> : null}</td>
              <td className="summary-cell">{folder.summary}</td></tr>;})}</tbody></table>
          {coverage.has_more_folders || offset ? <div className="job-actions pager">
            <button className="secondary" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 200))}>Previous</button>
            <span className="muted">Folders {offset + 1}–{offset + (coverage.folders?.length ?? 0)} of {coverage.total_discovered}</span>
            <button className="secondary" disabled={!coverage.has_more_folders} onClick={() => setOffset(offset + 200)}>Next</button></div> : null}
        </> : null}
        {!resolved || resolved.status !== 'resolved' ? <section aria-labelledby="recent-heading">
          <h2 id="recent-heading" className="decisions-heading">{selected ? 'Recent sessions in this project' : 'Recent sessions'}</h2>
          {sessions.length ? <ul className="session-list">{sessions.map(session => <li key={session.session_id}>
            <button className="session-link" onClick={() => void open({session_id: 'session_' + session.session_id})}>
              <span>{session.title || 'Untitled session'}</span><small>{outcomeLabel(session.outcome)} · {shortDate(session.updated_at)}</small></button></li>)}</ul>
            : <p className="muted">No sessions yet.</p>}
        </section> : null}
      </section>
    </div>
  </div>;
}
