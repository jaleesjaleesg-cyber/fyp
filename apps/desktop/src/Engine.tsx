import React, {useCallback, useEffect, useState} from 'react';
import {EngineInstall, Models} from './Models';
import {ExternalProviders} from './ExternalProviders';
import {native, request} from './bridge';
import type {RuntimeOverview, RuntimeState, ComputeSettings} from './generated/contracts';

const stateText: Record<RuntimeState, string> = {
  not_installed: 'Not installed', invalid: 'Installation not trusted', stopped: 'Stopped', starting: 'Starting',
  healthy: 'Running · answers not yet checked', probing: 'Checking a real answer', ready: 'Ready',
  degraded: 'Running · cannot answer yet', failed: 'Stopped unexpectedly',
};
const running = new Set<RuntimeState>(['starting', 'healthy', 'probing', 'ready', 'degraded']);

export function bytes(value: number | null | undefined) {
  if (value == null) return 'Not measurable';
  const gib = value / 1024 ** 3;
  return gib >= 1 ? `${gib.toFixed(gib >= 10 ? 0 : 1)} GiB` : `${Math.round(value / 1024 ** 2)} MiB`;
}

export function plainDeviceSummary(hardware: RuntimeOverview['hardware']): string {
  const usableGpu = hardware.accelerators.find(a => a.vendor === 'nvidia' && (a.vram_available_bytes ?? a.vram_bytes ?? 0) >= 4 * 1024 ** 3);
  const gpuPhrase = usableGpu
    ? `${usableGpu.name} graphics card (${bytes(usableGpu.vram_available_bytes ?? usableGpu.vram_bytes)} available)`
    : hardware.accelerators.length
      ? 'graphics card without enough dedicated memory for acceleration'
      : 'no dedicated graphics card';
  const runTarget = hardware.selected_compute === 'gpu'
    ? 'models run on your graphics card'
    : hardware.selected_compute === 'unavailable'
      ? 'GPU-only mode is waiting for a compatible graphics card'
      : 'models run on your processor';
  return `${hardware.logical_cpus} processor threads · ${bytes(hardware.memory_available_bytes)} memory available · ${gpuPhrase} · ${runTarget} · ${bytes(hardware.profile_disk_free_bytes)} free disk space.`;
}

function ComputeControls({overview, onChange}: {overview: RuntimeOverview; onChange: () => void}) {
  const [config, setConfig] = useState<ComputeSettings>(
    overview.compute_settings ?? {mode: 'auto', gpu_layers: -1, context_tokens: 4096, device: 'auto', idle_unload_minutes: 30}
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function save(event: React.FormEvent) {
    event.preventDefault(); setSaving(true); setError(null);
    try {await request('runtime_compute', config); onChange();}
    catch (failure) {setError(String(failure));}
    finally {setSaving(false);}
  }
  const backend = overview.backend as {cuda_compiled?: boolean; devices?: {id: string; name: string; free_bytes: number; total_bytes: number}[]};
  const allocation = overview.execution as {compute?: string; offloaded_layers?: number; total_layers?: number; context_tokens?: number; reason?: string;
    planned_reason?: string; gpu_weight_bytes?: number; host_weight_bytes?: number; estimated_host_weights_bytes?: number} | null;
  return <form className="compute-controls" onSubmit={event => void save(event)} aria-labelledby="compute-heading">
    <h3 id="compute-heading">Where models run</h3>
    <p className="muted">Auto uses a compatible graphics card when memory permits. Explicit GPU mode reports an error if it cannot run. Saving unloads the current model; start the engine and check answers to load it again.</p>
    <div className="control-grid">
      <label>Execution<select value={config.mode} onChange={e => setConfig({...config, mode: e.target.value as ComputeSettings['mode']})}>
        <option value="auto">Auto</option><option value="gpu">GPU</option><option value="cpu">CPU</option></select></label>
      <label>Graphics card<select value={config.device} disabled={config.mode === 'cpu'} onChange={e => setConfig({...config, device: e.target.value})}>
        <option value="auto">Auto</option>{backend.devices?.map(device => <option key={device.id} value={device.id}>{device.name} · {bytes(device.free_bytes)} free</option>)}</select></label>
      <label>GPU layers<input type="number" min={-1} max={1000} required value={config.gpu_layers} disabled={config.mode === 'cpu'} onChange={e => setConfig({...config, gpu_layers: Number(e.target.value)})}/><span className="muted">−1: Auto · 0: CPU · positive: layers on GPU</span></label>
      <label>Context tokens<input type="number" min={512} max={262144} required step={1} value={config.context_tokens} onChange={e => setConfig({...config, context_tokens: Number(e.target.value)})}/><span className="muted">Longer context needs more memory.</span></label>
      <label>Idle unload (minutes)<input type="number" min={0} max={1440} required step={1} value={config.idle_unload_minutes ?? 30} onChange={e => setConfig({...config, idle_unload_minutes: Number(e.target.value)})}/><span className="muted">Frees memory when idle (0 keeps the model loaded).</span></label>
    </div>
    <p className="muted">{backend.cuda_compiled ? 'CUDA kernels included in this build.' : 'This build includes CPU kernels. A CUDA build is required for NVIDIA acceleration.'} Model downloads and imports work with either build.</p>
    {/* Confirmation is the worker's measured weight placement; layer counts and plan figures are assignments and estimates. */}
    {allocation ? <>
      <p className="allocation" role="status">{allocation.compute === 'gpu'
        ? `Worker measured ${bytes(allocation.gpu_weight_bytes)} on GPU, ${bytes(allocation.host_weight_bytes)} in system memory`
        : `Worker measured ${bytes(allocation.host_weight_bytes)} in system memory, none on GPU`} · {allocation.context_tokens} context tokens.{allocation.compute === 'gpu' ? '' : ` ${allocation.reason ?? ''}`}</p>
      <p className="muted">{allocation.offloaded_layers ?? 0} of {allocation.total_layers ?? '?'} layers assigned to GPU.</p>
      {allocation.planned_reason && allocation.planned_reason !== allocation.reason ? <p className="muted">Estimate before loading: {allocation.planned_reason}{allocation.estimated_host_weights_bytes != null ? ` · about ${bytes(allocation.estimated_host_weights_bytes)} expected in system memory` : ''}.</p> : null}
    </> : null}
    {error ? <p className="error" role="alert">{error}</p> : null}
    <button className="secondary" disabled={saving || overview.runtime.state === 'probing'}>{saving ? 'Saving…' : 'Save execution settings'}</button>
  </form>;
}

export function Engine() {
  const [overview, setOverview] = useState<RuntimeOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await request<RuntimeOverview>('runtime');
        if (!disposed) {setOverview(next); setError(null);}
      } catch (failure) {if (!disposed) setError(String(failure));}
      if (!disposed) timer = setTimeout(poll, 1500);
    }
    if (native) void poll();
    return () => {disposed = true; clearTimeout(timer);};
  }, []);
  async function act(operation: string) {
    setBusy(true); setError(null);
    try {await request(operation); setOverview(await request<RuntimeOverview>('runtime'));}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  const refresh = useCallback(() => {void request<RuntimeOverview>('runtime').then(setOverview).catch(() => undefined);}, []);
  const runtime = overview?.runtime;
  const hardware = overview?.hardware;
  const state = runtime?.state;
  return <>
    <section className="intro"><h1>Models and the engine behind your assistant.</h1><p>Everything runs on this device. The native engine is included with the app. Add a verified model and check a real answer before using it.</p></section>
    {error ? <div className="error" role="alert">{error}</div> : null}
    <section className="work-area" aria-labelledby="engine-heading">
      <div className="section-head"><h2 id="engine-heading">Local engine</h2>
        <div className="job-actions">
          {state && (!running.has(state) || runtime?.idle_unloaded) && state !== 'not_installed' && state !== 'invalid' ? <button className="primary" disabled={busy} onClick={() => void act('runtime_start')}>{runtime?.idle_unloaded ? 'Reload model' : 'Start engine'}</button> : null}
          {state && ['healthy', 'ready', 'degraded'].includes(state) ? <button className="secondary" disabled={busy} onClick={() => void act('runtime_probe')}>Check answers</button> : null}
          {state && running.has(state) && !runtime?.idle_unloaded ? <button className="text-button" disabled={busy} onClick={() => void act('runtime_stop')}>Stop</button> : null}
        </div>
      </div>
      {runtime ? <div className="engine-status">
        <p className={'engine-state state-' + runtime.state} role="status"><span className="status-dot" aria-hidden="true"/>{runtime.idle_unloaded ? 'Unloaded while idle · reloads on next message' : stateText[runtime.state]}</p>
        <p className="engine-detail">{runtime.detail}</p>
        {runtime.recovery_guidance ? <div className={runtime.failure_kind === 'out_of_memory' ? 'error' : 'notice'} role="alert">
          <strong>{runtime.failure_kind === 'out_of_memory' ? 'Not enough memory for this configuration: ' : 'Local recovery guidance: '}</strong>
          {runtime.recovery_guidance}
          {runtime.restart_attempts ? ` (Local auto-restart attempts: ${runtime.restart_attempts})` : ''}
        </div> : null}
        <dl className="facts">
          <div><dt>Engine</dt><dd>{runtime.engine === 'fyp-native' ? 'Native engine' : 'Experimental engine'} {runtime.reported_version ?? runtime.pinned_version}{runtime.reported_version ? '' : ' (pinned)'}</dd></div>
          <div><dt>Answer check</dt><dd>{runtime.probe ? `${runtime.probe.passed ? 'Passed' : 'Failed'} with ${runtime.probe.model} in ${runtime.probe.seconds.toFixed(1)} s` : 'Not run yet'}</dd></div>
          <div><dt>Installed models</dt><dd>{runtime.installed_models.length ? runtime.installed_models.join(', ') : 'None yet'}</dd></div>
          <div><dt>Where it runs</dt><dd>This device only{runtime.owned ? ' · managed by this app' : ''}{runtime.idle_unloaded ? ' · idle memory freed' : ''}</dd></div>
          {runtime.arbitration ? <div data-arbitration-state={runtime.arbitration.state}><dt>Priority</dt><dd>{runtime.arbitration.detail}{runtime.arbitration.preemptions_count || runtime.arbitration.deferrals_count ? ` (${runtime.arbitration.preemptions_count} preempted · ${runtime.arbitration.deferrals_count} deferred)` : ''}</dd></div> : null}
        </dl>
      </div> : <div className="empty"><h3>{native ? 'Reading engine status…' : 'Engine status appears in the desktop app.'}</h3></div>}
      {overview ? <ComputeControls key={JSON.stringify(overview.compute_settings)} overview={overview} onChange={refresh}/> : null}
      {state === 'not_installed' || state === 'invalid' ? <EngineInstall onChange={refresh}/> : null}
      {runtime && state !== 'not_installed' ? <button className="text-button" onClick={() => void act('runtime_verify')}>Check engine files</button> : null}
    </section>
    {runtime && state !== 'not_installed' ? <Models/> : null}
    <ExternalProviders/>
    {hardware ? <section className="milestones" aria-labelledby="hardware-heading"><h2 id="hardware-heading">This device</h2>
      <p className="engine-detail">{plainDeviceSummary(hardware)}</p>
      <details className="device-technical">
        <summary className="text-button">Technical hardware details</summary>
        <dl className="facts">
          <div><dt>Processor</dt><dd>{hardware.cpu_model ?? hardware.architecture} · {hardware.logical_cpus} threads</dd></div>
          <div><dt>Memory</dt><dd>{bytes(hardware.memory_available_bytes)} free of {bytes(hardware.memory_total_bytes)}</dd></div>
          <div><dt>Graphics</dt><dd>{hardware.accelerators.length ? hardware.accelerators.map(a => `${a.name} (${bytes(a.vram_available_bytes)} free of ${bytes(a.vram_bytes)})`).join(', ') : 'None detected'}</dd></div>
          <div><dt>Selection note</dt><dd>{hardware.selected_compute === 'gpu' ? 'Graphics card' : hardware.selected_compute === 'unavailable' ? 'Not available (GPU mode)' : 'Processor'} — {hardware.compute_reason}</dd></div>
          <div><dt>Free space</dt><dd>{bytes(hardware.profile_disk_free_bytes)}</dd></div>
        </dl>
      </details></section> : null}
    {overview?.existing.length ? <section className="milestones" aria-labelledby="existing-heading"><h2 id="existing-heading">Other engines on this device</h2>
      <ul className="events">{overview.existing.map(found => <li key={found.endpoint}><span className="event-kind">External engine {found.version ?? ''} — left untouched. {found.reason}</span></li>)}</ul></section> : null}
    <footer>Downloads and optional update checks use official sources. Strict local mode blocks source and external-model traffic. Conversations stay on this device unless you explicitly approve a bounded external-model task.</footer>
  </>;
}

