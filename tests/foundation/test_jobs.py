import json
import time
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import StartCheck
from fyp_supervisor.api import create_app
from fyp_supervisor.jobs import Jobs
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store
from test_runtime import start, stop, call


def wait_for(read, predicate, timeout=7):
    deadline = time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=read()
        if predicate(value):return value
        time.sleep(.025)
    raise AssertionError('Job did not reach expected state within deadline')


def test_durable_ack_idempotence_owner_boundary_and_delivery_replay(tmp_path):
    store=Store(tmp_path/'state.sqlite')
    try:
        with TestClient(create_app(store,'secret'),base_url='http://127.0.0.1',headers={'Authorization':'Bearer secret'}) as client:
            body={'idempotency_key':'retryable_check','steps':10,'delay_ms':50}
            response=client.post('/v1/commands/check',json=body)
            assert response.status_code==202
            job=response.json()
            assert client.post('/v1/commands/check',json=body).json()['job_id']==job['job_id']
            assert client.post('/v1/commands/check',json={**body,'steps':11}).status_code==409
            assert client.post('/v1/commands/check',json={**body,'source':'direct_ui','user_id':store.identity['user_id']}).status_code==422
            assert client.post('/v1/jobs/not-a-uuid/cancel',json={}).status_code==422
            wait_for(lambda:client.get('/v1/jobs').json()['jobs'][0],lambda j:j['status']=='completed')
            events=client.get('/v1/events').json()['events']
            assert [e['session_sequence'] for e in events]==list(range(1,len(events)+1))
            assert all(e['privacy']=='local_only' for e in events)
            assert store.db.execute("SELECT count(*) FROM outbox WHERE state='pending'").fetchone()[0]==len(events)
            cursor=events[-1]['seq']
            assert client.post('/v1/events/ack',json={'through':cursor}).status_code==200
            assert client.post('/v1/events/ack',json={'through':cursor}).status_code==200
            assert client.post('/v1/events/ack',json={'through':cursor+100}).status_code==409
            assert store.db.execute("SELECT count(*) FROM outbox WHERE state='pending'").fetchone()[0]==0
            assert client.get('/v1/events').json()['events']==events
            assert client.get('/v1/events',params={'after':cursor}).json()['events']==[]
            with client.websocket_connect('ws://127.0.0.1/v1/events/ws?after=0') as socket:
                assert socket.receive_json()['events']==events
    finally:store.close()


@pytest.mark.parametrize('revoked',[False,True])
def test_cancel_and_revoke_before_execution_and_untrusted_creation(tmp_path,revoked):
    store=Store(tmp_path/'state.sqlite');jobs=Jobs(store)
    caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        with pytest.raises(PolicyDenied):
            jobs.create(Caller(caller.user_id,'model'),StartCheck(idempotency_key='untrusted_check'))
        job=jobs.create(caller,StartCheck(idempotency_key='stopped_check',steps=20,delay_ms=50))
        jobs.control(caller,job['job_id'],revoke=revoked)
        jobs.start()
        final=wait_for(lambda:jobs.list()[0],lambda j:j['status'] in {'cancelled','failed'})
        assert final['progress']==0
        assert final['status']==('failed' if revoked else 'cancelled')
        if revoked:
            assert any(e['kind']=='policy.decision' and e['data']['allowed'] is False for e in store.events())
    finally:jobs.close();store.close()


def test_live_cancel_bounded_and_queue_limit(tmp_path):
    store=Store(tmp_path/'state.sqlite');jobs=Jobs(store);caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        first=jobs.create(caller,StartCheck(idempotency_key='live_cancel_test',steps=100,delay_ms=100))
        for index in range(9):jobs.create(caller,StartCheck(idempotency_key=f'queued_job_{index}'))
        with pytest.raises(ValueError,match='full'):jobs.create(caller,StartCheck(idempotency_key='queue_overflow'))
        jobs.start()
        running=wait_for(lambda:next(j for j in jobs.list() if j['job_id']==first['job_id']),lambda j:j['status']=='running')
        began=time.monotonic();jobs.control(caller,first['job_id'])
        final=wait_for(lambda:next(j for j in jobs.list() if j['job_id']==first['job_id']),lambda j:j['status']=='cancelled')
        assert time.monotonic()-began<1
        assert running['progress']<=final['progress']<100
        progress=final['progress'];time.sleep(.2)
        assert next(j for j in jobs.list() if j['job_id']==first['job_id'])['progress']==progress
    finally:jobs.close();store.close()


def test_real_crash_recovers_committed_checkpoints_exactly_once(tmp_path):
    profile=tmp_path/'profile';process,connection=start(profile)
    body={'idempotency_key':'crash_recovery_check','steps':30,'delay_ms':100}
    try:
        acknowledged=call(connection,'/v1/commands/check',post=True,body=body)
        before=wait_for(lambda:call(connection,'/v1/jobs')['jobs'][0],lambda j:j['progress']>=3)
        process.kill();process.wait(timeout=3)
    finally:stop(process,connection)
    process,recovered=start(profile)
    try:
        assert recovered['identity']==connection['identity']
        assert recovered['token']!=connection['token']
        assert call(recovered,'/v1/commands/check',post=True,body=body)['job_id']==acknowledged['job_id']
        final=wait_for(lambda:call(recovered,'/v1/jobs')['jobs'][0],lambda j:j['status']=='completed')
        assert final['progress']==30 and before['progress']<30
        events=call(recovered,'/v1/events')['events']
        assert [e['data']['completed'] for e in events if e['kind']=='job.progress']==list(range(1,31))
        assert len({e['event_id'] for e in events})==len(events)
        assert any(e['kind']=='job.recovered' for e in events)
    finally:stop(process,recovered)


def test_event_pages_replay_beyond_first_page_without_loss(tmp_path):
    store=Store(tmp_path/'state.sqlite');jobs=Jobs(store);caller=Caller(store.identity['user_id'],'direct_ui')
    try:
        for index in range(2):jobs.create(caller,StartCheck(idempotency_key=f'pagination_check_{index}',steps=80,delay_ms=20))
        jobs.start()
        wait_for(jobs.list,lambda rows:all(row['status']=='completed' for row in rows),timeout=10)
        first=store.events()
        assert len(first)==256
        store.acknowledge(first[-1]['seq'])
        second=store.events(first[-1]['seq'])
        assert second and len(second)<256
        all_events=first+second
        assert [event['seq'] for event in all_events]==list(range(1,len(all_events)+1))
        assert store.db.execute("SELECT count(*) FROM outbox WHERE state='pending'").fetchone()[0]==len(second)
        store.acknowledge(second[-1]['seq'])
        assert store.events()==first  # Ack never truncates canonical history.
    finally:jobs.close();store.close()
