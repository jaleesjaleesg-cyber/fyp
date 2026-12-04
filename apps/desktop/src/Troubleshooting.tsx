import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {buildTroubleshootingChecks} from './troubleshooting_helpers';
import {needsDispatchReconciliation} from './workers_helpers';
import type {DiagnosticCheck, TroubleshootingTargetView} from './troubleshooting_helpers';
import type {
  BrowserStatus,
  ExternalGrantsOverview,
  HarnessRunPage,
  Health,
  ProvidersOverview,
  RuntimeOverview,
  Settings,
  ToolCatalog,
  WorkersOverview,
} from './generated/contracts';

export function Troubleshooting({
  onNavigate,
}: {
  onNavigate: (view: TroubleshootingTargetView) => void;
}) {
  const [checks, setChecks] = useState<DiagnosticCheck[]>(() =>
    buildTroubleshootingChecks({serviceConnected: false}),
  );
  const [busy, setBusy] = useState(false);
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const runDiagnostics = useCallback(async () => {
    if (!native) {
      setChecks(
        buildTroubleshootingChecks({
          serviceConnected: true,
          runtimeState: 'ready',
          activeModel: 'qwen3:1.7b',
          onboardingCompleted: true,
          sourceAccess: 'on_request',
          shellAvailable: true,
          harnessAvailable: true,
          browserAvailable: true,
          providerCount: 0,
          workerCount: 0,
        }),
      );
      setLastCheckedAt(new Date().toLocaleTimeString());
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const [health, settings, runtime, tools, browser, harness, providers, grants, workers] =
        await Promise.all([
          request<Health>('health').catch(() => null),
          request<Settings>('settings').catch(() => null),
          request<RuntimeOverview>('runtime').catch(() => null),
          request<ToolCatalog>('tools').catch(() => null),
          request<BrowserStatus>('browser_status').catch(() => null),
          request<HarnessRunPage>('harness').catch(() => null),
          request<ProvidersOverview>('providers').catch(() => null),
          request<ExternalGrantsOverview>('external_grants').catch(() => null),
          request<WorkersOverview>('workers').catch(() => null),
        ]);

      const shellTool = tools?.tools.find(t => t.name === 'shell.inspect');
      const savedProviders = providers?.providers ?? [];
      const failedProviders = savedProviders.filter(p => p.last_test_status === 'failed').length;
      const nearCapProviders = savedProviders.filter(p => {
        const usedCalls = p.today_usage?.calls_count ?? 0;
        const callCapReached = p.daily_call_limit > 0 && usedCalls >= p.daily_call_limit;
        const spendUsed = p.today_usage?.estimated_cost_usd ?? 0;
        const spendCapReached = p.daily_spend_usd_limit > 0 && spendUsed >= p.daily_spend_usd_limit;
        return callCapReached || spendCapReached;
      }).length;
      const activeGrants = (grants?.grants ?? []).filter(g => g.status === 'active').length;

      const workerList = workers?.workers ?? [];
      const impostorWorkers = workerList.filter(w =>
        ['impostor_detected', 'incompatible'].includes(w.status),
      ).length;
      const uncertainDispatches = (workers?.dispatches ?? []).filter(d =>
        needsDispatchReconciliation(d),
      ).length;
      const heldConflicts = (workers?.changesets ?? []).filter(
        c => c.conflict_status === 'conflict_local_modified' && c.resolution_state === 'pending_review',
      ).length;

      setChecks(
        buildTroubleshootingChecks({
          serviceConnected: Boolean(health),
          runtimeState: runtime?.runtime.state ?? null,
          runtimeDetail: runtime?.runtime.recovery_guidance || runtime?.runtime.detail || null,
          activeModel: runtime?.runtime.probe?.model ?? tools?.model ?? null,
          onboardingCompleted: settings?.onboarding_completed ?? false,
          sourceAccess: settings?.source_access ?? 'on_request',
          shellAvailable: shellTool ? shellTool.available : true,
          shellReason: shellTool?.unavailable_reason ?? null,
          harnessAvailable: harness ? harness.status.available : true,
          harnessReason: harness?.status.reason ?? null,
          browserAvailable: browser ? browser.available : true,
          browserReason: browser?.unavailable_reason ?? null,
          providerCount: savedProviders.length,
          failedProviders,
          nearCapProviders,
          activeExternalGrants: activeGrants,
          workerCount: workerList.filter(w => w.status !== 'revoked').length,
          impostorOrIncompatibleWorkers: impostorWorkers,
          uncertainDispatches,
          heldConflicts,
        }),
      );
      setLastCheckedAt(new Date().toLocaleTimeString());
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void runDiagnostics();
  }, [runDiagnostics]);

  const statusBadge: Record<DiagnosticCheck['status'], {label: string; cls: string}> = {
    ok: {label: 'Ready', cls: 'status-succeeded'},
    attention: {label: 'Needs attention', cls: 'status-needs_approval'},
    blocked: {label: 'Strict local', cls: 'status-running'},
  };

  return (
    <div className="troubleshooting" data-troubleshooting-view>
      <section className="intro compact">
        <p className="kicker">DIAGNOSTICS &amp; RECOVERY</p>
        <h1>Troubleshooting.</h1>
        <p>
          Plain-language readiness checks and step-by-step recovery guides for your local model,
          Linux sandbox, external AI quotas, and remote workers — without leaving the app.
        </p>
      </section>

      {!native ? (
        <div className="notice" role="status">
          This browser preview shows sample readiness checks. Open the desktop app to inspect your
          live system.
        </div>
      ) : null}
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}

      <section className="work-area" aria-labelledby="live-checks-heading">
        <div className="section-head">
          <div>
            <h2 id="live-checks-heading">Live system checks</h2>
            {lastCheckedAt ? (
              <p className="muted" style={{margin: '4px 0 0'}}>
                Checked at {lastCheckedAt}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            className="secondary"
            data-troubleshooting-refresh
            disabled={busy}
            onClick={() => void runDiagnostics()}
          >
            {busy ? 'Checking…' : 'Refresh checks'}
          </button>
        </div>

        <ul className="plain-list troubleshooting-checks" data-troubleshooting-checks>
          {checks.map(check => {
            const badge = statusBadge[check.status];
            return (
              <li
                key={check.id}
                className="troubleshooting-card"
                data-troubleshooting-check={check.id}
                data-check-status={check.status}
              >
                <div className="tool-head">
                  <div>
                    <h3>
                      {check.area}{' '}
                      <span className={'pill ' + badge.cls}>{badge.label}</span>
                    </h3>
                    <p className="troubleshooting-summary">{check.summary}</p>
                    <p className="muted">{check.detail}</p>
                  </div>
                  <button
                    type="button"
                    className="secondary"
                    data-check-action={check.id}
                    onClick={() => onNavigate(check.targetView)}
                  >
                    {check.actionLabel}
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      <section
        className="work-area"
        aria-labelledby="recovery-guides-heading"
        data-troubleshooting-guides
      >
        <div className="section-head">
          <h2 id="recovery-guides-heading">Common fixes &amp; recovery guides</h2>
        </div>

        <details className="troubleshooting-guide" data-guide="local-engine">
          <summary>Local model won’t start, runs out of memory, or replies slowly</summary>
          <div className="guide-body">
            <p>
              <strong>Why it happens:</strong> The selected model may need more free RAM/VRAM than
              is currently available, or the context window is set larger than your hardware fits.
            </p>
            <ol>
              <li>
                Open <strong>Models</strong> and switch to a smaller qualified model (for example{' '}
                <code>qwen3:1.7b</code>) or lower <strong>Context tokens</strong>.
              </li>
              <li>
                If graphics memory is full, switch <strong>Execution mode</strong> from Graphics
                card to Processor (CPU) in Models, then run the answer check again.
              </li>
              <li>
                For completely offline machines, place a verified <code>.gguf</code> file into your
                local import folder shown in Models and click <strong>Import local models</strong>.
              </li>
            </ol>
          </div>
        </details>

        <details className="troubleshooting-guide" data-guide="privacy-mode">
          <summary>Model downloads, web pages, external AI, or cloud workers say “Strict local mode”</summary>
          <div className="guide-body">
            <p>
              <strong>Why it happens:</strong> Either you turned on Strict local mode in Models, or
              you typed <code>/mode local</code> in Chat to immediately cut off all outbound network
              features and revoke active external grants.
            </p>
            <ol>
              <li>
                While Strict local mode is on, all local chat, memory, files, and confined local
                commands continue working offline.
              </li>
              <li>
                To download an official model or authorize a new external or worker request, open{' '}
                <strong>Models</strong>, disable Strict local mode (returning to{' '}
                <em>On-request</em> mode), and approve a fresh scoped grant when needed.
              </li>
            </ol>
          </div>
        </details>

        <details className="troubleshooting-guide" data-guide="linux-sandbox">
          <summary>Linux bubblewrap (bwrap) sandbox, Ubuntu AppArmor, or Firefox sign-in issues</summary>
          <div className="guide-body">
            <p>
              <strong>Why it happens:</strong> Confined shell tools (<code>shell.inspect</code>,{' '}
              <code>shell.run</code>), delegated ACP coding runs, and the isolated browser rely on
              Linux user namespaces via <code>bubblewrap</code> (<code>bwrap</code>).
            </p>
            <ol>
              <li>
                Ensure <code>bubblewrap</code> is installed (for example{' '}
                <code>sudo apt install bubblewrap</code> on Debian/Ubuntu).
              </li>
              <li>
                On Ubuntu 24.04+, if unprivileged user namespaces are restricted by AppArmor and{' '}
                <code>bwrap</code> reports <code>setting up uid map: Permission denied</code>, add
                an AppArmor profile for <code>/usr/bin/bwrap</code> or check{' '}
                <code>kernel.apparmor_restrict_unprivileged_userns</code>.
              </li>
              <li>
                If a site in the isolated browser asks for 2FA, login, or a human verification gate,
                the assistant stops immediately — use <strong>Open sign-in window</strong> in Tools
                to complete login yourself in the dedicated Firefox profile.
              </li>
            </ol>
          </div>
        </details>

        <details className="troubleshooting-guide" data-guide="external-providers">
          <summary>External AI connection fails, hits 429 rate limits, or reaches daily quota</summary>
          <div className="guide-body">
            <p>
              <strong>Why it happens:</strong> External providers enforce per-minute and per-day
              quotas, and this app also enforces your local daily call, token, and USD spend caps
              before any outbound call is sent.
            </p>
            <ol>
              <li>
                <strong>Google Gemini free tier:</strong> Prefer{' '}
                <code>gemini-3.5-flash-lite</code> (up to 500 RPD / 15 RPM) for routine external
                turns; reserve <code>gemini-3.8-flash</code> (20 RPD / 5 RPM) for harder multimodal
                tasks. Paid-only Pro models have <code>0</code> free RPD unless your key uses Paid
                billing.
              </li>
              <li>
                <strong>Anthropic &amp; OpenAI-compatible endpoints:</strong> Verify your API key in
                OS Secret Service (`gnome-keyring` / `kwallet`), check the base endpoint URL, and
                review your <strong>Daily USD spend cap</strong> in Models.
              </li>
              <li>
                <strong>Single explicit key per provider:</strong> Automatic multi-key rotation is
                intentionally never performed so provider terms of service are respected.
              </li>
            </ol>
          </div>
        </details>

        <details className="troubleshooting-guide" data-guide="cloud-workers">
          <summary>Remote cloud/VPS worker refuses connection, shows impostor alert, or pauses on uncertain sync</summary>
          <div className="guide-body">
            <p>
              <strong>Why it happens:</strong> Remote workers verify pinned SSH{' '}
              <code>known_hosts</code> keys, mutual TLS certificates, and machine/DMI identity on
              every connection so a replaced or cloned VM cannot impersonate your worker.
            </p>
            <ol>
              <li>
                <strong>Host key or impostor alert:</strong> If you intentionally rebuilt or resized
                a VM, revoke the old worker profile in <strong>Workers</strong>, inspect the new VM
                host key (`ssh-keyscan` / cloud console serial log), and enroll it fresh.
              </li>
              <li>
                <strong>Uncertain dispatch (`ack_uncertain`):</strong> Click{' '}
                <strong>Reconcile</strong> on the worker card so the supervisor queries the remote
                journal before deciding whether to retry or import artifacts.
              </li>
              <li>
                <strong>VM stopped or unreachable:</strong> Open <strong>Responsibilities</strong>{' '}
                or <strong>Workers</strong> and click <strong>Reclaim locally</strong> to fence off
                late remote results and continue the responsibility on this device.
              </li>
            </ol>
          </div>
        </details>
      </section>
      <footer>Diagnostics read your local supervisor state only; running checks never sends network traffic.</footer>
    </div>
  );
}
