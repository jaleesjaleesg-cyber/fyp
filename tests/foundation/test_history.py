"""B301 persistence, honest outcomes, replay, authority and migration proofs."""
from fyp_supervisor.store import SCHEMA_VERSION
import hashlib
import json
import sqlite3
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (HistorySessionRequest, SessionActionRequest, HistoryOutcomeRequest,
                                 HistoryDetail, HistorySessionPage, prefixed_id, identifier, now,
                                 SendMessage, SessionActionResult)
from fyp_supervisor.api import create_app
from fyp_supervisor.history import History
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store, MIGRATION, MIGRATION_2, CHECKSUM, CHECKSUM_2, CHECKSUM_3


@pytest.fixture
def setup_history(tmp_path):
    store = Store(tmp_path / 'state.sqlite')
    history = History(store)
    caller = Caller(store.identity['user_id'], 'direct_ui')
    project = history.project(caller, 'One project')['project_id']
    folders = [history.folder(caller, project, path)['folder_id'] for path in ['src/one', 'src/two', 'untouched']]
    session = history.create(caller, HistorySessionRequest(title='Cross-folder work', project_id=project, folder_ids=folders[:2]))['session_id']
    yield store, history, caller, project, folders, session
    store.close()


def action(session, **kwargs):
    return SessionActionRequest(idempotency_key='report_' + identifier(), session_id=session, tool_identity='owner.file-report', **kwargs)


def test_cross_folder_actual_file_work_and_failed_attempt_survive_restart(setup_history, tmp_path):
    store, history, caller, project, folders, session = setup_history
    # Actual task fixture: one failed read followed by real writes into siblings.
    root = tmp_path / 'fixture'; (root / 'src/one').mkdir(parents=True); (root / 'src/two').mkdir()
    with pytest.raises(FileNotFoundError):
        (root / 'src/one/missing.txt').read_text()
    history.record(caller, action(session, target_paths=['src/one'], status='failed', error='File missing', open_item='Create the missing report'))
    for directory in ['src/one', 'src/two']:
        (root / directory / 'result.txt').write_text('checked marker')
    request = action(session, target_paths=['src/one', 'src/two'], operation_kind='modify', status='succeeded',
                     result_summary='Wrote checked marker', artifact_name='report.txt', artifact_content='checked marker',
                     decision='Keep related work in one session', resolve_open_items=True)
    result = history.record(caller, request)
    assert history.record(caller, request) == result  # Response-loss retry is safe.
    SessionActionResult.model_validate(result, strict=False)
    with pytest.raises(ValueError, match='different input'):
        history.record(caller, request.model_copy(update={'result_summary': 'Changed payload'}))
    with pytest.raises(ValueError, match='mixed'):
        history.finish(caller, session, HistoryOutcomeRequest(outcome='succeeded', summary='All done'))
    history.finish(caller, session, HistoryOutcomeRequest(outcome='mixed', summary='First read failed; wrote two reports'))
    snapshot = history.detail(caller, session)
    HistoryDetail.model_validate(snapshot, strict=False)
    links = {l['relative_path']: l for l in snapshot['folder_links']}
    assert set(links) == {'.', 'src', 'src/one', 'src/two'}
    assert links['src/one']['attempt_count'] == 2 and links['src/one']['failure_count'] == 1
    assert links['src/one']['outcome'] == 'mixed' and links['src/one']['completed_count'] == 1
    assert links['src/two']['relationship'] == 'direct'
    assert links['src']['attempt_count'] == 2  # Shared ancestor counts successful multi-folder attempt once.
    assert links['src']['relationship'] == 'descendant_rollup'
    assert 'checked marker' not in links['src']['summary']  # No private child text in broader summary.
    assert snapshot['open_items'][0]['status'] == 'resolved'
    assert len(snapshot['actions']) == 2 and len(snapshot['decisions']) == 1
    assert all(a['record_source'] == 'owner_report' and not a['execution_timing_verified'] for a in snapshot['actions'])
    artifact = history.artifact(caller, result['artifact_id'])
    assert artifact['content'] == 'checked marker' and artifact['sha256'] == hashlib.sha256(b'checked marker').hexdigest()
    path = store.path; backup = tmp_path / 'restart.sqlite'; store.backup(backup)
    reopened = Store(backup)
    try:
        assert History(reopened).detail(caller, session) == snapshot
        assert History(reopened).artifact(caller, result['artifact_id']) == artifact
    finally:
        reopened.close()
    assert not (root / '.session').exists()  # No hidden filesystem registration/projection.


def test_read_is_observation_and_unfinished_attempt_is_not_success(setup_history):
    store, history, caller, project, folders, session = setup_history
    history.record(caller, action(session, target_paths=['src/one'], status='succeeded', operation_kind='observe', result_summary='Read a file'))
    history.record(caller, action(session, target_paths=['src/two'], status='attempted', operation_kind='modify'))
    detail = history.detail(caller, session)
    links = {l['relative_path']: l for l in detail['folder_links']}
    assert links['src/one']['activity_kind'] == 'observed' and links['src/one']['completed_count'] == 0
    assert links['src/two']['outcome'] == 'in_progress' and links['src/two']['completed_count'] == 0
    assert detail['session']['outcome'] == 'in_progress' and detail['session']['ended_at'] is None


def test_cross_project_and_untrusted_actor_refused_without_mutation(setup_history):
    store, history, caller, project, folders, session = setup_history
    other = history.project(caller, 'Private sibling')['project_id']
    foreign_folder = history.folder(caller, other, 'secret')['folder_id']
    before = store.db.total_changes
    for actor in [Caller(caller.user_id, 'model'), Caller(str(uuid4()), 'direct_ui')]:
        with pytest.raises(PolicyDenied): history.detail(actor, session)
        with pytest.raises(PolicyDenied): history.record(actor, action(session))
        with pytest.raises(PolicyDenied): history.project(actor, 'Injected')
    assert store.db.total_changes == before
    with pytest.raises(ValueError, match='outside'):
        history.create(caller, HistorySessionRequest(title='Denied', project_id=project, folder_ids=[foreign_folder]))
    with pytest.raises(ValueError):
        history.record(caller, action(session, project_id=other, target_paths=['secret']))
    assert not history.list(caller, project_id=other)['sessions']
    with pytest.raises(KeyError): history.detail(caller, identifier())
    HistorySessionPage.model_validate(history.list(caller, project_id=project), strict=False)


@pytest.mark.parametrize('path', ['../outside', '/tmp/private', 'src/../../outside', 'C:/secret', 'src\\one', './src', 'src//one'])
def test_logical_folder_paths_reject_escape_and_aliases(setup_history, path):
    store, history, caller, project, folders, session = setup_history
    with pytest.raises(ValueError): history.folder(caller, project, path)


def test_invalid_report_rolls_back_all_events_artifacts_and_links(setup_history):
    store, history, caller, project, folders, session = setup_history
    before = history.detail(caller, session)
    req = action(session, status='failed', target_paths=['src/one'], artifact_name='x.txt', artifact_content='rollback', resolve_open_items=True)
    with pytest.raises(ValueError): history.record(caller, req)
    assert history.detail(caller, session) == before
    assert store.db.execute('SELECT count(*) FROM session_artifacts').fetchone()[0] == 0
    assert store.db.execute('SELECT count(*) FROM commands WHERE idempotency_key=?', (req.idempotency_key,)).fetchone()[0] == 0
    with pytest.raises(ValueError, match='Credentials'):
        history.record(caller, action(session, arguments={'nested': [{'api_key': 'do-not-store'}]}))
    with pytest.raises(ValueError): history.record(caller, action(session, artifact_name='../bad', artifact_content='x'))
    assert history.detail(caller, session) == before


def test_event_pagination_and_content_hash_detect_tampering(setup_history):
    store, history, caller, project, folders, session = setup_history
    result = history.record(caller, action(session, status='succeeded', artifact_name='utf8.txt', artifact_content='سلام'))
    one = history.detail(caller, session, limit=1)
    assert one['has_more_events'] and len(one['events']) == 1
    two = history.detail(caller, session, after=one['events_after'], limit=1)
    assert two['events'][0]['session_sequence'] == one['events'][0]['session_sequence'] + 1
    artifact = history.artifact(caller, result['artifact_id'])
    assert artifact['byte_size'] == len('سلام'.encode())
    with store.transaction() as db:
        db.execute("UPDATE events SET data=? WHERE kind='artifact.recorded'", (json.dumps({'content': 'tampered'}),))
    with pytest.raises(ValueError, match='hash'): history.artifact(caller, result['artifact_id'])


def test_history_api_requires_auth_and_returns_validated_local_records(tmp_path):
    store = Store(tmp_path / 'api.sqlite')
    with TestClient(create_app(store, 'secret'), base_url='http://127.0.0.1') as client:
        assert client.get('/v1/history/sessions').status_code == 401
        client.headers['Authorization'] = 'Bearer secret'
        project = client.post('/v1/history/projects', json={'name': 'History'}).json()['project_id']
        folder = client.post('/v1/history/folders', json={'project_id': project, 'relative_path': 'work'}).json()['folder_id']
        response = client.post('/v1/history/sessions', json={'title': 'One task', 'project_id': project, 'folder_ids': [folder]})
        assert response.status_code == 201
        session = response.json()['session_id']
        request = action(session, target_paths=['work'], status='succeeded', artifact_name='proof.txt', artifact_content='API proof').model_dump(mode='json')
        response = client.post('/v1/history/actions', json=request)
        assert response.status_code == 201, response.text
        assert client.post('/v1/history/actions', json=request).json() == response.json()
        assert client.post('/v1/history/actions', json={**request, 'source': 'gateway'}).status_code == 422
        assert client.post('/v1/history/actions', json={**request, 'grant_id': identifier()}).status_code == 422
        assert client.get('/v1/history/sessions/' + session + '?after=-1').status_code == 422
        detail = client.get('/v1/history/sessions/' + session).json()
        HistoryDetail.model_validate(detail, strict=False)
        assert detail['actions'][0]['side_effect_status'] == 'none'
        assert client.get('/v1/history/artifacts/' + response.json()['artifact_id']).json()['content'] == 'API proof'
        assert client.get('/v1/history/sessions/' + identifier()).status_code == 404
        assert client.post('/v1/settings', json={'personal_fact_extraction': 'off'}).status_code == 200
        assert client.post('/v1/messages', json={'content': 'private', 'idempotency_key': 'temporary1', 'temporary': True}).status_code == 409
    store.close()


def test_nested_transaction_failure_does_not_commit_partial_history(tmp_path):
    store = Store(tmp_path / 'nested.sqlite')
    with store.transaction() as db:
        db.execute("INSERT INTO metadata VALUES ('outer','kept')")
        with pytest.raises(RuntimeError):
            with store.transaction() as inner:
                inner.execute("INSERT INTO metadata VALUES ('inner','must rollback')")
                raise RuntimeError('failed nested operation')
        assert db.execute("SELECT value FROM metadata WHERE key='inner'").fetchone() is None
    assert store.db.execute("SELECT value FROM metadata WHERE key='outer'").fetchone()[0] == 'kept'
    store.close()


@pytest.mark.parametrize('draft_m3', [False, True])
def test_v2_upgrade_preserves_identity_events_and_private_restore_backup(tmp_path, draft_m3):
    path = tmp_path / 'old.sqlite'
    user, machine, session, event = [str(uuid4()) for _ in range(4)]
    with sqlite3.connect(path) as db:
        db.executescript(MIGRATION + MIGRATION_2)
        db.executemany('INSERT INTO metadata VALUES (?,?)', [('migration_1_sha256', CHECKSUM), ('migration_2_sha256', CHECKSUM_2), ('user_id', user), ('machine_id', machine)])
        db.execute('INSERT INTO users VALUES (?)', (user,)); db.execute('INSERT INTO machines VALUES (?,?)', (machine, user))
        db.execute('INSERT INTO sessions VALUES (?,?,NULL,?)', (session, user, now()))
        db.execute("INSERT INTO events VALUES (1,?,?,1,NULL,?,?,?,'legacy.event','{}')", (event, session, user, machine, now()))
        db.execute('PRAGMA user_version=2')
        if draft_m3:
            from fyp_supervisor.store import MIGRATION_3
            db.executescript(MIGRATION_3)
            db.execute("INSERT INTO metadata VALUES ('migration_3_sha256',?)", (CHECKSUM_3,))
    store = Store(path)
    assert store.db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    assert store.public_identity()['user_id'] == user
    assert store.events()[0]['event_id'] == event
    History(store)
    assert History(store).detail(Caller(user, 'direct_ui'), session)['session']['session_id'] == session
    assert prefixed_id('session', session) == 'session_' + session  # Never rewrite a v4 ID into fake v7.
    backup = next(tmp_path.glob('old.sqlite.before-v3-*'))
    assert backup.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup) as db: assert db.execute('PRAGMA user_version').fetchone()[0] == 2
    assert store.db.execute('PRAGMA foreign_key_check').fetchall() == []
    store.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE metadata SET value='bad' WHERE key='migration_3_sha256'")
    with pytest.raises(RuntimeError, match='checksum'): Store(path)


def test_scoped_chat_records_actual_native_generation_and_reopens_durably(tmp_path):
    from pathlib import Path
    from fyp_supervisor.native_runtime import NativeRuntime, default_backend
    from fyp_supervisor.conversations import Conversations
    from engine_stub import wait_for
    root = Path(__file__).resolve().parents[2]
    models = root / '.local/m0/models'
    if not (default_backend() / 'fyp-inference').is_file() or not models.is_dir():
        pytest.skip('Source-built worker and prepared model weights unavailable')
    store = Store(tmp_path / 'native.sqlite')
    runtime = NativeRuntime(store, tmp_path / 'profile', models_dir=models)
    chats = None
    try:
        runtime.request_start(probe=True)
        wait_for(runtime.status, lambda status: status['state'] == 'ready', 90)
        chats = Conversations(store, runtime)
        history = chats.history; caller = Caller(store.identity['user_id'], 'direct_ui')
        project = history.project(caller, 'Native proof')['project_id']
        folder = history.folder(caller, project, 'src')['folder_id']
        sent = chats.send(caller, SendMessage(idempotency_key='history_native_01', content='Say hello in a single short sentence.', project_id=project, folder_id=folder))
        reply = wait_for(lambda: chats.detail(caller.user_id, sent['conversation_id'])['messages'][-1], lambda m: m['status'] in {'complete', 'failed'}, 90)
        assert reply['status'] == 'complete', reply
        summary = chats.detail(caller.user_id, sent['conversation_id'])['conversation']
        assert summary['project_id'] == project
        detail = history.detail(caller, summary['session_id'])
        assert detail['session']['outcome'] == 'succeeded'
        assert detail['session']['execution_locations'] == ['local_runtime']
        assert {e['kind'] for e in detail['events']} >= {'message.queued', 'message.started', 'policy.decision', 'message.completed'}
        assert len(detail['messages']) == 2 and detail['messages'][-1]['content'] == reply['content']
        assert detail['folder_links'][0]['folder_id'] == folder
        assert detail['folder_links'][0]['completed_count'] == 0  # Chat is not file work.
        sibling = history.project(caller, 'Other')['project_id']
        with pytest.raises(ValueError, match='scope'):
            chats.send(caller, SendMessage(idempotency_key='history_wrong_scope', content='Do not send', conversation_id=sent['conversation_id'], project_id=sibling))
        assert len(chats.detail(caller.user_id, sent['conversation_id'])['messages']) == 2
        backup = tmp_path / 'native-restored.sqlite'; store.backup(backup)
        restored = Store(backup)
        try:
            assert History(restored).detail(caller, summary['session_id']) == detail
        finally:
            restored.close()
    finally:
        if chats is not None: chats.close()
        runtime.close(); store.close()
