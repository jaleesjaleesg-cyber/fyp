"""B303 scope-first retrieval, source checks and real tokenizer budgets."""
from fyp_supervisor.store import SCHEMA_VERSION
import json
import threading
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, now, MemoryQueryRequest, MemoryQueryResult,
    HistorySessionRequest, SessionActionRequest, SendMessage, ContextManifest)
from fyp_supervisor.context import Context
from fyp_supervisor.history import History
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store
from fyp_supervisor.api import create_app


@pytest.fixture
def data(tmp_path):
    store=Store(tmp_path/'state.sqlite');history=History(store)
    caller=Caller(store.identity['user_id'],'direct_ui');context=Context(store,history)
    projects=[history.project(caller,name)['project_id'] for name in ['Public fixture','Private sibling']]
    folders=[history.folder(caller,projects[0],name)['folder_id'] for name in ['one','two']]
    def record(project=None,folder_ids=None,text='NEEDLE marker',artifact=None):
        session=history.create(caller,HistorySessionRequest(title=text,project_id=project,folder_ids=folder_ids or []))['session_id']
        paths=[r[0] for r in store.db.execute('SELECT relative_path FROM folders WHERE id IN ('+','.join('?' for _ in folder_ids)+')',folder_ids)] if folder_ids else []
        result=history.record(caller,SessionActionRequest(idempotency_key=identifier(),session_id=session,tool_identity='fixture.report',
            status='failed',error='Recorded failure',target_paths=paths,result_summary=text,artifact_name='fixture.txt' if artifact else None,artifact_content=artifact))
        return session,result
    yield store,history,caller,context,projects,folders,record
    store.close()


def query(context,caller,**kwargs):
    result=context.query(caller,MemoryQueryRequest(query='NEEDLE',budget_tokens=16000,**kwargs))
    MemoryQueryResult.model_validate(result,strict=False)
    return result['entries']


def test_scopes_are_filtered_before_fts_and_sql_injection_is_data(data,monkeypatch):
    store,history,caller,context,projects,folders,record=data
    own,_=record(projects[0],[folders[0]],'NEEDLE permitted failure')
    record(projects[1],text='NEEDLE private sibling secret')
    record(text='NEEDLE global personal secret')
    entries=query(context,caller,project_id=projects[0])
    assert entries and all(e['source_session_id']==own for e in entries)
    assert 'failure' in str(entries) and 'private sibling secret' not in str(entries) and 'personal secret' not in str(entries)
    assert 'global personal secret' in str(query(context,caller))
    assert 'permitted failure' not in str(query(context,caller))
    assert query(context,caller,project_id=projects[0],folder_id=folders[1])==[]
    for text in ['" OR * NOT (',"NEEDLE' UNION SELECT secret",'NEEDLE NEAR(foo)']:
        context.query(caller,MemoryQueryRequest(query=text,project_id=projects[0]))
    with pytest.raises(PolicyDenied):query(context,Caller(caller.user_id,'model'),project_id=projects[0])
    with pytest.raises(PolicyDenied):query(context,Caller(identifier(),'direct_ui'),project_id=projects[0])


def test_folder_does_not_expand_multifolder_session_or_invalid_scopes(data):
    store,history,caller,context,projects,folders,record=data
    record(projects[0],folders,'NEEDLE mixed child secrets')
    assert query(context,caller,project_id=projects[0],folder_id=folders[0])==[]
    with pytest.raises(ValueError):query(context,caller,folder_id=folders[0])
    with pytest.raises(ValueError):query(context,caller,project_id=projects[1],folder_id=folders[0])
    session,_=record(projects[1])
    with pytest.raises(ValueError):query(context,caller,project_id=projects[0],session_id=session)
    with pytest.raises(ValueError,match='embeddings'):query(context,caller,use_embeddings=True)


def test_temporary_deleted_sources_and_corrupt_artifacts_stay_out(data):
    store,history,caller,context,projects,folders,record=data
    session,result=record(projects[0],text='NEEDLE report',artifact='NEEDLE authentic artifact')
    entries=query(context,caller,project_id=projects[0]);artifact=next(e for e in entries if e['source_type']=='artifact')
    assert artifact['revision_or_hash']==history.artifact(caller,result['artifact_id'])['sha256']
    assert artifact['freshness_basis']=='historical_report'
    with store.transaction() as db:
        db.execute("UPDATE session_artifacts SET sha256=? WHERE id=?",('a'*64,result['artifact_id']))
    assert not any(e['source_type']=='artifact' for e in query(context,caller,project_id=projects[0]))
    with store.transaction() as db:db.execute('UPDATE session_details SET temporary=1 WHERE session_id=?',(session,))
    assert query(context,caller,project_id=projects[0])==[]
    with store.transaction() as db:
        db.execute('UPDATE session_details SET temporary=0 WHERE session_id=?',(session,))
        db.execute("INSERT INTO deletion_records(id,user_id,target_type,target_id,created_at) VALUES (?,?,?,?,?)",(identifier(),caller.user_id,'session',session,now()))
    assert query(context,caller,project_id=projects[0])==[]


def test_old_folder_summary_is_labeled_and_excerpt_reports_truncation(data):
    store,history,caller,context,projects,folders,record=data
    with store.transaction() as db:db.execute('UPDATE folders SET summary=? WHERE id=?',('NEEDLE old summary',folders[0]))
    entries=query(context,caller,project_id=projects[0],folder_id=folders[0])
    assert entries[0]['freshness']=='stale_summary'
    record(projects[0],artifact='NEEDLE '+('long '*700))
    assert any(e['excerpt_truncated'] for e in query(context,caller,project_id=projects[0]))
    assert context.query(caller,MemoryQueryRequest(query='NEEDLE',project_id=projects[0],budget_tokens=128))['entries']==[]


def test_fact_lifecycle_filters_and_no_implicit_user_to_project(data):
    store,history,caller,context,projects,folders,record=data
    stamp=now()
    with store.transaction() as db:
        for status in ['active','proposed','superseded','expired','deleted']:
            db.execute('''INSERT INTO memory_items(id,user_id,fact_key,text,category,scope_type,status,trust_state,freshness_checked_at,created_at,updated_at)
                VALUES (?,?,? ,?,'preference','user',?,'user_confirmed',?,?,?)''',(identifier(),caller.user_id,status,'NEEDLE '+status,status,stamp,stamp,stamp))
    entries=query(context,caller);assert len(entries)==1 and entries[0]['excerpt']=='NEEDLE active'
    assert query(context,caller,project_id=projects[0])==[]


def test_api_auth_strict_contract_and_no_runtime_required(data):
    store,history,caller,context,projects,folders,record=data
    record(projects[0])
    with TestClient(create_app(store,'secret'),base_url='http://127.0.0.1') as client:
        assert client.post('/v1/memory/query',json={}).status_code==401
        headers={'Authorization':'Bearer secret'}
        assert client.post('/v1/memory/query',headers=headers,json={'query':'NEEDLE','project_id':projects[0],'user_id':caller.user_id}).status_code==422
        r=client.post('/v1/memory/query',headers=headers,json={'query':'NEEDLE','project_id':projects[0]})
        assert r.status_code==200
        MemoryQueryResult.model_validate_json(r.content)


def test_budget_keeps_request_trims_pairs_and_rechecks_deleted_source(data,monkeypatch):
    from fyp_supervisor.conversations import Conversations
    store,history,caller,context,projects,folders,record=data
    source,_=record(projects[0],text='NEEDLE must be removed before generation')
    class Counter:
        mutated=False
        def status(self):return {'state':'ready'}
        def generation_target(self):return {'model':'fixture'}
        def count_chat(self,target,messages,cancel):
            if not self.mutated:
                self.mutated=True
                with store.transaction() as db:db.execute('INSERT INTO deletion_records(id,user_id,target_type,target_id,created_at) VALUES (?,?,?,?,?)',(identifier(),caller.user_id,'session',source,now()))
            return sum(len(m['content'].encode())+10 for m in messages)+20,512
    runtime=Counter();chats=Conversations(store,runtime);monkeypatch.setattr(chats,'_launch',lambda _:None)
    sent=chats.send(caller,SendMessage(idempotency_key=identifier(),content='NEEDLE current request',project_id=projects[0]))
    # Insert one old complete pair before the current request, with enough
    # Unicode tokens to exceed this capacity despite a short character count.
    with store.transaction() as db:
        for role in ['user','assistant']:
            db.execute('INSERT INTO messages VALUES (?,?,NULL,NULL,?,?,\'complete\',NULL,?,?,NULL)',(identifier(),sent['conversation_id'],role,'🙂'*200,'2020-01-01T00:00:00Z','2020-01-01T00:00:00Z'))
    messages,manifest=context.build(caller,sent['conversation_id'],sent['assistant_message']['message_id'],'system',runtime,{},threading.Event())
    assert messages[-1]['content']=='NEEDLE current request'
    assert manifest['history_turns_trimmed']==2 and manifest['history_turns_included']==0
    assert manifest['used_input_tokens']+manifest['reserved_output_tokens']<=512
    assert all(e['source_session_id']!=source for e in manifest['entries'])
    assert context.for_message(caller,sent['assistant_message']['message_id'])==manifest
    with pytest.raises(PolicyDenied):context.for_message(Caller(caller.user_id,'model'),sent['assistant_message']['message_id'])
    with store.transaction() as db:db.execute('UPDATE messages SET content=? WHERE id=?',('漢字'*500,sent['user_message']['message_id']))
    with pytest.raises(RuntimeError,match='Shorten'):context.build(caller,sent['conversation_id'],sent['assistant_message']['message_id'],'system',runtime,{},threading.Event())


def test_manifest_matches_real_native_prompt_and_persists(tmp_path):
    from test_native_runtime import REAL,MODELS
    from fyp_supervisor.native_runtime import NativeRuntime
    from fyp_supervisor.conversations import Conversations
    from engine_stub import wait_for
    if not REAL:pytest.skip('Prepared native backend and model weights are absent')
    store=Store(tmp_path/'db.sqlite');runtime=NativeRuntime(store,tmp_path/'profile',models_dir=MODELS)
    chats=Conversations(store,runtime);caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        runtime.request_start(probe=True);wait_for(runtime.status,lambda s:s['state']=='ready',180)
        project=chats.history.project(caller,'Native retrieval')['project_id']
        session=chats.history.create(caller,HistorySessionRequest(title='Reference',project_id=project))['session_id']
        chats.history.record(caller,SessionActionRequest(idempotency_key=identifier(),session_id=session,tool_identity='fixture.report',status='failed',result_summary='SATURN_CODE is violet. This was a failed attempt.'))
        sent=chats.send(caller,SendMessage(idempotency_key=identifier(),content='What does SATURN_CODE refer to? Answer briefly.',project_id=project))
        detail=wait_for(lambda:chats.detail(caller.user_id,sent['conversation_id']),lambda d:d['messages'][-1]['status'] not in {'pending','streaming'},180)
        assert detail['messages'][-1]['status']=='complete',detail
        manifest=detail['latest_manifest'];ContextManifest.model_validate(manifest,strict=False)
        assert manifest['accounting_method']=='native_tokenizer'
        assert manifest['used_input_tokens']+manifest['reserved_output_tokens']<=manifest['total_budget_tokens']
        assert manifest['system_tokens']+manifest['request_tokens']+manifest['history_tokens']+manifest['retrieval_tokens']==manifest['used_input_tokens']
        assert any(e['source_session_id']==session and 'failed' in e['excerpt'] for e in manifest['entries'])
        assert all(e['destination_eligibility']==['local_runtime'] for e in manifest['entries'])
        with runtime.lock:
            runtime.restart_attempts=1;runtime._status['restart_attempts']=1
        target=runtime.generation_target();a,_=runtime.count_chat(target,[{'role':'user','content':'hello'}],threading.Event());b,_=runtime.count_chat(target,[{'role':'user','content':'🙂漢字'*100}],threading.Event())
        assert b>a
        assert runtime.status()['restart_attempts']==1  # Counting is not a successful generation.
        store.backup(tmp_path/'reopen.sqlite')
        reopened=Store(tmp_path/'reopen.sqlite')
        try:assert Conversations(reopened,None).detail(caller.user_id,sent['conversation_id'])['latest_manifest']==manifest
        finally:reopened.close()
    finally:chats.close();runtime.close();store.close()


def test_candidate_cap_is_visible(data):
    store,history,caller,context,projects,folders,record=data
    session,_=record(projects[0])
    with store.transaction() as db:
        for i in range(502):
            store.event(db,session_id=session,job_id=None,kind='fixture.record',data={'label':'NEEDLE '+str(i)})
    result=context.query(caller,MemoryQueryRequest(query='NEEDLE',project_id=projects[0]))
    assert result['candidate_limit_reached'] and result['entries']


def test_v4_manifest_migration_preserves_private_records_and_backup(tmp_path):
    import sqlite3
    path=tmp_path/'old.sqlite';store=Store(path)
    with store.transaction() as db:
        db.execute('''INSERT INTO context_manifests(id,total_budget_tokens,reserved_output_tokens,used_input_tokens,system_tokens,memory_tokens,retrieval_tokens,history_tokens,history_turns_included,history_turns_trimmed,created_at)
            VALUES ('old',512,64,40,20,0,0,20,2,0,?)''',(now(),))
    store.close()
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE context_manifests DROP COLUMN accounting_json')
        db.execute("DELETE FROM metadata WHERE key='migration_5_sha256'")
        db.execute('PRAGMA user_version=4')
    store=Store(path)
    try:
        assert store.db.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION
        assert store.db.execute('SELECT used_input_tokens,accounting_json FROM context_manifests').fetchone()[:]==(40,'{}')
        backup=next(tmp_path.glob('old.sqlite.before-v5-*'))
        assert backup.stat().st_mode & 0o077==0
        with sqlite3.connect(backup) as db:assert db.execute('PRAGMA user_version').fetchone()[0]==4
    finally:store.close()
