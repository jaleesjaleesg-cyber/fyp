import React, {useEffect, useRef, useState} from 'react';
import {native, request} from './bridge';
import {prepareAttempt,draftAfterAcknowledgement} from './chat_request';
import {isAgentSlashCommand, isExternalSlashCommand, isSlashCommand} from './agent_helpers';
import {isWorkerSlashCommand} from './workers_helpers';
import {toolStatusLabel, errorGuidance} from './management';
import {Markdown} from './MarkdownView';
import {MessageTracePanel} from './Trace';
import type {Attempt} from './chat_request';
import type {
  AgentCommandResult,
  AttachmentHint,
  ConversationDetail,
  ConversationPage,
  ExternalCommandResult,
  ExternalPreviewResult,
  ExternalSendResult,
  Message,
  ProvidersOverview,
  RoutingOverview,
  SendResult,
  Settings,
  WorkerCommandResult,
} from './generated/contracts';

const active = new Set(['pending', 'streaming', 'cancel_requested']);
const statusText: Record<string, string> = {
  pending: 'Thinking…', streaming: 'Writing…', cancel_requested: 'Stopping…', cancelled: 'Stopped', failed: 'Could not finish',
};

function newKey() {return 'msg_' + crypto.randomUUID().replaceAll('-', '');}

function inferAttachmentKind(file: File): NonNullable<AttachmentHint['kind']> {
  const mime = (file.type || '').toLowerCase();
  const ext = (file.name.split('.').pop() || '').toLowerCase();
  if (mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'svg'].includes(ext)) return 'image';
  if (mime.startsWith('audio/') || ['mp3', 'wav', 'ogg', 'flac', 'm4a'].includes(ext)) return 'audio';
  if (mime.startsWith('video/') || ['mp4', 'mov', 'webm', 'mkv'].includes(ext)) return 'video';
  return 'file';
}

// Minimal, safe rendering of the inline Markdown local models commonly emit
// (**bold**, `code`). Everything stays a React text node; no HTML is parsed.

export function Chat({
  modelReady,
  assistantName,
  initialConversationId,
  onOpenEngine,
  onOpenSetup,
  onOpenTools,
}: {
  modelReady: boolean;
  assistantName?: string | null;
  initialConversationId?: string | null;
  onOpenEngine: () => void;
  onOpenSetup?: () => void;
  onOpenTools?: () => void;
}) {
  const [conversations, setConversations] = useState<ConversationPage['conversations']>([]);
  const [selected, setSelected] = useState<string | null>(initialConversationId ?? null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [draft, setDraft] = useState('');
  const [attachments, setAttachments] = useState<AttachmentHint[]>([]);
  const [traced, setTraced] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [keepFacts, setKeepFacts] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [routing, setRouting] = useState<RoutingOverview | null>(null);
  const [reasoningMode, setReasoningMode] = useState<'off' | 'auto' | 'on'>('off');
  const [providersOverview, setProvidersOverview] = useState<ProvidersOverview | null>(null);
  const [extPreview, setExtPreview] = useState<ExternalPreviewResult | null>(null);
  const [extLoading, setExtLoading] = useState(false);
  const [extProviderId, setExtProviderId] = useState('');
  const [extModel, setExtModel] = useState('');
  const [extExcludedIds, setExtExcludedIds] = useState<string[]>([]);
  const [extEnableTools, setExtEnableTools] = useState(false);
  const attempt = useRef<Attempt|null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const replying = detail?.messages.some(message => active.has(message.status)) ?? false;
  const label = assistantName?.trim() || 'Assistant';
  const enabledProviders = (providersOverview?.providers ?? []).filter(p => p.enabled);
  const strictLocal = Boolean(providersOverview?.strict_local);

  useEffect(() => {
    if (initialConversationId) setSelected(initialConversationId);
  }, [initialConversationId]);

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const [page, route, prov] = await Promise.all([
          request<ConversationPage>('conversations'),
          request<RoutingOverview>('routing').catch(() => null),
          request<ProvidersOverview>('providers').catch(() => null),
        ]);
        if (!disposed) {
          setConversations(page.conversations);
          if (route) {
            setRouting(route);
            setReasoningMode(((route.settings as {reasoning_mode?: string} | undefined)?.reasoning_mode as 'off' | 'auto' | 'on' | undefined) ?? 'off');
          }
          if (prov) {
            setProvidersOverview(prov);
          }
        }
      } catch (failure) {if (!disposed) setError(String(failure));}
      if (!disposed) timer = setTimeout(poll, 3000);
    }
    if (native) void poll();
    return () => {disposed = true; clearTimeout(timer);};
  }, []);

  useEffect(() => {
    if (!selected) {setDetail(null); return;}
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      let busy = false;
      try {
        const next = await request<ConversationDetail>('conversation', {conversation_id: selected});
        busy = next.messages.some(message => active.has(message.status));
        if (!disposed) setDetail(next);
      } catch (failure) {if (!disposed) setError(String(failure));}
      if (!disposed) timer = setTimeout(poll, busy ? 350 : 2000);
    }
    void poll();
    return () => {disposed = true; clearTimeout(timer);};
  }, [selected]);

  const lastLength = detail?.messages.at(-1)?.content.length ?? 0;
  useEffect(() => {endRef.current?.scrollIntoView({block: 'end'});}, [detail?.messages.length, lastLength]);

  async function refreshProvidersNow() {
    try {
      const prov = await request<ProvidersOverview>('providers');
      setProvidersOverview(prov);
    } catch { /* ignore background refresh errors */ }
  }

  async function loadExternalPreview(opts?: {
    providerId?: string;
    model?: string;
    excludedIds?: string[];
    enableTools?: boolean;
  }) {
    const content = draft.trim();
    const chosenProv = enabledProviders.find(p => p.provider_id === (opts?.providerId ?? extProviderId)) ?? enabledProviders[0];
    if (!content || !chosenProv) return;
    const chosenModel = opts?.model ?? (chosenProv.provider_id === extProviderId && extModel ? extModel : chosenProv.default_model);
    const chosenExcluded = opts?.excludedIds ?? extExcludedIds;
    const chosenTools = opts?.enableTools ?? extEnableTools;
    setExtLoading(true);
    setError(null);
    try {
      const preview = await request<ExternalPreviewResult>('external_preview', {
        provider_id: chosenProv.provider_id,
        model: chosenModel,
        content,
        conversation_id: selected ?? undefined,
        enable_tools: chosenTools,
        excluded_source_ids: chosenExcluded,
      });
      setExtProviderId(chosenProv.provider_id);
      setExtModel(preview.model);
      setExtExcludedIds(chosenExcluded);
      setExtEnableTools(chosenTools);
      setExtPreview(preview);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setExtLoading(false);
    }
  }

  async function sendExternalApproved() {
    if (!extPreview || sending || replying) return;
    const content = draft.trim();
    if (!content) return;
    setSending(true);
    setError(null);
    setNotice(null);
    const submitted = draft;
    const useMatchingGrant = Boolean(extPreview.matching_grant);
    try {
      const result = await request<ExternalSendResult>('external_send', {
        idempotency_key: newKey(),
        provider_id: extPreview.provider_id,
        model: extPreview.model,
        content,
        expected_manifest_sha256: extPreview.manifest_sha256,
        conversation_id: selected ?? undefined,
        grant_id: useMatchingGrant ? extPreview.matching_grant!.grant_id : undefined,
        approve_one_turn: !useMatchingGrant,
        enable_tools: extEnableTools,
        allow_tool_results: extEnableTools,
        max_calls: extEnableTools ? 3 : 1,
        excluded_source_ids: extExcludedIds,
      });
      setExtPreview(null);
      setExtExcludedIds([]);
      setDraft(current => draftAfterAcknowledgement(current, submitted));
      setSelected(result.conversation_id);
      setDetail(previous => previous && previous.conversation.conversation_id === result.conversation_id
        ? {...previous, messages: Array.from(new Map([...previous.messages, result.user_message, result.assistant_message].map(message => [message.message_id, message])).values())}
        : previous);
      setConversations((await request<ConversationPage>('conversations')).conversations);
      void refreshProvidersNow();
    } catch (failure) {
      setError(String(failure));
    } finally {
      setSending(false);
      inputRef.current?.focus();
    }
  }

  async function send() {
    const content = draft.trim();
    if (!content || sending) return;
    if (isAgentSlashCommand(content)) {
      setSending(true); setError(null); setNotice(null);
      try {
        const res = await request<AgentCommandResult>('agent_command', {
          idempotency_key: newKey(),
          command: content,
        });
        setDraft('');
        setExtPreview(null);
        setNotice(res.summary);
      } catch (failure) {setError(String(failure));}
      finally {setSending(false); inputRef.current?.focus();}
      return;
    }
    if (isExternalSlashCommand(content)) {
      setSending(true); setError(null); setNotice(null);
      try {
        const res = await request<ExternalCommandResult>('external_command', {
          idempotency_key: newKey(),
          command_text: content,
          conversation_id: selected ?? undefined,
        });
        setDraft('');
        setExtPreview(null);
        setNotice(res.summary);
        void refreshProvidersNow();
      } catch (failure) {setError(String(failure));}
      finally {setSending(false); inputRef.current?.focus();}
      return;
    }
    if (isWorkerSlashCommand(content)) {
      setSending(true); setError(null); setNotice(null);
      try {
        const res = await request<WorkerCommandResult>('worker_command', {
          idempotency_key: newKey(),
          command_text: content,
          conversation_id: selected ?? undefined,
        });
        setDraft('');
        setExtPreview(null);
        setNotice(res.summary);
      } catch (failure) {setError(String(failure));}
      finally {setSending(false); inputRef.current?.focus();}
      return;
    }
    if (replying || !modelReady) return;
    const submitted=draft;
    const submittedAttachments=attachments;
    const payload=prepareAttempt(attempt.current,selected,content,newKey,submittedAttachments);
    attempt.current=payload;
    setSending(true); setError(null); setNotice(null);
    try {
      const result = await request<SendResult>('send_message', payload);
      attempt.current=null;
      setExtPreview(null);
      setDraft(current=>draftAfterAcknowledgement(current,submitted));
      setAttachments(current=>current===submittedAttachments?[]:current);
      setSelected(result.conversation_id);
      setDetail(previous => previous && previous.conversation.conversation_id === result.conversation_id
        ? {...previous, messages: Array.from(new Map([...previous.messages, result.user_message, result.assistant_message].map(message=>[message.message_id,message])).values())} : previous);
      setConversations((await request<ConversationPage>('conversations')).conversations);
    } catch (failure) {setError(String(failure));}  // Draft and its key are kept, so retrying cannot duplicate.
    finally {setSending(false); inputRef.current?.focus();}
  }
  async function stop(message: Message) {
    try {await request('cancel_message', {message_id: message.message_id});}
    catch (failure) {setError(String(failure));}
  }
  function startNew() {setSelected(null); setDetail(null); setAttachments([]); setExtPreview(null); setExtExcludedIds([]); setError(null); setRenaming(null); setDeleting(false); inputRef.current?.focus();}
  async function remove() {
    if (!detail) return;
    try {
      const record = await request<{erased?: Record<string, number>; facts_forgotten?: number; facts_kept?: number}>('conversation_delete',
        {conversation_id: detail.conversation.conversation_id, idempotency_key: 'del_' + crypto.randomUUID().replaceAll('-', ''), keep_confirmed_facts: keepFacts});
      const removed = detail.conversation.conversation_id;
      setConversations(items => items.filter(item => item.conversation_id !== removed));
      startNew();
      setNotice(`Deleted. ${record.erased?.messages ?? 0} messages and their history were erased from this device`
        + (record.facts_forgotten ? `, with ${record.facts_forgotten} learned ${record.facts_forgotten === 1 ? 'fact' : 'facts'}` : '')
        + (record.facts_kept ? `; ${record.facts_kept} approved ${record.facts_kept === 1 ? 'fact was' : 'facts were'} kept` : '') + '.');
    } catch (failure) {setError(String(failure));}
  }
  async function rename() {
    const title = renaming?.trim();
    if (!detail || !title) return;
    try {
      const summary = await request<ConversationPage['conversations'][number]>('conversation_rename', {conversation_id: detail.conversation.conversation_id, title});
      setDetail(previous => previous ? {...previous, conversation: summary} : previous);
      setConversations(items => items.map(item => item.conversation_id === summary.conversation_id ? summary : item));
      setRenaming(null);
    } catch (failure) {setError(String(failure));}
  }

  const streaming = detail?.messages.find(message => active.has(message.status));
  const activePreviewProvider = enabledProviders.find(p => p.provider_id === (extPreview?.provider_id ?? extProviderId)) ?? enabledProviders[0];
  return <div className="chat">
    <section className="conversation-list" aria-labelledby="conversations-heading">
      <div className="section-head"><h2 id="conversations-heading">Conversations</h2><button className="secondary" onClick={startNew}>New</button></div>
      {conversations.length ? <ul>{conversations.map(item => <li key={item.conversation_id}>
        <button className={item.conversation_id === selected ? 'selected' : ''} aria-current={item.conversation_id === selected ? 'true' : undefined}
          onClick={() => {setSelected(item.conversation_id); setAttachments([]); setExtPreview(null); setExtExcludedIds([]); setError(null); setNotice(null); setRenaming(null); setDeleting(false);}}>
          <span className="conversation-title">{item.title}</span>
          <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleDateString(undefined, {month: 'short', day: 'numeric'})}</time>
        </button></li>)}</ul> : <p className="muted">Your conversations will appear here.</p>}
    </section>
    <section className="thread" aria-label="Conversation">
      {!modelReady && native ? <div className="notice" role="status">Your assistant can’t answer locally yet: the local engine isn’t ready. {onOpenSetup ? <><button className="text-button" onClick={onOpenSetup}>Guided setup</button> · </> : null}<button className="text-button" onClick={onOpenEngine}>Open Models</button></div> : null}
      {modelReady && native && routing?.active.warning ? <div className="notice" role="status" data-chat-qualification-warning>{routing.active.warning} <button className="text-button" onClick={onOpenEngine}>Open Models</button></div> : null}
      {!native ? <div className="notice" role="status">This browser preview shows the interface. Open the desktop app to talk to your assistant.</div> : null}
      {error ? <div className="error" role="alert">{error}</div> : null}
      {notice ? <div className="notice" role="status" data-chat-notice>{notice}</div> : null}
      {detail && selected ? <div className="thread-head">{renaming === null
        ? <><h2 className="thread-title">{detail.conversation.title}</h2><button className="text-button" onClick={() => setRenaming(detail.conversation.title)}>Rename</button>
            <button className="text-button" disabled={replying} title={replying ? 'Stop the reply first' : undefined} onClick={() => {setDeleting(true); setKeepFacts(false);}}>Delete…</button></>
        : <form className="rename-form" onSubmit={event => {event.preventDefault(); void rename();}}>
            <label className="visually-hidden" htmlFor="rename-input">Conversation name</label>
            <input id="rename-input" autoFocus value={renaming} maxLength={200} onChange={event => setRenaming(event.target.value)}
              onKeyDown={event => {if (event.key === 'Escape') setRenaming(null);}}/>
            <button className="primary" disabled={!renaming.trim()}>Save</button>
            <button type="button" className="secondary" onClick={() => setRenaming(null)}>Cancel</button>
          </form>}</div> : null}
      {detail && selected && deleting ? <div className="confirm-box" role="group" aria-label="Confirm deleting this conversation">
        <p>Delete this conversation? Its messages, its history record and suggestions learned from it are erased from this device. This can’t be undone.</p>
        <label className="toggle"><input type="checkbox" checked={keepFacts} onChange={event => setKeepFacts(event.target.checked)}/>Keep facts I approved from it (without the link to this conversation)</label>
        <p className="muted">Replies in other conversations that used it stay visible but won’t be used as context again. Exports and backups you already made aren’t changed.</p>
        <div className="job-actions"><button className="primary danger-action" disabled={replying} onClick={() => void remove()}>Delete conversation</button>
          <button className="secondary" onClick={() => setDeleting(false)}>Keep it</button></div>
      </div> : null}
      {detail?.latest_manifest ? <details className="context-inspector">
        <summary>Context for the latest reply · {detail.latest_manifest.used_input_tokens.toLocaleString()} / {detail.latest_manifest.total_budget_tokens.toLocaleString()} tokens</summary>
        <p>{detail.latest_manifest.reserved_output_tokens.toLocaleString()} tokens reserved for the reply. {detail.latest_manifest.history_turns_trimmed} earlier messages left out. {detail.latest_manifest.destination === 'external_provider'
          ? <>Approved outbound manifest{detail.latest_manifest.outbound_manifest_sha256 ? <> (<code>{detail.latest_manifest.outbound_manifest_sha256.slice(0, 12)}</code>)</> : null} sent for that external reply only.</>
          : 'Sources stay on this device.'}</p>
        <p className="muted">{detail.latest_manifest.accounting_method === 'native_tokenizer' ? 'Counted with this model’s tokenizer, including message formatting.' : 'Conservative UTF-8 budget estimate.'} {detail.latest_manifest.omitted_count} matching sources omitted or did not fit.{detail.latest_manifest.candidate_limit_reached ? ' Search covered a limited set of recent records; narrow the scope to find older material.' : ''}</p>
        <ul>{detail.latest_manifest.entries.map(source => <li key={source.source_type + source.source_id}>
          <strong>{source.title_or_label}</strong> · {source.reason}
          <p>{source.excerpt}{source.excerpt_truncated ? ' … (excerpt)' : ''}</p>
          <small>Source <code>{source.source_id}</code> · {source.sensitivity} · {source.freshness === 'stale_summary' ? 'Summary needs source review' : source.freshness_basis === 'historical_report' ? 'Historical report; current files not checked' : 'Canonical revision checked'}</small>
          <details><summary>Revision</summary><code>{source.revision_or_hash}</code></details>
        </li>)}</ul>
      </details> : null}
      <div className="messages">
        {detail?.messages.length ? detail.messages.map(message => <article key={message.message_id} className={'message ' + message.role}
            aria-live={active.has(message.status) ? 'polite' : undefined}>
          <p className="message-role">{message.role === 'user' ? 'You' : label}{statusText[message.status] ? <span className={'message-status status-' + message.status}> · {statusText[message.status]}</span> : null}</p>
          {message.content ? (message.role === 'assistant' ? <div className="message-content"><Markdown text={message.content}/></div>
            : <p className="message-content user-text">{message.content}</p>) : null}
          {message.tools_used?.length ? <ul className="tools-used" aria-label="Tools used for this reply">{message.tools_used.map(use =>
            <li key={use.call_id} className={'status-' + use.status}>{use.status === 'succeeded' ? 'Used' : toolStatusLabel(use) + ':'} {use.title}
              {use.status === 'needs_approval' && onOpenTools ? <button className="text-button" onClick={onOpenTools}>Review</button> : null}</li>)}</ul> : null}
          {message.error ? <p className="job-error">{message.error}{errorGuidance(message.error_kind) ? <span className="guidance"> {errorGuidance(message.error_kind)}</span> : null}</p> : null}
          {message.role === 'assistant' && !active.has(message.status) ? <details className="trace-toggle" onToggle={event => {const open = (event.target as HTMLDetailsElement).open;
              setTraced(current => open ? [...current, message.message_id] : current.filter(id => id !== message.message_id));}}>
            <summary>How this was made</summary>{traced.includes(message.message_id) ? <MessageTracePanel messageId={message.message_id}/> : null}</details> : null}
        </article>) : <div className="empty"><h3>{selected ? 'Loading…' : assistantName?.trim() ? `${assistantName.trim()} is ready — what can I help with?` : 'What can I help with?'}</h3>
          <p>Everything you write here is answered by a model running on this device unless you explicitly preview and approve a single external call.</p></div>}
        <div ref={endRef}/>
      </div>
      {extPreview ? <section className="confirm-box" role="region" aria-labelledby="ext-preview-heading" data-external-preview-panel>
        <h3 id="ext-preview-heading">Review outbound context before sending</h3>
        <p className="muted">
          Destination: <strong>{extPreview.provider_display_name}</strong> (<code>{extPreview.endpoint_host}</code>) · {extPreview.residency_region}
          {' · '}{extPreview.store_remote ? 'remote storage enabled' : 'store=false (remote storage off)'}
          {' · '}~{extPreview.estimated_input_tokens.toLocaleString()} / {extPreview.total_budget_tokens.toLocaleString()} input tokens
          {' · '}manifest <code data-external-manifest-sha>{extPreview.manifest_sha256.slice(0, 16)}…</code>
        </p>
        <div className="job-actions">
          {enabledProviders.length > 1 ? <>
            <label htmlFor="ext-preview-provider">Provider</label>
            <select id="ext-preview-provider" name="ext_provider" value={extPreview.provider_id} disabled={extLoading || sending}
              onChange={e => void loadExternalPreview({providerId: e.target.value, model: ''})}>
              {enabledProviders.map(p => <option key={p.provider_id} value={p.provider_id}>{p.display_name}</option>)}
            </select>
          </> : null}
          {activePreviewProvider ? <>
            <label htmlFor="ext-preview-model">External model</label>
            <select id="ext-preview-model" name="ext_model" data-external-preview-model value={extPreview.model} disabled={extLoading || sending}
              onChange={e => void loadExternalPreview({model: e.target.value})}>
              {activePreviewProvider.allowed_models.map(m => <option key={m} value={m}>{m}</option>)}
            </select>
          </> : null}
          <span>
            <input id="ext-preview-tools" name="ext_enable_tools" type="checkbox"
              checked={extEnableTools && ((routing?.settings as {assistant_tools?: string} | undefined)?.assistant_tools === 'read_only')}
              disabled={extLoading || sending || ((routing?.settings as {assistant_tools?: string} | undefined)?.assistant_tools !== 'read_only')}
              onChange={e => void loadExternalPreview({enableTools: e.target.checked})}/>
            <label htmlFor="ext-preview-tools"> Allow read-only local tools{((routing?.settings as {assistant_tools?: string} | undefined)?.assistant_tools !== 'read_only') ? ' (turn on read-only tools in Settings first)' : ' (results re-checked before continuation)'}</label>
          </span>
        </div>
        <fieldset>
          <legend>Context items leaving this device ({extPreview.entries.length})</legend>
          <ul className="plain-list" data-external-included-list>
            {extPreview.entries.map(entry => {
              const isCurrent = entry.reason === 'Current request';
              const boxId = `ext-inc-${entry.source_id}`;
              return <li key={entry.source_type + ':' + entry.source_id} data-external-entry={entry.source_id}>
                <input id={boxId} name={boxId} type="checkbox" checked disabled={isCurrent || extLoading || sending}
                  data-external-entry-toggle={entry.source_id}
                  onChange={() => {
                    const next = [...extExcludedIds, entry.source_id];
                    void loadExternalPreview({excludedIds: next});
                  }}/>
                <label htmlFor={boxId}> <strong>{entry.title_or_label}</strong> · {entry.source_type} · {entry.sensitivity} ({entry.token_count} tok){isCurrent ? ' — current prompt' : ''}</label>
              </li>;
            })}
            {extPreview.omitted_items.filter(o => o.reason === 'excluded_by_owner').map(om => {
              const boxId = `ext-exc-${om.source_id}`;
              return <li key={'omitted:' + om.source_id}>
                <input id={boxId} name={boxId} type="checkbox" checked={false} disabled={extLoading || sending}
                  data-external-entry-toggle={om.source_id}
                  onChange={() => {
                    const next = extExcludedIds.filter(id => id !== om.source_id);
                    void loadExternalPreview({excludedIds: next});
                  }}/>
                <label htmlFor={boxId}> <span className="muted">{om.title_or_label} (excluded by you — kept on this device)</span></label>
              </li>;
            })}
          </ul>
        </fieldset>
        {extPreview.omitted_items.some(o => o.reason !== 'excluded_by_owner') ? <div data-external-omitted-list>
          <p className="muted"><strong>Kept on this device automatically:</strong></p>
          <ul className="plain-list">
            {extPreview.omitted_items.filter(o => o.reason !== 'excluded_by_owner').map((om, idx) => <li key={`${om.source_id}-${idx}`}>
              <code>{om.reason}</code> · <strong>{om.title_or_label}</strong> ({om.sensitivity}) — {om.detail}
            </li>)}
          </ul>
        </div> : null}
        {extPreview.matching_grant ? <p className="muted">Matches active turn grant <code>{extPreview.matching_grant.grant_id.slice(0, 8)}</code> ({extPreview.matching_grant.max_calls} call limit).</p> : null}
        <div className="job-actions">
          <button type="button" className="primary" data-external-approve-send disabled={sending || extLoading} onClick={() => void sendExternalApproved()}>
            {sending ? 'Sending…' : extPreview.matching_grant ? 'Send with active turn grant' : 'Approve & send 1 external call'}
          </button>
          <button type="button" className="secondary" data-external-preview-cancel disabled={sending} onClick={() => {setExtPreview(null); setExtExcludedIds([]);}}>
            Stay local
          </button>
        </div>
      </section> : null}
      <form className="composer" onSubmit={event => {event.preventDefault(); void send();}}>
        <label className="visually-hidden" htmlFor="composer-input">Message</label>
        <textarea id="composer-input" ref={inputRef} value={draft} maxLength={4000} rows={3}
          placeholder={modelReady ? 'Ask anything… (Enter to send locally, Shift+Enter for a new line)' : enabledProviders.length && !strictLocal ? 'Local engine offline — start a local model or use Ask external model…' : 'Waiting for the local engine…'}
          onChange={event => {setDraft(event.target.value); if (extPreview) setExtPreview(null);}}
          onKeyDown={event => {if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {event.preventDefault(); void send();}}}/>
        {attachments.length ? <ul className="composer-attachments" data-composer-attachments aria-label="Staged attachments">
          {attachments.map((att, idx) => <li key={`${att.name ?? 'file'}-${idx}`} data-attachment-item={att.name ?? att.kind ?? 'file'}>
            <span>{att.name || att.kind || 'attachment'}{att.media_type ? ` (${att.media_type})` : ''}</span>
            <button type="button" className="text-button" aria-label={`Remove ${att.name || 'attachment'}`}
              onClick={() => setAttachments(items => items.filter((_, i) => i !== idx))}>×</button>
          </li>)}
        </ul> : null}
        <div className="composer-actions">
          <span className="muted">{draft.length > 3500 ? `${4000 - draft.length} characters left` : strictLocal ? 'Strict local mode' : 'On this device'}</span>
          <div className="composer-controls">
            <input ref={fileInputRef} type="file" multiple hidden data-composer-file-input
              onChange={event => {
                const files = Array.from(event.target.files ?? []);
                if (files.length) {
                  setAttachments(prev => [...prev, ...files.map(f => ({
                    kind: inferAttachmentKind(f),
                    name: f.name.slice(0, 260),
                    media_type: (f.type || '').slice(0, 120),
                    byte_size: f.size,
                  }))].slice(0, 16));
                }
                event.target.value = '';
              }}/>
            <button type="button" className="secondary" data-composer-attach disabled={!native || !modelReady || sending || replying || attachments.length >= 16}
              onClick={() => fileInputRef.current?.click()}>Attach</button>
            {native && !strictLocal && enabledProviders.length > 0 && !isSlashCommand(draft) ? <button type="button" className="secondary"
              data-chat-external-open disabled={!draft.trim() || sending || replying || extLoading}
              onClick={() => void loadExternalPreview()}>{extLoading ? 'Previewing…' : 'Ask external model…'}</button> : null}
            {native && routing?.active.reasoning_capable ? <select aria-label="Model reasoning" data-chat-reasoning value={reasoningMode} disabled={sending || replying}
              onChange={event => {
                const nextMode = event.target.value as 'off' | 'auto' | 'on';
                setReasoningMode(nextMode);
                void request<Settings>('settings_set', {reasoning_mode: nextMode}).catch(failure => setError(String(failure)));
              }}>
              <option value="off">Thinking: off</option>
              <option value="auto">Thinking: auto</option>
              <option value="on">Thinking: on</option>
            </select> : null}
            {streaming && !isSlashCommand(draft) ? <button type="button" className="secondary" onClick={() => void stop(streaming)} disabled={streaming.status === 'cancel_requested'}>Stop</button>
              : <button type="submit" className="primary" disabled={!native || (!modelReady && !isSlashCommand(draft)) || sending || !draft.trim()}>{sending ? 'Sending…' : isSlashCommand(draft) ? 'Run command' : 'Send'}</button>}
          </div>
        </div>
      </form>
    </section>
  </div>;
}
