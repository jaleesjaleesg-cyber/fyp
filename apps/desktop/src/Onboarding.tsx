import React, {useCallback, useEffect, useRef, useState} from 'react';
import {native, request} from './bridge';
import {bytes, plainDeviceSummary} from './Engine';
import {size} from './Models';
import type {ConversationDetail, Health, Message, RuntimeOverview, SendResult, Settings} from './generated/contracts';

type CatalogEntry = {
  id: string; name: string; quantization: string; parameters: string;
  download_bytes: number; memory_bytes: number; summary: string;
  license: string; page: string; installed: boolean; fits_device: boolean; disk_ok: boolean;
  qualification: {answer_check: string; tool_calls: string};
};
type Installed = {name: string; status: string; detail: string; bytes: number; provenance: string};
type Task = {kind: string | null; target: string | null; state: string; bytes_done: number; bytes_total: number; detail: string};
type ModelsOverview = {
  catalog: CatalogEntry[]; recommended: string | null; installed: Installed[];
  active_model: string | null; task: Task; import_folder: string; source_access: string;
  read_only?: boolean; catalog_error?: string | null;
};

type StepState = 'pending' | 'active' | 'done' | 'failed' | 'cancelled';

function speedClass(entry: CatalogEntry, gpuActive: boolean): string {
  if (gpuActive) return 'Fast on graphics card';
  if (entry.download_bytes <= 900 * 1024 ** 2) return 'Very fast on processor';
  if (entry.download_bytes <= 1.8 * 1024 ** 3) return 'Responsive on processor';
  return 'Thorough · steadier on processor';
}

function isUsableModelStatus(status: string): boolean {
  return status === 'verified' || status === 'imported' || status === 'changed';
}

function whyChosen(entry: CatalogEntry, isRecommended: boolean): string {
  if (!entry.fits_device) {
    return 'Needs more memory than is currently free on this device.';
  }
  const answerPassed = entry.qualification.answer_check.startsWith('passed');
  const toolsPassed = entry.qualification.tool_calls.startsWith('passed');
  if (isRecommended) {
    return `Chosen for this device because it fits comfortably in memory (${size(entry.memory_bytes)} needed) and ${
      toolsPassed ? 'passed both the native answer and tool checks' : answerPassed ? `answer check ${entry.qualification.answer_check}` : 'fits your available resources'
    }.`;
  }
  return answerPassed
    ? `Fits this device (${entry.qualification.answer_check}).`
    : 'Fits this device; answer check runs during setup.';
}

export function Onboarding({
  settings,
  onSettingsChange,
  onHealthChange,
  onFinishToChat,
  onOpenEngine,
  onOpenMemory,
}: {
  settings: Settings | null;
  onSettingsChange: (next: Settings) => void;
  onHealthChange?: (next: Health) => void;
  onFinishToChat: (conversationId?: string | null) => void;
  onOpenEngine: () => void;
  onOpenMemory?: () => void;
}) {
  const [runtimeView, setRuntimeView] = useState<RuntimeOverview | null>(null);
  const [modelsView, setModelsView] = useState<ModelsOverview | null>(null);
  const [localSettings, setLocalSettings] = useState<Settings | null>(null);
  const [savingLearning, setSavingLearning] = useState(false);
  const savingLearningRef = useRef(false);
  const [assistantName, setAssistantName] = useState(settings?.assistant_name ?? '');
  const [nameSaved, setNameSaved] = useState(false);
  const [selectedModelId, setSelectedModelId] = useState<string | null>(null);
  const [showAlternatives, setShowAlternatives] = useState(false);
  const [runningSetup, setRunningSetup] = useState(false);
  const [activePhase, setActivePhase] = useState<'idle' | 'engine' | 'model' | 'probe' | 'greeting' | 'complete'>('idle');
  const [error, setError] = useState<string | null>(null);
  const [cancelled, setCancelled] = useState(false);
  const [firstConversationId, setFirstConversationId] = useState<string | null>(null);
  const [firstAnswer, setFirstAnswer] = useState<string | null>(null);
  const cancelRef = useRef(false);
  const activeMessageIdRef = useRef<string | null>(null);

  useEffect(() => {
    const incomingName = (localSettings ?? settings)?.assistant_name;
    if (incomingName !== undefined && !runningSetup && !nameSaved) {
      setAssistantName(incomingName ?? '');
    }
  }, [localSettings, settings?.assistant_name, runningSetup, nameSaved]);

  const refreshState = useCallback(async () => {
    if (!native) return;
    try {
      const [rt, md, cfg] = await Promise.all([
        request<RuntimeOverview>('runtime'),
        request<ModelsOverview>('models'),
        request<Settings>('settings'),
      ]);
      setRuntimeView(rt);
      setModelsView(md);
      if (!savingLearningRef.current) {
        setLocalSettings(cfg);
      }
      setSelectedModelId(current => current ?? md.recommended ?? md.catalog[0]?.id ?? null);
    } catch (failure) {
      setError(String(failure));
    }
  }, []);

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      await refreshState();
      if (!disposed) timer = setTimeout(poll, runningSetup ? 600 : 1800);
    }
    if (native) void poll();
    return () => {disposed = true; clearTimeout(timer);};
  }, [refreshState, runningSetup]);

  async function saveName(nameValue: string) {
    const cleaned = nameValue.trim();
    const updated = await request<Settings>('settings_set', {assistant_name: cleaned});
    setLocalSettings(updated);
    onSettingsChange(updated);
    setNameSaved(true);
    return updated;
  }

  async function toggleLearning(enabled: boolean) {
    savingLearningRef.current = true;
    setSavingLearning(true);
    setError(null);
    try {
      const updated = await request<Settings>('settings_set', {
        personal_fact_extraction: enabled ? 'on' : 'off',
      });
      setLocalSettings(updated);
      onSettingsChange(updated);
    } catch (failure) {
      setError(String(failure));
    } finally {
      savingLearningRef.current = false;
      setSavingLearning(false);
    }
  }

  async function skipOnboarding() {
    try {
      const updated = await request<Settings>('settings_set', {
        assistant_name: assistantName.trim(),
        onboarding_completed: true,
      });
      setLocalSettings(updated);
      onSettingsChange(updated);
    } catch {
      // Allow leaving onboarding even if settings write fails.
    }
    onFinishToChat(firstConversationId);
  }

  async function cancelSetup() {
    cancelRef.current = true;
    setCancelled(true);
    try {
      await request('models_cancel');
    } catch {
      // Best-effort cancellation; loop observes cancelRef.current.
    }
    try {
      if (activeMessageIdRef.current) {
        await request('cancel_message', {message_id: activeMessageIdRef.current});
      }
    } catch {
      // Best-effort cancellation; loop observes cancelRef.current.
    }
  }

  async function runOneClickSetup(useImportFolder = false) {
    if (runningSetup) return;
    cancelRef.current = false;
    setCancelled(false);
    setError(null);
    setRunningSetup(true);

    try {
      // Save optional assistant name first.
      const updatedSettings = await saveName(assistantName);
      const displayLabel = updatedSettings.assistant_name || 'your assistant';

      // Step 1: Verify bundled native inference engine.
      setActivePhase('engine');
      const verified = await request<{state: string; detail: string}>('runtime_verify');
      if (verified.state === 'failed' || verified.state === 'not_installed' || verified.state === 'invalid') {
        throw new Error(verified.detail || 'The bundled local engine files could not be verified.');
      }
      if (cancelRef.current) throw new Error('Setup paused. Completed steps are saved on this device.');

      // Step 2: Ensure model is downloaded/imported and selected.
      setActivePhase('model');
      let latestModels = await request<ModelsOverview>('models');
      setModelsView(latestModels);
      const chosenEntry = latestModels.catalog.find(e => e.id === (selectedModelId ?? latestModels.recommended)) ?? latestModels.catalog[0];

      if (latestModels.task.state === 'running') {
        const sameTask = useImportFolder
          ? latestModels.task.kind === 'import'
          : (latestModels.task.kind === 'download' && latestModels.task.target === chosenEntry?.name);
        if (!sameTask) {
          await request('models_cancel');
          const cancelWaitDeadline = Date.now() + 5000;
          while (Date.now() < cancelWaitDeadline && latestModels.task.state === 'running') {
            await new Promise(r => setTimeout(r, 150));
            latestModels = await request<ModelsOverview>('models');
            setModelsView(latestModels);
          }
        }
      }

      let usableInstalled = latestModels.installed.filter(m => isUsableModelStatus(m.status));

      if (useImportFolder) {
        await request('models_import');
      } else if (chosenEntry && !chosenEntry.installed) {
        if (latestModels.source_access === 'strict_local') {
          if (usableInstalled.length === 0) {
            throw new Error(`Strict local mode is on, so ${chosenEntry.name} cannot be downloaded online. Put a model in ${latestModels.import_folder} and click "Set up from import folder", or allow official model downloads.`);
          }
        } else {
          if (!chosenEntry.disk_ok) {
            throw new Error(`Not enough free disk space to download ${chosenEntry.name} (${size(chosenEntry.download_bytes)} needed).`);
          }
          if (!(latestModels.task.state === 'running' && latestModels.task.kind === 'download' && latestModels.task.target === chosenEntry.name)) {
            await request('models_download', {id: chosenEntry.id});
          }
        }
      }

      // Wait for any active download/import task to finish.
      const taskDeadline = Date.now() + 30 * 60 * 1000;
      while (Date.now() < taskDeadline) {
        if (cancelRef.current) throw new Error('Setup paused. You can resume whenever you are ready.');
        latestModels = await request<ModelsOverview>('models');
        setModelsView(latestModels);
        if (latestModels.task.state === 'running') {
          await new Promise(r => setTimeout(r, 400));
          continue;
        }
        if (latestModels.task.state === 'failed') {
          throw new Error(latestModels.task.detail || 'Model preparation could not finish.');
        }
        if (latestModels.task.state === 'cancelled') {
          throw new Error('Model preparation was cancelled. Click Resume setup to continue.');
        }
        break;
      }

      latestModels = await request<ModelsOverview>('models');
      setModelsView(latestModels);
      usableInstalled = latestModels.installed.filter(m => isUsableModelStatus(m.status));
      const chosenUsable = chosenEntry && (chosenEntry.installed || usableInstalled.some(m => m.name === chosenEntry.name));
      const targetModelName = chosenUsable
        ? chosenEntry!.name
        : usableInstalled[0]?.name;
      if (!targetModelName) {
        throw new Error('No verified model is installed yet. Download the recommended model or add a .gguf file to the import folder.');
      }
      let requestedProbe = false;
      if (latestModels.active_model !== targetModelName) {
        await request('models_use', {name: targetModelName});
        requestedProbe = true;
      }
      if (cancelRef.current) throw new Error('Setup paused. Your model is verified and saved.');

      // Step 3: Start engine and run the real answer check.
      setActivePhase('probe');
      let rt = await request<RuntimeOverview>('runtime');
      setRuntimeView(rt);
      const alreadyReadyForTarget = (
        !requestedProbe
        && rt.runtime.state === 'ready'
        && !!rt.runtime.probe?.passed
        && rt.runtime.probe?.model === targetModelName
        && !rt.runtime.idle_unloaded
      );
      if (!alreadyReadyForTarget && !requestedProbe) {
        await request('runtime_probe');
        requestedProbe = true;
      }
      const probeDeadline = Date.now() + 180 * 1000;
      const pollStarted = Date.now();
      let sawProbingOrTarget = alreadyReadyForTarget;
      while (Date.now() < probeDeadline) {
        if (cancelRef.current) {
          await request('runtime_stop');
          throw new Error('Setup paused during engine startup.');
        }
        rt = await request<RuntimeOverview>('runtime');
        setRuntimeView(rt);
        if (rt.runtime.state === 'probing') {
          sawProbingOrTarget = true;
        }
        if (rt.runtime.state === 'ready' && rt.runtime.probe?.passed && rt.runtime.probe?.model === targetModelName) {
          sawProbingOrTarget = true;
          break;
        }
        if (['degraded', 'failed', 'invalid', 'not_installed'].includes(rt.runtime.state)) {
          if (sawProbingOrTarget || Date.now() - pollStarted > 1500 || ['invalid', 'not_installed'].includes(rt.runtime.state)) {
            throw new Error(rt.runtime.recovery_guidance
              ? `${rt.runtime.detail} — ${rt.runtime.recovery_guidance}`
              : rt.runtime.detail || 'The local answer check did not pass.');
          }
        }
        await new Promise(r => setTimeout(r, 350));
      }
      if (rt.runtime.state !== 'ready' || !rt.runtime.probe?.passed || rt.runtime.probe?.model !== targetModelName) {
        throw new Error('Timed out waiting for the local engine answer check.');
      }
      if (cancelRef.current) throw new Error('Setup paused after the engine answer check.');

      // Step 4: Generate the first local answer from the user's assistant.
      setActivePhase('greeting');
      const greetingPrompt = updatedSettings.assistant_name
        ? `Hello! Your name is ${updatedSettings.assistant_name}. Introduce yourself in one short, warm sentence and confirm that you run privately on this device.`
        : 'Hello! Introduce yourself in one short, warm sentence as my local assistant and confirm that you run privately on this device.';
      const sent = await request<SendResult>('send_message', {
        idempotency_key: 'onboard_' + crypto.randomUUID().replaceAll('-', ''),
        conversation_id: null,
        content: greetingPrompt,
      });
      setFirstConversationId(sent.conversation_id);
      activeMessageIdRef.current = sent.assistant_message.message_id;

      const replyDeadline = Date.now() + 120 * 1000;
      let latestMsg: Message = sent.assistant_message;
      while (Date.now() < replyDeadline) {
        if (cancelRef.current) {
          await request('cancel_message', {message_id: sent.assistant_message.message_id});
          throw new Error('Stopped during the first greeting. Click Resume setup to try again.');
        }
        const detail = await request<ConversationDetail>('conversation', {conversation_id: sent.conversation_id});
        latestMsg = detail.messages.at(-1) ?? latestMsg;
        if (latestMsg.content) {
          setFirstAnswer(latestMsg.content);
        }
        if (!['pending', 'streaming', 'cancel_requested'].includes(latestMsg.status)) {
          break;
        }
        await new Promise(r => setTimeout(r, 300));
      }
      activeMessageIdRef.current = null;
      if (latestMsg.status !== 'complete' || !latestMsg.content.trim()) {
        throw new Error(latestMsg.error || 'The assistant could not finish its first local greeting.');
      }
      setFirstAnswer(latestMsg.content);

      const finalSettings = await request<Settings>('settings_set', {
        assistant_name: updatedSettings.assistant_name ?? '',
        onboarding_completed: true,
      });
      onSettingsChange(finalSettings);
      const latestHealth = await request<Health>('health');
      onHealthChange?.(latestHealth);
      setActivePhase('complete');
      void displayLabel;
    } catch (failure) {
      setError(String(failure).replace(/^Error:\s*/, ''));
    } finally {
      activeMessageIdRef.current = null;
      setRunningSetup(false);
    }
  }

  const hardware = runtimeView?.hardware;
  const runtime = runtimeView?.runtime;
  const catalog = modelsView?.catalog ?? [];
  const recommendedId = modelsView?.recommended ?? catalog[0]?.id ?? null;
  const activeChoiceId = selectedModelId ?? recommendedId;
  const chosenModel = catalog.find(entry => entry.id === activeChoiceId) ?? catalog[0] ?? null;
  const otherModels = catalog.filter(entry => entry.id !== chosenModel?.id);
  const gpuActive = hardware?.selected_compute === 'gpu';
  const task = modelsView?.task;
  const taskPercent = task && task.bytes_total ? Math.min(100, Math.round((task.bytes_done / task.bytes_total) * 100)) : 0;

  // Compute truthful step statuses.
  const engineVerified = !!runtime && runtime.state !== 'not_installed' && runtime.state !== 'invalid';
  const modelInstalled = !!(chosenModel?.installed || (modelsView?.installed.some(m => isUsableModelStatus(m.status)) ?? false));
  const engineReady = runtime?.state === 'ready' && !!runtime.probe?.passed;
  const greetingDone = activePhase === 'complete' || (!!firstAnswer && !runningSetup && !error);

  function stepStatus(step: 'engine' | 'model' | 'probe' | 'greeting'): StepState {
    if (step === 'engine') {
      if (activePhase === 'engine' && runningSetup) return 'active';
      if (engineVerified) return 'done';
      if (error && activePhase === 'engine') return cancelled ? 'cancelled' : 'failed';
      return 'pending';
    }
    if (step === 'model') {
      if (activePhase === 'model' && runningSetup) return 'active';
      if (modelInstalled && activePhase !== 'engine') return 'done';
      if (error && activePhase === 'model') return cancelled ? 'cancelled' : 'failed';
      return 'pending';
    }
    if (step === 'probe') {
      if (activePhase === 'probe' && runningSetup) return 'active';
      if (engineReady) return 'done';
      if (error && activePhase === 'probe') return cancelled ? 'cancelled' : 'failed';
      return 'pending';
    }
    if (activePhase === 'greeting' && runningSetup) return 'active';
    if (greetingDone) return 'done';
    if (error && activePhase === 'greeting') return cancelled ? 'cancelled' : 'failed';
    return 'pending';
  }

  const stepBadge: Record<StepState, string> = {
    pending: 'Waiting',
    active: 'In progress',
    done: 'Done',
    failed: 'Needs attention',
    cancelled: 'Paused',
  };

  return <>
    <section className="intro">
      <p className="kicker">PRIVATE LOCAL SETUP</p>
      <h1>Welcome{assistantName.trim() ? ` to ${assistantName.trim()}` : ' to your personal assistant'}.</h1>
      <p>Everything runs on this computer. No account, no cloud API, and no other AI app to install. Set up takes one click and stays entirely on your device.</p>
    </section>

    {!native ? <div className="notice" role="status">This browser preview shows the guided setup flow. Open the desktop app to inspect your device and start your assistant.</div> : null}
    {error ? <div className="error" role="alert">
      <strong>Setup paused: </strong>{error}
      {modelsView?.source_access === 'strict_local' ? <div className="job-actions" style={{marginTop: 8}}>
        <button type="button" className="secondary" onClick={() => void request('settings_set', {source_access: 'on_request'}).then(() => refreshState())}>Allow official model download</button>
        <button type="button" className="secondary" onClick={() => void runOneClickSetup(true)}>Set up from import folder</button>
      </div> : null}
    </div> : null}

    <section className="work-area" aria-labelledby="welcome-name-heading">
      <div className="section-head">
        <h2 id="welcome-name-heading">1. Name your assistant (optional)</h2>
        <button type="button" className="text-button" onClick={() => void skipOnboarding()}>Skip setup for now</button>
      </div>
      <div className="onboarding-card">
        <p className="engine-detail">Give your assistant a name if you like, or leave it blank to use “Personal assistant”. You can change this at any time.</p>
        <div className="name-row">
          <label htmlFor="assistant-name-input" className="visually-hidden">Assistant name</label>
          <input
            id="assistant-name-input"
            type="text"
            maxLength={40}
            value={assistantName}
            disabled={runningSetup}
            placeholder="For example: Aria, Atlas, or leave blank"
            onChange={e => {setAssistantName(e.target.value); setNameSaved(false);}}
          />
          <button
            type="button"
            className="secondary"
            disabled={!native || runningSetup}
            onClick={() => void saveName(assistantName)}
          >
            {nameSaved ? 'Saved' : 'Save name'}
          </button>
        </div>
        <div className="source-row" data-onboarding-learning-disclosure>
          <p className="engine-detail" style={{marginBottom: 8}}>
            <strong>Local memory &amp; privacy choice:</strong> Learning from your messages is <strong>{((localSettings ?? settings)?.personal_fact_extraction ?? 'on') !== 'off' ? 'on by default' : 'currently off'}</strong>. When enabled, only new direct messages you send are checked by the local model on this computer — never sent to external AI services — and any candidate facts stay waiting in Memory until you approve each one.
          </p>
          <label className="toggle">
            <input
              type="checkbox"
              data-onboarding-learning-toggle
              disabled={!native || runningSetup || savingLearning || (native && !localSettings)}
              checked={((localSettings ?? settings)?.personal_fact_extraction ?? 'on') !== 'off'}
              onChange={e => void toggleLearning(e.target.checked)}
            />
            Learn personal facts locally from my messages (always held as proposals until I approve them)
          </label>
          {onOpenMemory ? <button type="button" className="text-button" data-onboarding-open-memory onClick={onOpenMemory}>
            Review or change anytime in Memory
          </button> : null}
        </div>
      </div>
    </section>

    <section className="work-area" aria-labelledby="device-summary-heading">
      <div className="section-head"><h2 id="device-summary-heading">2. Your device in plain language</h2></div>
      {hardware ? <div className="onboarding-card">
        <p className="device-plain" role="status">{plainDeviceSummary(hardware)}</p>
        <details className="device-technical">
          <summary className="text-button">Show technical hardware details</summary>
          <dl className="facts">
            <div><dt>Processor</dt><dd>{hardware.cpu_model ?? hardware.architecture} · {hardware.logical_cpus} threads</dd></div>
            <div><dt>System memory</dt><dd>{bytes(hardware.memory_available_bytes)} free of {bytes(hardware.memory_total_bytes)}</dd></div>
            <div><dt>Graphics</dt><dd>{hardware.accelerators.length ? hardware.accelerators.map(a => `${a.name} (${bytes(a.vram_available_bytes)} free of ${bytes(a.vram_bytes)})`).join(', ') : 'None detected'}</dd></div>
            <div><dt>Execution mode</dt><dd>{hardware.selected_compute === 'gpu' ? 'Graphics card' : hardware.selected_compute === 'unavailable' ? 'Not available (GPU mode)' : 'Processor'} — {hardware.compute_reason}</dd></div>
            <div><dt>Free disk space</dt><dd>{bytes(hardware.profile_disk_free_bytes)}</dd></div>
          </dl>
        </details>
      </div> : <p className="muted">Inspecting this device…</p>}
    </section>

    <section className="work-area" aria-labelledby="recommended-model-heading">
      <div className="section-head">
        <h2 id="recommended-model-heading">3. Recommended model for this device</h2>
        {otherModels.length ? <button type="button" className="text-button" onClick={() => setShowAlternatives(v => !v)}>
          {showAlternatives ? 'Hide other options' : `See ${otherModels.length} other options`}
        </button> : null}
      </div>
      {chosenModel ? <div className="onboarding-card model recommended">
        <div className="model-top">
          <div>
            <h3>
              {chosenModel.name}
              {chosenModel.id === recommendedId ? <span className="badge">Recommended for this device</span> : <span className="badge">Selected</span>}
              {chosenModel.installed ? <span className="badge">Installed</span> : null}
            </h3>
            <p>{chosenModel.summary}</p>
            <p className="muted">
              <strong>Download:</strong> {size(chosenModel.download_bytes)} ·{' '}
              <strong>Memory needed:</strong> about {size(chosenModel.memory_bytes)} ·{' '}
              <strong>Expected speed:</strong> {speedClass(chosenModel, !!gpuActive)} ·{' '}
              <strong>License:</strong> {chosenModel.license}
            </p>
            <p className="muted">{whyChosen(chosenModel, chosenModel.id === recommendedId)}</p>
          </div>
        </div>
      </div> : <p className="muted">Loading qualified model catalog…</p>}

      {showAlternatives && otherModels.length ? <ul className="catalog" aria-label="Alternative models">
        {otherModels.map(entry => <li key={entry.id} className="model">
          <div className="model-top">
            <div>
              <h3>{entry.name}{entry.installed ? <span className="badge">Installed</span> : null}</h3>
              <p>{entry.summary}</p>
              <p className="muted">
                Download: {size(entry.download_bytes)} · Memory needed: about {size(entry.memory_bytes)} · Speed: {speedClass(entry, !!gpuActive)}
                {entry.fits_device ? '' : ' · May exceed available memory'}
              </p>
            </div>
            <button
              type="button"
              className="secondary"
              disabled={runningSetup}
              onClick={() => {setSelectedModelId(entry.id); setShowAlternatives(false); setError(null); setCancelled(false);}}
            >
              Choose {entry.name}
            </button>
          </div>
        </li>)}
      </ul> : null}
    </section>

    <section className="work-area" aria-labelledby="setup-steps-heading">
      <div className="section-head">
        <h2 id="setup-steps-heading">4. One-click local setup</h2>
        <div className="job-actions">
          {runningSetup ? <button type="button" className="secondary" onClick={() => void cancelSetup()}>Cancel setup</button> : null}
          {!runningSetup && !greetingDone ? <button
            type="button"
            className="primary"
            disabled={!native}
            onClick={() => void runOneClickSetup(false)}
          >
            {error || cancelled || modelInstalled ? 'Resume setup' : 'Set up on this device'}
          </button> : null}
          {!runningSetup && modelsView ? <button
            type="button"
            className="text-button"
            disabled={!native}
            onClick={() => void runOneClickSetup(true)}
          >
            Use import folder instead
          </button> : null}
        </div>
      </div>

      <ol className="onboarding-steps" aria-label="Setup steps">
        <li className={'onboarding-step step-' + stepStatus('engine')}>
          <div className="job-top">
            <h3>Step 1 · Verify bundled local engine</h3>
            <span className="badge">{stepBadge[stepStatus('engine')]}</span>
          </div>
          <p className="muted">Checks the cryptographic hashes of the native inference engine included with this app. Stays on this device · under 1 second.</p>
        </li>

        <li className={'onboarding-step step-' + stepStatus('model')}>
          <div className="job-top">
            <h3>Step 2 · Prepare and verify {chosenModel?.name ?? 'model'}</h3>
            <span className="badge">{stepBadge[stepStatus('model')]}</span>
          </div>
          <p className="muted">
            {chosenModel?.installed
              ? `${chosenModel.name} is already verified in your local model library — no download needed.`
              : `Downloads ${chosenModel ? size(chosenModel.download_bytes) : 'the model'} from the official registry (or imports from your local folder) and verifies its SHA-256 digest before use. Resumable if interrupted.`}
          </p>
          {task && task.state === 'running' ? <div className="task" role="status">
            <p>{task.detail}</p>
            {task.bytes_total ? <progress value={taskPercent} max={100} aria-label="Model download progress"/> : null}
          </div> : null}
        </li>

        <li className={'onboarding-step step-' + stepStatus('probe')}>
          <div className="job-top">
            <h3>Step 3 · Start engine and check a real answer</h3>
            <span className="badge">{stepBadge[stepStatus('probe')]}</span>
          </div>
          <p className="muted">Loads the verified model into local memory and runs a real readiness check before opening chat · about 5–15 seconds.</p>
        </li>

        <li className={'onboarding-step step-' + stepStatus('greeting')}>
          <div className="job-top">
            <h3>Step 4 · First answer from {assistantName.trim() || 'your assistant'}</h3>
            <span className="badge">{stepBadge[stepStatus('greeting')]}</span>
          </div>
          <p className="muted">Your assistant replies locally so you can see it working right away. Your messages never leave this computer.</p>
          {firstAnswer ? <div className="first-answer" role="status">
            <p className="message-role">{assistantName.trim() || 'Assistant'} · Local reply</p>
            <p className="message-content">{firstAnswer}</p>
            {!runningSetup ? <div className="job-actions" style={{marginTop: 12}}>
              <button type="button" className="primary" onClick={() => onFinishToChat(firstConversationId)}>Continue in Chat</button>
              <button type="button" className="secondary" onClick={onOpenEngine}>Inspect Models &amp; Engine</button>
            </div> : null}
          </div> : null}
        </li>
      </ol>
    </section>
    <footer>Guided setup is 100% local. Network access is used only if you choose to download a model from the official library.</footer>
  </>;
}
