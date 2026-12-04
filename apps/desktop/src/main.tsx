import React, {useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {native, request} from './bridge';
import {Engine} from './Engine';
import {Chat} from './Chat';
import {Onboarding} from './Onboarding';
import {Memory} from './Memory';
import {Projects} from './Projects';
import {Data} from './Data';
import {Tools} from './Tools';
import {Responsibilities} from './Responsibilities';
import {Workers} from './Workers';
import {Troubleshooting} from './Troubleshooting';
import {SessionTraceView} from './Trace';
import {outcomeLabel, shortDate} from './management';
import {formatAgentNavBadge} from './agent_helpers';
import {formatWorkerNavBadge, needsDispatchReconciliation} from './workers_helpers';
import {buildGlobalStatusSummary} from './troubleshooting_helpers';
import type {Health, Event, EventPage, Job, JobPage, Settings, MemoryFactPage, HistorySessionPage, HistorySessionSummary, ResponsibilitiesOverview, WorkersOverview, ToolCallPage, WorkspacePage, ExternalGrantsOverview} from './generated/contracts';
import './style.css';

const terminal=new Set(['completed','cancelled','failed']);
const eventLabels: Record<string,string>={
  'job.queued':'Local check queued','job.started':'Local check started','job.completed':'Local check completed',
  'job.cancel_requested':'Cancellation requested','job.cancelled':'Local check cancelled','job.failed':'Local check stopped',
  'job.recovered':'Local check recovered after restart','grant.revoked':'Permission revoked',
  'message.completed':'Assistant replied','message.cancelled':'Reply stopped','message.failed':'Reply could not finish',
  'runtime.ready':'Engine ready','runtime.failed':'Engine stopped unexpectedly',
  'runtime.oom':'Engine out of memory','runtime.idle_unloaded':'Model unloaded while idle','runtime.reloaded':'Model reloaded on demand',
  'runtime.tool_probe':'Tool check finished','tool.started':'Tool started','tool.succeeded':'Tool finished','tool.failed':'Tool failed',
  'tool.denied':'Tool not allowed','tool.invalid':'Tool request refused','tool.timed_out':'Tool took too long','tool.cancelled':'Tool stopped',
  'tool.interrupted':'Tool interrupted','tool.uncertain':'Tool needs checking','tool.reconciled':'Tool outcome confirmed','tool.late_result':'Tool finished late',
  'tool.needs_approval':'Tool request waiting for approval','tool.approved':'Tool request approved','tool.reverted':'File change undone',
  'customization.updated':'Customizations updated','customization.rolled_back':'Customizations rolled back',
  'acp.run.queued':'Delegated ACP task queued','acp.session.started':'Delegated ACP task started','acp.run.completed':'Delegated ACP task completed',
  'acp.run.cancelled':'Delegated ACP task stopped','acp.run.failed':'Delegated ACP task failed','capability.missing':'Missing local capability reported',
  'agent.created':'Responsibility draft saved','agent.started':'Responsibility started','agent.paused':'Responsibility paused',
  'agent.stopped':'Responsibility stopped','agent.steered':'Responsibility steered','agent.steering_queued':'Steering queued for step boundary',
  'agent.run_started':'Bounded agent run started','agent.run_succeeded':'Bounded agent run completed','agent.run_checkpointed':'Agent checkpoint saved',
  'agent.run_cancelled':'Bounded agent run stopped','agent.run_failed':'Bounded agent run failed','agent.run_recovered':'Agent run recovered after restart',
  'agent.wakeup_skipped_unchanged':'Unchanged wakeup skipped','agent.notification':'Agent notification recorded',
  'service.background_enabled':'Background service enabled','service.background_disabled':'Background service disabled','service.quit':'Background service stopped',
  'worker.saved':'Remote worker profile saved','worker.enrolled':'Remote worker enrolled & verified',
  'worker.impostor_detected':'Impostor remote worker refused','worker.incompatible':'Incompatible worker refused',
  'worker.revoked':'Remote worker revoked','worker.dispatched':'Remote work dispatched','worker.synced':'Remote worker results synced',
  'worker.conflict_detected':'Remote changeset conflict held for review','worker.cancel_pending':'Remote cancellation queued',
};
type ViewName = 'chat'|'activity'|'engine'|'setup'|'memory'|'projects'|'data'|'tools'|'responsibilities'|'workers'|'help';
const VIEWS: ViewName[] = ['chat','activity','engine','setup','memory','projects','data','tools','responsibilities','workers','help'];
const TITLES: Record<ViewName,string> = {chat:'Chat',activity:'Activity',engine:'Models',setup:'Guided setup',memory:'Memory',projects:'Projects',data:'Your data',tools:'Tools',responsibilities:'Responsibilities',workers:'Remote workers',help:'Troubleshooting'};
function initialView(): ViewName {
  const param = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('view') : null;
  return VIEWS.includes(param as ViewName) ? param as ViewName : 'chat';
}
function App() {
  const [health,setHealth]=useState<Health|null>(null);
  const [settings,setSettings]=useState<Settings|null>(null);
  const [events,setEvents]=useState<Event[]>([]);
  const [jobs,setJobs]=useState<Job[]>([]);
  const [connectionError,setConnectionError]=useState<string|null>(null);
  const [actionError,setActionError]=useState<string|null>(null);
  const [busy,setBusy]=useState(false);
  const [view,setView]=useState<ViewName>(initialView);
  const [initialConversationId,setInitialConversationId]=useState<string|null>(null);
  const [projectReference,setProjectReference]=useState<{session_id?:string}|null>(null);
  const [waitingProposals,setWaitingProposals]=useState(0);
  const [pendingToolApprovals,setPendingToolApprovals]=useState(0);
  const [uncertainToolCalls,setUncertainToolCalls]=useState(0);
  const [reconcileFolders,setReconcileFolders]=useState(0);
  const [activeExternalGrants,setActiveExternalGrants]=useState(0);
  const [workerAttention,setWorkerAttention]=useState(0);
  const [agentBadge,setAgentBadge]=useState<string>('—');
  const [workerBadge,setWorkerBadge]=useState<string>('—');
  const [traceSession,setTraceSession]=useState<string|null>(null);
  const [sessions,setSessions]=useState<HistorySessionSummary[]>([]);
  useEffect(()=>{
    if(view!=='activity'||!native)return;
    let disposed=false;
    const load=()=>request<HistorySessionPage>('history_sessions').then(page=>{if(!disposed)setSessions(page.sessions);}).catch(()=>{});
    void load();const timer=setInterval(load,5000);
    return()=>{disposed=true;clearInterval(timer);};
  },[view]);
  const smoked=useRef(false);
  const autoOnboardChecked=useRef(false);
  useEffect(()=>{
    let disposed=false;
    let cursor: number|null=null;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const [state,page,work,cfg]=await Promise.all([
          request<Health>('health'),
          cursor===null
            ? request<EventPage & {cursor?: number}>('events_pending',{consumer:'desktop_ui'})
            : request<EventPage & {cursor?: number}>('events',{after:cursor}),
          request<JobPage>('jobs'),
          request<Settings>('settings'),
        ]);
        if(disposed)return;
        if(cursor===null)cursor=typeof page.cursor==='number' ? page.cursor : 0;
        setHealth(state);setJobs(work.jobs);setSettings(cfg);setConnectionError(null);
        if(page.events.length) {
          setEvents(previous=>Array.from(new Map([...previous,...page.events.filter(event=>eventLabels[event.kind])].map(event=>[event.event_id,event])).values()).slice(-40));
          const through=page.events.at(-1)!.seq;
          await request('ack_events',{through,consumer:'desktop_ui'});
          cursor=through;
        }
        const smokeFlag = (await request<{enabled:boolean}>('smoke_mode')).enabled;
        if(!smoked.current && smokeFlag) {
          smoked.current=true;
          void import('./smoke').then(module=>module.smoke(state));
        } else if(!autoOnboardChecked.current && !smokeFlag) {
          autoOnboardChecked.current=true;
          if(!cfg.onboarding_completed && !state.model_ready && !new URLSearchParams(window.location.search).get('view')) {
            setView('setup');
          }
        }
      } catch(failure) {if(!disposed){setConnectionError(String(failure));setHealth(null);}}
      if(!disposed)timer=setTimeout(poll,700);
    }
    if(native)void poll();
    return ()=>{disposed=true;clearTimeout(timer);};
  },[]);
  useEffect(()=>{
    // Waiting suggestions, pending approvals/reconciliations, external grants, persistent-agent counts, and remote workers are surfaced globally so background state is never silent.
    let disposed=false;let timer: ReturnType<typeof setTimeout>;
    async function poll(){
      try{
        const [page,ag,wk,tc,ws,eg]=await Promise.all([
          request<MemoryFactPage>('memory_facts',{status:'proposed',all_scopes:true}).catch(()=>null),
          request<ResponsibilitiesOverview>('agents').catch(()=>null),
          request<WorkersOverview>('workers').catch(()=>null),
          request<ToolCallPage>('tool_calls').catch(()=>null),
          request<WorkspacePage>('workspaces').catch(()=>null),
          request<ExternalGrantsOverview>('external_grants').catch(()=>null),
        ]);
        if(!disposed&&page)setWaitingProposals(page.proposals_waiting_total??page.facts.length);
        if(!disposed&&ag)setAgentBadge(formatAgentNavBadge(ag));
        if(!disposed&&wk){
          setWorkerBadge(formatWorkerNavBadge(wk));
          const wkImpostors=(wk.workers??[]).filter(w=>['impostor_detected','incompatible'].includes(w.status)).length;
          const wkUncertain=(wk.dispatches??[]).filter(d=>needsDispatchReconciliation(d)).length;
          const wkConflicts=(wk.changesets??[]).filter(c=>c.conflict_status==='conflict_local_modified'&&c.resolution_state==='pending_review').length;
          setWorkerAttention(wkImpostors+wkUncertain+wkConflicts);
        }
        if(!disposed&&tc){
          setPendingToolApprovals(tc.calls.filter(c=>c.status==='needs_approval').length);
          setUncertainToolCalls(tc.calls.filter(c=>c.status==='uncertain'&&!c.reconciled_at).length);
        }
        if(!disposed&&ws)setReconcileFolders(ws.workspaces.reduce((acc,w)=>acc+(w.reconcile_needed_count??0),0));
        if(!disposed&&eg)setActiveExternalGrants(eg.grants.filter(g=>g.status==='active').length);
      }catch{/* shown by the main status */}
      if(!disposed)timer=setTimeout(poll,5000);
    }
    if(native)void poll();
    return ()=>{disposed=true;clearTimeout(timer);};
  },[]);
  function openSession(sessionId:string){setProjectReference({session_id:'session_'+sessionId});setView('projects');}
  function openConversation(conversationId:string){setInitialConversationId(conversationId);setView('chat');}
  function openTrace(sessionId:string){setTraceSession(sessionId);setView('activity');}
  async function act(operation:string,payload?:Record<string,unknown>) {
    setBusy(true);setActionError(null);
    try {
      await request(operation,payload);
      const work=await request<JobPage>('jobs');setJobs(work.jobs);
    } catch(failure) {setActionError(String(failure));}
    finally {setBusy(false);}
  }
  const activeCount=jobs.filter(job=>!terminal.has(job.status)).length;
  const assistantTitle = settings?.assistant_name?.trim() || 'Personal assistant';
  const monogram = (settings?.assistant_name?.trim()?.[0] || 'p').toLowerCase();
  const statusSummary = buildGlobalStatusSummary({
    sourceAccess: settings?.source_access,
    modelReady: !!health?.model_ready,
    serviceConnected: !native || !!health,
    backgroundService: settings?.background_service,
    waitingProposals,
    pendingToolApprovals,
    uncertainToolCalls,
    reconcileFolders,
    activeExternalGrants,
    workerAttention,
  });
  return <div className="app">
    <a className="skip-link" href="#main">Skip to main content</a>
    <aside className="sidebar"><a className="wordmark" href="#main"><span className="mark" aria-hidden="true">{monogram}</span> {assistantTitle}</a>
      <p className="section-label">WORKSPACE</p><nav aria-label="Workspace">
      <button className={view==='chat'?'selected':''} aria-current={view==='chat'?'page':undefined} onClick={()=>setView('chat')}>Chat <span>{health?.model_ready?'':'…'}</span></button>
      <button className={view==='activity'?'selected':''} aria-current={view==='activity'?'page':undefined} onClick={()=>setView('activity')}>Activity <span>{activeCount?String(activeCount).padStart(2,'0'):'—'}</span></button>
      <button className={view==='engine'?'selected':''} aria-current={view==='engine'?'page':undefined} onClick={()=>setView('engine')}>Models <span>{health?.model_ready?'ready':'—'}</span></button>
      <button className={view==='setup'?'selected':''} aria-current={view==='setup'?'page':undefined} onClick={()=>setView('setup')}>Guided setup <span>{settings?.onboarding_completed || health?.model_ready?'done':'new'}</span></button>
      <button className={view==='memory'?'selected':''} aria-current={view==='memory'?'page':undefined} onClick={()=>setView('memory')}
        aria-label={waitingProposals?`Memory, ${waitingProposals} waiting for approval`:'Memory'}>Memory <span>{waitingProposals?String(waitingProposals).padStart(2,'0')+' new':'—'}</span></button>
      <button className={view==='projects'?'selected':''} aria-current={view==='projects'?'page':undefined} onClick={()=>{setProjectReference(null);setView('projects');}}>Projects <span>—</span></button>
      <button className={view==='tools'?'selected':''} aria-current={view==='tools'?'page':undefined} onClick={()=>setView('tools')}>Tools <span>{settings?.assistant_tools==='read_only'?'on':'—'}</span></button>
      <button className={view==='data'?'selected':''} aria-current={view==='data'?'page':undefined} onClick={()=>setView('data')}>Your data <span>—</span></button>
      <button className={view==='responsibilities'?'selected':''} aria-current={view==='responsibilities'?'page':undefined} data-nav-responsibilities onClick={()=>setView('responsibilities')}>Responsibilities <span>{agentBadge}</span></button>
      <button className={view==='workers'?'selected':''} aria-current={view==='workers'?'page':undefined} data-nav-workers onClick={()=>setView('workers')}>Workers <span>{workerBadge}</span></button>
      <button className={view==='help'?'selected':''} aria-current={view==='help'?'page':undefined} data-nav-troubleshooting onClick={()=>setView('help')}>Troubleshooting <span>help</span></button></nav>
      <div className="sidebar-foot"><span className={'status-dot '+(health?'ready':'')}/>{health?'Local service ready':'Local service disconnected'}<p>{settings?.background_service==='enabled'?'Background service enabled':'Local-first desktop'}</p></div>
    </aside>
    <main id="main" tabIndex={-1}><header>
        <span className="workspace-label">{TITLES[view]}</span>
        <div className="global-status-strip" data-global-status-strip role="region" aria-label="System status">
          <span className={'status-chip '+(statusSummary.strictLocal?'chip-strict':'')} data-status-privacy>{statusSummary.privacyLabel}</span>
          <button type="button" className={'status-chip '+(statusSummary.engineReady?'chip-ok':'chip-muted')} data-status-engine onClick={()=>setView('engine')}>{statusSummary.engineLabel}</button>
          {statusSummary.backgroundService?<span className="status-chip" data-status-background>Background service</span>:null}
          {statusSummary.attentionItems.map(item=><button key={item.key} type="button" className="status-chip chip-attention" data-status-attention={item.key} onClick={()=>setView(item.targetView)}>{item.label}</button>)}
          <button type="button" className="status-chip" data-open-troubleshooting onClick={()=>setView('help')}>Help</button>
        </div>
      </header>
      {view==='setup'?<Onboarding settings={settings} onSettingsChange={setSettings} onHealthChange={setHealth} onFinishToChat={cid=>{if(cid)setInitialConversationId(cid);setView('chat');}} onOpenEngine={()=>setView('engine')} onOpenMemory={()=>setView('memory')}/>
      :view==='chat'?<Chat modelReady={!!health?.model_ready} assistantName={settings?.assistant_name} initialConversationId={initialConversationId} onOpenEngine={()=>setView('engine')} onOpenSetup={()=>setView('setup')} onOpenTools={()=>setView('tools')}/>
      :view==='engine'?<Engine/>
      :view==='memory'?<Memory onOpenSession={openSession} onPendingChange={setWaitingProposals}/>
      :view==='projects'?<Projects initialReference={projectReference} onOpenConversation={openConversation} onOpenTrace={openTrace}/>
      :view==='data'?<Data onOpenProjects={()=>{setProjectReference(null);setView('projects');}}/>
      :view==='tools'?<Tools/>
      :view==='responsibilities'?<Responsibilities onOpenTrace={openTrace}/>
      :view==='workers'?<Workers onOpenTrace={openTrace}/>
      :view==='help'?<Troubleshooting onNavigate={next=>setView(next)}/>:<>
      <section className="intro"><h1>A clear view of what’s happening.</h1><p>Follow local work, see its progress, and stop it whenever you need to.</p></section>
      {!native?<div className="notice" role="status">This browser preview shows the interface. Open the desktop app to connect to your private service.</div>:null}
      {connectionError||actionError?<div className="error" role="alert">{actionError||connectionError}</div>:null}
      <section className="work-area" aria-labelledby="activity-heading"><div className="section-head"><h2 id="activity-heading">Local activity</h2><button className="secondary" onClick={()=>void act('restart')} disabled={!native||busy}>{busy?'Working…':'Restart service'}</button></div>
        <div className="check-intro"><div><h3>Try a local check</h3><p>A short test of progress, recovery, and cancellation. Runs entirely on this device; no model needed.</p></div><button className="primary" disabled={!health||busy||activeCount>=10} onClick={()=>void act('start_check',{idempotency_key:crypto.randomUUID(),steps:40,delay_ms:150})}>Run local check</button></div>
        {jobs.length?<ol className="jobs" aria-label="Recent checks">{jobs.map(job=><li key={job.job_id} className="job"><div className="job-top"><div><h3>Local check <span className="job-id">{job.job_id.slice(0,8)}</span></h3><p className="job-status" role="status">{job.status.replaceAll('_',' ')} · {job.progress} of {job.steps} steps</p></div>{!terminal.has(job.status)?<div className="job-actions"><button className="secondary" disabled={busy||!health||job.status==='cancel_requested'} onClick={()=>void act('cancel',{job_id:job.job_id})}>Cancel</button><button className="text-button" disabled={busy||!health} onClick={()=>void act('revoke',{job_id:job.job_id})}>Revoke permission</button></div>:null}</div><progress value={job.progress} max={job.steps} aria-label={`Local check ${job.job_id.slice(0,8)} progress`}/>{job.error?<p className="job-error">{job.error}</p>:null}</li>)}</ol>:<div className="empty"><h3>Ready for the first check.</h3><p>Start a check to see work move from queued to complete. Its saved progress survives a service restart.</p></div>}
      </section>
      <section className="work-area" aria-labelledby="sessions-heading"><div className="section-head"><h2 id="sessions-heading">Sessions and traces</h2></div>
        <p className="muted">Every conversation, tool use and check, with the permission, context and configuration version behind each result.</p>
        <div className="trace-layout"><ul className="session-list" aria-label="Recent sessions">{sessions.slice(0,40).map(s=><li key={s.session_id}>
          <button className={'session-link'+(traceSession===s.session_id?' selected':'')} data-session={s.session_id} onClick={()=>setTraceSession(s.session_id)}>{s.title||'Session'} <small>{outcomeLabel(s.outcome)} · {shortDate(s.updated_at)}</small></button></li>)}</ul>
          {traceSession?<SessionTraceView sessionId={traceSession} onOpenConversation={openConversation}/>:<p className="muted">Choose a session to see its trace.</p>}</div>
      </section>
      {events.length?<section className="milestones" aria-labelledby="milestones-heading"><h2 id="milestones-heading">Recent milestones</h2><ol className="events">{events.slice(-8).reverse().map(event=><li key={event.event_id}><span className="event-kind">{eventLabels[event.kind]}</span><time dateTime={event.created_at}>{new Date(event.created_at).toLocaleTimeString()}</time></li>)}</ol></section>:null}
      <footer>Activity and conversations stay on this device.</footer></>}
    </main>
  </div>;
}
createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>);

