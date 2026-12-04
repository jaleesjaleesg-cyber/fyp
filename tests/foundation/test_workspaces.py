"""B302 actual filesystem coverage, ownership, crash recovery and API checks."""
from fyp_supervisor.store import SCHEMA_VERSION
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (WorkspaceRegisterRequest,WorkspaceExclusionsRequest,WorkspaceCoverage,WorkspaceProjectionView,
                                 FolderProjection,HistorySessionRequest,SessionActionRequest,identifier)
from fyp_supervisor.api import create_app
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from fyp_supervisor.policy import Caller,PolicyDenied
from fyp_supervisor.projections import directory,write_projection


@pytest.fixture
def workspace(tmp_path):
    root=tmp_path/'work';root.mkdir()
    store=Store(tmp_path/'private/state.sqlite')
    manager=Workspaces(store,batch_size=8,reconcile_interval=3600)
    caller=Caller(store.identity['user_id'],'direct_ui')
    yield root,store,manager,caller
    manager.close();store.close()


def register(root,manager,caller,**kw):
    return manager.register(caller,WorkspaceRegisterRequest(name='Workspace',root_path=str(root),**kw))['project_id']


def settled(manager,caller,project,passes=2000):
    for _ in range(passes):
        manager.step();value=manager.coverage(caller,project)
        if value['registration_state'] in {'ready','error'} and value['pending_count']==0:
            return value
    raise AssertionError(value)


def test_nested_tree_coverage_schema_and_empty_history(workspace):
    root,store,manager,caller=workspace
    for path in ['a','a/b','a/c','empty','node_modules/deep','.git/objects','secrets/keys','dist/out']:
        (root/path).mkdir(parents=True,exist_ok=True)
    project=register(root,manager,caller)
    initial=manager.coverage(caller,project)
    assert initial['registration_state']=='scanning' and initial['scan_pending_count']==1
    result=settled(manager,caller,project)
    WorkspaceCoverage.model_validate(result,strict=False)
    assert result['registration_state']=='ready' and result['eligible_count']==5
    assert result['projected_current_count']==5 and result['excluded_count']==4
    for path in ['.','a','a/b','a/c','empty']:
        file=root/path/'.session';data=json.loads(file.read_text())
        FolderProjection.model_validate(data)
        assert data['recent_sessions']==[] and data['open_items']==[] and data['summary']==''
        assert file.stat().st_mode & 0o777==0o600
    assert not (root/'node_modules/.session').exists()
    assert not (root/'.git/.session').exists()
    assert store.db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
    before={f['folder_id']:f['projection_revision'] for f in result['folders']}
    manager.rescan(caller,project);again=settled(manager,caller,project)
    assert {f['folder_id']:f['projection_revision'] for f in again['folders']}==before


def test_committed_history_and_projection_outbox_are_one_transaction(workspace):
    root,store,manager,caller=workspace
    (root/'one').mkdir();(root/'two').mkdir();(root/'untouched').mkdir()
    project=register(root,manager,caller);coverage=settled(manager,caller,project)
    ids={f['relative_path']:f['folder_id'] for f in coverage['folders']}
    history=manager.history
    session=history.create(caller,HistorySessionRequest(title='Two folders',project_id=project,folder_ids=[ids['one'],ids['two']]))['session_id']
    before=store.db.execute('SELECT count(*) FROM projection_outbox').fetchone()[0]
    with pytest.raises(RuntimeError):
        with store.transaction():
            history.record(caller,SessionActionRequest(idempotency_key='rollback_01',session_id=session,tool_identity='owner.report',target_paths=['one'],status='failed',open_item='Do not persist'))
            raise RuntimeError('transaction crash')
    assert store.db.execute('SELECT count(*) FROM projection_outbox').fetchone()[0]==before
    history.record(caller,SessionActionRequest(idempotency_key='good_record_01',session_id=session,tool_identity='owner.report',target_paths=['one','two'],status='failed',open_item='Retry the report',result_summary='Attempt failed'))
    assert json.loads((root/'one/.session').read_text())['recent_sessions']==[]  # DB committed; disk still pending.
    pending=store.db.execute("SELECT count(*) FROM projection_outbox WHERE state='pending'").fetchone()[0]
    assert pending==3  # one, two and the common root, latest revisions only.
    manager.step()
    one=json.loads((root/'one/.session').read_text());ancestor=json.loads((root/'.session').read_text())
    assert one['recent_sessions'][0]['outcome']=='failed' and one['open_items'][0]['text']=='Retry the report'
    assert one['recent_sessions'][0]['session_id']=='session_'+session
    assert ancestor['open_items']==[] and 'Attempt failed' not in ancestor['summary']
    assert json.loads((root/'untouched/.session').read_text())['recent_sessions']==[]


def test_foreign_external_edit_special_and_hardlinked_metadata_preserved(workspace,tmp_path):
    root,store,manager,caller=workspace
    for path in ['foreign','edited','linked','fifo']:(root/path).mkdir()
    (root/'foreign/.session').write_text('owner control file: never replace')
    external=tmp_path/'outside';external.write_text('outside marker')
    (root/'linked/.session').symlink_to(external)
    os.mkfifo(root/'fifo/.session')
    project=register(root,manager,caller);result=settled(manager,caller,project)
    assert result['conflict_or_foreign_count']==3
    assert (root/'foreign/.session').read_text()=='owner control file: never replace'
    assert external.read_text()=='outside marker' and (root/'linked/.session').is_symlink()
    (root/'edited/.session').write_text('external edited content')
    manager.rescan(caller,project);result=settled(manager,caller,project)
    assert result['conflict_or_foreign_count']==4
    assert (root/'edited/.session').read_text()=='external edited content'
    # A shared inode must not be treated as our private owned metadata.
    (root/'hard').mkdir();os.link(external,root/'hard/.session')
    manager.rescan(caller,project);result=settled(manager,caller,project)
    assert result['conflict_or_foreign_count']==5 and external.read_text()=='outside marker'


def test_read_only_shadow_and_permission_recovery_without_chmod(workspace):
    root,store,manager,caller=workspace
    (root/'readonly/child').mkdir(parents=True);(root/'readonly').chmod(0o555)
    try:
        project=register(root,manager,caller);result=settled(manager,caller,project)
        assert result['read_only_count']==1
        assert not (root/'readonly/.session').exists()
        assert (root/'readonly/child/.session').is_file()  # Read-only parent still enumerated.
        folder=next(f for f in result['folders'] if f['relative_path']=='readonly')
        view=manager.projection(caller,folder['folder_id']);WorkspaceProjectionView.model_validate(view,strict=False)
        assert view['projection_status']=='shadow_only' and view['projection']['recent_sessions']==[]
        assert root.joinpath('readonly').stat().st_mode & 0o777==0o555
        (root/'readonly').chmod(0o755)
        manager.rescan(caller,project);result=settled(manager,caller,project)
        assert result['read_only_count']==0 and (root/'readonly/.session').exists()
    finally: (root/'readonly').chmod(0o755)


def test_symlink_alias_escape_and_root_replacement_cannot_write_outside(workspace,tmp_path):
    root,store,manager,caller=workspace
    outside=tmp_path/'outside';outside.mkdir();(outside/'.session').write_text('outside')
    (root/'escape').symlink_to(outside,target_is_directory=True)
    project=register(root,manager,caller);result=settled(manager,caller,project)
    assert result['excluded_count']==1 and (outside/'.session').read_text()=='outside'
    with pytest.raises(OSError): register(root/'escape',manager,caller)
    moved=root.with_name('moved');root.rename(moved);root.mkdir();(root/'.session').write_text('replacement root')
    manager.rescan(caller,project);result=settled(manager,caller,project)
    assert result['registration_state']=='error' and 'identity changed' in result['last_error']
    assert (root/'.session').read_text()=='replacement root'
    with pytest.raises(ValueError,match='identity'): register(root,manager,caller)


def test_nested_root_takes_ownership_without_parent_leaks(workspace):
    root,store,manager,caller=workspace
    (root/'nested/inner').mkdir(parents=True)
    parent=register(root,manager,caller);settled(manager,caller,parent)
    child=register(root/'nested',manager,caller);result=settled(manager,caller,child)
    assert result['projected_current_count']==2 and result['conflict_or_foreign_count']==0
    assert json.loads((root/'nested/.session').read_text())['project_id']=='project_'+child
    manager.rescan(caller,parent);old=settled(manager,caller,parent)
    assert next(f for f in old['folders'] if f['relative_path']=='nested')['status']=='excluded'
    assert json.loads((root/'nested/inner/.session').read_text())['project_id']=='project_'+child


def test_incremental_scan_large_directory_restarts_and_pages(workspace):
    root,store,manager,caller=workspace
    for n in range(240):(root/f'd{n:03}').mkdir()
    project=register(root,manager,caller)
    manager.step();first=manager.coverage(caller,project)
    assert first['registration_state']=='scanning' and first['total_discovered']<241
    manager.close()
    resumed=Workspaces(store,batch_size=32,reconcile_interval=3600)
    try:
        result=settled(resumed,caller,project)
        assert result['eligible_count']==241 and result['projected_current_count']==241
        assert result['has_more_folders'] and len(result['folders'])==200
        second=resumed.coverage(caller,project,offset=200)
        assert len(second['folders'])==41 and not second['has_more_folders']
        assert not ({f['folder_id'] for f in result['folders']} & {f['folder_id'] for f in second['folders']})
        assert len(list(root.rglob('.session')))==241
    finally:resumed.close()


def test_exclusions_are_explicit_and_protected_defaults_cannot_be_disabled(workspace):
    root,store,manager,caller=workspace
    for path in ['keep','custom','dist','secrets']:(root/path).mkdir()
    project=register(root,manager,caller,custom_exclusions=['custom'])
    result=settled(manager,caller,project)
    assert result['eligible_count']==2 and result['excluded_count']==3
    manager.exclusions(caller,project,WorkspaceExclusionsRequest(custom_exclusions=['keep'],disabled_default_exclusions=['dist']))
    result=settled(manager,caller,project)
    assert (root/'dist/.session').exists() and (root/'custom/.session').exists()
    assert next(f for f in result['folders'] if f['relative_path']=='keep')['status']=='excluded'
    with pytest.raises(ValueError):manager.exclusions(caller,project,WorkspaceExclusionsRequest(disabled_default_exclusions=['secrets']))
    assert not (root/'secrets/.session').exists()


def test_watcher_discovers_additions_and_pause_stops_new_writes(workspace):
    root,store,manager,caller=workspace
    manager.reconcile_interval=.05;manager.poll_interval=.01
    project=register(root,manager,caller);settled(manager,caller,project)
    manager.start();(root/'new/deeper').mkdir(parents=True)
    end=time.monotonic()+5
    while not (root/'new/deeper/.session').exists() and time.monotonic()<end:time.sleep(.02)
    assert (root/'new/deeper/.session').exists()
    manager.pause(caller,project,True);(root/'paused').mkdir();time.sleep(.1)
    assert not (root/'paused/.session').exists()
    manager.pause(caller,project,False)
    end=time.monotonic()+5
    while not (root/'paused/.session').exists() and time.monotonic()<end:time.sleep(.02)
    assert (root/'paused/.session').exists()


def test_copy_and_changed_folder_inode_require_reconciliation(workspace):
    root,store,manager,caller=workspace
    (root/'original').mkdir();project=register(root,manager,caller);first=settled(manager,caller,project)
    old=next(f for f in first['folders'] if f['relative_path']=='original')
    shutil.copytree(root/'original',root/'copy')
    manager.rescan(caller,project);result=settled(manager,caller,project)
    copy=next(f for f in result['folders'] if f['relative_path']=='copy')
    assert copy['status']=='reconcile_needed' and copy['conflict_source_folder_id']==old['folder_id']
    assert json.loads((root/'copy/.session').read_text())['folder_id']=='folder_'+old['folder_id']
    (root/'original').rename(root/'renamed');(root/'original').mkdir()
    manager.rescan(caller,project);result=settled(manager,caller,project)
    assert next(f for f in result['folders'] if f['relative_path']=='original')['status']=='reconcile_needed'


def test_projector_rechecks_external_edit_before_publication(workspace):
    root,store,manager,caller=workspace
    project=register(root,manager,caller);settled(manager,caller,project)
    old=(root/'.session').read_bytes()
    with directory(root) as fd:
        def edit(fd):(root/'.session').write_text('changed during preparation')
        with pytest.raises(ValueError,match='changed'):
            write_projection(fd,b'new data',accepted_hashes={hashlib.sha256(old).hexdigest()},before_publish=edit)
    assert (root/'.session').read_text()=='changed during preparation'
    assert not list(root.glob('.fyp-session-*.tmp'))


def test_actual_process_exit_after_publish_recovers_same_revision(tmp_path):
    root=tmp_path/'work';root.mkdir();db=tmp_path/'private/state.sqlite'
    code='''import os,sys
from pathlib import Path
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from fyp_supervisor.policy import Caller
from fyp_contracts.models import WorkspaceRegisterRequest
s=Store(Path(sys.argv[1]));c=Caller(s.identity['user_id'],'direct_ui')
w=Workspaces(s,after_publish=lambda folder:os._exit(73))
w.register(c,WorkspaceRegisterRequest(name='Crash',root_path=sys.argv[2]));w.step()
'''
    child=subprocess.run([sys.executable,'-c',code,str(db),str(root)],timeout=10)
    assert child.returncode==73 and (root/'.session').is_file()
    before=(root/'.session').read_bytes();store=Store(db);manager=Workspaces(store)
    try:
        caller=Caller(store.identity['user_id'],'direct_ui');project=store.db.execute('SELECT project_id FROM workspace_projects').fetchone()[0]
        value=settled(manager,caller,project)
        assert value['projected_current_count']==1
        assert (root/'.session').read_bytes()==before
        assert store.db.execute("SELECT count(*) FROM projection_outbox WHERE state='writing'").fetchone()[0]==0
        assert store.db.execute('PRAGMA foreign_key_check').fetchall()==[]
    finally:manager.close();store.close()


def test_vcs_exclusion_requires_explicit_opt_in_and_is_idempotent(workspace):
    root,store,manager,caller=workspace
    (root/'.git/info').mkdir(parents=True);exclude=root/'.git/info/exclude';exclude.write_text('# keep\n')
    project=register(root,manager,caller);settled(manager,caller,project)
    assert exclude.read_text()=='# keep\n'
    manager.exclusions(caller,project,WorkspaceExclusionsRequest(configure_vcs_exclude=True))
    once=exclude.read_text();assert once.startswith('# keep\n') and '\n.session\n' in once
    manager.exclusions(caller,project,WorkspaceExclusionsRequest(configure_vcs_exclude=True))
    assert exclude.read_text()==once
    assert not (root/'.git/.session').exists()


def test_api_authority_strict_input_shadow_and_coverage(tmp_path):
    root=tmp_path/'api-work';root.mkdir();store=Store(tmp_path/'private/state.sqlite')
    with TestClient(create_app(store,'secret'),base_url='http://127.0.0.1') as client:
        assert client.get('/v1/workspaces').status_code==401
        client.headers['Authorization']='Bearer secret'
        assert client.post('/v1/workspaces',json={'name':'Work','root_path':str(root),'grant':True}).status_code==422
        response=client.post('/v1/workspaces',json={'name':'Work','root_path':str(root)})
        assert response.status_code==202,response.text
        project=response.json()['project_id'];end=time.monotonic()+5
        while time.monotonic()<end:
            value=client.get('/v1/workspaces/'+project).json()
            if value['projected_current_count']==1:break
            time.sleep(.05)
        WorkspaceCoverage.model_validate(value,strict=False)
        assert value['projected_current_count']==1
        view=client.get('/v1/folders/'+value['folders'][0]['folder_id']+'/projection')
        WorkspaceProjectionView.model_validate(view.json(),strict=False)
        assert client.get('/v1/workspaces/'+project+'?limit=0').status_code==422
        assert client.post('/v1/workspaces/'+project+'/control',json={'paused':True}).json()['registration_state']=='paused'
    manager=Workspaces(store)
    try:
        for caller in [Caller(store.identity['user_id'],'model'),Caller(identifier(),'direct_ui')]:
            with pytest.raises(PolicyDenied):manager.list(caller)
            with pytest.raises(PolicyDenied):register(root,manager,caller)
        with pytest.raises(ValueError):register(store.path.parent,manager,Caller(store.identity['user_id'],'direct_ui'))
    finally:manager.close();store.close()


def test_existing_logical_project_promotes_without_losing_history(workspace):
    root,store,manager,caller=workspace;(root/'existing').mkdir()
    history=manager.history;project=history.project(caller,'Prior history')['project_id']
    folder=history.folder(caller,project,'existing')['folder_id']
    session=history.create(caller,HistorySessionRequest(title='Before registration',project_id=project,folder_ids=[folder]))['session_id']
    registered=register(root,manager,caller,project_id=project)
    assert registered==project
    result=settled(manager,caller,project)
    assert next(f for f in result['folders'] if f['relative_path']=='existing')['folder_id']==folder
    assert json.loads((root/'existing/.session').read_text())['recent_sessions'][0]['session_id']=='session_'+session


def test_actual_exit_before_publication_recovers_staged_bytes(tmp_path):
    root=tmp_path/'work';root.mkdir();db=tmp_path/'private/state.sqlite'
    code='''import os,sys
from pathlib import Path
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from fyp_supervisor.policy import Caller
from fyp_contracts.models import WorkspaceRegisterRequest
s=Store(Path(sys.argv[1]));c=Caller(s.identity['user_id'],'direct_ui')
w=Workspaces(s,before_publish=lambda fd:os._exit(74))
w.register(c,WorkspaceRegisterRequest(name='Crash before publication',root_path=sys.argv[2]));w.step()
'''
    child=subprocess.run([sys.executable,'-c',code,str(db),str(root)],timeout=10)
    assert child.returncode==74 and not (root/'.session').exists()
    stages=list(root.glob('.fyp-session-*.tmp'));assert len(stages)==1
    staged=stages[0].read_bytes();store=Store(db);manager=Workspaces(store)
    try:
        caller=Caller(store.identity['user_id'],'direct_ui');project=store.db.execute('SELECT project_id FROM workspace_projects').fetchone()[0]
        result=settled(manager,caller,project)
        assert result['projected_current_count']==1 and (root/'.session').read_bytes()==staged
        assert not list(root.glob('.fyp-session-*.tmp'))
    finally:manager.close();store.close()


def test_failed_vcs_opt_in_is_visible_and_pauses_projection(workspace):
    root,store,manager,caller=workspace
    with pytest.raises(ValueError,match='paused'):register(root,manager,caller,configure_vcs_exclude=True)
    value=manager.list(caller)['workspaces'][0]
    assert value['registration_state']=='paused' and 'VCS exclusion' in value['last_error']
    manager.step();assert not (root/'.session').exists()


def test_v3_to_v4_migration_preserves_projection_rows_and_foreign_keys(tmp_path):
    from fyp_supervisor.store import MIGRATION,MIGRATION_2,MIGRATION_3,CHECKSUM,CHECKSUM_2,CHECKSUM_3
    import sqlite3
    path=tmp_path/'old.sqlite'
    with sqlite3.connect(path) as db:
        db.executescript(MIGRATION+MIGRATION_2+MIGRATION_3)
        db.executemany('INSERT INTO metadata VALUES (?,?)',[('migration_1_sha256',CHECKSUM),('migration_2_sha256',CHECKSUM_2),('migration_3_sha256',CHECKSUM_3)])
        db.execute('PRAGMA user_version=3')
        user,machine,project,folder=[identifier() for _ in range(4)]
        db.executemany('INSERT INTO metadata VALUES (?,?)',[('user_id',user),('machine_id',machine)])
        db.execute('INSERT INTO users VALUES (?)',(user,));db.execute('INSERT INTO machines VALUES (?,?)',(machine,user))
        db.execute('INSERT INTO projects VALUES (?,?,?)',(project,user,'Retained'))
        db.execute("INSERT INTO folders(id,project_id,relative_path,created_at,updated_at) VALUES (?,?,'.',?,?)",(folder,project,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z'))
        db.execute("INSERT INTO projection_outbox(project_id,folder_id,target_revision,payload_json,payload_sha256,created_at,updated_at) VALUES (?,?,1,?,?,?,?)",(project,folder,'retained-v3-payload','a'*64,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z'))
    store=Store(path)
    try:
        assert store.db.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION
        assert store.db.execute('SELECT payload_json FROM projection_outbox').fetchone()[0]=='retained-v3-payload'
        assert store.db.execute('PRAGMA foreign_key_check').fetchall()==[]
        backup=next(tmp_path.glob('old.sqlite.before-v4-*'))
        with sqlite3.connect(backup) as db:assert db.execute('PRAGMA user_version').fetchone()[0]==3
    finally:store.close()


def test_real_read_only_mount_is_reported_as_shadow(tmp_path):
    if not shutil.which('bwrap'):pytest.skip('bwrap unavailable')
    root=tmp_path/'readonly';root.mkdir();private=tmp_path/'private';private.mkdir()
    code='''import sys,json
from pathlib import Path
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from fyp_supervisor.policy import Caller
from fyp_contracts.models import WorkspaceRegisterRequest
s=Store(Path(sys.argv[1])/'state.sqlite');w=Workspaces(s);c=Caller(s.identity['user_id'],'direct_ui')
p=w.register(c,WorkspaceRegisterRequest(name='Read only mount',root_path=sys.argv[2]))['project_id']
w.step();v=w.coverage(c,p);print(json.dumps({'read_only_count':v['read_only_count'],'pending_count':v['pending_count']}));w.close();s.close()
'''
    result=subprocess.run(['bwrap','--ro-bind','/','/','--bind',str(private),str(private),'--dev','/dev','--unshare-net','--',sys.executable,'-c',code,str(private),str(root)],text=True,capture_output=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'read_only_count':1,'pending_count':0}
    assert not (root/'.session').exists()


def test_reserved_and_nonportable_names_are_visible_exclusions(workspace):
    root,store,manager,caller=workspace
    for name in ['.session','not\\portable','notes:2026']:(root/name).mkdir()
    project=register(root,manager,caller);value=settled(manager,caller,project)
    assert value['excluded_count']==2 and value['eligible_count']==1 and value['conflict_or_foreign_count']==1
    assert (root/'notes:2026/.session').exists()
    assert not (root/'.session/.session').exists()
    assert next(f for f in value['folders'] if f['relative_path']=='not\\portable')['status']=='excluded'


def test_new_commit_during_projection_acknowledgement_stays_pending(workspace):
    root,store,manager,caller=workspace
    project=register(root,manager,caller);injected=[]
    def commit_new_history(folder):
        if not injected:
            injected.append(folder)
            manager.history.create(caller,HistorySessionRequest(title='Arrived during publication',project_id=project,folder_ids=[folder]))
    manager.after_publish=commit_new_history
    manager.step()
    value=manager.coverage(caller,project)
    assert value['pending_count']==1 and value['projected_current_count']==0
    assert value['folders'][0]['projection_revision']>value['folders'][0]['projected_revision']
    final=settled(manager,caller,project)
    assert final['projected_current_count']==1
    assert json.loads((root/'.session').read_text())['recent_sessions']


def test_actual_exit_during_partial_staging_recovers_attested_inode(tmp_path):
    root=tmp_path/'work';root.mkdir();db=tmp_path/'private/state.sqlite'
    code='''import os,sys
from pathlib import Path
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces
from fyp_supervisor.policy import Caller
from fyp_contracts.models import WorkspaceRegisterRequest
import fyp_supervisor.projections as projections
s=Store(Path(sys.argv[1]));c=Caller(s.identity['user_id'],'direct_ui');w=Workspaces(s)
w.register(c,WorkspaceRegisterRequest(name='Partial write',root_path=sys.argv[2]))
class Interrupted:
 def __init__(self,fd):self.fd=fd
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def write(self,data):os.write(self.fd,data[:12]);os.fsync(self.fd);os._exit(75)
projections.os.fdopen=lambda fd,mode:Interrupted(fd)
w.step()
'''
    child=subprocess.run([sys.executable,'-c',code,str(db),str(root)],timeout=10)
    assert child.returncode==75 and not (root/'.session').exists()
    stages=list(root.glob('.fyp-session-*.tmp'));assert len(stages)==1 and stages[0].stat().st_size==12
    store=Store(db);manager=Workspaces(store)
    try:
        caller=Caller(store.identity['user_id'],'direct_ui');project=store.db.execute('SELECT project_id FROM workspace_projects').fetchone()[0]
        value=settled(manager,caller,project)
        assert value['projected_current_count']==1
        FolderProjection.model_validate_json((root/'.session').read_bytes())
        assert not list(root.glob('.fyp-session-*.tmp'))
    finally:manager.close();store.close()


def test_exclusive_staging_creation_collision_preserves_foreign_file(workspace,monkeypatch):
    root,store,manager,caller=workspace
    stage='.fyp-session-creation-race.tmp';original=os.open;injected=[]
    def racing_open(name,flags,*args,**kwargs):
        if name==stage and flags & os.O_EXCL and not injected:
            injected.append(True)
            fd=original(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=kwargs['dir_fd'])
            os.write(fd,b'foreign stage marker');os.close(fd)
        return original(name,flags,*args,**kwargs)
    with directory(root) as fd:
        monkeypatch.setattr(os,'open',racing_open)
        with pytest.raises(FileExistsError):write_projection(fd,b'new projection',accepted_hashes=set(),staging_name=stage)
    assert (root/stage).read_bytes()==b'foreign stage marker'
    assert not (root/'.session').exists()
