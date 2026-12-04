import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import type {
  ExternalCommandResult,
  ExternalGrantRecord,
  ExternalGrantsOverview,
  ProviderRecord,
  ProvidersOverview,
  ProviderTestResult,
  Settings,
} from './generated/contracts';

function idKey(prefix: string): string {
  return `${prefix}_${crypto.randomUUID().replaceAll('-', '')}`;
}

function backendLabel(kind: ProviderRecord['credential_backend']): string {
  if (kind === 'os_keyring_secret_service') return 'Computer keyring';
  if (kind === 'profile_vault_0600') return 'Protected local file (0600)';
  return 'Isolated test store';
}

function grantStatusLabel(status: ExternalGrantRecord['status']): string {
  if (status === 'active') return 'Active';
  if (status === 'exhausted') return 'Limit reached';
  if (status === 'revoked') return 'Revoked';
  return 'Expired';
}

export function ExternalProviders() {
  const [overview, setOverview] = useState<ProvidersOverview | null>(null);
  const [grantsOverview, setGrantsOverview] = useState<ExternalGrantsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Beginner-friendly setup state (IDEA-005, B901)
  const [showAddForm, setShowAddForm] = useState(false);
  const [providerKind, setProviderKind] = useState<'gemini' | 'anthropic' | 'openai_compatible'>('gemini');
  const [displayName, setDisplayName] = useState('Google Gemini (Free quota)');
  const [apiKey, setApiKey] = useState('');
  const [customEndpoint, setCustomEndpoint] = useState('');
  const [billingTier, setBillingTier] = useState<'free_quota' | 'paid'>('free_quota');
  const [dailySpendUsdLimit, setDailySpendUsdLimit] = useState(0);
  const [defaultModel, setDefaultModel] = useState('gemini-3.5-flash-lite');
  const [selectedModels, setSelectedModels] = useState<string[]>(['gemini-3.5-flash-lite', 'gemini-3.8-flash']);
  const [customModelId, setCustomModelId] = useState('gpt-4.1-mini');
  const [flashLiteDaily, setFlashLiteDaily] = useState(500);
  const [flash38Daily, setFlash38Daily] = useState(20);
  const [providerDailyCalls, setProviderDailyCalls] = useState(100);
  const [dailyTokenLimit, setDailyTokenLimit] = useState(500000);
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [copiedPortal, setCopiedPortal] = useState(false);

  // Scoped grant creation form (B502)
  const [grantProviderId, setGrantProviderId] = useState<string>('');
  const [grantScopeType, setGrantScopeType] = useState<'turn' | 'job' | 'responsibility'>('turn');
  const [grantScopeId, setGrantScopeId] = useState('');
  const [grantModel, setGrantModel] = useState('gemini-3.5-flash-lite');
  const [grantMaxCalls, setGrantMaxCalls] = useState(1);
  const [grantMinutes, setGrantMinutes] = useState(10);
  const [grantTask, setGrantTask] = useState('');
  const [allowTools, setAllowTools] = useState(false);
  const [allowRetries, setAllowRetries] = useState(false);
  const [allowChildren, setAllowChildren] = useState(false);

  const loadAll = useCallback(async () => {
    const [prov, gr] = await Promise.all([
      request<ProvidersOverview>('providers'),
      request<ExternalGrantsOverview>('external_grants'),
    ]);
    setOverview(prov);
    setGrantsOverview(gr);
    if (prov.providers.length && !grantProviderId) {
      const first = prov.providers[0];
      setGrantProviderId(first.provider_id);
      setGrantModel(first.default_model);
    }
  }, [grantProviderId]);

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const [prov, gr] = await Promise.all([
          request<ProvidersOverview>('providers'),
          request<ExternalGrantsOverview>('external_grants'),
        ]);
        if (!disposed) {
          setOverview(prov);
          setGrantsOverview(gr);
          if (prov.providers.length && !grantProviderId) {
            setGrantProviderId(prov.providers[0].provider_id);
            setGrantModel(prov.providers[0].default_model);
          }
        }
      } catch (failure) {
        if (!disposed) setError(String(failure));
      }
      if (!disposed) timer = setTimeout(poll, 2500);
    }
    void poll();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [grantProviderId]);

  if (!overview) return null;

  const geminiTemplate = overview.templates.find(t => t.provider_kind === 'gemini') ?? overview.templates[0];
  const activeTemplate = overview.templates.find(t => t.provider_kind === providerKind) ?? geminiTemplate;
  const strictLocal = overview.strict_local || Boolean(grantsOverview?.strict_local);
  const providers = overview.providers;
  const grants = grantsOverview?.grants ?? [];
  const activeGrants = grants.filter(g => g.status === 'active');

  function toggleModel(modelId: string) {
    setSelectedModels(prev => {
      const exists = prev.includes(modelId);
      const next = exists ? prev.filter(m => m !== modelId) : [...prev, modelId];
      if (!next.length) return prev;
      if (!next.includes(defaultModel)) setDefaultModel(next[0]);
      return next;
    });
  }

  async function saveConnection(event: React.FormEvent) {
    event.preventDefault();
    if (!apiKey.trim()) {
      setError('Paste an API key first.');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const modelLimits: Record<string, number> = {};
      let allowedList = selectedModels;
      if (providerKind === 'gemini') {
        if (selectedModels.includes('gemini-3.5-flash-lite')) modelLimits['gemini-3.5-flash-lite'] = Math.max(1, flashLiteDaily);
        if (selectedModels.includes('gemini-3.8-flash')) modelLimits['gemini-3.8-flash'] = Math.max(1, flash38Daily);
      } else if (providerKind === 'openai_compatible') {
        const parsedModels = customModelId
          .split(',')
          .map(item => item.trim())
          .filter(Boolean);
        allowedList = parsedModels.length ? parsedModels : ['gpt-4.1-mini'];
      }
      const totalCalls = providerKind === 'gemini'
        ? (Object.values(modelLimits).reduce((a, b) => a + b, 0) || 100)
        : Math.max(1, providerDailyCalls);
      const effectiveDefault = allowedList.includes(defaultModel) ? defaultModel : allowedList[0];
      const saved = await request<ProviderRecord>('provider_save', {
        idempotency_key: idKey('prov_save'),
        provider_kind: providerKind,
        display_name: displayName.trim() || 'External model connection',
        api_key: apiKey.trim(),
        endpoint_url: providerKind === 'openai_compatible' ? customEndpoint.trim() : undefined,
        billing_tier: billingTier,
        store_remote: false,
        timeout_ms: Math.max(1000, Math.min(300000, Math.round(timeoutSeconds * 1000))),
        allowed_models: allowedList,
        default_model: effectiveDefault,
        daily_call_limit: totalCalls,
        daily_token_limit: Math.max(1000, dailyTokenLimit),
        daily_spend_usd_limit: billingTier === 'paid' ? Math.max(0, dailySpendUsdLimit) : 0,
        model_daily_call_limits: modelLimits,
        enabled: true,
      });
      setApiKey('');
      setShowAddForm(false);
      setGrantProviderId(saved.provider_id);
      setGrantModel(saved.default_model);
      await loadAll();
      setNotice(`Saved "${saved.display_name}". Key stored in ${backendLabel(saved.credential_backend)} (fingerprint …${saved.credential_fingerprint.slice(-6)}). Nothing is sent until you run a test or approve a task.`);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function testConnection(provider: ProviderRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<ProviderTestResult>('provider_test', {
        provider_id: provider.provider_id,
        idempotency_key: idKey('prov_test'),
        model: provider.default_model,
      });
      await loadAll();
      if (res.provider.last_test_status === 'passed') {
        setNotice(`Connection check passed on ${res.provider.default_model}: ${res.provider.last_test_detail ?? 'OK'}`);
      } else {
        setError(res.provider.last_test_detail ?? 'Connection check could not reach the provider.');
      }
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function removeConnection(provider: ProviderRecord) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await request('provider_remove', {
        provider_id: provider.provider_id,
        idempotency_key: idKey('prov_rm'),
      });
      await loadAll();
      setNotice(`Removed "${provider.display_name}", wiped its stored key, and revoked any active permissions on it.`);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function createGrant(event: React.FormEvent) {
    event.preventDefault();
    if (!grantProviderId) {
      setError('Connect a provider first.');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await request<ExternalGrantRecord>('external_grant_create', {
        idempotency_key: idKey('ext_grant'),
        provider_id: grantProviderId,
        scope_type: grantScopeType,
        scope_id: grantScopeId.trim() || undefined,
        task_summary: grantTask.trim(),
        allowed_models: [grantModel],
        minutes: Math.max(1, grantMinutes),
        max_calls: Math.max(1, grantMaxCalls),
        allow_tool_results: allowTools,
        allow_retries: allowRetries,
        allow_child_calls: allowChildren,
      });
      setGrantTask('');
      setGrantScopeId('');
      await loadAll();
      setNotice(`Authorized ${created.scope_type} permission (${created.scope_id}) for ${created.allowed_models.join(', ')} — max ${created.max_calls} call(s).`);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function revokeGrant(grantId: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await request('external_grant_revoke', {
        grant_id: grantId,
        idempotency_key: idKey('ext_rev'),
        reason: 'owner_ui_revoke',
      });
      await loadAll();
      setNotice('External permission revoked immediately.');
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function returnToLocalMode() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await request<ExternalCommandResult>('external_command', {
        idempotency_key: idKey('mode_local'),
        command_text: '/mode local',
      });
      await loadAll();
      setNotice(res.summary);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  async function allowOnRequestMode() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await request<Settings>('settings_set', {source_access: 'on_request'});
      await loadAll();
      setNotice('Strict local mode turned off. Chats still run on this device unless you explicitly approve an external task.');
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  const selectedGrantProvider = providers.find(p => p.provider_id === grantProviderId) ?? providers[0] ?? null;

  return (
    <section className="milestones" aria-labelledby="external-providers-heading" data-external-providers>
      <div className="section-head">
        <h2 id="external-providers-heading">Optional external models</h2>
        <div className="job-actions">
          {strictLocal ? (
            <button type="button" className="secondary" data-disable-strict-local disabled={busy} onClick={() => void allowOnRequestMode()}>
              Turn off strict local mode
            </button>
          ) : (
            <button type="button" className="secondary" data-mode-local disabled={busy} onClick={() => void returnToLocalMode()}>
              Return to local-only (/mode local)
            </button>
          )}
          <button
            type="button"
            className={providers.length ? 'secondary' : 'primary'}
            data-provider-toggle-add
            disabled={busy}
            onClick={() => setShowAddForm(open => !open)}
          >
            {showAddForm ? 'Close setup' : providers.length ? 'Add another key' : 'Connect Gemini (free quota)'}
          </button>
        </div>
      </div>

      <p className="muted">
        Your assistant always answers on this device by default. Connecting an external provider never sends chats online automatically, and local errors never fall back to the cloud.
      </p>

      {strictLocal ? (
        <div className="notice" role="status" data-external-strict-banner>
          <strong>Strict local mode is active.</strong> All external model tests, permissions, and calls are blocked until you turn off strict local mode.
        </div>
      ) : null}
      {error ? <div className="error" role="alert" data-external-error>{error}</div> : null}
      {notice ? <div className="notice" role="status" data-external-notice>{notice}</div> : null}

      {showAddForm || !providers.length ? (
        <form className="compute-controls" aria-labelledby="provider-setup-heading" data-provider-form onSubmit={e => void saveConnection(e)}>
          <h3 id="provider-setup-heading">Step-by-step connection setup</h3>

          <div className="control-grid">
            <label>
              1. Choose a provider
              <select
                name="provider_kind"
                data-provider-kind
                value={providerKind}
                onChange={e => {
                  const next = e.target.value as 'gemini' | 'anthropic' | 'openai_compatible';
                  setProviderKind(next);
                  setCopiedPortal(false);
                  if (next === 'gemini') {
                    setDisplayName('Google Gemini (Free quota)');
                    setBillingTier('free_quota');
                    setDailySpendUsdLimit(0);
                    setSelectedModels(['gemini-3.5-flash-lite', 'gemini-3.8-flash']);
                    setDefaultModel('gemini-3.5-flash-lite');
                  } else if (next === 'anthropic') {
                    setDisplayName('Anthropic Claude (Messages API)');
                    setBillingTier('paid');
                    setDailySpendUsdLimit(5);
                    setProviderDailyCalls(100);
                    setSelectedModels(['claude-sonnet-4-5', 'claude-haiku-4-5']);
                    setDefaultModel('claude-sonnet-4-5');
                  } else {
                    setDisplayName('Custom HTTPS model');
                    setBillingTier('paid');
                    setDailySpendUsdLimit(5);
                    setProviderDailyCalls(50);
                    setCustomModelId('gpt-4.1-mini');
                    setSelectedModels(['gpt-4.1-mini']);
                    setDefaultModel('gpt-4.1-mini');
                  }
                }}
              >
                <option value="gemini">Google Gemini (AI Studio — free quota)</option>
                <option value="anthropic">Anthropic Claude (Messages API)</option>
                <option value="openai_compatible">Custom HTTPS endpoint (OpenAI-compatible)</option>
              </select>
            </label>

            <label>
              Connection label
              <input
                name="display_name"
                data-provider-name
                maxLength={120}
                required
                value={displayName}
                onChange={e => setDisplayName(e.target.value)}
              />
            </label>

            <label>
              Billing &amp; quota mode
              <select
                name="billing_tier"
                data-provider-billing-tier
                value={billingTier}
                onChange={e => {
                  const tier = e.target.value as 'free_quota' | 'paid';
                  setBillingTier(tier);
                  if (tier === 'paid' && dailySpendUsdLimit <= 0) setDailySpendUsdLimit(5);
                }}
              >
                <option value="free_quota">Free quota only ($0 spend cap)</option>
                <option value="paid">Paid API billing (with daily USD cap)</option>
              </select>
            </label>

            {providerKind === 'openai_compatible' ? (
              <label>
                HTTPS endpoint address
                <input
                  name="endpoint_url"
                  data-provider-endpoint
                  placeholder="example.com/v1/chat/completions"
                  required
                  value={customEndpoint}
                  onChange={e => setCustomEndpoint(e.target.value)}
                />
                <span className="muted">Must use encrypted HTTPS on a public host.</span>
              </label>
            ) : null}

            <label>
              2. Paste your API key
              <input
                type="password"
                name="api_key"
                data-provider-key
                autoComplete="off"
                spellCheck={false}
                placeholder={
                  providerKind === 'gemini'
                    ? 'Paste your Gemini API key…'
                    : providerKind === 'anthropic'
                      ? 'Paste your Anthropic key (sk-ant-…)…'
                      : 'Paste your API key…'
                }
                required
                value={apiKey}
                onChange={e => setApiKey(e.target.value)}
              />
              <span className="muted">
                Saved only in your computer’s secure keyring — never in chats, logs, or exports.
              </span>
            </label>
          </div>

          {providerKind === 'gemini' ? (
            <div className="notice">
              <strong>Where to get a free Gemini key:</strong> Open <code>aistudio.google.com/apikey</code> in your browser, click <em>Create API key</em>, and paste it above.{' '}
              {native && navigator.clipboard ? (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    void navigator.clipboard.writeText('aistudio.google.com/apikey').then(() => setCopiedPortal(true)).catch(() => undefined);
                  }}
                >
                  {copiedPortal ? 'Copied address' : 'Copy address'}
                </button>
              ) : null}
            </div>
          ) : providerKind === 'anthropic' ? (
            <div className="notice">
              <strong>Where to get an Anthropic key:</strong> Open <code>console.anthropic.com/settings/keys</code> in your browser, create an API key, and paste it above.{' '}
              {native && navigator.clipboard ? (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    void navigator.clipboard.writeText('console.anthropic.com/settings/keys').then(() => setCopiedPortal(true)).catch(() => undefined);
                  }}
                >
                  {copiedPortal ? 'Copied address' : 'Copy address'}
                </button>
              ) : null}
            </div>
          ) : null}

          {activeTemplate ? (
            <dl className="facts" data-provider-disclosure>
              <div>
                <dt>3. Where data goes</dt>
                <dd>
                  <code>{activeTemplate.endpoint_host || 'HTTPS provider host'}</code> · {activeTemplate.residency_region}
                </dd>
              </div>
              <div>
                <dt>Provider storage</dt>
                <dd>{billingTier === 'paid' ? activeTemplate.retention_paid : activeTemplate.retention_free_quota}</dd>
              </div>
            </dl>
          ) : null}

          {providerKind === 'gemini' ? (
            <fieldset>
              <legend>4. Allowed models and daily limits (for this single key)</legend>
              <p className="muted">
                Keys are never rotated automatically. Free Tier rates: 15 RPM · 250K TPM · 500 RPD for Gemini 3.5 Flash-Lite, and 5 RPM · 250K TPM · 20 RPD for Gemini 3.8 Flash (Gemini 4 Argon/Carbon have 0 Free Tier RPD). When a key reaches its daily limit, calls stop cleanly and report the limit.
              </p>
              <div className="control-grid">
                <label className="toggle">
                  <input
                    type="checkbox"
                    name="allow_flash_lite"
                    checked={selectedModels.includes('gemini-3.5-flash-lite')}
                    onChange={() => toggleModel('gemini-3.5-flash-lite')}
                  />
                  Gemini 3.5 Flash-Lite (<code>gemini-3.5-flash-lite</code>)
                </label>
                <label>
                  Flash-Lite calls/day
                  <input
                    type="number"
                    name="flash_lite_daily"
                    data-limit-flash-lite
                    min={1}
                    max={10000}
                    value={flashLiteDaily}
                    onChange={e => setFlashLiteDaily(Number(e.target.value))}
                  />
                </label>
                <label className="toggle">
                  <input
                    type="checkbox"
                    name="allow_flash_38"
                    checked={selectedModels.includes('gemini-3.8-flash')}
                    onChange={() => toggleModel('gemini-3.8-flash')}
                  />
                  Gemini 3.8 Flash (<code>gemini-3.8-flash</code>)
                </label>
                <label>
                  Flash 3.8 calls/day
                  <input
                    type="number"
                    name="flash_38_daily"
                    data-limit-flash-38
                    min={1}
                    max={10000}
                    value={flash38Daily}
                    onChange={e => setFlash38Daily(Number(e.target.value))}
                  />
                </label>
                <label>
                  Default model
                  <select
                    name="default_model"
                    data-provider-default-model
                    value={defaultModel}
                    onChange={e => setDefaultModel(e.target.value)}
                  >
                    {selectedModels.map(m => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                  </select>
                </label>
                <label>
                  Daily token cap
                  <input
                    type="number"
                    name="daily_tokens"
                    min={1000}
                    max={50000000}
                    value={dailyTokenLimit}
                    onChange={e => setDailyTokenLimit(Number(e.target.value))}
                  />
                </label>
                {billingTier === 'paid' ? (
                  <label>
                    Daily spend cap (USD)
                    <input
                      type="number"
                      name="daily_spend_usd"
                      data-provider-spend-cap
                      min={0}
                      max={10000}
                      step="0.25"
                      value={dailySpendUsdLimit}
                      onChange={e => setDailySpendUsdLimit(Number(e.target.value))}
                    />
                  </label>
                ) : null}
                <label>
                  Call timeout (seconds)
                  <input
                    type="number"
                    name="timeout_seconds"
                    min={2}
                    max={300}
                    value={timeoutSeconds}
                    onChange={e => setTimeoutSeconds(Number(e.target.value))}
                  />
                </label>
              </div>
            </fieldset>
          ) : (
            <fieldset>
              <legend>4. Allowed models and daily limits (for this single key)</legend>
              <p className="muted">
                Keys are never rotated automatically. When this connection reaches its daily call, token, or USD spend limit, calls stop cleanly without falling back to another provider.
              </p>
              <div className="control-grid">
                {providerKind === 'anthropic' ? (
                  <>
                    {(activeTemplate?.models ?? []).map(spec => (
                      <label key={spec.id} className="toggle">
                        <input
                          type="checkbox"
                          name={`allow_${spec.id}`}
                          data-allow-model={spec.id}
                          checked={selectedModels.includes(spec.id)}
                          onChange={() => toggleModel(spec.id)}
                        />
                        {spec.label} (<code>{spec.id}</code>)
                      </label>
                    ))}
                    <label>
                      Default model
                      <select
                        name="default_model"
                        data-provider-default-model
                        value={defaultModel}
                        onChange={e => setDefaultModel(e.target.value)}
                      >
                        {selectedModels.map(m => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      </select>
                    </label>
                  </>
                ) : (
                  <label>
                    Allowed model ID(s) (comma-separated, first is default)
                    <input
                      name="custom_models"
                      data-provider-custom-models
                      placeholder="gpt-4.1-mini"
                      required
                      value={customModelId}
                      onChange={e => {
                        setCustomModelId(e.target.value);
                        const first = e.target.value.split(',').map(s => s.trim()).filter(Boolean)[0];
                        if (first) setDefaultModel(first);
                      }}
                    />
                  </label>
                )}
                <label>
                  Daily calls cap
                  <input
                    type="number"
                    name="daily_calls"
                    data-provider-daily-calls
                    min={1}
                    max={100000}
                    value={providerDailyCalls}
                    onChange={e => setProviderDailyCalls(Number(e.target.value))}
                  />
                </label>
                <label>
                  Daily token cap
                  <input
                    type="number"
                    name="daily_tokens"
                    min={1000}
                    max={50000000}
                    value={dailyTokenLimit}
                    onChange={e => setDailyTokenLimit(Number(e.target.value))}
                  />
                </label>
                {billingTier === 'paid' ? (
                  <label>
                    Daily spend cap (USD)
                    <input
                      type="number"
                      name="daily_spend_usd"
                      data-provider-spend-cap
                      min={0}
                      max={10000}
                      step="0.25"
                      value={dailySpendUsdLimit}
                      onChange={e => setDailySpendUsdLimit(Number(e.target.value))}
                    />
                  </label>
                ) : null}
                <label>
                  Call timeout (seconds)
                  <input
                    type="number"
                    name="timeout_seconds"
                    min={2}
                    max={300}
                    value={timeoutSeconds}
                    onChange={e => setTimeoutSeconds(Number(e.target.value))}
                  />
                </label>
              </div>
            </fieldset>
          )}

          <div className="job-actions">
            <button type="submit" className="primary" data-provider-save disabled={busy || !apiKey.trim()}>
              {busy ? 'Saving…' : 'Save connection'}
            </button>
          </div>
        </form>
      ) : null}

      {providers.length ? (
        <ul className="installed" data-saved-providers>
          {providers.map(provider => {
            const flashLiteUsed = provider.today_usage.by_model['gemini-3.5-flash-lite']?.calls_count ?? 0;
            const flash38Used = provider.today_usage.by_model['gemini-3.8-flash']?.calls_count ?? 0;
            const flashLiteCap = provider.model_daily_call_limits['gemini-3.5-flash-lite'];
            const flash38Cap = provider.model_daily_call_limits['gemini-3.8-flash'];
            return (
              <li key={provider.provider_id} data-provider-card={provider.provider_id}>
                <div>
                  <strong>{provider.display_name}</strong>
                  <span className="badge">{provider.billing_tier === 'free_quota' ? 'Free quota' : 'Paid'}</span>
                  <p className="muted">
                    Destination: <code>{provider.endpoint_host}</code> · Server storage: {provider.store_remote ? 'On' : 'Off (store=false)'} · Key in {backendLabel(provider.credential_backend)} (…{provider.credential_fingerprint.slice(-6)})
                  </p>
                  <p className="muted" data-provider-usage>
                    Today ({provider.today_usage.day_utc}): {provider.today_usage.calls_count} / {provider.daily_call_limit} calls · {provider.today_usage.total_tokens.toLocaleString()} / {provider.daily_token_limit.toLocaleString()} tokens
                    {provider.daily_spend_usd_limit > 0
                      ? ` · $${provider.today_usage.estimated_cost_usd.toFixed(4)} / $${provider.daily_spend_usd_limit.toFixed(2)}`
                      : provider.billing_tier === 'paid'
                        ? ` · $${provider.today_usage.estimated_cost_usd.toFixed(4)}`
                        : ''}
                    {flashLiteCap ? ` · Flash-Lite ${flashLiteUsed}/${flashLiteCap}` : ''}
                    {flash38Cap ? ` · Flash 3.8 ${flash38Used}/${flash38Cap}` : ''}
                  </p>
                  {provider.last_test_status ? (
                    <p className={provider.last_test_status === 'passed' ? 'muted' : 'job-error'} data-provider-test-status={provider.last_test_status}>
                      One-call test ({provider.last_test_status}): {provider.last_test_detail}
                    </p>
                  ) : (
                    <p className="muted">Not tested yet. Testing sends one tiny check ("Reply with OK") using 1 call of your quota.</p>
                  )}
                </div>
                <div className="job-actions">
                  <button
                    type="button"
                    className="secondary"
                    data-provider-test
                    disabled={busy || strictLocal}
                    title={strictLocal ? 'Turn off strict local mode first' : undefined}
                    onClick={() => void testConnection(provider)}
                  >
                    Test connection (1 call)
                  </button>
                  <button
                    type="button"
                    className="text-button danger"
                    data-provider-remove
                    disabled={busy}
                    onClick={() => void removeConnection(provider)}
                  >
                    Remove
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}

      {providers.length ? (
        <details className="device-technical" data-external-grants open={activeGrants.length > 0}>
          <summary className="text-button">
            Explicit external permissions ({activeGrants.length} active · {grants.length} recorded)
          </summary>
          <p className="muted">
            Every external permission is tied to one turn, job, or named responsibility, with a model allowlist, call limit, and expiry. You can also type <code>/external grant …</code> or <code>/mode local</code> in Chat.
          </p>

          <form className="compute-controls" aria-labelledby="grant-create-heading" data-grant-form onSubmit={e => void createGrant(e)}>
            <h3 id="grant-create-heading">Authorize a bounded external permission</h3>
            <div className="control-grid">
              <label>
                Connection
                <select
                  name="grant_provider"
                  value={grantProviderId}
                  onChange={e => {
                    const pid = e.target.value;
                    setGrantProviderId(pid);
                    const found = providers.find(p => p.provider_id === pid);
                    if (found) setGrantModel(found.default_model);
                  }}
                >
                  {providers.map(p => (
                    <option key={p.provider_id} value={p.provider_id}>{p.display_name}</option>
                  ))}
                </select>
              </label>

              <label>
                Scope
                <select
                  name="grant_scope_type"
                  data-grant-scope-type
                  value={grantScopeType}
                  onChange={e => setGrantScopeType(e.target.value as 'turn' | 'job' | 'responsibility')}
                >
                  <option value="turn">Single turn</option>
                  <option value="job">Specific job ID</option>
                  <option value="responsibility">Named responsibility</option>
                </select>
              </label>

              {grantScopeType !== 'turn' ? (
                <label>
                  Concrete {grantScopeType} ID
                  <input
                    name="grant_scope_id"
                    data-grant-scope-id
                    placeholder={grantScopeType === 'job' ? 'Job UUID' : 'e.g. resp_daily_digest'}
                    required
                    value={grantScopeId}
                    onChange={e => setGrantScopeId(e.target.value)}
                  />
                </label>
              ) : null}

              <label>
                Allowed model
                <select
                  name="grant_model"
                  data-grant-model
                  value={grantModel}
                  onChange={e => setGrantModel(e.target.value)}
                >
                  {(selectedGrantProvider?.allowed_models ?? ['gemini-3.5-flash-lite']).map(m => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </label>

              <label>
                Max calls
                <input
                  type="number"
                  name="grant_max_calls"
                  data-grant-max-calls
                  min={1}
                  max={100}
                  value={grantMaxCalls}
                  onChange={e => setGrantMaxCalls(Number(e.target.value))}
                />
              </label>

              <label>
                Expires after (minutes)
                <input
                  type="number"
                  name="grant_minutes"
                  data-grant-minutes
                  min={1}
                  max={1440}
                  value={grantMinutes}
                  onChange={e => setGrantMinutes(Number(e.target.value))}
                />
              </label>

              <label>
                Task note (optional)
                <input
                  name="grant_task"
                  data-grant-task
                  maxLength={300}
                  placeholder="What this permission is for"
                  value={grantTask}
                  onChange={e => setGrantTask(e.target.value)}
                />
              </label>
            </div>

            <div className="control-grid">
              <label className="toggle">
                <input type="checkbox" checked={allowTools} onChange={e => setAllowTools(e.target.checked)} />
                Allow tool-result follow-ups
              </label>
              <label className="toggle">
                <input type="checkbox" checked={allowRetries} onChange={e => setAllowRetries(e.target.checked)} />
                Allow retries within call limit
              </label>
              <label className="toggle">
                <input type="checkbox" checked={allowChildren} onChange={e => setAllowChildren(e.target.checked)} />
                Allow delegated child calls
              </label>
            </div>

            <button type="submit" className="secondary" data-grant-submit disabled={busy || strictLocal}>
              Authorize permission
            </button>
          </form>

          {grants.length ? (
            <ul className="installed" data-grant-list>
              {grants.map(grant => (
                <li key={grant.grant_id} data-grant-item={grant.grant_id} data-grant-status={grant.status}>
                  <div>
                    <strong>{grant.scope_type}: <code>{grant.scope_id}</code></strong>
                    <span className="badge">{grantStatusLabel(grant.status)}</span>
                    <p className="muted">
                      {grant.provider_display_name} (<code>{grant.endpoint_host}</code>) · Models: {grant.allowed_models.join(', ')} · Calls: {grant.calls_used}/{grant.max_calls} · Expires {new Date(grant.expires_at).toLocaleTimeString()}
                      {grant.task_summary ? ` · "${grant.task_summary}"` : ''}
                    </p>
                  </div>
                  {grant.status === 'active' ? (
                    <div className="job-actions">
                      <button
                        type="button"
                        className="text-button danger"
                        data-grant-revoke
                        disabled={busy}
                        onClick={() => void revokeGrant(grant.grant_id)}
                      >
                        Revoke
                      </button>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">No external permissions issued yet.</p>
          )}
        </details>
      ) : null}
    </section>
  );
}
