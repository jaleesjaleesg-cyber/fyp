import React, {useEffect, useState} from 'react';
import {native, request} from './bridge';

type CatalogEntry = {id: string; name: string; quantization: string; parameters: string; download_bytes: number; memory_bytes: number; summary: string;
  license: string; page: string; installed: boolean; fits_device: boolean; disk_ok: boolean; qualification: {answer_check: string; tool_calls: string}};
type Installed = {name: string; status: string; detail: string; bytes: number; provenance: string};
type Task = {kind: string | null; target: string | null; state: string; bytes_done: number; bytes_total: number; detail: string};
type Overview = {catalog: CatalogEntry[]; recommended: string | null; installed: Installed[]; active_model: string | null; task: Task;
  updates: {checked_at: string | null; results: {name: string; changed: boolean | null}[]};
  discovered: {checked_at: string | null; variants: {name: string; reviewed: boolean}[]}; import_folder: string; source_access: string; read_only?: boolean; catalog_error?: string | null; monitor: {enabled: boolean; paused: boolean; interval_hours: number; next_check: string; error: string | null}};

export function size(bytes: number) {
  const gib = bytes / 1024 ** 3;
  return gib >= 1 ? `${gib.toFixed(1)} GiB` : `${Math.round(bytes / 1024 ** 2)} MiB`;
}
const percent = (done: number, total: number) => total ? Math.min(100, Math.round(done / total * 100)) : 0;
const phaseText: Record<string, string> = {checking: 'Checking space', downloading: 'Downloading', verifying: 'Checking the file',
  extracting: 'Unpacking', recording: 'Recording files', publishing: 'Finishing', verifying_installed: 'Checking installed files'};

export function EngineInstall({onChange}: {onChange: () => void}) {
  return <div className="error" role="alert"><p>The local engine is included with the application, but its files are missing or could not be verified. Reinstall the application to restore them.</p><button className="secondary" onClick={()=>void request('runtime_verify').then(onChange)}>Check again</button></div>;
}

export function Models() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [repository, setRepository] = useState('qwen3-coder-next');
  const [tag, setTag] = useState('q4_K_M');
  const [preview, setPreview] = useState<{entry: CatalogEntry; manifest_sha256: string; source_name: string} | null>(null);
  useEffect(() => {
    let disposed = false; let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {const next = await request<Overview>('models'); if (!disposed) setOverview(next);}
      catch (failure) {if (!disposed) setError(String(failure));}
      if (!disposed) timer = setTimeout(poll, 1200);
    }
    if (native) void poll();
    return () => {disposed = true; clearTimeout(timer);};
  }, []);
  async function act(operation: string, payload?: Record<string, unknown>) {
    setBusy(true); setError(null); setConfirm(null);
    try {await request(operation, payload); setOverview(await request<Overview>('models'));} catch (failure) {setError(String(failure));} finally {setBusy(false);}
  }
  async function setStrict(strict: boolean) {
    await act('settings_set', {source_access: strict ? 'strict_local' : 'on_request'});
  }
  async function review(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError(null); setPreview(null);
    try {setPreview(await request('models_review', {repository, tag}));}
    catch (failure) {setError(String(failure));} finally {setBusy(false);}
  }
  async function pinAndDownload() {
    if (!preview) return;
    setBusy(true); setError(null);
    try {
      await request('models_pin', {repository, tag, manifest_sha256: preview.manifest_sha256});
      await request('models_download', {id: preview.entry.id});
      setPreview(null); setShowAll(true); setOverview(await request<Overview>('models'));
    } catch (failure) {setError(String(failure));} finally {setBusy(false);}
  }
  if (!overview) return null;
  const task = overview.task;
  const running = task.state === 'running';
  const strict = overview.source_access === 'strict_local';
  const recommended = overview.catalog.find(entry => entry.id === overview.recommended);
  const others = overview.catalog.filter(entry => entry.id !== overview.recommended);
  const card = (entry: CatalogEntry, highlight: boolean) => <li key={entry.id} className={'model' + (highlight ? ' recommended' : '')}>
    <div className="model-top"><div>
      <h3>{entry.name}{highlight ? <span className="badge">Recommended for this device</span> : null}</h3>
      <p>{entry.summary}</p>
      <p className="muted">{entry.quantization} · {size(entry.download_bytes)} download · needs about {size(entry.memory_bytes)} memory · {entry.license} ·
        answer check: {entry.qualification.answer_check}{entry.fits_device ? '' : ' · may be too large for this device'}</p>
    </div>
      {entry.installed ? <span className="muted">Installed</span>
        : <button className={highlight ? 'primary' : 'secondary'} disabled={busy || running || strict || !!overview.read_only || !entry.disk_ok}
            title={strict ? 'Strict local mode is on' : !entry.disk_ok ? 'Not enough free space' : undefined}
            onClick={() => void act('models_download', {id: entry.id})}>Download</button>}
    </div></li>;
  return <section className="milestones" aria-labelledby="models-heading">
    <div className="section-head"><h2 id="models-heading">Models</h2>
      <button className="text-button" disabled={busy || running || !!overview.read_only} onClick={() => void act('models_import')}>Add from import folder</button></div>
    {error || overview.catalog_error ? <div className="error" role="alert">{error || overview.catalog_error}</div> : null}
    {running || task.state === 'failed' || task.state === 'cancelled' ? <div className="task" role="status">
      <p className={task.state === 'failed' ? 'job-error' : undefined}>{running ? `${task.kind === 'import' ? 'Adding' : 'Downloading'} ${task.target ?? ''}… ` : ''}{task.detail}</p>
      {running && task.bytes_total ? <progress value={percent(task.bytes_done, task.bytes_total)} max={100} aria-label="Model task progress"/> : null}
      {!running && task.state !== 'complete' ? <button className="text-button" disabled={busy || (strict && task.kind === 'download')} onClick={() => {const entry = overview.catalog.find(e => e.name === task.target); if (task.kind === 'download' && entry) void act('models_download', {id: entry.id}); else if (task.kind === 'import') void act('models_import');}}>Retry task</button> : null}
      {running ? <button className="text-button" onClick={() => void act('models_cancel')}>Cancel</button> : null}
    </div> : task.state === 'complete' && task.detail ? <p className="muted" role="status">{task.detail}</p> : null}
    {overview.installed.length ? <ul className="installed">{overview.installed.map(model => <li key={model.name}>
      <div><strong>{model.name}</strong>{model.name === overview.active_model ? <span className="badge">In use</span> : null}
        <p className="muted">{model.detail} · {size(model.bytes)}</p></div>
      <div className="job-actions">
        {model.name === overview.active_model ? <button className="secondary" disabled={busy} onClick={() => void act('models_unload', {name: model.name})}>Unload</button> : null}
        {model.name !== overview.active_model && !['incomplete', 'checking', 'incompatible'].includes(model.status) ? <button disabled={busy || running} className="secondary" onClick={() => void act('models_use', {name: model.name})}>Use</button> : null}
        {confirm === model.name ? <button className="text-button danger" onClick={() => void act('models_delete', {name: model.name})}>Confirm delete</button>
          : <button className="text-button" disabled={busy || running || !!overview.read_only} onClick={() => setConfirm(model.name)}>Delete</button>}
      </div></li>)}</ul> : <p className="muted">No models installed yet. The recommended one below is a good start.</p>}
    <ul className="catalog">{recommended ? card(recommended, true) : null}{showAll ? others.map(entry => card(entry, false)) : null}</ul>
    {others.length ? <button className="text-button" onClick={() => setShowAll(!showAll)}>{showAll ? 'Show fewer' : `See ${others.length} other options`}</button> : null}
    <div className="source-row">
      <label className="toggle"><input type="checkbox" checked={strict} onChange={event => void setStrict(event.target.checked)}/>
        Strict local mode: never contact model sources (use the import folder instead)</label>
      <div className="job-actions">
        <button className="text-button" disabled={busy || strict} onClick={() => void act('models_check_updates')}>Check for updates</button>
        <button className="text-button" disabled={busy || strict} onClick={() => void act('models_discover')}>Find other versions</button>
      </div>
      {overview.updates.checked_at ? <p className="muted">Updates checked: {overview.updates.results.map(r => `${r.name} ${r.changed === null ? 'unknown' : r.changed ? 'has a newer upstream version (not installed; needs review)' : 'up to date'}`).join(' · ')}</p> : null}
      <form className="variant-form" onSubmit={event => void review(event)} aria-labelledby="variant-heading">
        <h3 id="variant-heading">Choose an official version or quantization</h3>
        <p className="muted">Browse available variants or enter a library model and tag. Review the exact source version, size and quantization before downloading. Each accepted version keeps its own immutable pin.</p>
        {overview.discovered.variants.length ? <label>Available variants<select value="" onChange={event => {const [repo, variant] = event.target.value.split(':'); setRepository(repo); setTag(variant); setPreview(null);}}>
          <option value="" disabled>Choose a variant to review</option>{overview.discovered.variants.map(v => <option key={v.name} value={v.name}>{v.name}</option>)}</select></label> : null}
        <div className="control-grid"><label>Library model<input required pattern="[a-z0-9][a-z0-9._-]{0,63}" value={repository} onChange={event => {setRepository(event.target.value); setPreview(null);}} placeholder="qwen3-coder-next"/></label>
          <label>Version / quantization tag<input required pattern="[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}" value={tag} onChange={event => {setTag(event.target.value); setPreview(null);}} placeholder="q4_K_M"/></label></div>
        <button className="secondary" disabled={busy || strict}>{busy ? 'Checking…' : 'Review this variant'}</button>
        {preview ? <div className="variant-preview" role="status"><p><strong>{preview.source_name}</strong> · {preview.entry.quantization} · {size(preview.entry.download_bytes)} download</p>
          <p className="muted">{preview.entry.license}. Answer and tool compatibility must be checked after download.</p><p className="muted">Immutable manifest: <code>{preview.manifest_sha256}</code></p>
          <button type="button" className="primary" disabled={busy || running || strict || !!overview.read_only} onClick={() => void pinAndDownload()}>Pin and download this version</button></div> : null}
      </form>
      <label className="toggle"><input type="checkbox" checked={overview.monitor.enabled} disabled={busy || (strict && !overview.monitor.enabled)} onChange={event => void act('models_monitor', {enabled: event.target.checked, interval_hours: overview.monitor.interval_hours})}/>Check official sources automatically every {overview.monitor.interval_hours} hours</label>
      {overview.monitor.enabled ? <p className="muted">{overview.monitor.paused ? 'Paused in strict local mode.' : `Next check: ${new Date(overview.monitor.next_check).toLocaleString()}.`} Checks only report changes; installed pins stay unchanged. {overview.monitor.error}</p> : null}
      <p className="muted">Import folder: <code>{overview.import_folder}</code>. Put a complete <code>.gguf</code> file or <code>.fypmodel</code> package folder there. Stable files are detected automatically; “Add from import folder” checks immediately. Originals are preserved.</p>
    </div>
  </section>;
}
