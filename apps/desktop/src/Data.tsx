import React, {useCallback, useEffect, useState} from 'react';
import {native, request} from './bridge';
import {deletionSummary, fileSize, shortDate} from './management';
import {remoteCopiesDisclosure} from './workers_helpers';
import type {DataOverview, ExportResult, ImportSummary, ImportResult, Settings} from './generated/contracts';

const RETENTION = [0, 30, 90, 180, 365];
function newKey(prefix: string) {return prefix + '_' + crypto.randomUUID().replaceAll('-', '');}

export function Data({onOpenProjects}: {onOpenProjects: () => void}) {
  const [overview, setOverview] = useState<DataOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [directory, setDirectory] = useState('');
  const [encryptExport, setEncryptExport] = useState(false);
  const [exportPassphrase, setExportPassphrase] = useState('');
  const [exportPassphraseConfirm, setExportPassphraseConfirm] = useState('');
  const [exported, setExported] = useState<ExportResult | null>(null);
  const [importPath, setImportPath] = useState('');
  const [importPassphrase, setImportPassphrase] = useState('');
  const [summary, setSummary] = useState<ImportSummary | null>(null);
  const [policy, setPolicy] = useState<'review_each' | 'keep_confirmed'>('review_each');
  const [imported, setImported] = useState<ImportResult | null>(null);
  const [confirmBackup, setConfirmBackup] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    if (!native) return;
    try {
      const next = await request<DataOverview>('data_overview');
      setOverview(next); setPollError(null);
      setDirectory(current => current || next.suggested_export_directory);
    } catch (failure) {setPollError(String(failure));}
  }, []);
  useEffect(() => {
    let disposed = false; let timer: ReturnType<typeof setTimeout>;
    async function loop() {await refresh(); if (!disposed) timer = setTimeout(loop, 4000);}
    void loop();
    return () => {disposed = true; clearTimeout(timer);};
  }, [refresh]);

  async function run<T>(operation: string, payload: Record<string, unknown>, done: (value: T) => void) {
    setBusy(true); setError(null); setNotice(null);
    try {done(await request<T>(operation, payload)); void refresh();}
    catch (failure) {setError(String(failure));}
    finally {setBusy(false);}
  }
  const setRetention = (field: 'retention_days_messages' | 'retention_days_events', days: number) =>
    run<Settings>('settings_set', {[field]: days}, () => setNotice(days ? `Saved. Anything older than ${days} days is deleted automatically.` : 'Saved. Nothing is deleted automatically.'));

  return <div className="data">
    <section className="intro compact"><h1>Your data.</h1>
      <p>Take a copy of everything with you, bring it back on another computer, choose what is deleted automatically, and see what has been erased.</p></section>
    {!native ? <div className="notice" role="status">This browser preview shows the interface. Open the desktop app to manage your data.</div> : null}
    {error || pollError ? <div className="error" role="alert">{error || pollError}</div> : null}
    {notice ? <div className="notice" role="status">{notice}</div> : null}

    <section className="data-section" aria-labelledby="export-heading">
      <h2 id="export-heading">Export a copy</h2>
      <p className="muted">One file with your conversations, history, folder records and memory, including what you’ve forgotten or deleted (as records with the text removed). It doesn’t include the app’s permissions, so a copy can’t act on your behalf.</p>
      <div className="notice" data-export-privacy-disclosure>
        <strong>Privacy notice:</strong> Plain JSON exports are saved owner-only (<code>0600</code>) on this computer, but anyone you copy or share the file with can read your conversations and memory unless you protect the export with a passphrase below.
      </div>
      <form onSubmit={event => {
        event.preventDefault();
        if (encryptExport) {
          if (exportPassphrase.length < 8) {setError('Choose a passphrase of at least 8 characters to encrypt this export.'); return;}
          if (exportPassphrase !== exportPassphraseConfirm) {setError('The two passphrases do not match.'); return;}
        }
        void run<ExportResult>('data_export', {directory: directory.trim(), ...(encryptExport ? {passphrase: exportPassphrase} : {})}, value => {
          setExported(value);
          setExportPassphrase('');
          setExportPassphraseConfirm('');
          setNotice(value.encrypted ? 'Passphrase-encrypted export saved.' : 'Export saved.');
        });
      }}>
        <label htmlFor="export-directory">Save to folder</label>
        <div className="add-row"><input id="export-directory" value={directory} onChange={event => setDirectory(event.target.value)}/>
          <button className="primary" disabled={busy || !directory.trim()}>Export</button></div>
        <label className="toggle" style={{marginTop: 6}}>
          <input type="checkbox" data-export-encrypt-toggle checked={encryptExport} onChange={event => {setEncryptExport(event.target.checked); setError(null);}}/>
          Protect export with a passphrase (AES-256-GCM, 8+ characters)
        </label>
        {encryptExport ? <div className="control-grid" style={{margin: '6px 0'}}>
          <label htmlFor="export-passphrase">Export passphrase
            <input id="export-passphrase" data-export-passphrase type="password" minLength={8} maxLength={256} autoComplete="new-password" value={exportPassphrase} placeholder="At least 8 characters" onChange={event => setExportPassphrase(event.target.value)}/>
          </label>
          <label htmlFor="export-passphrase-confirm">Confirm passphrase
            <input id="export-passphrase-confirm" data-export-passphrase-confirm type="password" minLength={8} maxLength={256} autoComplete="new-password" value={exportPassphraseConfirm} placeholder="Repeat passphrase" onChange={event => setExportPassphraseConfirm(event.target.value)}/>
          </label>
        </div> : null}
      </form>
      {exported ? <p className="data-result" data-export-path={exported.path} data-export-encrypted={String(Boolean(exported.encrypted))}>Saved <code>{exported.path}</code> ({exported.encrypted ? 'Passphrase-encrypted archive' : 'Plain JSON archive'}) · {fileSize(exported.byte_size)} · {exported.counts?.conversations ?? 0} conversations, {exported.counts?.facts_active ?? 0} remembered facts.</p> : null}
    </section>

    <section className="data-section" aria-labelledby="import-heading">
      <h2 id="import-heading">Restore or import</h2>
      <p className="muted">Choose an export file. You’ll see what it contains before anything changes. Items you deleted on this computer are never brought back.</p>
      <form onSubmit={event => {event.preventDefault(); setImported(null); void run<ImportSummary>('data_inspect', {path: importPath.trim(), ...(importPassphrase ? {passphrase: importPassphrase} : {})}, setSummary);}}>
        <label htmlFor="import-path">Export file</label>
        <div className="add-row"><input id="import-path" value={importPath} placeholder="/home/you/Documents/personal-assistant-export-….json" onChange={event => {setImportPath(event.target.value); setSummary(null);}}/>
          <button className="secondary" disabled={busy || !importPath.trim()}>Review file</button></div>
        <label htmlFor="import-passphrase">Archive passphrase (only if encrypted)</label>
        <input id="import-passphrase" data-import-passphrase type="password" maxLength={256} autoComplete="off" value={importPassphrase} placeholder="Leave blank for unencrypted .json exports" onChange={event => {setImportPassphrase(event.target.value); setSummary(null);}}/>
      </form>
      {summary ? <div className="import-review" aria-label="Import review" data-import-encrypted={String(Boolean(summary.encrypted))}>
        <p><strong>{summary.mode === 'restore' ? 'Restore into this empty app' : 'Add to what’s already here'}</strong> · exported {shortDate(summary.exported_at)}{summary.same_profile ? ' from this app' : ' from another computer or profile'}{summary.encrypted ? ' · Encrypted archive unlocked' : ''}</p>
        <p>{summary.counts?.conversations ?? 0} conversations, {summary.counts?.sessions ?? 0} history sessions, {summary.counts?.facts_active ?? 0} remembered facts, {summary.counts?.workspaces ?? 0} project {summary.counts?.workspaces === 1 ? 'folder' : 'folders'}.
          {summary.skipped_existing ? ` ${summary.skipped_existing} items are already here and will be skipped.` : ''}
          {summary.skipped_deleted_here ? ` ${summary.skipped_deleted_here} you deleted here will stay deleted.` : ''}</p>
        {summary.confirmed_facts ? <fieldset className="choices-inline"><legend>{summary.confirmed_facts} facts were approved in the export</legend>
          <label className="toggle"><input type="radio" name="fact-policy" checked={policy === 'review_each'} onChange={() => setPolicy('review_each')}/>Let me review them first (they aren’t used until I approve each one)</label>
          <label className="toggle"><input type="radio" name="fact-policy" checked={policy === 'keep_confirmed'} onChange={() => setPolicy('keep_confirmed')}/>Use them right away, as before</label>
        </fieldset> : null}
        <p className="muted">Things the app was about to learn from your messages are paused until you choose Retry in Memory.{summary.workspaces_to_locate?.length ? ` Project folders (${summary.workspaces_to_locate.join(', ')}) stay paused until you confirm where they are on this computer.` : ''}</p>
        <div className="job-actions"><button className="primary" disabled={busy} onClick={() => void run<ImportResult>('data_import',
          {path: summary.path, expected_sha256: summary.file_sha256, fact_policy: policy, idempotency_key: newKey('import'), ...(importPassphrase ? {passphrase: importPassphrase} : {})},
          value => {setImported(value); setSummary(null); setImportPassphrase(''); setNotice('Import finished.');})}>{summary.mode === 'restore' ? 'Restore' : 'Import'}</button>
          <button className="secondary" disabled={busy} onClick={() => setSummary(null)}>Cancel</button></div>
      </div> : null}
      {imported ? <p className="data-result" data-import-id={imported.record.import_id}>Imported {imported.record.counts?.conversations ?? 0} conversations and {imported.record.counts?.sessions ?? 0} sessions.
        {imported.record.counts?.facts_for_review ? ` ${imported.record.counts.facts_for_review} facts are waiting for your review in Memory.` : ''}
        {imported.record.counts?.workspaces ? <> {imported.record.counts.workspaces} project {imported.record.counts.workspaces === 1 ? 'folder needs' : 'folders need'} their location confirmed. <button className="text-button" onClick={onOpenProjects}>Open Projects</button></> : null}</p> : null}
    </section>

    <section className="data-section" aria-labelledby="retention-heading">
      <h2 id="retention-heading">Delete automatically</h2>
      <p className="muted">Old items are erased along with their records and suggestions. Facts you approved are kept.</p>
      {overview?.retention_error ? <p className="job-error" role="alert">{overview.retention_error}</p> : null}
      <div className="retention-grid">
        <label htmlFor="retention-messages">Conversations not used for</label>
        <select id="retention-messages" disabled={busy || !overview} value={overview?.retention_days_messages ?? 0} onChange={event => void setRetention('retention_days_messages', Number(event.target.value))}>
          {RETENTION.map(days => <option key={days} value={days}>{days ? `${days} days` : 'Never delete'}</option>)}</select>
        <label htmlFor="retention-events">Other history (checks and reports) older than</label>
        <select id="retention-events" disabled={busy || !overview} value={overview?.retention_days_events ?? 0} onChange={event => void setRetention('retention_days_events', Number(event.target.value))}>
          {RETENTION.map(days => <option key={days} value={days}>{days ? `${days} days` : 'Never delete'}</option>)}</select>
      </div>
    </section>

    <section className="data-section" aria-labelledby="backups-heading">
      <h2 id="backups-heading">Backups kept by the app</h2>
      <p className="muted">Before an update changes how your data is stored, the app keeps a private copy of it. These copies still contain anything you later deleted.</p>
      {overview?.backups?.length ? <ul className="plain-list backups">{overview.backups.map(backup => <li key={backup.name} data-backup={backup.name}>
        <span>Before an update · {shortDate(backup.created_at)} · {fileSize(backup.byte_size)}</span>
        {confirmBackup === backup.name ? <div className="confirm-box" role="group" aria-label="Confirm deleting this backup" onKeyDown={event => {if (event.key === 'Escape') setConfirmBackup(null);}}>
          <p>Delete this backup? It can’t be recovered.</p>
          <div className="job-actions"><button className="primary" disabled={busy} onClick={() => void run('backup_delete', {name: backup.name}, () => {setConfirmBackup(null); setNotice('Backup deleted.');})}>Delete</button>
            <button className="secondary" onClick={() => setConfirmBackup(null)}>Keep it</button></div></div>
          : <button className="text-button" disabled={busy} onClick={() => setConfirmBackup(backup.name)}>Delete…</button>}
      </li>)}</ul> : <p className="muted">No backups are kept right now.</p>}
      <p className="muted">Database size: {overview ? fileSize(overview.database_bytes) : '…'}.</p>
    </section>

    <section className="data-section" aria-labelledby="deleted-heading">
      <h2 id="deleted-heading">Deleted</h2>
      <p className="muted" data-remote-copies={overview?.remote_copies ?? 'none'}>A record of what was erased. It lists counts only, never the deleted content. {remoteCopiesDisclosure(overview?.remote_copies)}</p>
      {overview?.deletions?.length ? <ul className="plain-list deletions">{overview.deletions.map(record => <li key={record.deletion_id} data-deletion={record.target_id}>
        <span className="muted">{shortDate(record.created_at)}</span> · {deletionSummary(record)}</li>)}</ul>
        : <p className="muted">Nothing has been deleted.</p>}
    </section>
  </div>;
}
