"""Fresh extracted native application smoke test with hidden source and offline namespace."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tarfile

ROOT=Path(__file__).resolve().parents[1]


def main():
    from_installer='--from-installer' in sys.argv
    archive=ROOT/('.local/product/personal-assistant-installer-linux-x86_64.tar.gz' if from_installer else '.local/product/personal-assistant-preview-linux-x86_64.tar.gz')
    run=ROOT/'.local/product/smoke'/secrets.token_hex(8)
    (run/'output/home').mkdir(parents=True)
    with tarfile.open(archive) as tar:tar.extractall(run,filter='data')
    installer_dir=run/'personal-assistant-installer'
    bundle=(installer_dir/'payload/personal-assistant') if from_installer else (run/'personal-assistant')
    manifest=json.loads((bundle/'build-manifest.json').read_text())
    assert all(hashlib.sha256((bundle/p).read_bytes()).hexdigest()==sha for p,sha in manifest.items())
    report_path=run/'output/report.json';profile=run/'output/profile';install_prefix=run/'output/prefix'
    env={k:v for k,v in os.environ.items() if k in {'DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','LANG'}}
    env.update(PATH='/usr/bin:/bin',HOME=str(run/'output/home'),GSETTINGS_BACKEND='memory',LIBGL_ALWAYS_SOFTWARE='1',WEBKIT_DISABLE_DMABUF_RENDERER='1')
    ro_src=installer_dir if from_installer else bundle
    command=['bwrap','--bind','/','/','--tmpfs',str(Path.home()),'--ro-bind',str(ro_src),str(ro_src),'--bind',str(run/'output'),str(run/'output'),
             '--tmpfs','/tmp','--dev','/dev','--unshare-net','--die-with-parent','--chdir',str(ro_src)]
    if Path('/tmp/.X11-unix').exists():command+=['--ro-bind','/tmp/.X11-unix','/tmp/.X11-unix']
    # Supply the verified private runtime/model store read-only when present:
    # the packaged app must start it, get a real answer offline and stop it.
    models=ROOT/'.local/m0/models'
    supply=models.is_dir() and '--no-runtime' not in sys.argv
    runtime_args=['--models-dir',str(models)] if supply else []
    if supply:command+=['--ro-bind',str(models),str(models)]
    auth=env.get('XAUTHORITY')
    if auth and Path(auth).exists() and Path(auth).is_relative_to(Path.home()):command+=['--ro-bind',auth,auth]
    launch_bin=str(install_prefix/'bin/personal-assistant') if from_installer else str(bundle/'bin/fyp-desktop')
    install_step=(f"subprocess.run(['/bin/sh',{str(installer_dir/'install.sh')!r},'install','--prefix',{str(install_prefix)!r},'--state-dir',{str(profile)!r}],check=True,stdout=subprocess.DEVNULL); "
                  f"subprocess.run(['/bin/sh',{str(install_prefix/'bin/personal-assistant-ctl')!r},'verify'],check=True,stdout=subprocess.DEVNULL); ") if from_installer else ""
    check=("import socket,os,json,subprocess; from pathlib import Path; s=socket.socket(); s.settimeout(.5); "
           f"d={{'external_errno':s.connect_ex(('1.1.1.1',443)),'source_hidden':not Path({str(ROOT/'services/supervisor/src')!r}).exists(),'development_python_hidden':not Path({str(ROOT/'.local/dev/venv/bin/python')!r}).exists(),'installed_via_rootless_installer':{from_installer!r}}}; "
           "print(json.dumps(d),flush=True); assert d['external_errno']!=0 and d['source_hidden'] and d['development_python_hidden']; "
           + install_step +
           f"os.execv({launch_bin!r},[{launch_bin!r},'--profile',{str(profile)!r},'--smoke-report',{str(report_path)!r}]+{runtime_args!r})")
    command+=['--','/usr/bin/python3','-c',check]
    report={'started_at_utc':datetime.now(timezone.utc).isoformat(),'from_installer':from_installer,'archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'verified_files':len(manifest)}
    process=None
    with (run/'output/desktop.log').open('w') as log:
        try:
            process=subprocess.Popen(command,env=env,stdout=log,stderr=log,start_new_session=True)
            report['exit_code']=process.wait(timeout=480 if supply else 90)
        except subprocess.TimeoutExpired:report['timed_out']=True
        finally:
            if process:
                try:os.killpg(process.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait()
    lines=(run/'output/desktop.log').read_text().splitlines()
    report['isolation']=json.loads(lines[0]) if lines and lines[0].startswith('{') else None
    report['desktop']=json.loads(report_path.read_text()) if report_path.exists() else None
    report['descriptor_removed']=not (profile/'connection.json').exists()
    required=['native_backend','passed','native_bridge','authenticated_health','event_connection','credential_rotated','identity_persisted',
              'durable_job_completed','job_recovered','cancellation','outbox_acknowledged','hardware_reported','onboarding_settings_persisted',
              'detailed_history_persisted','cross_folder_history','history_artifact_verified',
              'workspace_coverage','workspace_projection_persisted','workspace_foreign_preserved','scoped_retrieval','memory_lifecycle','memory_persisted',
              'ui_memory_controls','ui_reconcile','ui_session_trace',
              'ui_history_delete','projection_scrubbed','ui_data_export','ui_data_import','ui_retention','ui_deletion_log',
              'ui_tool_run','ui_tool_timeout','ui_tool_cancel','tool_invalid_refused','ui_tool_toggle','tool_events_content_free','ui_file_write','ui_file_undo','confined_command','ui_command_stop','ui_activity_trace','ui_web_sites','web_offline_refused','ui_browser','browser_offline_handled',
              'ui_customizations','harness_confined','routing_verified','arbitration_reported',
              'ui_external_providers','external_offline_refused','ui_external_preview','ui_responsibilities','ui_workers','worker_strict_local_refused','ui_worker_diagnostics',
              'ui_global_status_strip','ui_onboarding_disclosure','ui_encrypted_export','ui_anthropic_provider','ui_troubleshooting']
    if supply:required+=['runtime_supplied','runtime_ready','runtime_stopped','chat_completed','chat_cancelled','chat_persisted','context_budget','memory_extraction','ui_conversation_rename','ui_conversation_delete','tool_probe_passed','chat_tool_use','ui_chat_tool_chip','chat_file_approval','ui_reply_trace','delegated_harness_run','ui_attachment_refused','agent_local_run']
    # B306: after the app exits, the deleted report's marker must be gone from
    # every profile database file, every .session file and the export, and the
    # export must be private (owner-only permissions).
    marker=b'smokeDeleteMarker306'
    secret_marker=b'AIzaSySmokeTestKeyB504NeverPersistToSqlite99'
    worker_secret_marker=b'SmokeWorkerSecretB705NeverPersistToSqlite99'
    passphrase_marker=b'SmokePassphraseB902!'
    files=[p for p in profile.glob('canonical.sqlite*') if p.is_file()]
    files+=[p for p in (profile.parent/'workspace-fixture').rglob('.session') if p.is_file()]
    exports=[p for p in (profile.parent/'data-fixture').glob('*.json') if p.is_file()]
    enc_exports=[p for p in exports if p.name.endswith('.enc.json')]
    report['deleted_marker_absent_on_disk']=bool(files) and bool(exports) and not any(marker in p.read_bytes() for p in files+exports)
    report['external_secret_absent_on_disk']=bool(files) and len(exports)>=2 and not any(secret_marker in p.read_bytes() for p in files+exports)
    report['worker_secret_absent_on_disk']=bool(files) and len(exports)>=3 and not any(worker_secret_marker in p.read_bytes() for p in files+exports)
    report['export_passphrase_absent_on_disk']=bool(files) and bool(enc_exports) and not any(passphrase_marker in p.read_bytes() for p in files+exports)
    report['encrypted_export_redacts_plaintext']=bool(enc_exports) and not any(b'favMemMarker82' in p.read_bytes() for p in enc_exports)
    report['export_private']=bool(exports) and all(p.stat().st_mode & 0o077==0 for p in exports)
    report['checked_database_files']=sorted(p.name for p in files if p.name.startswith('canonical'))
    report['models_supplied_read_only']=supply
    report['backend']='source-built fyp-inference included in archive; no Ollama runtime supplied'
    report['passed']=report.get('exit_code')==0 and bool(report['desktop']) and all(report['desktop'].get(key) is True for key in required) and report['descriptor_removed'] \
        and report['deleted_marker_absent_on_disk'] and report['external_secret_absent_on_disk'] and report['worker_secret_absent_on_disk'] \
        and report['export_passphrase_absent_on_disk'] and report['encrypted_export_redacts_plaintext'] and report['export_private']
    report['finished_at_utc']=datetime.now(timezone.utc).isoformat()
    target=ROOT/'docs/development/evidence/m1-desktop-smoke.json'
    for idx,arg in enumerate(sys.argv):
        if arg=='--output' and idx+1<len(sys.argv):
            target=Path(sys.argv[idx+1])
            if not target.is_absolute():target=ROOT/target
    target.write_text(json.dumps(report,indent=2)+'\n')
    if target!=ROOT/'docs/development/evidence/m1-desktop-smoke.json' and supply:
        (ROOT/'docs/development/evidence/m1-desktop-smoke.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'passed':report['passed'],'evidence':str(target),'private_log':str(run/'output/desktop.log')}))
    raise SystemExit(0 if report['passed'] else 1)

if __name__=='__main__':main()
