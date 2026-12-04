import React, {useEffect, useState} from 'react';
import {native, request} from './bridge';
import {configurationSummary, errorGuidance, shortDate, shortHash, toolStatusLabel, toolEffectLabel} from './management';
import type {Configuration, HarnessTrace, MessageTrace, SessionTrace} from './generated/contracts';

function ConfigurationView({config}: {config: Configuration}) {
  const body = config.body as Record<string, any>;
  const custom = body.customization as {revision_number?: number; effective_sha256?: string; active_skills?: {id: string; name: string}[]} | undefined;
  return <details className="trace-config" data-config={config.sha256}>
    <summary>Configuration <code>{shortHash(config.sha256)}</code> · {configurationSummary(body)}</summary>
    {body.kind === 'reply' ? <dl className="trace-facts">
      <dt>Model</dt><dd>{body.runtime?.model?.name} {body.runtime?.model?.sha256 ? <code>file {shortHash(body.runtime.model.sha256)}</code> : null}</dd>
      <dt>Ran on</dt><dd>{body.runtime?.location === 'external_provider'
        ? <>{body.runtime?.display_name ?? 'External provider'} (<code>{body.runtime?.endpoint_host ?? 'remote'}</code>) · {body.runtime?.residency_region ?? 'remote endpoint'} · {body.runtime?.store_remote ? 'remote storage enabled' : 'store=false (remote storage off)'}</>
        : <>{body.runtime?.engine ?? 'local engine'}{body.runtime?.compute ? `, ${body.runtime.compute.toUpperCase()}` : ''}{body.runtime?.offloaded_layers != null ? `, ${body.runtime.offloaded_layers}/${body.runtime.total_layers} layers on GPU` : ''} · on this device</>}</dd>
      {body.runtime?.location !== 'external_provider' ? <><dt>Engine</dt><dd>{body.runtime?.backend_revision ? <code>{shortHash(body.runtime.backend_revision)}</code> : '—'} · sampler {body.runtime?.sampler ?? '—'} · reasoning {body.runtime?.reasoning ?? '—'}</dd></> : null}
      <dt>Context</dt><dd>{body.context?.total_budget_tokens?.toLocaleString()} tokens, {body.context?.reserved_output_tokens?.toLocaleString()} reserved for the reply · {body.context?.accounting_method === 'native_tokenizer' ? "counted with the model's tokenizer" : 'estimated'}{body.context?.outbound_manifest_sha256 ? <> · manifest <code>{shortHash(body.context.outbound_manifest_sha256)}</code></> : null}</dd>
      <dt>Tools offered</dt><dd>{(body.tools_offered ?? []).map((t: any) => t.name).join(', ') || 'none'}{body.routing?.mode === 'auto' && body.routing?.omitted_count ? ` (${body.routing.omitted_count} omitted for this turn)` : ''}</dd>
      {custom ? <><dt>Customization</dt><dd>revision {custom.revision_number ?? 1} (<code>{shortHash(custom.effective_sha256)}</code>){custom.active_skills?.length ? ` · skills: ${custom.active_skills.map(s => s.name || s.id).join(', ')}` : ' · no active skills'}</dd></> : null}
      <dt>Settings</dt><dd>{Object.entries(body.settings ?? {}).map(([k, v]) => `${k.replaceAll('_', ' ')}: ${v}`).join(' · ')}</dd>
      <dt>Policy</dt><dd>version {body.policy_version}</dd>
    </dl> : <dl className="trace-facts">
      <dt>Tool</dt><dd>{body.tool} version {body.tool_version} · schema <code>{shortHash(body.schema_sha256)}</code></dd>
      <dt>Reach</dt><dd>{body.filesystem === 'none' ? 'no files' : body.filesystem === 'folder_read' ? 'one folder, read-only' : 'one folder, read and write'} · {body.network?.length ? `network: allowed sites only (allow-list ${shortHash(body.sites_sha256)}), ${body.profile?.name ?? 'dedicated profile'}` : 'no network'}{body.sandbox ? ` · ${body.sandbox.engine}, ${body.sandbox.namespaces}` : ''}</dd>
      <dt>Limits</dt><dd>{Math.round(body.timeout_ms / 1000)} s · {body.cancellation} stop · results kept: {body.result_retention}</dd>
      <dt>Policy</dt><dd>version {body.policy_version}{body.approval_required_for_assistant ? ' · the assistant must ask first' : ''}</dd>
    </dl>}
    {body.system_prompt ? <details className="trace-prompt"><summary>Exact instructions given to the model</summary><pre className="tool-result">{body.system_prompt}</pre></details> : null}
    <p className="muted">Full version <code>{config.sha256}</code></p>
  </details>;
}

export function MessageTracePanel({messageId}: {messageId: string}) {
  const [trace, setTrace] = useState<MessageTrace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!native) return;
    request<MessageTrace>('trace_message', {message_id: messageId}).then(setTrace).catch(failure => setError(String(failure)));
  }, [messageId]);
  if (error) return <p className="job-error">{error}</p>;
  if (!trace) return <p className="muted">Loading…</p>;
  const t = trace.timings;
  const extCalls = trace.external_calls ?? [];
  const cfgRuntime = ((trace.configuration?.body as Record<string, any> | undefined)?.runtime ?? {}) as {display_name?: string; endpoint_host?: string};
  return <div className="trace-panel" aria-label="How this reply was made" data-trace-message={trace.message_id}>
    <dl className="trace-facts">
      <dt>Asked</dt><dd>{trace.request_excerpt ?? '—'}</dd>
      <dt>Outcome</dt><dd>{trace.status}{trace.error ? ` · ${trace.error.message}` : ''} · {trace.output_characters.toLocaleString()} characters</dd>
      {trace.error?.kind ? <><dt>What to do</dt><dd>{errorGuidance(trace.error.kind)}</dd></> : null}
      <dt>Timing</dt><dd>queued {shortDate(t.queued_at)}{t.seconds != null ? ` · ${t.seconds} s` : ''}{t.prompt_tokens != null ? ` · ${t.prompt_tokens} input / ${t.output_tokens ?? '?'} output tokens` : ''}</dd>
      <dt>Where</dt><dd>{trace.location === 'external_provider'
        ? <span data-trace-external-location>External provider ({trace.model ?? 'remote model'}{cfgRuntime.display_name ? ` · ${cfgRuntime.display_name}` : extCalls[0] ? ` · ${extCalls[0].provider_kind}` : ''}{cfgRuntime.endpoint_host ? ` · ${cfgRuntime.endpoint_host}` : ''})</span>
        : <>On this device ({trace.model ?? 'local model'})</>}</dd>
      <dt>Permission</dt><dd>{trace.grants.map(g => `${g.capability} @ ${g.location} (${g.state})`).join(' · ') || 'none recorded'}</dd>
      <dt>Context</dt><dd>{trace.context ? <>{trace.context.used_input_tokens.toLocaleString()} of {trace.context.total_budget_tokens.toLocaleString()} tokens · {trace.context.entries.length} sources{trace.context.omitted_count ? ` · ${trace.context.omitted_count} omitted` : ''}{trace.context.outbound_manifest_sha256 ? <> · manifest <code>{shortHash(trace.context.outbound_manifest_sha256)}</code></> : null}</> : 'not recorded'}</dd>
    </dl>
    {trace.reasoning_text ? <details className="trace-prompt"><summary>Model reasoning (thinking)</summary><pre className="tool-result">{trace.reasoning_text}</pre></details> : null}
    {trace.configuration ? <ConfigurationView config={trace.configuration}/> : <p className="muted">No configuration was recorded for this reply (made before traces existed).</p>}
    {extCalls.length ? <div className="trace-tools" data-trace-external-calls><h4>External provider calls</h4><ul className="plain-list">{extCalls.map(ec => <li key={ec.call_id} data-trace-ext-call={ec.call_id}>
      <strong>{cfgRuntime.display_name ?? ec.provider_kind}</strong> (<code>{ec.model}</code> · <code>{ec.endpoint_url}</code>) · {ec.call_kind} · {ec.status}
      {' · '}{ec.input_tokens} in / {ec.output_tokens} out{ec.thought_tokens ? ` (+${ec.thought_tokens} thought)` : ''} tokens
      {ec.latency_ms != null ? ` · ${ec.latency_ms} ms` : ''}{ec.estimated_cost_usd > 0 ? ` · ~$${ec.estimated_cost_usd.toFixed(6)}` : ' · free quota'}
      {ec.error ? <span className="job-error"> · {ec.error}</span> : null}
    </li>)}</ul></div> : null}
    {trace.tool_calls.length ? <div className="trace-tools"><h4>Tools</h4><ul className="plain-list">{trace.tool_calls.map(call => <li key={call.call_id} data-trace-call={call.call_id}>
      <strong>{call.title}</strong> · {toolStatusLabel(call)} · {call.policy.reason}
      <details><summary>Arguments and result</summary>
        <pre className="tool-result">{JSON.stringify({arguments: call.arguments, result: call.result ?? call.result_summary, error: call.error}, null, 2)}</pre>
        <p className="muted">{toolEffectLabel(call)}</p>
        {call.configuration ? <ConfigurationView config={call.configuration}/> : null}
      </details></li>)}</ul></div> : null}
    <details className="trace-events"><summary>{trace.events.length} recorded events</summary>
      <ol>{trace.events.map(e => <li key={e.event_id}><code>{e.kind}</code> · {shortDate(e.created_at)}</li>)}</ol></details>
  </div>;
}

export function HarnessTracePanel({runId}: {runId: string}) {
  const [trace, setTrace] = useState<HarnessTrace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!native) return;
    request<HarnessTrace>('trace_harness', {run_id: runId}).then(setTrace).catch(failure => setError(String(failure)));
  }, [runId]);
  if (error) return <p className="job-error">{error}</p>;
  if (!trace) return <p className="muted">Loading…</p>;
  const r = trace.run;
  return <div className="trace-panel" aria-label="How this delegated run was made" data-trace-harness={r.run_id}>
    <dl className="trace-facts">
      <dt>Task</dt><dd>{r.prompt}</dd>
      <dt>Outcome</dt><dd>{r.status}{r.stop_reason ? ` (${r.stop_reason})` : ''}{r.error ? ` · ${r.error}` : ''} · {r.response_text.length.toLocaleString()} characters</dd>
      {r.error_kind ? <><dt>What to do</dt><dd>{errorGuidance(r.error_kind)}</dd></> : null}
      <dt>Timing</dt><dd>queued {shortDate(r.created_at)}{r.seconds != null ? ` · ${r.seconds} s` : ''}{r.prompt_tokens != null ? ` · ${r.prompt_tokens} input / ${r.output_tokens ?? '?'} output tokens` : ''}</dd>
      <dt>Harness</dt><dd>{r.adapter} · confined bubblewrap sandbox (no network, no files) · local model {r.model ?? '—'}{r.customization_revision ? ` · pinned custom rev ${r.customization_revision}` : ''}</dd>
      <dt>Permission</dt><dd>{trace.grants.map(g => `${g.capability} (${g.state})`).join(' · ') || 'none recorded'}</dd>
      <dt>Context</dt><dd>{trace.context ? `${trace.context.used_input_tokens.toLocaleString()} of ${trace.context.total_budget_tokens.toLocaleString()} tokens · ${trace.context.entries.length} sources` : 'not recorded'}</dd>
    </dl>
    {r.thought_text ? <details className="trace-prompt"><summary>Model reasoning (thinking)</summary><pre className="tool-result">{r.thought_text}</pre></details> : null}
    {trace.configuration ? <ConfigurationView config={trace.configuration}/> : null}
    {trace.tool_calls.length ? <div className="trace-tools"><h4>Tools routed via gateway</h4><ul className="plain-list">{trace.tool_calls.map(call => <li key={call.call_id} data-trace-call={call.call_id}>
      <strong>{call.title}</strong> · {toolStatusLabel(call)} · {call.policy.reason}
      <details><summary>Arguments and result</summary>
        <pre className="tool-result">{JSON.stringify({arguments: call.arguments, result: call.result ?? call.result_summary, error: call.error}, null, 2)}</pre>
        <p className="muted">{toolEffectLabel(call)}</p>
        {call.configuration ? <ConfigurationView config={call.configuration}/> : null}
      </details></li>)}</ul></div> : null}
    <details className="trace-events"><summary>{trace.events.length} recorded events</summary>
      <ol>{trace.events.map(e => <li key={e.event_id}><code>{e.kind}</code> · {shortDate(e.created_at)}</li>)}</ol></details>
  </div>;
}

const KIND_LABEL: Record<string, string> = {message: 'Message', tool_call: 'Tool', external_call: 'External model', job: 'Check', report: 'Report', artifact: 'Artifact', harness_run: 'Delegated ACP', agent_run: 'Agent run'};

export function SessionTraceView({sessionId, onOpenConversation}: {sessionId: string; onOpenConversation?: (id: string) => void}) {
  const [trace, setTrace] = useState<SessionTrace | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    if (!native) return;
    setTrace(null);
    request<SessionTrace>('trace_session', {session_id: sessionId}).then(setTrace).catch(failure => setError(String(failure)));
  }, [sessionId]);
  if (error) return <p className="job-error">{error}</p>;
  if (!trace) return <p className="muted">Loading…</p>;
  return <section className="session-trace" aria-label={`Trace of ${trace.title}`} data-trace-session={trace.session_id}>
    <div className="tool-head"><div><h3>{trace.title}</h3>
      <p className="muted">{trace.folder_label ? `${trace.folder_label} · ` : ''}{trace.outcome ?? '—'} · ran {trace.execution_locations.map(l => l === 'local_runtime' ? 'on the local model' : l === 'external_provider' ? 'on an external provider' : l === 'local_supervisor' ? 'in the app' : l === 'local_process' ? 'as a local check' : l).join(', ') || 'nowhere yet'} · {trace.event_count} events</p></div>
      {trace.conversation_id && onOpenConversation ? <button className="secondary" onClick={() => onOpenConversation(trace.conversation_id!)}>Open in Chat</button> : null}</div>
    {trace.configurations.length ? <div className="trace-configs"><h4>Configuration versions used</h4>{trace.configurations.map(c => <ConfigurationView key={c.sha256} config={c}/>)}</div> : null}
    <ol className="trace-items">{trace.items.map(item => <li key={item.kind + item.id} data-kind={item.kind} data-status={item.status} className={item.parent_id ? 'nested' : ''}>
      <div className="trace-row"><span className="pill">{KIND_LABEL[item.kind] ?? item.kind}</span> <strong>{item.title}</strong> · {item.status.replaceAll('_', ' ')} · <span className="muted">{shortDate(item.at)}</span>
        {item.configuration_sha256 ? <code className="muted"> cfg {shortHash(item.configuration_sha256)}</code> : null}
        {(item.kind === 'message' && item.title === 'Assistant reply') || item.kind === 'harness_run' ? <button className="text-button" onClick={() => setOpen(open === item.id ? null : item.id)}>{open === item.id ? 'Hide details' : 'How this was made'}</button> : null}</div>
      {item.excerpt ? <p className="trace-excerpt">{item.excerpt}</p> : null}
      {item.detail ? <p className="job-error">{item.detail}{errorGuidance(item.error_kind) ? ` — ${errorGuidance(item.error_kind)}` : ''}</p> : null}
      {open === item.id ? (item.kind === 'harness_run' ? <HarnessTracePanel runId={item.id}/> : <MessageTracePanel messageId={item.id}/>) : null}
    </li>)}</ol>
  </section>;
}
