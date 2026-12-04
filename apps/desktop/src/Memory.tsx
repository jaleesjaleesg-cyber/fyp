import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {categoryLabels, trustLabel, statusLabel, extractionLabel, canRetryExtraction, shortDate} from './management';
import type {MemoryFactRecord, MemoryFactPage, MemoryExtractionPage, MemoryExtractionRecord, Settings, WorkspacePage} from './generated/contracts';

type Scope = {key: string; label: string; project_id?: string; folder_id?: string; all?: boolean};
const USER_SCOPE: Scope = {key: 'user', label: 'About you'};
const ALL_SCOPES: Scope = {key: 'all', label: 'Everything', all: true};
function key(prefix: string) {return prefix + '_' + crypto.randomUUID().replaceAll('-', '');}

function FactHistory({fact}: {fact: MemoryFactRecord}) {
  const [chain, setChain] = useState<MemoryFactRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function load() {
    try {
      const items: MemoryFactRecord[] = []; let next = fact.supersedes_id;
      while (next && items.length < 20) {const item = await request<MemoryFactRecord>('memory_fact', {fact_id: next}); items.push(item); next = item.supersedes_id;}
      setChain(items);
    } catch (failure) {setError(String(failure));}
  }
  if (!fact.supersedes_id) return null;
  return <details className="fact-history" onToggle={event => {if ((event.target as HTMLDetailsElement).open && !chain) void load();}}>
    <summary>Earlier versions</summary>
    {error ? <p className="job-error">{error}</p> : chain === null ? <p className="muted">Loading…</p>
      : <ol>{chain.map(item => <li key={item.fact_id}><span className={item.status === 'deleted' ? 'muted' : ''}>{item.text || 'Text erased'}</span>
        <small> · {statusLabel(item.status)} · {shortDate(item.updated_at)}</small></li>)}</ol>}
  </details>;
}

function scopeLabel(fact: MemoryFactRecord, names: Record<string, string>): string {
  if (fact.scope_type === 'user') return 'About you';
  const project = names[fact.project_id ?? ''] ?? 'a project';
  return fact.scope_type === 'project' ? 'Project · ' + project : 'A folder in ' + project;
}

function FactCard({fact, where, onChanged, onOpenSession, busy, setBusy}: {fact: MemoryFactRecord; where: string; onChanged: (message?: string) => void;
    onOpenSession: (sessionId: string) => void; busy: boolean; setBusy: (value: boolean) => void}) {
  const [mode, setMode] = useState<'view' | 'edit' | 'forget'>('view');
  const [text, setText] = useState(fact.text);
  const [error, setError] = useState<string | null>(null);
  const proposed = fact.status === 'proposed';
  async function act(operation: string, payload: Record<string, unknown> = {}, message?: string) {
    setBusy(true); setError(null);
    try {
      await request(operation, {fact_id: fact.fact_id, idempotency_key: key('mem'), expected_revision: fact.revision, ...payload});
      setMode('view'); onChanged(message);
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  return <li className={'fact fact-' + fact.status} data-fact-id={fact.fact_id}>
    <p className="fact-text">{fact.text || <span className="muted">Text erased</span>}</p>
    <p className="fact-meta">{categoryLabels[fact.category] ?? fact.category} · {where} · {trustLabel(fact)} · {shortDate(fact.updated_at)}</p>
    {fact.source_type === 'user_message' && fact.source_session_id ? <p className="fact-source">Source: your message
      {' '}<button className="text-button" onClick={() => onOpenSession(fact.source_session_id!)}>Open the conversation</button></p> : null}
    <FactHistory fact={fact}/>
    {error ? <p className="job-error" role="alert">{error}</p> : null}
    {mode === 'edit' ? <form className="fact-edit" onSubmit={event => {event.preventDefault(); void act('memory_correct', {text: text.trim()}, proposed ? 'Saved and approved your edited version.' : 'Saved the correction. The earlier version is kept as history and no longer used.');}}>
      <label className="visually-hidden" htmlFor={'edit-' + fact.fact_id}>Corrected text</label>
      <textarea id={'edit-' + fact.fact_id} value={text} maxLength={1000} rows={2} onChange={event => setText(event.target.value)}/>
      <div className="job-actions"><button className="primary" disabled={busy || !text.trim() || text.trim() === fact.text}>{proposed ? 'Save and approve' : 'Save correction'}</button>
        <button type="button" className="secondary" onClick={() => {setMode('view'); setText(fact.text);}}>Cancel</button></div>
    </form> : mode === 'forget' ? <div className="confirm-box" role="group" aria-label="Confirm forgetting">
      <p>Forget this? The assistant stops using it, its earlier versions and the message it came from in future replies. The text is erased from memory.</p>
      <p className="muted">The original conversation stays in your history. To erase the conversation itself, delete it in Chat.</p>
      <div className="job-actions"><button className="primary" disabled={busy} onClick={() => void act('memory_forget', {}, 'Forgotten. It won’t be used in future replies.')}>Forget</button>
        <button className="secondary" onClick={() => setMode('view')}>Keep it</button></div>
    </div> : <div className="job-actions fact-actions">
      {proposed ? <>
        <button className="primary" disabled={busy} onClick={() => void act('memory_confirm', {}, 'Approved. The assistant can use this from now on.')}>Approve</button>
        <button className="secondary" disabled={busy} onClick={() => setMode('edit')}>Edit, then approve</button>
        <button className="text-button" disabled={busy} onClick={() => void act('memory_reject', {}, 'Rejected. The suggestion was erased; your conversation is unchanged.')}>Reject</button>
      </> : fact.status === 'active' ? <>
        <button className="secondary" disabled={busy} onClick={() => setMode('edit')}>Correct</button>
        <button className="text-button" disabled={busy} onClick={() => setMode('forget')}>Forget…</button>
      </> : null}
    </div>}
  </li>;
}

export function Memory({onOpenSession, onPendingChange}: {onOpenSession: (sessionId: string) => void; onPendingChange?: (count: number) => void}) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [scopes, setScopes] = useState<Scope[]>([USER_SCOPE]);
  const [scope, setScope] = useState<Scope>(USER_SCOPE);
  const [proposed, setProposed] = useState<MemoryFactRecord[]>([]);
  const [active, setActive] = useState<MemoryFactRecord[]>([]);
  const [earlier, setEarlier] = useState<MemoryFactRecord[]>([]);
  const [queue, setQueue] = useState<MemoryExtractionRecord[]>([]);
  const [counts, setCounts] = useState({pending: 0, failed: 0});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState('');
  const [category, setCategory] = useState('preference');
  const [showAllQueue, setShowAllQueue] = useState(false);
  const [waitingTotal, setWaitingTotal] = useState(0);
  const [names, setNames] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    if (!native) return;
    try {
      const where = scope.all ? {all_scopes: true} : {project_id: scope.project_id ?? null, folder_id: scope.folder_id ?? null};
      const [cfg, p, a, s, x, d, page, workspaces] = await Promise.all([
        request<Settings>('settings'),
        request<MemoryFactPage>('memory_facts', {...where, status: 'proposed'}),
        request<MemoryFactPage>('memory_facts', {...where, status: 'active'}),
        request<MemoryFactPage>('memory_facts', {...where, status: 'superseded'}),
        request<MemoryFactPage>('memory_facts', {...where, status: 'expired'}),
        request<MemoryFactPage>('memory_facts', {...where, status: 'deleted'}),
        request<MemoryExtractionPage>('memory_extractions'),
        request<WorkspacePage>('workspaces'),
      ]);
      setSettings(cfg); setProposed(p.facts); setActive(a.facts);
      setEarlier([...s.facts, ...x.facts, ...d.facts].sort((l, r) => r.updated_at.localeCompare(l.updated_at)));
      setQueue(page.extractions); setCounts({pending: p.extraction_queue_pending, failed: p.extraction_queue_failed});
      setScopes([USER_SCOPE, ...workspaces.workspaces.map(w => ({key: 'project:' + w.project_id, label: 'Project · ' + w.name, project_id: w.project_id})), ALL_SCOPES]);
      setNames(Object.fromEntries(workspaces.workspaces.map(w => [w.project_id, w.name])));
      onPendingChange?.(p.proposals_waiting_total ?? 0); setWaitingTotal(p.proposals_waiting_total ?? 0);
      setError(null);
    } catch (failure) {setError(String(failure));}
  }, [scope, onPendingChange]);

  useEffect(() => {
    let disposed = false; let timer: ReturnType<typeof setTimeout>;
    async function loop() {await refresh(); if (!disposed) timer = setTimeout(loop, 3000);}
    void loop();
    return () => {disposed = true; clearTimeout(timer);};
  }, [refresh]);

  function changed(message?: string) {setNotice(message ?? null); void refresh();}

  async function setLearning(on: boolean) {
    setBusy(true); setError(null);
    try {
      setSettings(await request<Settings>('settings_set', {personal_fact_extraction: on ? 'on' : 'off'}));
      setNotice(on ? 'Learning is on. New suggestions will wait here for your approval.' : 'Learning is off. Waiting suggestions were stopped; approved memories are kept.');
      void refresh();
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }

  async function add() {
    const text = draft.trim(); if (!text) return;
    setBusy(true); setError(null);
    try {
      await request('memory_create', {idempotency_key: key('mem'), text, category, confirm_immediately: true,
        scope_type: scope.project_id ? 'project' : 'user', project_id: scope.project_id ?? null,
        sensitivity: scope.project_id ? 'project_private' : 'user_private'});
      setDraft(''); changed('Added. The assistant can use this from now on.');
    } catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }

  async function retry(item: MemoryExtractionRecord) {
    setBusy(true); setError(null);
    try {await request('memory_retry', {extraction_id: item.extraction_id, idempotency_key: key('retry')}); changed('Trying again with the local model.');}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }

  const learning = settings?.personal_fact_extraction ?? null;
  const visibleQueue = (showAllQueue ? queue : queue.filter(item => item.state !== 'completed')).slice(0, showAllQueue ? 50 : 8);
  return <div className="memory">
    <section className="intro compact"><h1>What your assistant remembers.</h1>
      <p>Review suggestions, correct what’s wrong, and forget what you don’t want used. Everything here stays on this device.</p></section>
    {!native ? <div className="notice" role="status">This browser preview shows the interface. Open the desktop app to see your memory.</div> : null}
    {error ? <div className="error" role="alert">{error}</div> : null}
    {notice ? <div className="notice" role="status">{notice}</div> : null}

    <section className="memory-settings" aria-labelledby="learning-heading">
      <div className="section-head"><h2 id="learning-heading">Learning from your messages</h2></div>
      <label className="toggle"><input type="checkbox" checked={learning === 'on'} disabled={busy || !settings} onChange={event => void setLearning(event.target.checked)}/>
        Suggest things to remember from what I write</label>
      <p className="muted">{learning === 'on'
        ? 'On. The model on this device reads each new message you send (not the assistant’s replies), only while it’s already loaded and you’re not chatting. Suggestions wait below; nothing is used until you approve it.'
        : learning === 'off' ? 'Off. No new suggestions are made. Things you approved or added stay remembered.' : 'Loading…'}</p>
      {counts.pending || counts.failed ? <p className="muted">{counts.pending ? `${counts.pending} ${counts.pending === 1 ? 'message' : 'messages'} waiting to be read. ` : ''}{counts.failed ? `${counts.failed} couldn’t be read — see Learning activity.` : ''}</p> : null}
    </section>

    <div className="scope-row">
      <label htmlFor="memory-scope">Showing</label>
      <select id="memory-scope" value={scope.key} onChange={event => {setScope(scopes.find(s => s.key === event.target.value) ?? USER_SCOPE); setNotice(null);}}>
        {scopes.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}
      </select>
      <span className="muted">{scope.all ? 'Every place, together. New items you add here are about you.' : scope.project_id ? 'Used only in conversations for this project.' : 'Used in every conversation that isn’t tied to a project.'}</span>
    </div>

    <section className="fact-section" aria-labelledby="proposals-heading">
      <div className="section-head"><h2 id="proposals-heading">Waiting for your approval <span className="count">{proposed.length || ''}</span></h2></div>
      {proposed.length ? <ul className="facts-list">{proposed.map(fact => <FactCard key={fact.fact_id + fact.revision} fact={fact} where={scopeLabel(fact, names)} busy={busy} setBusy={setBusy} onChanged={changed} onOpenSession={onOpenSession}/>)}</ul>
        : <p className="muted empty-line">No suggestions waiting here.</p>}
      {waitingTotal > proposed.length ? <p className="muted">{waitingTotal - proposed.length} more {waitingTotal - proposed.length === 1 ? 'suggestion is' : 'suggestions are'} waiting in other places — choose one from “Showing”.</p> : null}
    </section>

    <section className="fact-section" aria-labelledby="active-heading">
      <div className="section-head"><h2 id="active-heading">Remembered <span className="count">{active.length || ''}</span></h2></div>
      {active.length ? <ul className="facts-list">{active.map(fact => <FactCard key={fact.fact_id + fact.revision} fact={fact} where={scopeLabel(fact, names)} busy={busy} setBusy={setBusy} onChanged={changed} onOpenSession={onOpenSession}/>)}</ul>
        : <p className="muted empty-line">Nothing remembered here yet.</p>}
      <form className="add-fact" onSubmit={event => {event.preventDefault(); void add();}}>
        <label htmlFor="new-fact">Add something to remember</label>
        <div className="add-row">
          <input id="new-fact" value={draft} maxLength={1000} placeholder="For example: I prefer metric units" onChange={event => setDraft(event.target.value)}/>
          <label className="visually-hidden" htmlFor="new-fact-category">Kind</label>
          <select id="new-fact-category" value={category} onChange={event => setCategory(event.target.value)}>
            {Object.entries(categoryLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>
          <button className="primary" disabled={busy || !draft.trim() || !native}>Add</button>
        </div>
      </form>
    </section>

    <section className="fact-section" aria-labelledby="queue-heading">
      <div className="section-head"><h2 id="queue-heading">Learning activity</h2>
        <button className="text-button" onClick={() => setShowAllQueue(value => !value)}>{showAllQueue ? 'Hide finished' : 'Show finished'}</button></div>
      {visibleQueue.length ? <ul className="queue-list">{visibleQueue.map(item => <li key={item.extraction_id} data-extraction-id={item.extraction_id}>
        <div><strong>{extractionLabel(item)}</strong><span className="muted"> · {shortDate(item.updated_at)}{item.model ? ' · ' + item.model : ''}</span>
          {item.error && item.state !== 'completed' ? <p className="muted">{item.error}</p> : null}</div>
        <div className="job-actions">
          <button className="text-button" onClick={() => onOpenSession(item.session_id)}>Open message</button>
          {canRetryExtraction(item, learning) ? <button className="secondary" disabled={busy} onClick={() => void retry(item)}>Try again</button> : null}
        </div></li>)}</ul> : <p className="muted empty-line">{showAllQueue ? 'No learning activity yet.' : 'Nothing waiting or failed.'}</p>}
    </section>

    {earlier.length ? <details className="fact-section earlier">
      <summary>Corrected, expired and forgotten ({earlier.length})</summary>
      <ul className="facts-list">{earlier.map(fact => <FactCard key={fact.fact_id + fact.revision} fact={fact} where={scopeLabel(fact, names)} busy={busy} setBusy={setBusy} onChanged={changed} onOpenSession={onOpenSession}/>)}</ul>
    </details> : null}

    <aside className="boundary" aria-labelledby="boundary-heading"><h2 id="boundary-heading">Forgetting and your history</h2>
      <p>Forgetting or rejecting removes the text from memory and stops the assistant using it. Forgetting also stops it using the message that fact came from.</p>
      <p>Forgetting doesn’t delete the conversation: your conversations aren’t deleted, and neither are earlier backups of this app’s data. To erase a conversation and everything learned from it, use Delete in Chat. Backups, automatic deletion and exports are in Your data.</p></aside>
  </div>;
}
