import {request, finishSmoke} from './bridge';
import type {Health, Job, JobPage, EventPage, RuntimeOverview, SendResult, ConversationDetail, ConversationPage, Message, Settings, HistoryDetail, HistorySessionSummary, SessionActionResult, WorkspaceCoverage, WorkspaceProjectionView, MemoryQueryResult, ContextManifest, MemoryFactRecord, MemoryFactPage, MemoryExtractionPage, DataOverview, ToolCatalog, ToolCallPage, ToolCallRecord, SessionTrace, MessageTrace, ConnectorSites, BrowserStatus, CustomizationState, HarnessRun, HarnessRunPage, HarnessTrace, RoutingOverview, ProvidersOverview, ExternalGrantsOverview, ResponsibilitiesOverview, ResponsibilityRecord, ResponsibilityDetail, WorkersOverview} from './generated/contracts';

async function until(jobId: string, test: (job: Job)=>boolean): Promise<Job> {
  const deadline = Date.now()+20000;
  while (Date.now()<deadline) {
    const job=(await request<JobPage>('jobs')).jobs.find(job=>job.job_id===jobId);
    if (job && test(job)) return job;
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  throw new Error('Desktop job verification timed out');
}

// Ordinary-control helpers: the smoke drives the rendered screens the way a
// person does (click, type), then checks the canonical result over the bridge.
const pause=(ms:number)=>new Promise(resolve=>setTimeout(resolve,ms));
let stage='start';  // Named in the report when a step fails.
async function waitFor<T>(find:()=>T|null|undefined|false,ms=20000):Promise<T>{
  const end=Date.now()+ms;
  while(Date.now()<end){const found=find();if(found)return found as T;await pause(100);}
  throw new Error('UI element did not appear in time ('+stage+')');
}
function button(text:string,scope:ParentNode=document):HTMLButtonElement|undefined{
  return [...scope.querySelectorAll('button')].find(b=>b.textContent?.trim()===text&&!b.disabled) as HTMLButtonElement|undefined;
}
async function nav(name:string){(await waitFor(()=>[...document.querySelectorAll('nav button')].find(b=>b.textContent?.trim().startsWith(name)) as HTMLButtonElement|undefined)).click();}
function fill(element:HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement,value:string){
  const proto=element instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:element instanceof HTMLSelectElement?HTMLSelectElement.prototype:HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto,'value')!.set!.call(element,value);
  element.dispatchEvent(new Event(element instanceof HTMLSelectElement?'change':'input',{bubbles:true}));
}
async function factCard(text:string){return waitFor(()=>[...document.querySelectorAll('li.fact')].find(li=>li.querySelector('.fact-text')?.textContent===text) as HTMLElement|undefined);}

export async function smoke(initial: Health) {
  try {
    const savedSettings = await request<Settings>('settings_set', {assistant_name: 'Aria', onboarding_completed: true,personal_fact_extraction:'off'});
    const onboardingSettingsPersisted = savedSettings.assistant_name === 'Aria' && savedSettings.onboarding_completed === true;
    // Synthetic owner reports exercise durable history through the packaged
    // bridge; these are labelled reports and never represented as tool runs.
    const historyProject=await request<{project_id:string}>('history_project',{name:'Desktop history smoke'});
    const historyFolders=await Promise.all(['src/one','src/two'].map(relative_path=>request<{folder_id:string}>('history_folder',{project_id:historyProject.project_id,relative_path})));
    const historySession=await request<HistorySessionSummary>('history_create',{title:'Cross-folder history fixture',project_id:historyProject.project_id,folder_ids:historyFolders.map(f=>f.folder_id)});
    await request('history_record',{session_id:historySession.session_id,idempotency_key:'history_'+crypto.randomUUID(),tool_identity:'fixture.report',status:'failed',target_paths:['src/one'],result_summary:'Synthetic failed-attempt fixture'});
    const action=await request<SessionActionResult>('history_record',{session_id:historySession.session_id,idempotency_key:'history_'+crypto.randomUUID(),tool_identity:'fixture.report',status:'succeeded',operation_kind:'modify',target_paths:['src/one','src/two'],result_summary:'Synthetic success fixture',artifact_name:'proof.txt',artifact_content:'desktopHistoryMarker742'});
    await request('history_finish',{session_id:historySession.session_id,outcome:'mixed',summary:'Synthetic failed and successful reports retained'});
    const workspaceFixture=await request<{root_path:string}>('smoke_workspace_fixture');
    const workspace=await request<WorkspaceCoverage>('workspace_register',{name:'Workspace smoke',root_path:workspaceFixture.root_path});
    const waitCoverage=async()=>{const end=Date.now()+20000;let value=await request<WorkspaceCoverage>('workspace_coverage',{project_id:workspace.project_id});
      while((value.registration_state==='scanning'||value.pending_count>0)&&Date.now()<end){await new Promise(r=>setTimeout(r,100));value=await request<WorkspaceCoverage>('workspace_coverage',{project_id:workspace.project_id});} return value;};
    const coverage=await waitCoverage();
    const workspaceCoverage=coverage.projected_current_count===4&&coverage.excluded_count===1&&coverage.conflict_or_foreign_count===1;
    const oneFolder=(coverage.folders??[]).find(folder=>folder.relative_path==='one')!;
    const workspaceSession=await request<HistorySessionSummary>('history_create',{title:'Workspace projection fixture',project_id:workspace.project_id,folder_ids:[oneFolder.folder_id]});
    await request('history_record',{session_id:workspaceSession.session_id,idempotency_key:'workspace_'+crypto.randomUUID(),tool_identity:'fixture.report',status:'failed',target_paths:['one'],result_summary:'Synthetic projection history fixture',open_item:'Synthetic unresolved item'});
    const projectionEnd=Date.now()+10000;
    while(Date.now()<projectionEnd){const view=await request<WorkspaceProjectionView>('workspace_projection',{folder_id:oneFolder.folder_id});
      if(view.projection_status==='current'&&view.projection.recent_sessions.length>0)break;await new Promise(r=>setTimeout(r,100));}
    const factBody={idempotency_key:'memory_'+crypto.randomUUID(),text:'My favMemMarker82 color is teal.',fact_key:'desktopColor82'};
    const firstFact=await request<MemoryFactRecord>('memory_create',factBody);
    const corrected=await request<MemoryFactRecord>('memory_correct',{fact_id:firstFact.fact_id,idempotency_key:'memory_'+crypto.randomUUID(),expected_revision:firstFact.revision,text:'My favMemMarker82 color is amber.'});
    const job=await request<Job>('start_check',{idempotency_key:crypto.randomUUID(),steps:40,delay_ms:100});
    await until(job.job_id,job=>job.progress>=2);
    const restarted=await request<{credential_rotated:boolean}>('restart');
    const recovered=await request<Health>('health');
    const restoredCoverage=await waitCoverage();
    const disk=await request<{projection_on_disk:boolean;untouched_empty:boolean;foreign_preserved:boolean;excluded_unwritten:boolean}>('smoke_workspace_verify',{session_id:workspaceSession.session_id});
    const workspaceProjectionPersisted=restoredCoverage.project_id===workspace.project_id&&disk.projection_on_disk&&disk.untouched_empty;
    const workspaceForeignPreserved=disk.foreign_preserved&&disk.excluded_unwritten;
    // B305 + B902: global status strip, guided setup learning disclosure, and ordinary desktop controls for memory, reconciliation and tracing.
    let uiGlobalStatusStrip=false,uiOnboardingDisclosure=false,uiMemoryControls=false,uiReconcile=false,uiSessionTrace=false;
    {
      stage='b902: status & onboarding';
      uiGlobalStatusStrip=!!await waitFor(()=>document.querySelector('[data-global-status-strip] [data-status-privacy]')&&document.querySelector('[data-global-status-strip] [data-status-engine]')&&document.querySelector('[data-global-status-strip] [data-open-troubleshooting]'),10000);
      await nav('Guided setup');
      const learnDisc=await waitFor(()=>document.querySelector('[data-onboarding-learning-disclosure]') as HTMLElement|null,10000);
      const learnToggle=await waitFor(()=>learnDisc.querySelector('input[data-onboarding-learning-toggle]:not(:disabled)') as HTMLInputElement|null,10000);
      const obBefore=(await request<Settings>('settings')).personal_fact_extraction;
      learnToggle.click();
      const obEnd1=Date.now()+10000;let obMid=(await request<Settings>('settings')).personal_fact_extraction;
      while(obMid===obBefore&&Date.now()<obEnd1){await pause(150);obMid=(await request<Settings>('settings')).personal_fact_extraction;}
      (await waitFor(()=>learnDisc.querySelector('input[data-onboarding-learning-toggle]:not(:disabled)') as HTMLInputElement|null,10000)).click();
      const obEnd2=Date.now()+10000;let obAfter=(await request<Settings>('settings')).personal_fact_extraction;
      while(obAfter!==obBefore&&Date.now()<obEnd2){await pause(150);obAfter=(await request<Settings>('settings')).personal_fact_extraction;}
      uiOnboardingDisclosure=obMid!==obBefore&&obAfter===obBefore&&/waiting in Memory/i.test(learnDisc.textContent??'');

      stage='b305: memory';
      await nav('Memory');
      await waitFor(()=>document.getElementById('learning-heading'));
      await waitFor(()=>(document.getElementById('memory-scope') as HTMLSelectElement|null)?.querySelector('option[value="all"]'));
      fill(document.getElementById('memory-scope') as HTMLSelectElement,'user');
      const approveText='uiApproveMarker305 I prefer large fonts.',rejectText='uiRejectMarker305 I like jazz.';
      for(const text of [approveText,rejectText])await request<MemoryFactRecord>('memory_create',{idempotency_key:'ui_'+crypto.randomUUID(),text,confirm_immediately:false});
      const toApprove=await factCard(approveText);const approveId=toApprove.dataset.factId!;
      (await waitFor(()=>button('Approve',toApprove))).click();
      const approvedEnd=Date.now()+15000;let approved=await request<MemoryFactRecord>('memory_fact',{fact_id:approveId});
      while(approved.status!=='active'&&Date.now()<approvedEnd){await pause(150);approved=await request<MemoryFactRecord>('memory_fact',{fact_id:approveId});}
      const toReject=await factCard(rejectText);const rejectId=toReject.dataset.factId!;
      (await waitFor(()=>button('Reject',toReject))).click();
      const rejectEnd=Date.now()+15000;let rejected=await request<MemoryFactRecord>('memory_fact',{fact_id:rejectId});
      while(rejected.status!=='deleted'&&Date.now()<rejectEnd){await pause(150);rejected=await request<MemoryFactRecord>('memory_fact',{fact_id:rejectId});}
      const learningBox=await waitFor(()=>document.querySelector('.memory-settings input[type=checkbox]') as HTMLInputElement|null);
      const before=(await request<Settings>('settings')).personal_fact_extraction;
      learningBox.click();
      const toggleEnd=Date.now()+10000;let toggled=(await request<Settings>('settings')).personal_fact_extraction;
      while(toggled===before&&Date.now()<toggleEnd){await pause(150);toggled=(await request<Settings>('settings')).personal_fact_extraction;}
      (await waitFor(()=>document.querySelector('.memory-settings input[type=checkbox]:not(:disabled)') as HTMLInputElement|null)).click();
      const restoreEnd=Date.now()+10000;let restored=(await request<Settings>('settings')).personal_fact_extraction;
      while(restored!==before&&Date.now()<restoreEnd){await pause(150);restored=(await request<Settings>('settings')).personal_fact_extraction;}
      const remembered=await factCard(approveText);
      (await waitFor(()=>button('Forget…',remembered))).click();
      (await waitFor(()=>button('Forget',document.querySelector(`li.fact[data-fact-id="${approveId}"] .confirm-box`)??document.createElement('div')))).click();
      const forgetEnd=Date.now()+15000;let forgotten=await request<MemoryFactRecord>('memory_fact',{fact_id:approveId});
      while(forgotten.status!=='deleted'&&Date.now()<forgetEnd){await pause(150);forgotten=await request<MemoryFactRecord>('memory_fact',{fact_id:approveId});}
      const boundaryShown=!!document.getElementById('boundary-heading')&&/aren’t deleted/.test(document.querySelector('.boundary')?.textContent??'');
      uiMemoryControls=approved.status==='active'&&approved.trust_state==='user_confirmed'&&rejected.status==='deleted'&&rejected.text===''
        &&toggled!==before&&restored===before&&forgotten.status==='deleted'&&forgotten.text===''&&boundaryShown;

      // Rename one folder and copy another on disk, then resolve both in the Projects screen.
      const twoId=(restoredCoverage.folders??[]).find(f=>f.relative_path==='two')?.folder_id;
      const changed=await request<{one_session_path:string}>('smoke_workspace_mutate');
      await nav('Projects');
      (await waitFor(()=>[...document.querySelectorAll('.project-list button')].find(b=>b.textContent?.includes('Workspace smoke')) as HTMLButtonElement|undefined)).click();
      (await waitFor(()=>button('Check for changes'))).click();
      const renamedCard=await waitFor(()=>document.querySelector('li.decision[data-folder-path="renamed-two"]') as HTMLElement|null,30000);
      const copyCard=await waitFor(()=>document.querySelector('li.decision[data-folder-path="one-copy"]') as HTMLElement|null,30000);
      (await waitFor(()=>renamedCard.querySelector('button.primary[data-action="confirm_rename"]:not(:disabled)') as HTMLButtonElement|null)).click();
      await waitFor(()=>!document.querySelector('li.decision[data-folder-path="renamed-two"]'),20000);
      (await waitFor(()=>document.querySelector('li.decision[data-folder-path="one-copy"] button.primary[data-action="assign_new_identity"]:not(:disabled)') as HTMLButtonElement|null)).click();
      void copyCard;
      const settleEnd=Date.now()+30000;let reconciled=await waitCoverage();
      while((reconciled.reconcile_needed_count>0||reconciled.pending_count>0||!(reconciled.folders??[]).some(f=>f.relative_path==='one-copy'&&f.projection_status==='current'))&&Date.now()<settleEnd){await pause(200);reconciled=await waitCoverage();}
      const onDisk=await request<{renamed_folder_id:string|null;copy_folder_id:string|null;one_folder_id:string|null}>('smoke_workspace_read');
      const renamedRow=(reconciled.folders??[]).find(f=>f.relative_path==='renamed-two');
      const copyRow=(reconciled.folders??[]).find(f=>f.relative_path==='one-copy');
      uiReconcile=!!twoId&&renamedRow?.folder_id===twoId&&onDisk.renamed_folder_id==='folder_'+twoId&&!!copyRow&&copyRow.folder_id!==oneFolder.folder_id
        &&onDisk.copy_folder_id==='folder_'+copyRow.folder_id&&onDisk.one_folder_id==='folder_'+oneFolder.folder_id&&reconciled.reconcile_needed_count===0
        &&!(reconciled.folders??[]).some(f=>f.relative_path==='two');

      // Trace a folder's .session summary to its exact session after the restart above.
      fill(await waitFor(()=>document.getElementById('lookup-input') as HTMLInputElement|null),changed.one_session_path);
      (await waitFor(()=>button('Open'))).click();
      const sessionLink=await waitFor(()=>[...document.querySelectorAll('.resolved .session-link')].find(b=>b.textContent?.includes('Workspace projection fixture')) as HTMLButtonElement|undefined);
      const folderView=document.querySelector('.resolved')?.textContent??'';
      sessionLink.click();
      const sessionView=await waitFor(()=>{const text=document.querySelector('.resolved')?.textContent??'';return text.includes('session_'+workspaceSession.session_id)&&text.includes('Synthetic unresolved item')?text:null;});
      uiSessionTrace=folderView.includes('one')&&sessionView.includes('Reported actions')&&sessionView.includes('did not run or verify');
      await nav('Activity');
    }
      stage='b306';
    // B306: delete a history session in Projects (its folder .session is
    // rewritten without it), then export, review/import, retention and the
    // deletion log through the Your data screen.
    let uiHistoryDelete=false,projectionScrubbed=false,uiDataExport=false,uiDataImport=false,uiEncryptedExport=false,uiRetention=false,uiDeletionLog=false,exportPath='';
    {
      const marked=await request<HistorySessionSummary>('history_create',{title:'Delete me 306',project_id:workspace.project_id,folder_ids:[oneFolder.folder_id]});
      await request('history_record',{session_id:marked.session_id,idempotency_key:'delete_'+crypto.randomUUID(),tool_identity:'fixture.report',status:'succeeded',operation_kind:'modify',target_paths:['one'],result_summary:'smokeDeleteMarker306 report'});
      const mentionEnd=Date.now()+20000;let mentioned=false;
      while(Date.now()<mentionEnd){mentioned=(await request<{one_mentions_marker:boolean}>('smoke_workspace_read')).one_mentions_marker;if(mentioned)break;await pause(150);}
      await nav('Projects');
      fill(await waitFor(()=>document.getElementById('lookup-input') as HTMLInputElement|null),'session_'+marked.session_id);
      (await waitFor(()=>button('Open'))).click();
      await waitFor(()=>document.querySelector('.resolved')?.textContent?.includes('Delete me 306'));
      (await waitFor(()=>button('Delete this session…'))).click();
      (await waitFor(()=>button('Delete session'))).click();
      await waitFor(()=>[...document.querySelectorAll('.notice')].some(n=>n.textContent?.includes('history session was deleted')));
      let gone=false;try{await request('history_detail',{session_id:marked.session_id});}catch{gone=true;}
      const scrubEnd=Date.now()+20000;let still=true;
      while(Date.now()<scrubEnd){still=(await request<{one_mentions_marker:boolean}>('smoke_workspace_read')).one_mentions_marker;if(!still)break;await pause(150);}
      uiHistoryDelete=mentioned&&gone;projectionScrubbed=mentioned&&!still;
      await nav('Your data');
      const hasPrivacyDisclosure=!!await waitFor(()=>document.querySelector('[data-export-privacy-disclosure]'),10000);
      const directory=(await request<{directory:string}>('smoke_data_dir')).directory;
      fill(await waitFor(()=>document.getElementById('export-directory') as HTMLInputElement|null),directory);
      (await waitFor(()=>button('Export'))).click();
      exportPath=await waitFor(()=>(document.querySelector('.data-result[data-export-path]') as HTMLElement|null)?.dataset.exportPath,60000);
      uiDataExport=exportPath.startsWith(directory+'/');
      fill(await waitFor(()=>document.getElementById('import-path') as HTMLInputElement|null),exportPath);
      (await waitFor(()=>button('Review file'))).click();
      const review=await waitFor(()=>document.querySelector('.import-review') as HTMLElement|null,60000);
      const merge=review.textContent?.includes('Add to what’s already here')??false;
      (await waitFor(()=>button('Import',review))).click();
      const importId=await waitFor(()=>(document.querySelector('.data-result[data-import-id]') as HTMLElement|null)?.dataset.importId,60000);
      const record=(await request<DataOverview>('data_overview')).imports?.find(item=>item.import_id===importId);
      uiDataImport=merge&&!!record&&record.mode==='merge'&&(record.counts?.sessions??-1)===0&&(record.counts?.skipped_existing??0)>0;
      stage='b902: encrypted export';
      const encToggle=await waitFor(()=>document.querySelector('input[data-export-encrypt-toggle]') as HTMLInputElement|null,10000);
      if(!encToggle.checked)encToggle.click();
      fill(await waitFor(()=>document.getElementById('export-passphrase') as HTMLInputElement|null,10000),'SmokePassphraseB902!');
      fill(await waitFor(()=>document.getElementById('export-passphrase-confirm') as HTMLInputElement|null,10000),'SmokePassphraseB902!');
      (await waitFor(()=>button('Export'))).click();
      const encExportPath=await waitFor(()=>(document.querySelector('.data-result[data-export-encrypted="true"]') as HTMLElement|null)?.dataset.exportPath,60000);
      fill(await waitFor(()=>document.getElementById('import-path') as HTMLInputElement|null),encExportPath);
      fill(await waitFor(()=>document.getElementById('import-passphrase') as HTMLInputElement|null),'');
      (await waitFor(()=>button('Review file'))).click();
      const missingPassError=await waitFor(()=>{const t=document.querySelector('.error[role="alert"]')?.textContent??'';return /passphrase/i.test(t)?t:null;},15000);
      fill(await waitFor(()=>document.getElementById('import-passphrase') as HTMLInputElement|null),'SmokePassphraseB902!');
      (await waitFor(()=>button('Review file'))).click();
      const encReview=await waitFor(()=>document.querySelector('.import-review[data-import-encrypted="true"]') as HTMLElement|null,30000);
      const unlockedEncrypted=encReview.textContent?.includes('Encrypted archive unlocked')??false;
      (await waitFor(()=>button('Cancel',encReview))).click();
      fill(await waitFor(()=>document.getElementById('import-passphrase') as HTMLInputElement|null),'');
      uiEncryptedExport=hasPrivacyDisclosure&&encExportPath.endsWith('.enc.json')&&!!missingPassError&&unlockedEncrypted;
      uiDeletionLog=!!await waitFor(()=>document.querySelector(`.deletions li[data-deletion="${marked.session_id}"]`),15000);
      const retention=await waitFor(()=>document.querySelector('#retention-messages:not(:disabled)') as HTMLSelectElement|null);
      fill(retention,'365');
      const setEnd=Date.now()+10000;let saved=(await request<Settings>('settings')).retention_days_messages;
      while(saved!==365&&Date.now()<setEnd){await pause(150);saved=(await request<Settings>('settings')).retention_days_messages;}
      fill(await waitFor(()=>document.querySelector('#retention-messages:not(:disabled)') as HTMLSelectElement|null),'0');
      const resetEnd=Date.now()+10000;let reset=(await request<Settings>('settings')).retention_days_messages;
      while(reset!==0&&Date.now()<resetEnd){await pause(150);reset=(await request<Settings>('settings')).retention_days_messages;}
      uiRetention=saved===365&&reset===0;
      await nav('Activity');
    }
    // B401: run tools through the Tools screen (success, time limit, stop),
    // refuse invalid arguments at the gateway, and switch assistant tool use.
    let webSites=false,webOffline=false,webDetail:Record<string,unknown>|null=null;
    let uiBrowser=false,browserOffline=false,browserDetail:Record<string,unknown>|null=null;
    let uiActivityTrace=false,uiReplyTrace=false,replyTraceDetail:Record<string,unknown>|null=null;
    let uiFileWrite=false,uiFileUndo=false,confinedCommand=false,uiCommandStop=false,fileDetail:Record<string,unknown>|null=null;
    let uiToolRun=false,uiToolTimeout=false,uiToolCancel=false,toolInvalidRefused=false,uiToolToggle=false,toolEventsContentFree=false;
    let uiCustomizations=false,harnessConfined=false,routingVerified=false;
    let uiExternalProviders=false,externalOfflineRefused=false,uiExternalPreview=false,uiAnthropicProvider=false;
    let uiResponsibilities=false;
    let uiWorkers=false,workerStrictLocalRefused=false,uiWorkerDiagnostics=false;
    let uiTroubleshooting=false;
    {
      stage='tools: open';
      await nav('Tools');
      const callFor=async(tool:string,since:Set<string>,test:(c:ToolCallRecord)=>boolean,ms=20000)=>{const end=Date.now()+ms;
        while(Date.now()<end){const found=(await request<ToolCallPage>('tool_calls')).calls.find(c=>c.tool===tool&&!since.has(c.call_id));if(found&&test(found))return found;await pause(150);}
        return null;};
      const tryTool=async(name:string,value?:string)=>{const card=await waitFor(()=>document.querySelector(`li[data-tool="${name}"]`) as HTMLElement|null);
        if(!card.querySelector('form.tool-try'))(await waitFor(()=>button('Try it',card))).click();
        if(value!==undefined)fill(await waitFor(()=>card.querySelector('input[name="milliseconds"]') as HTMLInputElement|null),value);
        (await waitFor(()=>button('Run',card))).click();};
      const seen=new Set((await request<ToolCallPage>('tool_calls')).calls.map(c=>c.call_id));
      stage='tools: time.now';
      await tryTool('time.now');
      const ran=await callFor('time.now',seen,c=>c.status==='succeeded');
      uiToolRun=!!ran&&ran.source==='direct_ui'&&ran.policy.allowed&&typeof (ran.result as {weekday?:string})?.weekday==='string'
        &&!!await waitFor(()=>document.querySelector(`li[data-call="${ran.call_id}"][data-status="succeeded"]`),10000);
      stage='tools: timeout';
      await tryTool('diagnostics.wait','12000');
      const timed=await callFor('diagnostics.wait',seen,c=>!['running','cancel_requested'].includes(c.status),20000);
      uiToolTimeout=timed?.status==='timed_out'&&timed.error_kind==='timeout'&&timed.side_effect_status==='none';
      if(timed)seen.add(timed.call_id);
      stage='tools: stop';
      await tryTool('diagnostics.wait','9000');
      const running=await callFor('diagnostics.wait',seen,c=>c.status==='running',5000);
      if(running){(await waitFor(()=>{const el=document.querySelector(`li[data-call="${running.call_id}"]`);return el?button('Stop',el):undefined;},10000)).click();}
      const stopped=running?await callFor('diagnostics.wait',seen,c=>c.call_id===running.call_id&&!['running','cancel_requested'].includes(c.status),10000):null;
      uiToolCancel=stopped?.status==='cancelled';
      const invalid=await request<ToolCallRecord>('tool_call',{idempotency_key:'tool_'+crypto.randomUUID().replaceAll('-',''),tool:'memory.search',arguments:{query:'x',path:'/etc/passwd'}});
      toolInvalidRefused=invalid.status==='invalid'&&invalid.error_kind==='invalid_arguments'&&invalid.started_at===null;
      const toolEvents=(await request<EventPage>('events',{after:0})).events.filter(e=>e.kind.startsWith('tool.'));
      toolEventsContentFree=toolEvents.length>0&&toolEvents.every(e=>!('arguments' in e.data)&&!('result' in e.data));
      stage='tools: toggle';
      const select=await waitFor(()=>document.querySelector('#assistant-tools:not(:disabled)') as HTMLSelectElement|null);
      fill(select,'read_only');
      const onEnd=Date.now()+10000;let on=(await request<Settings>('settings')).assistant_tools;
      while(on!=='read_only'&&Date.now()<onEnd){await pause(150);on=(await request<Settings>('settings')).assistant_tools;}
      const catalog=await request<ToolCatalog>('tools');
      fill(await waitFor(()=>document.querySelector('#assistant-tools:not(:disabled)') as HTMLSelectElement|null),'off');
      const offEnd=Date.now()+10000;let off=(await request<Settings>('settings')).assistant_tools;
      while(off!=='off'&&Date.now()<offEnd){await pause(150);off=(await request<Settings>('settings')).assistant_tools;}
      uiToolToggle=on==='read_only'&&catalog.assistant_tools==='read_only'&&off==='off'&&catalog.tools.every(t=>(t.filesystem==='none')===(t.scope==='none')&&(t.network.length===0||(t.filesystem==='none'&&t.network.join()==='owner_allowed_sites')));
      // B402: write a file in a registered folder, see its diff, undo it; run
      // a confined read-only command; stop a changing command and settle it.
      stage='files: write';
      const folderCard=async(name:string)=>{const card=await waitFor(()=>document.querySelector(`li[data-tool="${name}"]`) as HTMLElement|null);
        const unavailable=card.querySelector('.job-error')?.textContent;if(unavailable)stage+=' (unavailable: '+unavailable+')';
        if(!card.querySelector('form.tool-try'))(await waitFor(()=>button('Try it',card))).click();
        const select=await waitFor(()=>card.querySelector('select[name="folder"]') as HTMLSelectElement|null);
        const option=await waitFor(()=>[...select.options].find(o=>o.textContent==='Workspace smoke/one'));
        fill(select,option.value);return card;};
      const toolNow=async(tool:string,args:Record<string,unknown>)=>{let c=await request<ToolCallRecord>('tool_call',{idempotency_key:'tool_'+crypto.randomUUID().replaceAll('-',''),tool,folder_id:oneFolder.folder_id,arguments:args});
        const end=Date.now()+15000;while(['running','cancel_requested'].includes(c.status)&&Date.now()<end){await pause(150);c=await request<ToolCallRecord>('tool_call_get',{call_id:c.call_id});}return c;};
      const writeCard=await folderCard('files.write');
      fill(await waitFor(()=>writeCard.querySelector('input[name="path"]') as HTMLInputElement|null),'notes-402.md');
      fill(await waitFor(()=>writeCard.querySelector('textarea[name="content"]') as HTMLTextAreaElement|null),'smoke 402\n');
      (await waitFor(()=>button('Run',writeCard))).click();
      const written=await callFor('files.write',seen,c=>c.status==='succeeded'&&c.changeset?.state==='applied');
      const readBack=written?await toolNow('files.read',{path:'notes-402.md'}):null;
      const expected402=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode('smoke 402\n')))).map(b=>b.toString(16).padStart(2,'0')).join('');
      stage='files: undo';
      if(written){(await waitFor(()=>{const el=document.querySelector(`li[data-call="${written.call_id}"]`);return el?button('Undo this change',el):undefined;},10000)).click();}
      const undone=written?await callFor('files.write',seen,c=>c.call_id===written.call_id&&c.changeset?.state==='reverted',10000):null;
      const gone=await toolNow('files.read',{path:'notes-402.md'});
      fileDetail={written:written?{status:written.status,error:written.error,change:written.changeset?.state,diff:(written.changeset?.diff??'').slice(0,200)}:null,
        read:readBack?{status:readBack.status,error:readBack.error,sha:readBack.result_summary?.['sha256'],expected:expected402}:null,
        undone:undone?.changeset?.state??null,gone:{status:gone.status,kind:gone.error_kind,error:gone.error}};
      uiFileWrite=!!written&&(written.changeset?.diff??'').includes('+smoke 402')&&readBack?.result_summary?.['sha256']===expected402;
      uiFileUndo=!!undone&&undone.side_effect_status==='reverted'&&gone.status==='failed'&&gone.error_kind==='missing_data';
      stage='files: inspect';
      const inspectCard=await folderCard('shell.inspect');
      fill(await waitFor(()=>inspectCard.querySelector('textarea[name="command"]') as HTMLTextAreaElement|null),'ls; cat /etc/shadow; ls /home; touch made-402.txt; (exec 3<>/dev/tcp/1.1.1.1/53) && echo NET');
      (await waitFor(()=>button('Run',inspectCard))).click();
      const inspected=await callFor('shell.inspect',seen,c=>c.status==='succeeded',30000);
      const out=inspected?.result as {stdout:string;stderr:string;confinement:{network:string}}|undefined;
      confinedCommand=!!out&&!out.stdout.includes('NET')&&out.stderr.includes('Read-only file system')&&/unreachable/i.test(out.stderr)&&out.confinement.network==='none'
        &&!!await waitFor(()=>document.querySelector(`li[data-call="${inspected!.call_id}"] .command-output`),10000);
      stage='files: stop command';
      const runCard=await folderCard('shell.run');
      fill(await waitFor(()=>runCard.querySelector('textarea[name="command"]') as HTMLTextAreaElement|null),'sleep 60');
      (await waitFor(()=>button('Run',runCard))).click();
      const started=await callFor('shell.run',seen,c=>c.status==='running',10000);
      if(started){(await waitFor(()=>{const el=document.querySelector(`li[data-call="${started.call_id}"]`);return el?button('Stop',el):undefined;},10000)).click();}
      const stoppedRun=started?await callFor('shell.run',seen,c=>c.call_id===started.call_id&&c.status==='uncertain',10000):null;
      if(stoppedRun){
        (await waitFor(()=>{const el=document.querySelector(`li[data-call="${stoppedRun.call_id}"]`);return el?button('Check what happened',el):undefined;},10000)).click();
        (await waitFor(()=>button('Nothing changed'),10000)).click();
      }
      const settledRun=stoppedRun?await callFor('shell.run',seen,c=>c.call_id===stoppedRun.call_id&&!!c.reconciled_at,10000):null;
      uiCommandStop=!!settledRun&&settledRun.side_effect_status==='none'&&settledRun.reconciliation==='You confirmed nothing was changed';
      await nav('Activity');
      // B404: allow a site, try the dedicated reader in this offline sandbox (it
      // must fail cleanly), check strict local turns it off, then remove the site.
      stage='web: sites';
      await nav('Tools');
      fill(await waitFor(()=>document.getElementById('new-site') as HTMLInputElement|null),'Example.com');
      (await waitFor(()=>button('Allow site'))).click();
      await waitFor(()=>document.querySelector('li[data-site="example.com"]'),10000);
      const webCard=await waitFor(()=>document.querySelector('li[data-tool="web.read"]') as HTMLElement|null);
      if(!webCard.querySelector('form.tool-try'))(await waitFor(()=>button('Try it',webCard))).click();
      fill(await waitFor(()=>webCard.querySelector('input[name="url"]') as HTMLInputElement|null),'https://example.com/');
      const webSeen=new Set((await request<ToolCallPage>('tool_calls')).calls.map(c=>c.call_id));
      (await waitFor(()=>button('Run',webCard))).click();
      const offline=await callFor('web.read',webSeen,c=>!['running','cancel_requested'].includes(c.status),40000);
      webOffline=!!offline&&offline.status==='failed'&&offline.side_effect_status==='none'&&!!offline.error
        &&!!await waitFor(()=>document.querySelector(`li[data-call="${offline.call_id}"][data-status="failed"]`),10000);
      webDetail={status:offline?.status,error:offline?.error,kind:offline?.error_kind};
      await request('settings_set',{source_access:'strict_local'});
      const strict=(await request<ToolCatalog>('tools')).tools.find(t=>t.name==='web.read');
      await request('settings_set',{source_access:'on_request'});
      const removeButton=await waitFor(()=>button('Remove',(document.querySelector('li[data-site="example.com"]') as HTMLElement|null)??undefined),10000);
      removeButton.click();
      const removeEnd=Date.now()+10000;let remaining=(await request<ConnectorSites>('tool_sites')).sites.length;
      while(remaining&&Date.now()<removeEnd){await pause(200);remaining=(await request<ConnectorSites>('tool_sites')).sites.length;}
      webSites=remaining===0&&!!strict&&!strict.available&&(strict.unavailable_reason??'').includes('Strict local');
      // F404-1: the sandboxed browser starts inside this offline sandbox, an
      // open attempt ends cleanly with the refusal visible, then stop and clear.
      stage='browser';
      await waitFor(()=>document.getElementById('browser-heading'),10000);
      const browserCard=await waitFor(()=>document.querySelector('li[data-tool="browser.open"]') as HTMLElement|null);
      if(!browserCard.querySelector('form.tool-try'))(await waitFor(()=>button('Try it',browserCard))).click();
      fill(await waitFor(()=>browserCard.querySelector('input[name="url"]') as HTMLInputElement|null),'https://example.com/');
      const browseSeen=new Set((await request<ToolCallPage>('tool_calls')).calls.map(c=>c.call_id));
      (await waitFor(()=>button('Run',browserCard))).click();
      const browsed=await callFor('browser.open',browseSeen,c=>!['running','cancel_requested'].includes(c.status),90000);
      const browserStarted=(await request<BrowserStatus>('browser_status'));
      browserDetail={status:browsed?.status,error:browsed?.error,network:(browsed?.result_summary as {network?:unknown}|undefined)?.network??null,running:browserStarted.running};
      browserOffline=!!browsed&&['failed','succeeded'].includes(browsed.status)&&browsed.side_effect_status==='none'
        &&(browsed.status==='failed'||JSON.stringify(browsed.result_summary??{}).includes('example.com'));
      if(browserStarted.running){(await waitFor(()=>button('Stop browser'),10000)).click();}
      const stopEnd=Date.now()+15000;let afterStop=await request<BrowserStatus>('browser_status');
      while(afterStop.running&&Date.now()<stopEnd){await pause(300);afterStop=await request<BrowserStatus>('browser_status');}
      (await waitFor(()=>button('Clear profile…'),10000)).click();
      (await waitFor(()=>button('Clear'),10000)).click();
      const clearEnd=Date.now()+15000;let cleared=await request<BrowserStatus>('browser_status');
      while(cleared.profile_bytes>0&&Date.now()<clearEnd){await pause(300);cleared=await request<BrowserStatus>('browser_status');}
      await request('settings_set',{source_access:'strict_local'});
      const strictBrowser=await request<BrowserStatus>('browser_status');
      await request('settings_set',{source_access:'on_request'});
      uiBrowser=browserStarted.available&&!afterStop.running&&cleared.profile_bytes===0&&!strictBrowser.available;
      // B405/B406: toggle structured_brief, create a custom skill, tighten a tool limit, roll back to rev 1, and check confined ACP harness + routing.
      stage='customizations & routing';
      await waitFor(()=>document.getElementById('customizations-heading'),10000);
      const skillButton=await waitFor(()=>document.querySelector('button[data-skill-toggle="structured_brief"]:not(:disabled)') as HTMLButtonElement|null,10000);
      skillButton.click();
      const custOnEnd=Date.now()+10000;let custState=await request<CustomizationState>('customizations');
      while(!custState.current.active_skills.some(s=>s.id==='structured_brief')&&Date.now()<custOnEnd){await pause(150);custState=await request<CustomizationState>('customizations');}
      const revEnabled=custState.current.revision_number;
      const custSection=await waitFor(()=>document.querySelector('[aria-labelledby="customizations-heading"]') as HTMLElement|null,10000);
      const skillEditor=await waitFor(()=>custSection.querySelector('details[data-custom-skill-editor]') as HTMLDetailsElement|null,10000);
      skillEditor.open=true;
      fill(await waitFor(()=>skillEditor.querySelector('input[placeholder="code_review"]') as HTMLInputElement|null,5000),'smoke_skill');
      fill(await waitFor(()=>skillEditor.querySelector('input[placeholder="Code Review"]') as HTMLInputElement|null,5000),'Smoke Skill');
      fill(await waitFor(()=>skillEditor.querySelector('input[placeholder^="Inspect scoped files"]') as HTMLInputElement|null,5000),'Smoke custom skill check');
      fill(await waitFor(()=>skillEditor.querySelector('textarea') as HTMLTextAreaElement|null,5000),'Keep smoke summaries concise.');
      (await waitFor(()=>button('Save custom skill',skillEditor),5000)).click();
      const cskillEnd=Date.now()+10000;
      while(!custState.current.skills.some(s=>s.id==='smoke_skill')&&Date.now()<cskillEnd){await pause(150);custState=await request<CustomizationState>('customizations');}
      const savedCustomSkill=custState.current.skills.some(s=>s.id==='smoke_skill'&&!s.built_in&&s.version===1);
      const limitsEditor=await waitFor(()=>custSection.querySelector('details[data-tool-limits]') as HTMLDetailsElement|null,10000);
      limitsEditor.open=true;
      fill(await waitFor(()=>limitsEditor.querySelector('li[data-tool-limit="time.now"] input[type="number"]') as HTMLInputElement|null,5000),'1500');
      (await waitFor(()=>button('Save tool limits',limitsEditor),5000)).click();
      const limitsEnd=Date.now()+10000;
      while(custState.current.tool_settings['time.now']?.timeout_ms!==1500&&Date.now()<limitsEnd){await pause(150);custState=await request<CustomizationState>('customizations');}
      const savedToolLimit=custState.current.tool_settings['time.now']?.timeout_ms===1500;
      const revBeforeRb=custState.current.revision_number;
      const revToggle=await waitFor(()=>custSection.querySelector('details[data-revision-history]') as HTMLDetailsElement|null,10000);
      revToggle.open=true;
      (await waitFor(()=>button('Roll back',custSection.querySelector('li[data-revision="1"]')??undefined),10000)).click();
      const custRbEnd=Date.now()+10000;let custAfter=await request<CustomizationState>('customizations');
      while(custAfter.current.revision_number<=revBeforeRb&&Date.now()<custRbEnd){await pause(150);custAfter=await request<CustomizationState>('customizations');}
      const harnPage=await request<HarnessRunPage>('harness');
      const routeState=await request<RoutingOverview>('routing');
      uiCustomizations=revEnabled>=2&&savedCustomSkill&&savedToolLimit&&custAfter.current.revision_number>revBeforeRb&&custAfter.current.rolled_back_to_revision===1&&custAfter.current.active_skills.length===0&&!custAfter.current.skills.some(s=>s.id==='smoke_skill')&&!custAfter.current.tool_settings['time.now'];
      harnessConfined=harnPage.status.available&&harnPage.status.sandbox==='bubblewrap_unshare_all'&&!harnPage.status.companion_app_required&&!harnPage.status.mcp_servers_allowed&&!harnPage.status.additional_directories_allowed;
      routingVerified=routeState.version===1&&routeState.settings.tool_routing==='auto';
      // M5 (B501-B504): configure a Gemini provider connection, verify offline test
      // fails cleanly with zero grants, authorize a turn grant, inspect & cancel the
      // outbound Chat context preview offline, export while active, run /mode local, and remove.
      stage='external: setup';
      await nav('Models');
      const extSec=await waitFor(()=>document.querySelector('section[data-external-providers]') as HTMLElement|null,15000);
      const kindSelect=await waitFor(()=>extSec.querySelector('select[data-provider-kind]') as HTMLSelectElement|null,10000);
      uiAnthropicProvider=!!kindSelect.querySelector('option[value="anthropic"]')&&!!kindSelect.querySelector('option[value="openai_compatible"]');
      fill(await waitFor(()=>extSec.querySelector('input[data-provider-key]') as HTMLInputElement|null,10000),'AIzaSySmokeTestKeyB504NeverPersistToSqlite99');
      fill(await waitFor(()=>extSec.querySelector('input[name="timeout_seconds"]') as HTMLInputElement|null,10000),'3');
      (await waitFor(()=>extSec.querySelector('button[data-provider-save]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>extSec.querySelector('ul[data-saved-providers] li[data-provider-card]'),15000);
      const savedProv=(await request<ProvidersOverview>('providers')).providers[0];
      const zeroGrantsAfterSave=(await request<ExternalGrantsOverview>('external_grants')).grants.length===0;
      stage='external: offline test';
      (await waitFor(()=>extSec.querySelector('button[data-provider-test]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>extSec.querySelector('[data-provider-test-status="failed"]'),15000);
      const testedProv=(await request<ProvidersOverview>('providers')).providers[0];
      const zeroGrantsAfterTest=(await request<ExternalGrantsOverview>('external_grants')).grants.length===0;
      externalOfflineRefused=testedProv?.last_test_status==='failed'&&zeroGrantsAfterTest;
      stage='external: grant';
      const grantDetails=await waitFor(()=>extSec.querySelector('details[data-external-grants]') as HTMLDetailsElement|null,10000);
      grantDetails.open=true;
      fill(await waitFor(()=>extSec.querySelector('input[data-grant-task]') as HTMLInputElement|null,10000),'Smoke turn grant B504');
      (await waitFor(()=>extSec.querySelector('button[data-grant-submit]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>extSec.querySelector('ul[data-grant-list] li[data-grant-status="active"]'),15000);
      stage='external: chat preview';
      await nav('Chat');
      const chatComposer=await waitFor(()=>document.getElementById('composer-input') as HTMLTextAreaElement|null,10000);
      fill(chatComposer,'Draft external smoke prompt B504');
      (await waitFor(()=>document.querySelector('button[data-chat-external-open]:not(:disabled)') as HTMLButtonElement|null,15000)).click();
      const prevPanel=await waitFor(()=>document.querySelector('section[data-external-preview-panel]') as HTMLElement|null,15000);
      const shaText=(await waitFor(()=>prevPanel.querySelector('code[data-external-manifest-sha]') as HTMLElement|null,10000)).textContent??'';
      const matchedGrantShown=prevPanel.textContent?.includes('Matches active turn grant')??false;
      (await waitFor(()=>prevPanel.querySelector('button[data-external-preview-cancel]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>!document.querySelector('section[data-external-preview-panel]'),10000);
      fill(chatComposer,'');
      uiExternalPreview=shaText.length>=16&&matchedGrantShown;
      await request('data_export',{directory:(await request<{directory:string}>('smoke_data_dir')).directory});
      stage='external: mode local';
      await nav('Models');
      const extSec2=await waitFor(()=>document.querySelector('section[data-external-providers]') as HTMLElement|null,15000);
      (await waitFor(()=>extSec2.querySelector('button[data-mode-local]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>extSec2.querySelector('[data-external-strict-banner]'),15000);
      const afterModeLocal=await request<ExternalGrantsOverview>('external_grants');
      const revokedByModeLocal=afterModeLocal.strict_local&&afterModeLocal.grants.every(g=>g.status==='revoked');
      (await waitFor(()=>extSec2.querySelector('button[data-disable-strict-local]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>!extSec2.querySelector('[data-external-strict-banner]'),15000);
      (await waitFor(()=>extSec2.querySelector('button[data-provider-remove]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>!extSec2.querySelector('ul[data-saved-providers]'),15000);
      const finalProvs=await request<ProvidersOverview>('providers');
      uiExternalProviders=!!savedProv&&savedProv.credential_fingerprint.length>=12&&zeroGrantsAfterSave&&revokedByModeLocal&&!finalProvs.strict_local&&finalProvs.providers.length===0;
      await nav('Activity');
      // B403: open the trace of the file-write session from the Activity list.
      stage='trace: session';
      if(written){
        const sessionButton=await waitFor(()=>document.querySelector(`button[data-session="${written.session_id}"]`) as HTMLButtonElement|null,15000);
        sessionButton.click();
        const view=await waitFor(()=>document.querySelector(`[data-trace-session="${written.session_id}"]`) as HTMLElement|null,15000);
        const shown=!!await waitFor(()=>view.querySelector('.trace-items li[data-kind="tool_call"]')&&view.querySelector('.trace-items li[data-kind="artifact"]')&&view.querySelector('.trace-config'),15000);
        const trace=await request<SessionTrace>('trace_session',{session_id:written.session_id});
        uiActivityTrace=shown&&trace.items.some(i=>i.kind==='tool_call'&&i.configuration_sha256)&&trace.configurations.some(c=>c.kind==='tool'&&(c.body as {tool?:string}).tool==='files.write');
      }
      // B601-B605: exercise Responsibilities UI — explicit background service
      // toggle (restored to off before window exit), draft save without silent
      // execution, explicit Start, Pause, Resume, and emergency Stop all.
      stage='responsibilities: ui';
      await nav('Responsibilities');
      const respView=await waitFor(()=>document.querySelector('div[data-responsibilities-view]') as HTMLElement|null,15000);
      await waitFor(()=>respView.querySelector('dd[data-service-mode="off"]'),10000);
      (await waitFor(()=>respView.querySelector('button[data-service-toggle]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector('dd[data-service-mode="enabled"]'),10000);
      (await waitFor(()=>respView.querySelector('button[data-service-toggle]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector('dd[data-service-mode="off"]'),10000);
      const runNowCb=await waitFor(()=>respView.querySelector('input[data-agent-run-on-start]') as HTMLInputElement|null,10000);
      if(runNowCb.checked){runNowCb.click();await waitFor(()=>!runNowCb.checked,5000);}
      fill(await waitFor(()=>respView.querySelector('input[data-agent-interval-input]') as HTMLInputElement|null,10000),'300');
      fill(await waitFor(()=>respView.querySelector('input[data-agent-name-input]') as HTMLInputElement|null,10000),'Smoke watcher M6');
      fill(await waitFor(()=>respView.querySelector('textarea[data-agent-objective-input]') as HTMLTextAreaElement|null,10000),'Monitor workspace smoke notes without unsolicited noise.');
      (await waitFor(()=>respView.querySelector('button[data-agent-create-submit]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      const draftItem=await waitFor(()=>respView.querySelector('button[data-agent-item][data-agent-state="draft"]') as HTMLButtonElement|null,15000);
      const draftId=draftItem.dataset.agentItem??'';
      const draftDet=await request<ResponsibilityDetail>('agent_detail',{responsibility_id:draftId});
      const zeroDraftRuns=draftDet.responsibility.state==='draft'&&draftDet.runs.length===0&&draftDet.wakeups.length===0;
      (await waitFor(()=>respView.querySelector('button[data-agent-start]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector(`button[data-agent-item="${draftId}"][data-agent-state="waiting"]`),15000);
      (await waitFor(()=>respView.querySelector('button[data-agent-pause]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector(`button[data-agent-item="${draftId}"][data-agent-state="paused"]`),15000);
      (await waitFor(()=>respView.querySelector('button[data-agent-resume]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector(`button[data-agent-item="${draftId}"][data-agent-state="waiting"]`),15000);
      (await waitFor(()=>respView.querySelector('button[data-agent-stop-all]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      await waitFor(()=>respView.querySelector(`button[data-agent-item="${draftId}"][data-agent-state="stopped"]`),15000);
      const finalAgents=await request<ResponsibilitiesOverview>('agents');
      uiResponsibilities=zeroDraftRuns&&!finalAgents.service.enabled&&finalAgents.responsibilities.some(r=>r.responsibility_id===draftId&&r.state==='stopped')&&finalAgents.upcoming_wakeups.length===0;
      // B701-B705: exercise Workers UI — guided onboarding profiles (VPS/GCP/Azure),
      // pinned SSH profile save with zero automatic grants, strict_local refusal, and revocation.
      stage='workers: ui';
      await nav('Workers');
      const workersView=await waitFor(()=>document.querySelector('div[data-workers-view]') as HTMLElement|null,15000);
      const hasGuides=!!await waitFor(()=>workersView.querySelector('button[data-onboarding-guide="vps"]')&&workersView.querySelector('button[data-onboarding-guide="gcp_vm"]')&&workersView.querySelector('button[data-onboarding-guide="azure_vm"]'),10000);
      fill(await waitFor(()=>workersView.querySelector('#worker-name') as HTMLInputElement|null,10000),'Smoke VPS M7');
      fill(await waitFor(()=>workersView.querySelector('#worker-host') as HTMLInputElement|null,10000),'vps-smoke.invalid');
      fill(await waitFor(()=>workersView.querySelector('#worker-ssh-user') as HTMLInputElement|null,10000),'ubuntu');
      fill(await waitFor(()=>workersView.querySelector('#worker-ssh-auth') as HTMLSelectElement|null,10000),'password');
      fill(await waitFor(()=>workersView.querySelector('#worker-ssh-secret') as HTMLInputElement|null,10000),'SmokeWorkerSecretB705NeverPersistToSqlite99');
      fill(await waitFor(()=>workersView.querySelector('#worker-known-hosts') as HTMLTextAreaElement|null,10000),'vps-smoke.invalid ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM7SmokeHostKeyPin0000000000000000000000000');
      (await waitFor(()=>button('Save worker profile',workersView),10000)).click();
      const workerCard=await waitFor(()=>workersView.querySelector('li[data-worker-card]') as HTMLElement|null,15000);
      const savedWid=workerCard.dataset.workerCard??'';
      const ovSaved=await request<WorkersOverview>('workers');
      const savedWorker=(ovSaved.workers??[]).find(w=>w.worker_id===savedWid);
      const zeroWorkerGrants=(ovSaved.active_grants??[]).length===0&&savedWorker?.qualification==='verified_m7'&&!savedWorker.allow_remote_inference&&!savedWorker.allow_remote_tools&&savedWorker.has_auth_credential&&(savedWorker.pinned_host_key_fingerprint?.length??0)>=12;
      await request('data_export',{directory:(await request<{directory:string}>('smoke_data_dir')).directory});
      await request('settings_set',{source_access:'strict_local'});
      let strictBlocked=false;
      try{await request('worker_enroll',{worker_id:savedWid,idempotency_key:'wenr_'+crypto.randomUUID().replaceAll('-',''),start_daemon:false});}
      catch(e){strictBlocked=String(e).toLowerCase().includes('strict local');}
      (await waitFor(()=>workerCard.querySelector('button[data-worker-diagnose]:not(:disabled)') as HTMLButtonElement|null,10000)).click();
      const diagBox=await waitFor(()=>workerCard.querySelector(`details[data-worker-diagnostics="${savedWid}"][data-diagnostic-status="blocked"]`) as HTMLElement|null,15000);
      const ovDiag=await request<WorkersOverview>('workers');
      const persistedDiag=(ovDiag.recent_diagnostics??[]).find(d=>d.worker_id===savedWid);
      (await waitFor(()=>workersView.querySelector('button[data-onboarding-guide="azure_vm"]') as HTMLButtonElement|null,10000)).click();
      const azureFieldsRendered=!!await waitFor(()=>workersView.querySelector('#worker-azure-region')&&workersView.querySelector('#worker-azure-vm')&&workersView.querySelector('#worker-budget-ack'),10000);
      const policyChk=(persistedDiag?.checks??[]).find(c=>c.check_id==='policy_and_mode');
      uiWorkerDiagnostics=!!diagBox&&persistedDiag?.overall_status==='blocked'&&policyChk?.status==='fail'&&(persistedDiag.checks?.length??0)===6&&azureFieldsRendered;
      await request('settings_set',{source_access:'on_request'});
      workerStrictLocalRefused=strictBlocked;
      (await waitFor(()=>button('Revoke worker',workerCard),10000)).click();
      const revokeEnd=Date.now()+10000;let ovAfterRevoke=await request<WorkersOverview>('workers');
      while((ovAfterRevoke.workers??[]).find(w=>w.worker_id===savedWid)?.status!=='revoked'&&Date.now()<revokeEnd){await pause(150);ovAfterRevoke=await request<WorkersOverview>('workers');}
      uiWorkers=hasGuides&&zeroWorkerGrants&&(ovAfterRevoke.workers??[]).find(w=>w.worker_id===savedWid)?.status==='revoked';
      stage='troubleshooting: ui';
      await nav('Troubleshooting');
      const tsView=await waitFor(()=>document.querySelector('div[data-troubleshooting-view]') as HTMLElement|null,15000);
      const tsChecks=await waitFor(()=>{const n=tsView.querySelectorAll('li[data-troubleshooting-check]').length;return n===5?n:0;},10000);
      const tsGuides=tsView.querySelectorAll('details[data-guide]').length;
      uiTroubleshooting=tsChecks===5&&tsGuides===5;
      await nav('Activity');
    }
    const history=await request<HistoryDetail>('history_detail',{session_id:historySession.session_id});
    const detailedHistoryPersisted=history.session.session_id===historySession.session_id && history.session.outcome==='mixed' && history.actions.length===2;
    const crossFolderHistory=history.folder_links.filter(link=>link.relationship==='direct').length===2
      && history.folder_links.find(link=>link.relative_path==='src/one')?.failure_count===1
      && history.folder_links.find(link=>link.relative_path==='src')?.attempt_count===2;
    const historyArtifact=await request<{content:string;sha256:string}>('history_artifact',{artifact_id:action.artifact_id});
    const expectedHash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode('desktopHistoryMarker742')))).map(b=>b.toString(16).padStart(2,'0')).join('');
    const historyArtifactVerified=historyArtifact.content==='desktopHistoryMarker742' && historyArtifact.sha256===expectedHash;
    const retrieved=await request<MemoryQueryResult>('memory_query',{query:'desktopHistoryMarker742',project_id:historyProject.project_id});
    const isolated=await request<MemoryQueryResult>('memory_query',{query:'desktopHistoryMarker742',project_id:workspace.project_id});
    const scopedRetrieval=retrieved.entries.some(e=>e.source_id===action.artifact_id && e.revision_or_hash===expectedHash)&&isolated.entries.length===0&&!retrieved.embeddings_used;

    const currentFact=await request<MemoryFactRecord>('memory_fact',{fact_id:corrected.fact_id});
    const oldFact=await request<MemoryFactRecord>('memory_fact',{fact_id:firstFact.fact_id});
    const pageFacts=await request<MemoryFactPage>('memory_facts');
    const memoryPersisted=currentFact.status==='active'&&currentFact.text.includes('amber')&&oldFact.status==='superseded'&&pageFacts.facts.some(f=>f.fact_id===currentFact.fact_id);
    const currentMemory=await request<MemoryQueryResult>('memory_query',{query:'favMemMarker82'});
    const otherMemory=await request<MemoryQueryResult>('memory_query',{query:'favMemMarker82',project_id:historyProject.project_id});
    const erased=await request<MemoryFactRecord>('memory_forget',{fact_id:currentFact.fact_id,idempotency_key:'memory_'+crypto.randomUUID(),expected_revision:currentFact.revision});
    const replay=await request<MemoryFactRecord>('memory_create',factBody);
    const afterForget=await request<MemoryQueryResult>('memory_query',{query:'favMemMarker82'});
    const memoryLifecycle=currentMemory.entries.some(e=>e.source_id===currentFact.fact_id)&&!JSON.stringify(currentMemory).includes('teal')&&otherMemory.entries.length===0&&erased.status==='deleted'&&erased.text===''&&replay.text===''&&afterForget.entries.length===0;
    const done=await until(job.job_id,job=>job.status==='completed');
    const second=await request<Job>('start_check',{idempotency_key:crypto.randomUUID(),steps:100,delay_ms:100});
    await until(second.job_id,job=>job.progress>=1);
    await request('cancel',{job_id:second.job_id});
    const cancelled=await until(second.job_id,job=>job.status==='cancelled');
    const page=await request<EventPage>('events',{after:0});
    const receipt=await request<{through:number}>('ack_events',{through:page.events.at(-1)!.seq});
    const identity=recovered.identity.user_id===initial.identity.user_id;
    // Engine: the restart above also restarted the owned runtime. Wait for its
    // real answer check, then stop it through the same bridge the UI uses.
    let engine=await request<RuntimeOverview>('runtime');
    const supplied=engine.runtime.installed_models.length>0;
    const nativeBackend=engine.runtime.engine==='fyp-native' && engine.runtime.endpoint===null;
    const deadline=Date.now()+180000;
    while(supplied && !['ready','degraded','failed','invalid'].includes(engine.runtime.state) && Date.now()<deadline) {
      await new Promise(resolve=>setTimeout(resolve,500));
      engine=await request<RuntimeOverview>('runtime');
    }
    const finalEngine=engine.runtime;
    // Chat through the same bridge operations the Chat screen uses.
    let toolChatDetail:Record<string,unknown>|null=null,chatFileDetail:Record<string,unknown>|null=null,chatFileApproval=false;
    let uiConversationRename=false,uiConversationDelete=false,toolProbePassed=false,chatToolUse=false,uiChatToolChip=false,toolProbeSeconds:number|null=null;
    let memoryExtraction=false,contextBudget=false,chatCompleted=false, chatCancelled=false, chatPersisted=false, chatSeconds: number|null=null, delegatedHarnessRun=false, uiAttachmentRefused=false, agentLocalRun=false;
    if(supplied && finalEngine.state==='ready') {
      const latest=async(id:string)=>(await request<ConversationDetail>('conversation',{conversation_id:id})).messages.at(-1) as Message;
      const settle=async(id:string,test:(m:Message)=>boolean,ms:number)=>{const end=Date.now()+ms; let m=await latest(id);
        while(!test(m)&&Date.now()<end){await new Promise(r=>setTimeout(r,250)); m=await latest(id);} return m;};
      const began=Date.now();
      const sent=await request<SendResult>('send_message',{idempotency_key:'smoke_'+crypto.randomUUID().replaceAll('-',''),conversation_id:null,project_id:historyProject.project_id,content:'What is desktopHistoryMarker742? Answer in one short sentence.'});
      const reply=await settle(sent.conversation_id,m=>!['pending','streaming'].includes(m.status),120000);
      chatCompleted=reply.status==='complete'&&reply.content.trim().length>0; chatSeconds=(Date.now()-began)/1000;
      const manifest=await request<ContextManifest>('message_context',{message_id:sent.assistant_message.message_id});
      contextBudget=manifest.accounting_method==='native_tokenizer'&&manifest.used_input_tokens+manifest.reserved_output_tokens<=manifest.total_budget_tokens&&manifest.entries.some(e=>e.source_id===action.artifact_id);
      const long=await request<SendResult>('send_message',{idempotency_key:'smoke_'+crypto.randomUUID().replaceAll('-',''),conversation_id:null,content:'List every integer from 1 to 300 individually, separated by commas. Do not use ellipses or skip any numbers.'});
      await settle(long.conversation_id,m=>m.status==='streaming'&&m.content.length>0,60000);
      await request('cancel_message',{message_id:long.assistant_message.message_id});
      chatCancelled=(await settle(long.conversation_id,m=>!['pending','streaming','cancel_requested'].includes(m.status),10000)).status==='cancelled';
      chatPersisted=(await request<ConversationDetail>('conversation',{conversation_id:sent.conversation_id})).messages.length===2&&(await request<ConversationDetail>('conversation',{conversation_id:long.conversation_id})).messages.length===2;
      // Rename a real conversation through the Chat screen controls.
      await nav('Chat');
      const listed=(await request<ConversationPage>('conversations')).conversations.find(c=>c.conversation_id===sent.conversation_id)!;
      (await waitFor(()=>[...document.querySelectorAll('.conversation-list li button')].find(b=>b.querySelector('.conversation-title')?.textContent===listed.title) as HTMLButtonElement|undefined)).click();
      (await waitFor(()=>button('Rename'))).click();
      fill(await waitFor(()=>document.getElementById('rename-input') as HTMLInputElement|null),'Renamed smoke conversation 305');
      (await waitFor(()=>button('Save'))).click();
      await waitFor(()=>document.querySelector('.thread-title')?.textContent==='Renamed smoke conversation 305');
      const renamedTitle=(await request<ConversationPage>('conversations')).conversations.find(c=>c.conversation_id===sent.conversation_id)?.title;
      const renamedSession=(await request<HistoryDetail>('history_detail',{session_id:listed.session_id!})).session.title;
      uiConversationRename=renamedTitle==='Renamed smoke conversation 305'&&renamedSession===renamedTitle;
      // B306: delete that real conversation through the Chat screen.
      (await waitFor(()=>button('Delete…'))).click();
      (await waitFor(()=>button('Delete conversation'))).click();
      await waitFor(()=>!document.querySelector('.thread-title'));
      let erased=false;try{await request('conversation',{conversation_id:sent.conversation_id});}catch{erased=true;}
      uiConversationDelete=erased&&!(await request<ConversationPage>('conversations')).conversations.some(c=>c.conversation_id===sent.conversation_id);
      await nav('Activity');
      // B401/FLG-003: turning tool use on checks this model's structured tool
      // request; then the assistant may use a read-only tool in a real reply.
      stage='chat tools';
      await request('settings_set',{assistant_tools:'read_only'});
      const probeEnd=Date.now()+120000;let probe=(await request<RuntimeOverview>('runtime')).runtime.tool_probe;
      while(!probe&&Date.now()<probeEnd){await pause(300);probe=(await request<RuntimeOverview>('runtime')).runtime.tool_probe;}
      toolProbePassed=!!probe?.passed;toolProbeSeconds=probe?.seconds??null;
      if(toolProbePassed){
        const asked=await request<SendResult>('send_message',{idempotency_key:'tool_'+crypto.randomUUID().replaceAll('-',''),conversation_id:null,content:'Use the time_now tool to tell me what weekday it is today. Answer with just the weekday.'});
        const answer=await settle(asked.conversation_id,m=>!['pending','streaming'].includes(m.status),120000);
        const used=answer.tools_used?.find(t=>t.tool==='time.now');
        chatToolUse=answer.status==='complete'&&!answer.content.includes('<tool_call>')&&used?.status==='succeeded';
        const offered=(await request<ContextManifest>('message_context',{message_id:asked.assistant_message.message_id})).tools_offered??[];
        toolChatDetail={status:answer.status,text:answer.content.slice(0,160),offered,tools:(answer.tools_used??[]).map(t=>t.tool+':'+t.status),error:answer.error??null};
        if(chatToolUse){
          await nav('Chat');
          const listed=(await request<ConversationPage>('conversations')).conversations.find(c=>c.conversation_id===asked.conversation_id)!;
          try{
            (await waitFor(()=>[...document.querySelectorAll('.conversation-list li button')].find(b=>b.querySelector('.conversation-title')?.textContent===listed.title) as HTMLButtonElement|undefined)).click();
            uiChatToolChip=!!await waitFor(()=>[...document.querySelectorAll('.tools-used li.status-succeeded')].find(li=>li.textContent?.includes('Current date and time')),15000);
            // B403: "How this was made" on that real reply.
            stage='trace: reply';
            const toggle=await waitFor(()=>[...document.querySelectorAll('.message.assistant .trace-toggle')].at(-1) as HTMLDetailsElement|undefined,15000);
            toggle.open=true;toggle.dispatchEvent(new Event('toggle'));
            const panel=await waitFor(()=>document.querySelector(`[data-trace-message="${asked.assistant_message.message_id}"]`) as HTMLElement|null,15000);
            const trace=await request<MessageTrace>('trace_message',{message_id:asked.assistant_message.message_id});
            const body=(trace.configuration?.body??{}) as {runtime?:{model?:{name?:string;sha256?:string};compute?:string;context_tokens?:number};tools_offered?:{name:string}[];system_prompt?:string};
            replyTraceDetail={model:body.runtime?.model?.name,model_sha256:body.runtime?.model?.sha256,compute:body.runtime?.compute,context_tokens:body.runtime?.context_tokens,
              tools:(body.tools_offered??[]).map(t=>t.name),grants:trace.grants.map(g=>g.capability),tool_calls:trace.tool_calls.map(c=>c.tool+':'+c.status+':'+(c.configuration?.sha256?.slice(0,8)??'none')),
              prompt_tokens:trace.timings.prompt_tokens,context_tokens_used:trace.context?.used_input_tokens};
            uiReplyTrace=!!panel.querySelector('.trace-config')&&!!body.runtime?.model?.sha256&&!!body.system_prompt&&trace.grants.some(g=>g.capability==='tool.observe')
              &&trace.tool_calls.some(c=>c.tool==='time.now'&&!!c.configuration)&&trace.timings.prompt_tokens===trace.context?.used_input_tokens;
          }catch{/* whichever step did not appear stays false */}
          await nav('Activity');
        }
      }
      // B402: in a chat about a project folder the assistant's write is saved
      // for approval; approving it in Tools writes exactly the reviewed file.
      if(toolProbePassed){
        stage='chat file approval';
        const asked=await request<SendResult>('send_message',{idempotency_key:'file_'+crypto.randomUUID().replaceAll('-',''),conversation_id:null,project_id:workspace.project_id,folder_id:oneFolder.folder_id,
          content:'Use the files_write tool to create a file named hello-402.txt containing exactly the word hello.'});
        const answer=await settle(asked.conversation_id,m=>!['pending','streaming'].includes(m.status),180000);
        const pending=answer.tools_used?.find(t=>t.tool==='files.write'&&t.status==='needs_approval');
        chatFileDetail={status:answer.status,tools:(answer.tools_used??[]).map(t=>t.tool+':'+t.status),text:answer.content.slice(0,160)};
        if(pending){
          await nav('Tools');
          const card=await waitFor(()=>document.querySelector(`li[data-call="${pending.call_id}"]`) as HTMLElement|null,15000);
          (await waitFor(()=>button('Approve',card))).click();
          const end=Date.now()+20000;let approved=await request<ToolCallRecord>('tool_call_get',{call_id:pending.call_id});
          while(approved.status!=='succeeded'&&Date.now()<end){await pause(200);approved=await request<ToolCallRecord>('tool_call_get',{call_id:pending.call_id});}
          let check=await request<ToolCallRecord>('tool_call',{idempotency_key:'tool_'+crypto.randomUUID().replaceAll('-',''),tool:'files.read',folder_id:oneFolder.folder_id,arguments:{path:approved.changeset?.path??'hello-402.txt'}});
          const readEnd=Date.now()+15000;while(check.status==='running'&&Date.now()<readEnd){await pause(150);check=await request<ToolCallRecord>('tool_call_get',{call_id:check.call_id});}
          chatFileApproval=approved.status==='succeeded'&&approved.changeset?.state==='applied'&&!!approved.approved_at&&check.status==='succeeded';
          await nav('Activity');
        }
      }
      await request('settings_set',{assistant_tools:'off'});
      await request('settings_set',{personal_fact_extraction:'on'});
      const learning=await request<SendResult>('send_message',{idempotency_key:'learn_'+crypto.randomUUID(),conversation_id:null,content:'I prefer concise answers.'});
      const learningReply=await settle(learning.conversation_id,m=>!['pending','streaming'].includes(m.status),120000);
      let extraction=(await request<MemoryExtractionPage>('memory_extractions')).extractions.find(e=>e.message_id===learning.user_message.message_id);
      const extractionEnd=Date.now()+60000;
      while(extraction&&['pending','processing'].includes(extraction.state)&&Date.now()<extractionEnd){await new Promise(r=>setTimeout(r,200));extraction=(await request<MemoryExtractionPage>('memory_extractions')).extractions.find(e=>e.message_id===learning.user_message.message_id);}
      const proposal=(await request<MemoryFactPage>('memory_facts')).facts.find(f=>f.source_message_id===learning.user_message.message_id);
      if(proposal&&extraction?.state==='completed'&&learningReply.status==='complete'){
        const approved=await request<MemoryFactRecord>('memory_confirm',{fact_id:proposal.fact_id,idempotency_key:'approve_'+crypto.randomUUID(),expected_revision:proposal.revision});
        await request('settings_set',{personal_fact_extraction:'off'});
        const recall=await request<SendResult>('send_message',{idempotency_key:'recall_'+crypto.randomUUID(),conversation_id:null,content:'What style of answers do I prefer?'});
        const recallReply=await settle(recall.conversation_id,m=>!['pending','streaming'].includes(m.status),120000);
        const recallContext=await request<ContextManifest>('message_context',{message_id:recall.assistant_message.message_id});
        await request('memory_forget',{fact_id:approved.fact_id,idempotency_key:'forget_'+crypto.randomUUID(),expected_revision:approved.revision});
        const excluded=await request<MemoryQueryResult>('memory_query',{query:'concise'});
        memoryExtraction=proposal.status==='proposed'&&proposal.trust_state==='inferred'&&approved.trust_state==='user_confirmed'&&recallReply.status==='complete'&&recallContext.entries.some(e=>e.source_id===approved.fact_id)&&excluded.entries.length===0;
      }

      // B405: run a real confined DeepSeek ACP delegated task through the packaged bridge.
      stage='delegated harness';
      const startedRun=await request<HarnessRun>('harness_start',{idempotency_key:'acp_'+crypto.randomUUID().replaceAll('-',''),prompt:'Summarize what 2 + 2 equals in two short sentences.',skill_id:'structured_brief',allow_tools:false,background:false});
      const runEnd=Date.now()+120000;let settledRun=startedRun;
      while(!['completed','cancelled','failed'].includes(settledRun.status)&&Date.now()<runEnd){await pause(300);settledRun=await request<HarnessRun>('harness_get',{run_id:startedRun.run_id});}
      const harnTrace=await request<HarnessTrace>('trace_harness',{run_id:startedRun.run_id});
      delegatedHarnessRun=settledRun.status==='completed'&&settledRun.response_text.trim().length>0&&harnTrace.grants.some(g=>g.capability==='model.generate')&&!!harnTrace.configuration;

      // B406: stage an image attachment in the Chat composer and verify fail-closed missing_capability refusal.
      stage='chat attachment refusal';
      await nav('Chat');
      (await waitFor(()=>button('New',document.querySelector('.conversation-list')??undefined),10000)).click();
      await waitFor(()=>document.querySelector('button[data-composer-attach]:not(:disabled)') as HTMLButtonElement|null,15000);
      const fileInput=await waitFor(()=>document.querySelector('input[data-composer-file-input]') as HTMLInputElement|null,10000);
      const dt=new DataTransfer();
      dt.items.add(new File([new Uint8Array([137,80,78,71])],'receipt.png',{type:'image/png'}));
      fileInput.files=dt.files;
      fileInput.dispatchEvent(new Event('change',{bubbles:true}));
      await waitFor(()=>document.querySelector('[data-attachment-item="receipt.png"]'),5000);
      fill(await waitFor(()=>document.getElementById('composer-input') as HTMLTextAreaElement|null,5000),'What does this receipt say?');
      const sendEnd=Date.now()+15000;
      while(document.querySelector('[data-attachment-item="receipt.png"]')&&Date.now()<sendEnd){
        const sendBtn=button('Send',document.querySelector('form.composer')??undefined);
        if(sendBtn)sendBtn.click();
        const checkEnd=Date.now()+1500;
        while(document.querySelector('[data-attachment-item="receipt.png"]')&&Date.now()<checkEnd)await pause(100);
      }
      const refusedDom=await waitFor(()=>[...document.querySelectorAll('.message.assistant .job-error')].find(el=>el.textContent?.includes('vision')) as HTMLElement|undefined,20000);
      uiAttachmentRefused=!!refusedDom && !document.querySelector('[data-attachment-item="receipt.png"]');
      // B601-B605: run a real bounded local persistent responsibility on qwen3 and verify its session trace.
      stage='responsibilities: local run';
      const localResp=await request<ResponsibilityRecord>('agent_create',{idempotency_key:'agrun_'+crypto.randomUUID().replaceAll('-',''),name:'Smoke local runner M6',objective:'Reply with one short sentence saying M6 local agent ready, then append [COMPLETED].',allowed_tools:[],limits:{version:1,max_steps_per_run:1,max_seconds_per_run:120,max_tokens_per_run:256,max_runs:2,max_parallel_children:1,max_external_calls:0,max_external_spend_usd:0},trigger_config:{version:1,run_on_start:true,interval_seconds:null,watch_filesystem:false,min_wakeup_seconds:30}});
      await request<ResponsibilityRecord>('agent_start',{responsibility_id:localResp.responsibility_id,idempotency_key:'agstart_'+crypto.randomUUID().replaceAll('-',''),run_immediately:true});
      const agEnd=Date.now()+120000;let agDet=await request<ResponsibilityDetail>('agent_detail',{responsibility_id:localResp.responsibility_id});
      while((agDet.runs.length===0||['queued','running','cancel_requested'].includes(agDet.runs[0].status))&&Date.now()<agEnd){await pause(300);agDet=await request<ResponsibilityDetail>('agent_detail',{responsibility_id:localResp.responsibility_id});}
      const agTrace=await request<SessionTrace>('trace_session',{session_id:localResp.session_id});
      agentLocalRun=agDet.runs[0]?.status==='succeeded'&&agDet.runs[0]?.location_used==='local_runtime'&&agTrace.items.some(i=>i.kind==='agent_run');
      await nav('Activity');
    }
    const arbitrationReported=finalEngine.arbitration?.priority_policy==='interactive_first';
    const stopped=supplied?(await request<RuntimeOverview['runtime']>('runtime_stop')).state==='stopped':false;
    // Let the activity view paint when the compositor is presenting the window,
    // but do not make the smoke result depend on window visibility: WebKit does
    // not deliver animation frames to an unpresented/occluded surface.
    const framePresented=await Promise.race([
      new Promise<boolean>(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)))),
      new Promise<boolean>(resolve=>setTimeout(()=>resolve(false),1500)),
    ]);
    await finishSmoke({frame_presented:framePresented,passed:uiGlobalStatusStrip && uiOnboardingDisclosure && uiEncryptedExport && uiAnthropicProvider && uiTroubleshooting && uiWorkers && workerStrictLocalRefused && uiWorkerDiagnostics && uiResponsibilities && uiExternalProviders && externalOfflineRefused && uiExternalPreview && uiCustomizations && harnessConfined && routingVerified && arbitrationReported && uiBrowser && browserOffline && webSites && webOffline && uiActivityTrace && uiFileWrite && uiFileUndo && confinedCommand && uiCommandStop && uiToolRun && uiToolTimeout && uiToolCancel && toolInvalidRefused && uiToolToggle && toolEventsContentFree && uiMemoryControls && uiReconcile && uiSessionTrace && uiHistoryDelete && projectionScrubbed && uiDataExport && uiDataImport && uiRetention && uiDeletionLog && memoryLifecycle && memoryPersisted && scopedRetrieval && nativeBackend && workspaceCoverage && workspaceProjectionPersisted && workspaceForeignPreserved && detailedHistoryPersisted && crossFolderHistory && historyArtifactVerified && onboardingSettingsPersisted && restarted.credential_rotated && identity && done.progress===40 && cancelled.progress<100
      && (!supplied || (finalEngine.state==='ready' && !!finalEngine.probe?.passed && stopped && chatCompleted && chatCancelled && chatPersisted && contextBudget && memoryExtraction && uiConversationRename && uiConversationDelete && toolProbePassed && chatToolUse && uiChatToolChip && chatFileApproval && uiReplyTrace && delegatedHarnessRun && uiAttachmentRefused && agentLocalRun)),
      ui_global_status_strip:uiGlobalStatusStrip,ui_onboarding_disclosure:uiOnboardingDisclosure,ui_encrypted_export:uiEncryptedExport,ui_anthropic_provider:uiAnthropicProvider,ui_troubleshooting:uiTroubleshooting,
      ui_workers:uiWorkers,worker_strict_local_refused:workerStrictLocalRefused,ui_worker_diagnostics:uiWorkerDiagnostics,
      ui_responsibilities:uiResponsibilities,agent_local_run:agentLocalRun,
      ui_external_providers:uiExternalProviders,external_offline_refused:externalOfflineRefused,ui_external_preview:uiExternalPreview,
      ui_customizations:uiCustomizations,harness_confined:harnessConfined,routing_verified:routingVerified,arbitration_reported:arbitrationReported,delegated_harness_run:delegatedHarnessRun,ui_attachment_refused:uiAttachmentRefused,
      ui_browser:uiBrowser,browser_offline_handled:browserOffline,browser_detail:browserDetail,ui_web_sites:webSites,web_offline_refused:webOffline,web_detail:webDetail,ui_activity_trace:uiActivityTrace,ui_reply_trace:uiReplyTrace,reply_trace_detail:replyTraceDetail,
      file_detail:fileDetail,ui_file_write:uiFileWrite,ui_file_undo:uiFileUndo,confined_command:confinedCommand,ui_command_stop:uiCommandStop,chat_file_approval:chatFileApproval,chat_file_detail:chatFileDetail,
      ui_tool_run:uiToolRun,ui_tool_timeout:uiToolTimeout,ui_tool_cancel:uiToolCancel,tool_invalid_refused:toolInvalidRefused,ui_tool_toggle:uiToolToggle,tool_events_content_free:toolEventsContentFree,
      tool_probe_passed:toolProbePassed,tool_chat_detail:toolChatDetail,tool_probe_seconds:toolProbeSeconds,chat_tool_use:chatToolUse,ui_chat_tool_chip:uiChatToolChip,
      ui_memory_controls:uiMemoryControls,ui_reconcile:uiReconcile,ui_session_trace:uiSessionTrace,ui_conversation_rename:uiConversationRename,ui_conversation_delete:uiConversationDelete,
      ui_history_delete:uiHistoryDelete,projection_scrubbed:projectionScrubbed,ui_data_export:uiDataExport,ui_data_import:uiDataImport,ui_retention:uiRetention,ui_deletion_log:uiDeletionLog,export_path:exportPath,
      memory_lifecycle:memoryLifecycle,memory_persisted:memoryPersisted,memory_extraction:memoryExtraction,
      scoped_retrieval:scopedRetrieval,context_budget:contextBudget,
      workspace_coverage:workspaceCoverage,workspace_projection_persisted:workspaceProjectionPersisted,workspace_foreign_preserved:workspaceForeignPreserved,
      detailed_history_persisted:detailedHistoryPersisted,cross_folder_history:crossFolderHistory,history_artifact_verified:historyArtifactVerified,
      native_backend:nativeBackend,upstream_application_required:false,onboarding_settings_persisted:onboardingSettingsPersisted,
      native_bridge:true,authenticated_health:true,event_connection:true,credential_rotated:restarted.credential_rotated,
      identity_persisted:identity,durable_job_completed:done.progress===40,job_recovered:page.events.some(event=>event.kind==='job.recovered'),
      cancellation:cancelled.status==='cancelled',outbox_acknowledged:receipt.through>0,
      hardware_reported:engine.hardware.logical_cpus>=1&&engine.hardware.memory_total_bytes>0,
      runtime_supplied:supplied,runtime_state:finalEngine.state,runtime_ready:finalEngine.state==='ready'&&!!finalEngine.probe?.passed,
      runtime_probe_model:finalEngine.probe?.model??null,runtime_probe_seconds:finalEngine.probe?.seconds??null,runtime_stopped:stopped,chat_completed:chatCompleted,chat_cancelled:chatCancelled,chat_persisted:chatPersisted,chat_reply_seconds:chatSeconds,
      model_loaded:finalEngine.state==='ready'});
  } catch (error) {await finishSmoke({passed:false,error:String(error),stage});}
}

