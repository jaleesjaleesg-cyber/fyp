"""B305 owner management: proposal rejection, conversation rename, session
resolution from folders/.session files, and explicit identity reconciliation.

Every case uses a real temporary directory tree, real SQLite state and the
actual projection writer; reopening the store is the restart check.
"""
import json
import shutil
import sqlite3
import threading
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, SendMessage, MemoryMutationRequest, MemoryQueryRequest,
    WorkspaceRegisterRequest, HistorySessionRequest, SessionActionRequest, ReconcileFolderRequest,
    RelocateWorkspaceRequest, SessionResolverRequest, ResolvedSessionView, FolderRecord, ConversationSummary)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store, SCHEMA_VERSION
from fyp_supervisor.workspaces import Workspaces


class LocalModel:
    def __init__(self):self.calls=[]
    def status(self):return {'state':'ready'}
    def generation_target(self):return {'model':'local-fixture','backend':'fyp-native'}
    def count_chat(self,target,messages,cancel):return sum(len(m['content'].encode())+10 for m in messages)+20,8192
    def stream_chat(self,target,messages,cancel,*,holder,max_tokens):
        self.calls.append(messages)
        yield {'message':{'content':json.dumps({'facts':[{'text':messages[-1]['content'],'category':'preference'}]})}}
        yield {'done':True,'prompt_tokens':self.count_chat(target,messages,cancel)[0]}


@pytest.fixture
def chat(tmp_path,monkeypatch):
    store=Store(tmp_path/'state.sqlite');runtime=LocalModel();chats=Conversations(store,runtime)
    monkeypatch.setattr(chats,'_launch',lambda _:None)
    caller=Caller(store.identity['user_id'],'direct_ui')
    def send(text):
        sent=chats.send(caller,SendMessage(idempotency_key=identifier(),content=text))
        chats.context.build(caller,sent['conversation_id'],sent['assistant_message']['message_id'],'fixture system',runtime,runtime.generation_target(),threading.Event())
        session=chats.detail(caller.user_id,sent['conversation_id'])['conversation']['session_id']
        chats._finish(sent['assistant_message']['message_id'],session,'complete','Noted.')
        return sent
    yield store,chats,caller,send
    chats.close();store.close()


def mutation(row):return MemoryMutationRequest(idempotency_key=identifier(),expected_revision=row['revision'])


def test_reject_erases_proposal_without_suppressing_source_history(chat):
    store,chats,caller,send=chat
    sent=send('I prefer QR77 dark themes.')
    assert chats.memory.step()
    proposal=chats.memory.page(caller,status='proposed')['facts'][0]
    request=mutation(proposal)
    rejected=chats.memory.change(caller,proposal['fact_id'],request,'reject')
    assert rejected['status']=='deleted' and rejected['text']=='' and rejected['source_excerpt'] is None
    assert chats.memory.change(caller,proposal['fact_id'],request,'reject')['fact_id']==proposal['fact_id']  # idempotent replay
    assert not store.db.execute('SELECT 1 FROM memory_suppressions').fetchone()
    # The original message remains ordinary history and remains retrievable.
    entries=chats.context.query(caller,MemoryQueryRequest(query='QR77',budget_tokens=16000))['entries']
    assert any(e['source_id']==sent['user_message']['message_id'] for e in entries)
    assert not any(e['source_type']=='personal_fact' for e in entries)
    queue=chats.memory.extractions(caller)['extractions'][0]
    assert queue['state']=='completed' and not chats.memory.step()
    # Approved facts are forgotten, not rejected.
    send('I prefer QR78 tabs.');chats.memory.step()
    other=chats.memory.page(caller,status='proposed')['facts'][0]
    active=chats.memory.change(caller,other['fact_id'],mutation(other),'confirm')
    with pytest.raises(ValueError,match='forget'):chats.memory.change(caller,active['fact_id'],mutation(active),'reject')
    with pytest.raises(PolicyDenied):chats.memory.change(Caller(caller.user_id,'model'),other['fact_id'],mutation(active),'reject')


def test_conversation_rename_updates_history_title_and_survives_restart(chat,tmp_path):
    store,chats,caller,send=chat
    sent=send('Plan the garden layout')
    conversation=sent['conversation_id']
    renamed=chats.rename(caller,conversation,'  Garden   plan 2026 ')
    ConversationSummary.model_validate(renamed,strict=False)
    assert renamed['title']=='Garden plan 2026'
    session=renamed['session_id']
    assert chats.history.detail(caller,session)['session']['title']=='Garden plan 2026'
    assert any(e['kind']=='conversation.renamed' and 'Garden' not in json.dumps(e['data']) for e in chats.history.detail(caller,session)['events'])
    count=store.db.execute('SELECT count(*) FROM events').fetchone()[0]
    chats.rename(caller,conversation,'Garden plan 2026')
    assert store.db.execute('SELECT count(*) FROM events').fetchone()[0]==count  # no-op rename adds nothing
    with pytest.raises(ValueError):chats.rename(caller,conversation,'   ')
    with pytest.raises(KeyError):chats.rename(caller,identifier(),'Other')
    with pytest.raises(PolicyDenied):chats.rename(Caller(caller.user_id,'model'),conversation,'Injected')
    reopened=Store(tmp_path/'state.sqlite')
    try:assert reopened.db.execute('SELECT title FROM conversations WHERE id=?',(conversation,)).fetchone()[0]=='Garden plan 2026'
    finally:reopened.close()


@pytest.fixture
def work(tmp_path):
    root=tmp_path/'work';root.mkdir()
    store=Store(tmp_path/'private/state.sqlite')
    manager=Workspaces(store,batch_size=16,reconcile_interval=3600)
    caller=Caller(store.identity['user_id'],'direct_ui')
    state={'store':store,'manager':manager}
    def reopen():
        state['manager'].close();state['store'].close()
        state['store']=Store(tmp_path/'private/state.sqlite')
        state['manager']=Workspaces(state['store'],batch_size=16,reconcile_interval=3600)
        return state['store'],state['manager']
    yield root,state,caller,reopen
    state['manager'].close();state['store'].close()


def settle(manager,caller,project):
    for _ in range(4000):
        manager.step();value=manager.coverage(caller,project)
        if value['registration_state'] in {'ready','error'} and value['pending_count']==0 and value['scan_pending_count']==0:
            return value
    raise AssertionError(value)


def rescan(manager,caller,project):
    manager.rescan(caller,project);return settle(manager,caller,project)


def by_path(coverage):return {f['relative_path']:f for f in coverage['folders']}


def reconcile(manager,caller,project,folder,action,source=None):
    return manager.reconcile(caller,project,ReconcileFolderRequest(folder_id=folder,action=action,source_folder_id=source))


def history_for(manager,caller,project,folder_id,label):
    session=manager.history.create(caller,HistorySessionRequest(title=label,project_id=project,folder_ids=[folder_id]))['session_id']
    path=next(f['relative_path'] for f in manager.coverage(caller,project)['folders'] if f['folder_id']==folder_id)
    manager.history.record(caller,SessionActionRequest(idempotency_key='rec_'+identifier().replace('-',''),session_id=session,tool_identity='owner.report',
        target_paths=[path],status='succeeded',operation_kind='modify',result_summary=label+' finished'))
    return session


def test_folder_summary_traces_to_exact_sessions_after_restart(work):
    root,state,caller,reopen=work
    (root/'docs').mkdir()
    manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    folders=by_path(settle(manager,caller,project))
    first=history_for(manager,caller,project,folders['docs']['folder_id'],'Draft chapter')
    second=history_for(manager,caller,project,folders['docs']['folder_id'],'Edit chapter')
    settle(manager,caller,project)
    store,manager=reopen()
    resolved=manager.resolve(caller,SessionResolverRequest(session_file_path=str(root/'docs/.session')))
    ResolvedSessionView.model_validate(resolved,strict=False)
    assert resolved['status']=='resolved' and resolved['kind']=='folder' and resolved['projection_matches_canonical'] is True
    on_disk=json.loads((root/'docs/.session').read_text())
    assert {s['session_id'] for s in on_disk['recent_sessions']}=={'session_'+first,'session_'+second}
    assert {s['session_id'] for s in resolved['sessions']}=={first,second}
    for reference in [on_disk['recent_sessions'][0]['session_id'],on_disk['recent_sessions'][0]['session_id'].removeprefix('session_')]:
        detail=manager.resolve(caller,SessionResolverRequest(session_id=reference))
        assert detail['status']=='resolved' and detail['kind']=='session' and detail['session']['title'] in {'Draft chapter','Edit chapter'}
        assert detail['actions'][0]['record_source']=='owner_report' and detail['folder_links'][0]['relative_path'] in {'docs','.'}
    folder=manager.resolve(caller,SessionResolverRequest(folder_id=on_disk['folder_id']))
    assert folder['status']=='resolved' and folder['folder']['relative_path']=='docs'
    assert manager.resolve(caller,SessionResolverRequest(session_id='session_'+identifier()))['status']=='detail_unavailable'
    assert manager.resolve(caller,SessionResolverRequest(session_id='project_'+identifier()))['status']=='invalid_schema'
    outside=root.parent/'outside';outside.mkdir();(outside/'.session').write_text(json.dumps(on_disk))
    assert manager.resolve(caller,SessionResolverRequest(session_file_path=str(outside/'.session')))['status']=='detail_unavailable'
    (root/'docs/notes').mkdir();(root/'docs/notes/.session').write_text('{"not":"ours"}')
    assert manager.resolve(caller,SessionResolverRequest(session_file_path=str(root/'docs/notes/.session')))['status']=='invalid_schema'
    assert manager.resolve(caller,SessionResolverRequest(session_file_path=str(root/'docs/../docs/.session')))['status']=='invalid_schema'
    with pytest.raises(ValueError):SessionResolverRequest(session_id='a',folder_id='b')
    with pytest.raises(PolicyDenied):manager.resolve(Caller(caller.user_id,'model'),SessionResolverRequest(session_id=first))


def test_copy_kept_separate_gets_its_own_identity_and_original_is_untouched(work):
    root,state,caller,reopen=work
    (root/'original').mkdir();manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    original=by_path(settle(manager,caller,project))['original']
    history_for(manager,caller,project,original['folder_id'],'Original work');settle(manager,caller,project)
    original_bytes=(root/'original/.session').read_bytes()
    shutil.copytree(root/'original',root/'copy')
    copy=by_path(rescan(manager,caller,project))['copy']
    FolderRecord.model_validate(copy,strict=False)
    assert copy['status']=='reconcile_needed' and copy['suggested_resolution']=='assign_new_identity'
    assert copy['conflict_source_relative_path']=='original' and copy['conflict_source_status']=='eligible'
    view=manager.resolve(caller,SessionResolverRequest(session_file_path=str(root/'copy/.session')))
    assert view['folder']['relative_path']=='original' and 'copied or moved' in view['detail_message'] and view['projection_matches_canonical'] is False
    with pytest.raises(ValueError,match='still at its old location'):reconcile(manager,caller,project,copy['folder_id'],'confirm_rename',original['folder_id'])
    result=reconcile(manager,caller,project,copy['folder_id'],'assign_new_identity')
    assert result['folder_id']==copy['folder_id'] and result['location_history'][-1]['copied_from_folder_id']==original['folder_id']
    after=by_path(settle(manager,caller,project))
    written=json.loads((root/'copy/.session').read_text())
    assert written['folder_id']=='folder_'+copy['folder_id'] and written['recent_sessions']==[]
    assert after['copy']['status']=='eligible' and after['copy']['projection_status']=='current'
    assert (root/'original/.session').read_bytes()==original_bytes
    # The decision survives restart and repeated scans.
    store,manager=reopen()
    assert by_path(rescan(manager,caller,project))['copy']['projection_status']=='current'


def test_confirmed_rename_keeps_identity_history_and_subfolders(work):
    root,state,caller,reopen=work
    (root/'drafts/images').mkdir(parents=True);manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    before=by_path(settle(manager,caller,project))
    drafts,images=before['drafts'],before['drafts/images']
    session=history_for(manager,caller,project,drafts['folder_id'],'Wrote drafts');settle(manager,caller,project)
    (root/'drafts').rename(root/'chapters')
    renamed=by_path(rescan(manager,caller,project))
    top=renamed['chapters']
    assert top['suggested_resolution']=='confirm_rename' and top['conflict_source_folder_id']==drafts['folder_id']
    assert renamed['drafts']['status']=='missing'
    with pytest.raises(ValueError,match='original folder'):reconcile(manager,caller,project,top['folder_id'],'confirm_rename',identifier())
    moved=reconcile(manager,caller,project,top['folder_id'],'confirm_rename',drafts['folder_id'])
    assert moved['folder_id']==drafts['folder_id'] and moved['relative_path']=='chapters'
    assert moved['location_history'][-1]['relative_path']=='drafts' and moved['location_history'][-1]['moved_to']=='chapters'
    store,manager=reopen()
    final=by_path(rescan(manager,caller,project))
    assert 'drafts' not in final and final['chapters']['folder_id']==drafts['folder_id']
    assert final['chapters/images']['folder_id']==images['folder_id'] and final['chapters/images']['parent_id']==drafts['folder_id']
    assert final['chapters']['status']=='eligible' and final['chapters']['projection_status']=='current'
    assert final['chapters/images']['projection_status']=='current'
    assert manager.coverage(caller,project)['reconcile_needed_count']==0
    disk=json.loads((root/'chapters/.session').read_text())
    assert disk['folder_id']=='folder_'+drafts['folder_id'] and disk['relative_path']=='chapters'
    assert disk['recent_sessions'][0]['session_id']=='session_'+session
    assert json.loads((root/'chapters/images/.session').read_text())['relative_path']=='chapters/images'
    detail=manager.resolve(caller,SessionResolverRequest(session_id=session))
    assert any(link['relative_path']=='chapters' for link in detail['folder_links'])


def test_replaced_directory_accept_identity_and_keep_shadow_persist(work):
    root,state,caller,reopen=work
    (root/'notes').mkdir();(root/'shared').mkdir();manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    settle(manager,caller,project)
    shutil.rmtree(root/'notes');(root/'notes').mkdir()
    notes=by_path(rescan(manager,caller,project))['notes']
    assert notes['status']=='reconcile_needed' and notes['suggested_resolution']=='accept_identity'
    reconcile(manager,caller,project,notes['folder_id'],'accept_identity')
    accepted=by_path(settle(manager,caller,project))['notes']
    assert accepted['folder_id']==notes['folder_id'] and accepted['status']=='eligible' and accepted['projection_status']=='current'
    # Keep an unrelated copied file exactly as it is.
    shutil.copy2(root/'shared/.session',root/'notes/.session')
    conflict=by_path(rescan(manager,caller,project))['notes']
    assert conflict['suggested_resolution']=='assign_new_identity'
    copied=(root/'notes/.session').read_bytes()
    kept=reconcile(manager,caller,project,notes['folder_id'],'keep_shadow')
    assert kept['owner_resolution']=='keep_shadow'
    store,manager=reopen()
    for _ in range(2):
        view=by_path(rescan(manager,caller,project))['notes']
        assert view['projection_status']=='shadow_only' and view['status']=='eligible' and view['conflict_source_folder_id'] is None
        assert (root/'notes/.session').read_bytes()==copied
    # The decision is bound to that exact content: once the file is gone, the
    # app writes its own record again.
    (root/'notes/.session').unlink()
    assert by_path(rescan(manager,caller,project))['notes']['projection_status']=='current'
    assert json.loads((root/'notes/.session').read_text())['folder_id']=='folder_'+notes['folder_id']
    with pytest.raises(ValueError):reconcile(manager,caller,project,notes['folder_id'],'accept_identity')
    with pytest.raises(KeyError):reconcile(manager,caller,project,identifier(),'keep_shadow')


def test_relocated_workspace_root_keeps_history(work,tmp_path):
    root,state,caller,reopen=work
    (root/'src').mkdir();manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    src=by_path(settle(manager,caller,project))['src']
    session=history_for(manager,caller,project,src['folder_id'],'Built src');settle(manager,caller,project)
    moved=tmp_path/'renamed-work'
    with pytest.raises(ValueError,match='still at its registered'):
        other=tmp_path/'other';other.mkdir()
        manager.relocate(caller,project,RelocateWorkspaceRequest(root_path=str(other),accept_new_identity=True))
    root.rename(moved)
    broken=rescan(manager,caller,project)
    assert broken['registration_state']=='error' and broken['last_error']
    unrelated=tmp_path/'unrelated';unrelated.mkdir()
    with pytest.raises(ValueError,match='not the one originally registered'):
        manager.relocate(caller,project,RelocateWorkspaceRequest(root_path=str(unrelated)))
    with pytest.raises(ValueError):manager.relocate(caller,project,RelocateWorkspaceRequest(root_path=str(moved)+'/'))
    result=manager.relocate(caller,project,RelocateWorkspaceRequest(root_path=str(moved)))
    assert result['root_path']==str(moved)
    store,manager=reopen()
    final=rescan(manager,caller,project)
    assert final['registration_state']=='ready' and final['last_error'] is None and by_path(final)['src']['folder_id']==src['folder_id']
    assert json.loads((moved/'src/.session').read_text())['recent_sessions'][0]['session_id']=='session_'+session
    assert by_path(final)['.']['location_history'][-1]['reason']=='owner_relocated_workspace'


def test_api_routes_are_authenticated_strict_and_bridge_shaped(tmp_path):
    root=tmp_path/'api-work';(root/'a').mkdir(parents=True);store=Store(tmp_path/'private/state.sqlite')
    try:
        with TestClient(create_app(store,'secret'),base_url='http://127.0.0.1') as client:
            assert client.post('/v1/history/resolve',json={'session_id':'x'}).status_code==401
            client.headers['Authorization']='Bearer secret'
            project=client.post('/v1/workspaces',json={'name':'Work','root_path':str(root)}).json()['project_id']
            assert client.post('/v1/history/resolve',json={}).status_code==422
            assert client.post('/v1/history/resolve',json={'session_id':'session_'+identifier(),'grant':True}).status_code==422
            assert client.post('/v1/history/resolve',json={'session_id':'session_'+identifier()}).json()['status']=='detail_unavailable'
            folder=client.get('/v1/workspaces/'+project).json()['folders'][0]['folder_id']
            assert client.post(f'/v1/workspaces/{project}/reconcile',json={'folder_id':folder,'action':'delete'}).status_code==422
            assert client.post(f'/v1/workspaces/{project}/reconcile',json={'folder_id':folder,'action':'accept_identity'}).status_code==409
            assert client.post(f'/v1/workspaces/{identifier()}/reconcile',json={'folder_id':folder,'action':'keep_shadow'}).status_code==404
            assert client.post(f'/v1/workspaces/{project}/relocate',json={'root_path':'relative'}).status_code==409
            assert client.post('/v1/conversations/'+identifier()+'/rename',json={'title':'Hi'}).status_code==404
            assert client.post('/v1/conversations/'+identifier()+'/rename',json={'title':'bad\x07title'}).status_code==422
            fact=client.post('/v1/memory/facts',json={'idempotency_key':identifier(),'text':'An approved fact','confirm_immediately':True}).json()
            refused=client.post(f"/v1/memory/facts/{fact['fact_id']}/reject",json={'idempotency_key':identifier(),'expected_revision':fact['revision']})
            assert refused.status_code==409 and 'forget' in refused.json()['detail']
            caps=client.get('/v1/health').json()['capabilities']
            assert 'history.resolve' in caps and 'workspace.reconcile' in caps
    finally:store.close()


def test_genuine_v6_upgrade_adds_owner_resolution_and_private_backup(tmp_path):
    path=tmp_path/'v6.sqlite';store=Store(path)
    folder=identifier()
    with store.transaction() as db:
        db.execute('INSERT INTO projects VALUES (?,?,?)',(project:=identifier(),store.identity['user_id'],'Legacy'))
        db.execute("INSERT INTO folders(id,project_id,relative_path,created_at,updated_at) VALUES (?,?,'.','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')",(folder,project))
    store.close()
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE folders DROP COLUMN owner_resolution_sha256');db.execute('ALTER TABLE folders DROP COLUMN owner_resolution')
        db.execute("DELETE FROM metadata WHERE key='migration_7_sha256'");db.execute('PRAGMA user_version=6')
    upgraded=Store(path)
    try:
        assert upgraded.db.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION>=7
        row=upgraded.db.execute('SELECT owner_resolution,owner_resolution_sha256 FROM folders WHERE id=?',(folder,)).fetchone()
        assert tuple(row)==(None,None)
        with pytest.raises(sqlite3.IntegrityError):
            with upgraded.transaction() as db:db.execute("UPDATE folders SET owner_resolution='overwrite' WHERE id=?",(folder,))
    finally:upgraded.close()
    backup=next(tmp_path.glob('v6.sqlite.before-v7-*'));assert backup.stat().st_mode & 0o077==0
    with sqlite3.connect(backup) as db:assert db.execute('PRAGMA user_version').fetchone()[0]==6


def test_rename_plus_copy_suggests_move_only_for_the_same_directory(work):
    root,state,caller,reopen=work
    (root/'drafts').mkdir();manager=state['manager']
    project=manager.register(caller,WorkspaceRegisterRequest(name='Work',root_path=str(root)))['project_id']
    drafts=by_path(settle(manager,caller,project))['drafts']
    (root/'drafts').rename(root/'chapters');shutil.copytree(root/'chapters',root/'chapters-copy')
    found=by_path(rescan(manager,caller,project))
    assert found['chapters']['suggested_resolution']=='confirm_rename'
    assert found['chapters-copy']['suggested_resolution']=='assign_new_identity'
    reconcile(manager,caller,project,found['chapters']['folder_id'],'confirm_rename',drafts['folder_id'])
    after=by_path(settle(manager,caller,project))
    # The original now lives at "chapters", so the copy is offered only as a copy.
    with pytest.raises(ValueError,match='still at its old location'):
        reconcile(manager,caller,project,after['chapters-copy']['folder_id'],'confirm_rename',drafts['folder_id'])
    reconcile(manager,caller,project,after['chapters-copy']['folder_id'],'assign_new_identity')
    final=by_path(settle(manager,caller,project))
    assert final['chapters']['folder_id']==drafts['folder_id'] and final['chapters-copy']['folder_id']!=drafts['folder_id']
    assert final['chapters-copy']['projection_status']=='current' and manager.coverage(caller,project)['reconcile_needed_count']==0
