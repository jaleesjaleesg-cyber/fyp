"""B304 durable proposals, owner lifecycle, source suppression and local IO."""
from fyp_supervisor.store import SCHEMA_VERSION
import json
import sqlite3
import threading
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, now, SendMessage, CreateMemoryFactRequest,
    CorrectMemoryFactRequest, MemoryMutationRequest, MemoryQueryRequest, MemoryFactRecord,
    MemoryFactPage, MemoryExtractionPage, MemoryRetryRequest)
from fyp_supervisor.store import Store
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.api import create_app
from engine_stub import wait_for


class LocalModel:
    """Local protocol test double; real native proof is a separate test below."""
    def __init__(self):self.result=None;self.fail=False;self.slow=False;self.entered=threading.Event();self.calls=[]
    def status(self):return {'state':'ready'}
    def generation_target(self):return {'model':'local-fixture','backend':'fyp-native'}
    def count_chat(self,target,messages,cancel):return sum(len(m['content'].encode())+10 for m in messages)+20,8192
    def stream_chat(self,target,messages,cancel,*,holder,max_tokens):
        self.calls.append(messages);self.entered.set()
        if self.fail:raise RuntimeError('Synthetic local failure')
        if self.slow:
            holder['cancel']=lambda:cancel.set()
            cancel.wait(3)
        result=self.result if self.result is not None else {'facts':[{'text':messages[-1]['content'],'category':'preference'}]}
        yield {'message':{'content':json.dumps(result)}}
        yield {'done':True,'prompt_tokens':self.count_chat(target,messages,cancel)[0]}


@pytest.fixture
def setup(tmp_path,monkeypatch):
    store=Store(tmp_path/'state.sqlite');runtime=LocalModel();chats=Conversations(store,runtime)
    monkeypatch.setattr(chats,'_launch',lambda _:None)
    caller=Caller(store.identity['user_id'],'direct_ui')
    def source(text='I prefer concise ZX91 answers.',**kwargs):
        sent=chats.send(caller,SendMessage(idempotency_key=identifier(),content=text,**kwargs))
        # Exercise actual canonical context provenance for the fixture reply.
        chats.context.build(caller,sent['conversation_id'],sent['assistant_message']['message_id'],'fixture system',runtime,runtime.generation_target(),threading.Event())
        chats._finish(sent['assistant_message']['message_id'],chats.detail(caller.user_id,sent['conversation_id'])['conversation']['session_id'],'complete','Acknowledged '+text)
        return sent
    yield store,runtime,chats,caller,source
    chats.close();store.close()


def request(**kwargs):return CreateMemoryFactRequest(idempotency_key=identifier(),**kwargs)
def mutation(row):return MemoryMutationRequest(idempotency_key=identifier(),expected_revision=row['revision'])
def matches(chats,caller,query='ZX91',**kwargs):
    return chats.context.query(caller,MemoryQueryRequest(query=query,budget_tokens=16000,**kwargs))['entries']


def test_auto_queue_local_proposal_and_owner_confirmation(setup):
    store,runtime,chats,caller,source=setup;sent=source()
    queue=chats.memory.extractions(caller)['extractions'][0]
    assert queue['state']=='pending' and queue['message_id']==sent['user_message']['message_id']
    assert chats.memory.step()
    rows=chats.memory.page(caller);MemoryFactPage.model_validate(rows,strict=False)
    fact=rows['facts'][0];MemoryFactRecord.model_validate(fact,strict=False)
    assert fact['status']=='proposed' and fact['trust_state']=='inferred'
    assert fact['source_message_id']==sent['user_message']['message_id'] and fact['source_command_id']
    assert not any(e['source_type']=='personal_fact' for e in matches(chats,caller))
    assert len(runtime.calls)==1 and runtime.calls[0][-1]['content']==sent['user_message']['content']
    active=chats.memory.change(caller,fact['fact_id'],mutation(fact),'confirm')
    assert active['status']=='active' and active['trust_state']=='user_confirmed'
    assert any(e['source_id']==active['fact_id'] for e in matches(chats,caller))
    assert store.db.execute('SELECT content FROM memory_extraction_queue').fetchone()[0]==''
    grant=store.db.execute('SELECT capability,location FROM grants WHERE id=(SELECT grant_id FROM memory_extraction_queue)').fetchone()
    assert tuple(grant)==('memory.extract','local_runtime')


def test_correction_forgetting_suppress_raw_and_transitive_derived_context(setup):
    store,runtime,chats,caller,source=setup;sent=source('I prefer ZX91 teal answers.')
    assert chats.memory.step()
    old=chats.memory.page(caller)['facts'][0];old=chats.memory.change(caller,old['fact_id'],mutation(old),'confirm')
    follow=source('What ZX91 answers do I prefer?',conversation_id=sent['conversation_id'])
    # Model output is fixture text; make the dependency's old value explicit.
    with store.transaction() as db:db.execute('UPDATE messages SET content=? WHERE id=?',('You prefer ZX91 teal answers.',follow['assistant_message']['message_id']))
    assert store.db.execute('SELECT count(*) FROM context_manifests').fetchone()[0]>=2
    correction=CorrectMemoryFactRequest(idempotency_key=identifier(),expected_revision=old['revision'],text='I prefer ZX91 amber answers.')
    new=chats.memory.change(caller,old['fact_id'],correction,'correct')
    assert new['supersedes_id']==old['fact_id'] and new['source_type']=='direct_owner'
    assert chats.memory.get(caller,old['fact_id'])['status']=='superseded'
    assert chats.memory.change(caller,old['fact_id'],correction,'correct')==new
    entries=matches(chats,caller)
    assert 'teal' not in str(entries) and 'amber' in str(entries)
    assert store.db.execute('SELECT count(*) FROM context_manifests').fetchone()[0]==0
    # Raw detailed history is retained and visibly distinct from active memory.
    assert 'teal' in str(chats.detail(caller.user_id,sent['conversation_id'])['messages'])
    forgotten=chats.memory.change(caller,new['fact_id'],mutation(new),'forget')
    assert forgotten['status']=='deleted' and forgotten['text']=='' and forgotten['source_excerpt'] is None
    assert not any(word in str(matches(chats,caller)) for word in ['teal','amber'])
    future=source('What answer style should I use?',conversation_id=sent['conversation_id'])
    assert not any(word in str(chats.detail(caller.user_id,future['conversation_id'])['latest_manifest']) for word in ['teal','amber'])
    assert store.db.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'ZX91'").fetchone()[0]==0
    assert all(r[0]=='' for r in store.db.execute('SELECT text FROM memory_items'))
    replay=chats.memory.change(caller,old['fact_id'],correction,'correct')
    assert replay['status']=='deleted' and replay['text']==''
    with pytest.raises(ValueError,match='suppressed'):chats.memory.request_extraction(caller,sent['user_message']['message_id'])
    path=store.path;copy=path.with_name('reopened.sqlite');store.backup(copy);reopened=Store(copy)
    try:
        again=Conversations(reopened,None)
        assert not any(word in str(matches(again,caller)) for word in ['teal','amber'])
        assert again.memory.get(caller,old['fact_id'])['text']==''
    finally:reopened.close()


def test_manual_assertions_scope_keys_concurrency_and_idempotence(setup):
    store,runtime,chats,caller,source=setup
    first=request(text='ZX91 user preference',fact_key='answers');fact=chats.memory.create(caller,first)
    assert chats.memory.create(caller,first)==fact and fact['source_command_id']
    with pytest.raises(ValueError,match='different'):chats.memory.create(caller,first.model_copy(update={'text':'Changed'}))
    with pytest.raises(ValueError,match='already'):chats.memory.create(caller,request(text='Different',fact_key='answers'))
    project=chats.history.project(caller,'Project')['project_id'];other=chats.history.project(caller,'Private')['project_id']
    folder=chats.history.folder(caller,project,'one')['folder_id']
    scoped=chats.memory.create(caller,request(text='ZX91 project preference',scope_type='project',project_id=project))
    assert all(e['source_id']!=fact['fact_id'] for e in matches(chats,caller,project_id=project))
    assert scoped['fact_id'] not in str(matches(chats,caller,project_id=other))
    assert chats.memory.page(caller,project=project)['facts'][0]['fact_id']==scoped['fact_id']
    with pytest.raises(ValueError):chats.memory.create(caller,request(text='x',scope_type='user',project_id=project))
    with pytest.raises(ValueError):chats.memory.create(caller,request(text='x',scope_type='folder',scope_id=folder,project_id=other))
    with pytest.raises(ValueError,match='revision'):chats.memory.change(caller,fact['fact_id'],MemoryMutationRequest(idempotency_key=identifier(),expected_revision=99),'confirm')
    for actor in [Caller(caller.user_id,'model'),Caller(identifier(),'direct_ui')]:
        with pytest.raises(PolicyDenied):chats.memory.create(actor,request(text='Unauthorized'))
        with pytest.raises(PolicyDenied):chats.memory.change(actor,fact['fact_id'],mutation(fact),'forget')


@pytest.mark.parametrize('result',[
    {'facts':[{'text':'Invented assertion','category':'fact'}]},
    {'facts':[{'text':'I prefer concise ZX91 answers.','category':'preference','trust_state':'user_confirmed'}]},
    {'facts':[],'project_id':'injected'}, {'facts':'wrong'},
])
def test_model_output_cannot_invent_confirm_or_expand_scope(setup,result):
    store,runtime,chats,caller,source=setup;source();runtime.result=result
    assert not chats.memory.step()
    assert chats.memory.page(caller)['facts']==[]
    row=chats.memory.extractions(caller)['extractions'][0];assert row['state']=='failed' and row['error']


def test_only_user_messages_and_no_credential_extraction(setup):
    store,runtime,chats,caller,source=setup
    sent=source('My password is synthetic-secret-value.')
    assert chats.memory.extractions(caller)['extractions']==[]
    with pytest.raises(ValueError):chats.memory.request_extraction(caller,sent['assistant_message']['message_id'])
    with pytest.raises(ValueError):chats.memory.request_extraction(caller,sent['user_message']['message_id'])
    with pytest.raises(ValueError):chats.memory.create(caller,request(text='api_key=synthetic-value'))


def test_queue_restart_retry_bounds_and_disable_preserve_confirmed_facts(setup):
    store,runtime,chats,caller,source=setup;source();runtime.fail=True
    for i in range(3):
        with store.transaction() as db:db.execute('UPDATE memory_extraction_queue SET available_at=?',(now(),))
        assert not chats.memory.step()
    row=chats.memory.extractions(caller)['extractions'][0];assert row['state']=='failed' and row['attempts']==3
    retry=MemoryRetryRequest(idempotency_key=identifier());reset=chats.memory.retry(caller,row['extraction_id'],retry)
    assert reset['state']=='pending' and reset['attempts']==0
    assert chats.memory.retry(caller,row['extraction_id'],retry)==reset
    # Simulate a process interruption after claiming; a new coordinator repairs it.
    with store.transaction() as db:db.execute("UPDATE memory_extraction_queue SET state='processing',attempts=1")
    from fyp_supervisor.memory import Memory
    recovered=Memory(store,chats.history,None,lambda:False);recovered.start();recovered.close()
    assert recovered.extractions(caller)['extractions'][0]['state']=='pending'
    runtime.fail=False;assert chats.memory.step()
    proposed=chats.memory.page(caller)['facts'][0]
    active=chats.memory.change(caller,proposed['fact_id'],mutation(proposed),'confirm')
    source('Another eligible message')
    chats.memory.configure('off')
    assert chats.memory.get(caller,active['fact_id'])['status']=='active'
    assert all(e['state'] in {'completed','skipped'} for e in chats.memory.extractions(caller)['extractions'])
    before=len(chats.memory.extractions(caller)['extractions']);source('Learning is disabled')
    assert len(chats.memory.extractions(caller)['extractions'])==before


def test_foreground_preempts_background_and_waiting_native_io_is_cancellable(setup):
    store,runtime,chats,caller,source=setup;source();runtime.slow=True
    worker=threading.Thread(target=chats.memory.step);worker.start();assert runtime.entered.wait(2)
    began=time.monotonic()
    with chats.memory.foreground():pass
    worker.join(2);assert not worker.is_alive() and time.monotonic()-began<1
    row=chats.memory.extractions(caller)['extractions'][0];assert row['state']=='pending' and row['attempts']==0
    assert chats.memory.page(caller)['facts']==[]
    from fyp_supervisor.native_runtime import NativeRuntime
    native=NativeRuntime.__new__(NativeRuntime);native.io=threading.Lock();native.io.acquire()
    cancel=threading.Event();errors=[]
    def waiting():
        try:list(native.stream_chat({},[],cancel))
        except RuntimeError as e:errors.append(str(e))
    t=threading.Thread(target=waiting);t.start();cancel.set();t.join(1);native.io.release()
    assert not t.is_alive() and errors and 'cancelled' in errors[0]


def test_source_mutation_during_extraction_cannot_commit_and_mutation_waits_for_reply(setup):
    store,runtime,chats,caller,source=setup;sent=source()
    original=runtime.count_chat
    def changed(*args):
        with store.transaction() as db:db.execute('UPDATE messages SET content=? WHERE id=?',('Changed source',sent['user_message']['message_id']))
        return original(*args)
    runtime.count_chat=changed
    assert not chats.memory.step() and chats.memory.page(caller)['facts']==[]
    fact=chats.memory.create(caller,request(text='Current owner assertion'))
    with store.transaction() as db:db.execute("UPDATE messages SET status='streaming' WHERE id=?",(sent['assistant_message']['message_id'],))
    with pytest.raises(ValueError,match='Stop'):chats.memory.change(caller,fact['fact_id'],mutation(fact),'forget')


def test_expired_fact_invalidates_derived_context_and_fts(setup):
    store,runtime,chats,caller,source=setup
    fact=chats.memory.create(caller,request(text='I prefer ZX91 answers'))
    with store.transaction() as db:db.execute("UPDATE memory_items SET expires_at='2020-01-01T00:00:00Z' WHERE id=?",(fact['fact_id'],))
    assert not matches(chats,caller)
    assert chats.memory.get(caller,fact['fact_id'])['status']=='expired'
    assert store.db.execute('SELECT count(*) FROM memory_fts').fetchone()[0]==0


def test_api_auth_strict_mutations_and_queue_contract(tmp_path):
    store=Store(tmp_path/'db.sqlite')
    try:
        with TestClient(create_app(store,'test-secret'),base_url='http://127.0.0.1') as client:
            assert client.get('/v1/memory/facts').status_code==401
            client.headers['Authorization']='Bearer test-secret'
            body=request(text='A confirmed preference').model_dump(mode='json')
            assert client.post('/v1/memory/facts',json={**body,'trust_state':'user_confirmed'}).status_code==422
            result=client.post('/v1/memory/facts',json=body);assert result.status_code==201,result.text
            fact=result.json();MemoryFactRecord.model_validate_json(result.content)
            MemoryFactPage.model_validate_json(client.get('/v1/memory/facts').content)
            MemoryExtractionPage.model_validate_json(client.get('/v1/memory/extractions').content)
            assert client.post('/v1/settings',json={'personal_fact_extraction':'off'}).status_code==200
            assert client.post('/v1/settings',json={'local_embeddings':'on'}).status_code==409
            assert client.post('/v1/memory/facts/'+fact['fact_id']+'/forget',json=mutation(fact).model_dump(mode='json')).status_code==200
            assert client.get('/v1/memory/facts/'+identifier()).status_code==404
    finally:store.close()


def test_real_native_proposal_confirmation_recall_and_forgetting(tmp_path):
    from test_native_runtime import REAL,MODELS
    from fyp_supervisor.native_runtime import NativeRuntime
    if not REAL:pytest.skip('Prepared native worker and model weights are absent')
    store=Store(tmp_path/'db.sqlite');runtime=NativeRuntime(store,tmp_path/'profile',models_dir=MODELS)
    chats=Conversations(store,runtime);caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        runtime.request_start(probe=True);wait_for(runtime.status,lambda s:s['state']=='ready',90)
        sent=chats.send(caller,SendMessage(idempotency_key=identifier(),content='I prefer concise answers.'))
        detail=lambda:chats.detail(caller.user_id,sent['conversation_id'])
        wait_for(detail,lambda d:d['messages'][-1]['status'] in {'complete','failed'},90)
        assert chats.memory.step(),chats.memory.extractions(caller)
        proposed=chats.memory.page(caller)['facts'];assert proposed, chats.memory.extractions(caller)
        fact=proposed[0];assert fact['status']=='proposed' and fact['text'] in sent['user_message']['content']
        fact=chats.memory.change(caller,fact['fact_id'],mutation(fact),'confirm')
        recalled=chats.send(caller,SendMessage(idempotency_key=identifier(),content='What style of answers do I prefer?'))
        recall=wait_for(lambda:chats.detail(caller.user_id,recalled['conversation_id']),lambda d:d['messages'][-1]['status'] in {'complete','failed'},90)
        assert recall['messages'][-1]['status']=='complete'
        assert any(e['source_id']==fact['fact_id'] for e in recall['latest_manifest']['entries'])
        assert 'concise' in recall['messages'][-1]['content'].lower()
        chats.memory.change(caller,fact['fact_id'],mutation(fact),'forget')
        assert not any('concise' in e['excerpt'].lower() for e in matches(chats,caller,'concise'))
        # Re-extraction of the source is refused after forgetting, and raw
        # source history is explicitly retained for B306's separate erasure.
        with pytest.raises(ValueError):chats.memory.request_extraction(caller,sent['user_message']['message_id'])
        store.backup(tmp_path/'restart.sqlite');reopened=Store(tmp_path/'restart.sqlite')
        try:assert not any('concise' in e['excerpt'].lower() for e in matches(Conversations(reopened,None),caller,'concise'))
        finally:reopened.close()
    finally:chats.close();runtime.close();store.close()


def test_real_process_exit_reopens_bound_extraction_without_losing_source(setup,tmp_path):
    import subprocess,sys
    from fyp_supervisor.memory import Memory
    from fyp_supervisor.history import History
    store,runtime,chats,caller,source=setup;sent=source()
    copied=tmp_path/'crash.sqlite';store.backup(copied)
    script="""import os,sys
from fyp_supervisor.store import Store
s=Store(sys.argv[1])
with s.transaction() as db:
 db.execute(\"UPDATE memory_extraction_queue SET state='processing',attempts=1\")
os._exit(42)
"""
    result=subprocess.run([sys.executable,'-c',script,str(copied)],timeout=10)
    assert result.returncode==42
    reopened=Store(copied);memory=Memory(reopened,History(reopened),None,lambda:False)
    try:
        memory.start();memory.close()
        row=memory.extractions(caller)['extractions'][0]
        assert row['state']=='pending' and row['attempts']==1
        assert reopened.db.execute('SELECT content FROM memory_extraction_queue').fetchone()[0]==sent['user_message']['content']
        memory=Memory(reopened,History(reopened),LocalModel(),lambda:False);assert memory.step()
        assert memory.page(caller)['facts'][0]['status']=='proposed'
    finally:memory.close();reopened.close()


def test_no_background_reload_of_idle_model_and_busy_foreground_keeps_queue_pending(setup):
    store,runtime,chats,caller,source=setup;sent=source()
    runtime.generation_target=lambda:{'model':'idle','backend':'fyp-native','idle_unloaded':True}
    assert not chats.memory.step() and not runtime.calls
    row=chats.memory.extractions(caller)['extractions'][0];assert row['attempts']==0
    with store.transaction() as db:db.execute("UPDATE messages SET status='pending' WHERE id=?",(sent['assistant_message']['message_id'],))
    runtime.generation_target=lambda:{'model':'fixture','backend':'fyp-native'}
    assert not chats.memory.step() and not runtime.calls


def test_genuine_v5_upgrade_preserves_facts_and_private_backup(tmp_path):
    import fyp_supervisor.store as schema
    path=tmp_path/'v5.sqlite';user,machine,fact=identifier(),identifier(),identifier();stamp=now()
    with sqlite3.connect(path) as db:
        scripts=[schema.MIGRATION,schema.MIGRATION_2,schema.MIGRATION_3,schema.MIGRATION_4,schema.MIGRATION_5]
        checks=[schema.CHECKSUM,schema.CHECKSUM_2,schema.CHECKSUM_3,schema.CHECKSUM_4,schema.CHECKSUM_5]
        db.executescript(''.join(scripts))
        db.executemany('INSERT INTO metadata VALUES (?,?)',[(f'migration_{i}_sha256',v) for i,v in enumerate(checks,1)]+[('user_id',user),('machine_id',machine)])
        db.execute('INSERT INTO users VALUES (?)',(user,));db.execute('INSERT INTO machines VALUES (?,?)',(machine,user))
        db.execute("""INSERT INTO memory_items(id,user_id,fact_key,text,category,scope_type,status,trust_state,freshness_checked_at,created_at,updated_at)
            VALUES (?,?,'old','Existing preference','preference','user','active','user_confirmed',?,?,?)""",(fact,user,stamp,stamp,stamp))
        db.execute('PRAGMA user_version=5')
    upgraded=Store(path)
    try:
        assert upgraded.db.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION
        row=upgraded.db.execute('SELECT * FROM memory_items WHERE id=?',(fact,)).fetchone()
        assert row['text']=='Existing preference' and row['source_type']=='imported_untrusted'
        assert row['source_command_id'] is None and row['source_sha256'] is None
        assert upgraded.db.execute('PRAGMA foreign_key_check').fetchall()==[]
        backup=next(tmp_path.glob('v5.sqlite.before-v6-*'));assert backup.stat().st_mode & 0o077==0
        with sqlite3.connect(backup) as db:assert db.execute('PRAGMA user_version').fetchone()[0]==5
    finally:upgraded.close()


def test_revocation_during_count_stops_decode_and_never_auto_regrants(setup):
    store,runtime,chats,caller,source=setup;source();original=runtime.count_chat
    # Revocation is controller state, not text accepted from the model.
    def revoked(*args):
        with store.transaction() as db:db.execute('UPDATE grants SET revoked_at=? WHERE capability=?',(now(),'memory.extract'))
        return original(*args)
    runtime.count_chat=revoked
    assert not chats.memory.step() and runtime.calls==[]
    queue=chats.memory.extractions(caller)['extractions'][0];assert queue['state']=='skipped'
    before=store.db.execute("SELECT count(*) FROM grants WHERE capability='memory.extract'").fetchone()[0]
    assert not chats.memory.step()
    assert store.db.execute("SELECT count(*) FROM grants WHERE capability='memory.extract'").fetchone()[0]==before
    runtime.count_chat=original
    chats.memory.retry(caller,queue['extraction_id'],MemoryRetryRequest(idempotency_key=identifier()))
    assert chats.memory.step()  # A new explicit owner retry authorizes a new attempt.


def test_revocation_at_terminal_discards_proposals_and_crash_retry_cannot_bypass_it(setup):
    store,runtime,chats,caller,source=setup;source();original=runtime.stream_chat
    def revoked(*args,**kwargs):
        for chunk in original(*args,**kwargs):
            if chunk.get('done'):
                with store.transaction() as db:db.execute('UPDATE grants SET revoked_at=? WHERE capability=?',(now(),'memory.extract'))
            yield chunk
    runtime.stream_chat=revoked
    assert not chats.memory.step() and chats.memory.page(caller)['facts']==[]
    with store.transaction() as db:db.execute("UPDATE memory_extraction_queue SET state='pending'")
    assert not chats.memory.step()
    assert chats.memory.extractions(caller)['extractions'][0]['state']=='skipped'
