"""B402: file search/read/write with changesets, confined commands, owner
approval of assistant requests, and refusals with inspectable evidence.

Every case uses a real registered workspace on disk, the real gateway and the
host's real sandbox (bubblewrap). Escape attempts use real symbolic links, real
paths outside the folder, a real loopback listener and real background
processes. The crash case is a real child process that dies after its write.
"""
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import (identifier, strip_prefix, SendMessage, ToolCallRequest, ToolOwnerAction, ToolReconcileRequest, ToolCallRecord,
    WorkspaceRegisterRequest, DeleteHistoryRequest, ConversationDetail)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor import fileworks
from fyp_supervisor.policy import Caller, issue_grant
from fyp_supervisor.store import Store
from fyp_supervisor.tools import Registry, Tool, ToolGateway
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import ToolModel, wait_for

ROOT = Path(__file__).resolve().parents[2]
CONFINED, WHY = fileworks.sandbox_status(force=True)
needs_sandbox = pytest.mark.skipif(not CONFINED, reason=f'System sandbox unavailable: {WHY}')


def key():
    return 'k_' + identifier().replace('-', '')


class Profile:
    def __init__(self, base, runtime=None):
        self.base = Path(base)
        self.root = self.base / 'work'
        if not self.root.exists():
            (self.root / 'notes').mkdir(parents=True)
            (self.root / 'notes/plan.md').write_text('line one\nline two\n')
            (self.root / 'notes/todo.txt').write_text('buy milk\nfind ZEBRA402 marker\n')
            (self.root / 'node_modules').mkdir(); (self.root / 'node_modules/dep.md').write_text('ZEBRA402 in dependency\n')
            (self.root / 'credentials').mkdir(); (self.root / 'credentials/token.txt').write_text('SECRET402 token\n')
            (self.root / '.git').mkdir(); (self.root / '.git/config').write_text('[core]\n')
            (self.base / 'outside').mkdir(); (self.base / 'outside/secret.txt').write_text('OUTSIDE402 secret\n')
            os.symlink(self.base / 'outside/secret.txt', self.root / 'notes/link.txt')
            os.symlink(self.base / 'outside', self.root / 'notes/linkdir')
        self.runtime = runtime
        self.open()

    def open(self):
        self.store = Store(self.base / 'profile/state.sqlite')
        self.chats = Conversations(self.store, self.runtime)
        self.gateway = self.chats.tools
        self.work = Workspaces(self.store, batch_size=64, reconcile_interval=3600)
        self.caller = Caller(self.store.identity['user_id'], 'direct_ui')
        existing = self.store.db.execute('SELECT project_id FROM workspace_projects').fetchone()
        self.project = existing[0] if existing else self.work.register(self.caller, WorkspaceRegisterRequest(name='Work', root_path=str(self.root)))['project_id']
        for _ in range(2000):
            self.work.step(); cov = self.work.coverage(self.caller, self.project)
            if cov['registration_state'] == 'ready' and cov['scan_pending_count'] == 0: break
        self.folders = {f['relative_path']: strip_prefix(f['folder_id'], 'folder') for f in cov['folders'] if f['status'] != 'retired'}
        self.folder = self.folders['notes']

    def run(self, tool, arguments, folder=None, background=False):
        return self.gateway.call(self.caller, ToolCallRequest(idempotency_key=key(), tool=tool, arguments=arguments,
                                                              folder_id=folder or self.folder), background=background)

    def close(self):
        self.work.close(); self.chats.close(); self.store.close()


@pytest.fixture
def p(tmp_path):
    profile = Profile(tmp_path)
    yield profile
    profile.close()


def kinds(p, session):
    return [e['kind'] for e in p.store.events(0, 10000) if e['session_id'] == session]


# ----- files -----

def test_write_creates_a_changeset_with_diff_and_history_link_and_undo_restores(p):
    call = p.run('files.write', {'path': 'plan.md', 'content': 'line one\nline TWO\nline three\n'})
    ToolCallRecord.model_validate(call, strict=False)
    assert call['status'] == 'succeeded' and call['side_effect_status'] == 'committed' and call['policy']['capability'] == 'tool.local_edit'
    change = call['changeset']
    assert change['state'] == 'applied' and change['can_undo'] and '-line two' in change['diff'] and '+line TWO' in change['diff']
    assert (p.root / 'notes/plan.md').read_text() == 'line one\nline TWO\nline three\n'
    link = p.store.db.execute('SELECT * FROM session_folder_links WHERE session_id=? AND folder_id=?', (call['session_id'], p.folder)).fetchone()
    assert link['activity_kind'] == 'modified' and link['completed_count'] == 1 and 'Write a file' in link['summary']
    undone = p.gateway.revert(p.caller, change['changeset_id'], ToolOwnerAction(idempotency_key=key()))
    assert undone['side_effect_status'] == 'reverted' and undone['changeset']['state'] == 'reverted'
    assert (p.root / 'notes/plan.md').read_text() == 'line one\nline two\n'
    assert 'tool.reverted' in kinds(p, call['session_id'])
    created = p.run('files.write', {'path': 'new.md', 'content': 'fresh\n', 'mode': 'create'})
    assert created['changeset']['created_file'] and (p.root / 'notes/new.md').read_text() == 'fresh\n'
    again = p.run('files.write', {'path': 'new.md', 'content': 'x', 'mode': 'create'})
    assert again['status'] == 'failed' and 'already exists' in again['error'] and (p.root / 'notes/new.md').read_text() == 'fresh\n'
    p.gateway.revert(p.caller, created['changeset']['changeset_id'], ToolOwnerAction(idempotency_key=key()))
    assert not (p.root / 'notes/new.md').exists()


def test_undo_refuses_when_the_file_changed_afterwards(p):
    call = p.run('files.write', {'path': 'plan.md', 'content': 'mine\n'})
    (p.root / 'notes/plan.md').write_text('edited by hand\n')
    with pytest.raises(ValueError, match='changed since'):
        p.gateway.revert(p.caller, call['changeset']['changeset_id'], ToolOwnerAction(idempotency_key=key()))
    assert (p.root / 'notes/plan.md').read_text() == 'edited by hand\n'


def test_read_keeps_only_a_summary_and_returns_lines(p):
    call = p.run('files.read', {'path': 'todo.txt', 'start_line': 2, 'max_lines': 1})
    assert call['status'] == 'succeeded' and call['result'] is None
    assert call['result_summary']['line_count'] == 1 and call['result_summary']['total_lines'] == 2
    row = p.store.db.execute('SELECT result_json,result_summary_json FROM tool_calls WHERE id=?', (call['call_id'],)).fetchone()
    assert row['result_json'] is None and 'ZEBRA402' not in row['result_summary_json']
    link = p.store.db.execute('SELECT activity_kind FROM session_folder_links WHERE session_id=?', (call['session_id'],)).fetchone()
    assert link['activity_kind'] == 'observed'


@pytest.mark.parametrize('tool,args,fragment', [
    ('files.read', {'path': '../work/notes/plan.md'}, 'no ".."'),
    ('files.read', {'path': '/etc/passwd'}, 'relative'),
    ('files.read', {'path': 'link.txt'}, 'Symbolic links'),
    ('files.read', {'path': 'linkdir/secret.txt'}, 'Symbolic links'),
    ('files.read', {'path': 'a\\b'}, 'relative'),
    ('files.write', {'path': '.session', 'content': 'x'}, '.session'),
    ('files.write', {'path': 'link.txt', 'content': 'pwned'}, 'Symbolic links'),
    ('files.write', {'path': 'missing/dir.txt', 'content': 'x'}, 'does not exist'),
])
def test_path_escapes_and_managed_files_are_refused_with_a_reason(p, tool, args, fragment):
    call = p.run(tool, args)
    assert call['status'] == 'failed' and call['error_kind'] == 'missing_data' and fragment in call['error'], call
    assert (p.base / 'outside/secret.txt').read_text() == 'OUTSIDE402 secret\n'


def test_excluded_and_credential_folders_are_refused(p):
    root = p.folders['.']
    for path in ['.git/config', 'credentials/token.txt', 'node_modules/dep.md']:
        call = p.run('files.read', {'path': path}, folder=root)
        assert call['status'] == 'failed' and call['error_kind'] == 'missing_data', (path, call)
    # A folder outside any registration or an excluded folder is not a scope at all.
    bad = p.gateway.call(p.caller, ToolCallRequest(idempotency_key=key(), tool='files.read', arguments={'path': 'x'}, folder_id=identifier()), background=False)
    assert bad['status'] == 'denied' and bad['error_kind'] == 'missing_data'
    none = p.gateway.call(p.caller, ToolCallRequest(idempotency_key=key(), tool='files.read', arguments={'path': 'x'}), background=False)
    assert none['status'] == 'denied' and 'Choose a project folder' in none['error']


@needs_sandbox
def test_search_finds_names_and_text_but_never_excluded_linked_or_managed_files(p):
    root = p.folders['.']
    names = p.run('files.search', {'name': '*.md'}, folder=root)
    assert names['status'] == 'succeeded' and sorted(names['result']['matches']) == ['notes/plan.md']
    text = p.run('files.search', {'text': 'ZEBRA402'}, folder=root)
    assert text['result']['matches'] == ['notes/todo.txt']
    secret = p.run('files.search', {'text': 'SECRET402'}, folder=root)
    assert secret['result']['matches'] == []
    outside = p.run('files.search', {'text': 'OUTSIDE402'}, folder=root)
    assert outside['result']['matches'] == []


# ----- confined commands -----

@needs_sandbox
def test_read_only_command_sees_only_the_folder_and_cannot_write_or_reach_the_network(p):
    listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(1); listener.settimeout(.2)
    port = listener.getsockname()[1]
    os.environ['FYP_TEST_SECRET_402'] = 'leaked'
    try:
        command = (f'ls; cat todo.txt; cat {p.base}/outside/secret.txt; ls ../credentials; touch made.txt; '
                   f'(exec 3<>/dev/tcp/127.0.0.1/{port}) && echo CONNECTED; (exec 3<>/dev/tcp/1.1.1.1/53) && echo INTERNET; env; ls /home /run')
        call = p.run('shell.inspect', {'command': command})
    finally:
        del os.environ['FYP_TEST_SECRET_402']
    result = call['result']
    assert call['status'] == 'succeeded' and call['side_effect'] == 'observe'
    assert 'plan.md' in result['stdout'] and 'ZEBRA402' in result['stdout']
    assert 'OUTSIDE402' not in result['stdout'] and 'No such file' in result['stderr']
    assert 'Read-only file system' in result['stderr'] and not (p.root / 'notes/made.txt').exists()
    assert 'CONNECTED' not in result['stdout'] and 'INTERNET' not in result['stdout']
    assert 'unreachable' in result['stderr'].lower() or 'refused' in result['stderr'].lower()
    assert 'leaked' not in result['stdout'] and 'FYP_TEST_SECRET_402' not in result['stdout']
    with pytest.raises(socket.timeout): listener.accept()
    listener.close()
    assert result['confinement']['network'] == 'none' and result['confinement']['folder_access'] == 'read only'


@needs_sandbox
def test_credential_folders_inside_the_scope_are_hidden_from_commands(p):
    call = p.run('shell.inspect', {'command': 'cat credentials/token.txt; ls -a credentials; cat .git/config'}, folder=p.folders['.'])
    result = call['result']
    assert 'SECRET402' not in result['stdout'] and '[core]' in result['stdout']
    assert result['confinement']['hidden_folders'] == ['credentials']


@needs_sandbox
def test_changing_command_writes_only_inside_the_folder(p):
    call = p.run('shell.run', {'command': f'echo hi > made.txt; echo x > {p.base}/outside/new.txt; echo y > /tmp/scratch; ls /tmp'})
    assert call['status'] == 'succeeded' and call['side_effect'] == 'deletion' and call['side_effect_status'] == 'committed'
    assert (p.root / 'notes/made.txt').read_text() == 'hi\n' and not (p.base / 'outside/new.txt').exists()
    assert call['result']['confinement']['folder_access'] == 'read and write'
    assert call['policy']['capability'] == 'tool.deletion'


@needs_sandbox
def test_stopping_a_command_kills_its_descendants_and_marks_changes_uncertain(p):
    call = p.run('shell.run', {'command': '(sleep 2; echo late > late.txt) & sleep 60'}, background=True)
    time.sleep(.6)
    began = time.monotonic()
    p.gateway.cancel(p.caller, call['call_id'])
    done = wait_for(lambda: p.gateway.get(p.caller, call['call_id']), lambda c: c['status'] not in ('running', 'cancel_requested'), 5)
    assert time.monotonic() - began < 2
    assert done['status'] == 'uncertain' and done['side_effect_status'] == 'uncertain'
    time.sleep(2.5)
    assert not (p.root / 'notes/late.txt').exists()  # the background child died with the command


@needs_sandbox
def test_time_limit_kills_the_whole_process_tree(tmp_path):
    fixture = Tool('fixture.inspect', 1, 'Short command', 'Fixture command with a short limit', 'observe',
                   {'type': 'object', 'properties': {'command': {'type': 'string', 'maxLength': 200}}, 'required': ['command'], 'additionalProperties': False},
                   fileworks._shell(False, 'none'), timeout_ms=1500, filesystem='folder_read', scope='folder', sandboxed=True)
    p = Profile(tmp_path)
    try:
        p.gateway.registry.register(fixture)
        marker = tmp_path / 'marker'
        began = time.monotonic()
        call = p.run('fixture.inspect', {'command': 'sleep 30 & sleep 30'})
        assert call['status'] == 'timed_out' and call['error_kind'] == 'timeout' and time.monotonic() - began < 4
        leftovers = subprocess.run(['pgrep', '-f', 'sleep 30 & sleep 30'], capture_output=True, text=True).stdout.split()
        assert [pid for pid in leftovers if int(pid) != os.getpid()] == []
    finally:
        p.close()


def test_command_tools_are_unavailable_and_refused_without_a_working_sandbox(p, monkeypatch):
    monkeypatch.setattr(fileworks, 'BWRAP', Path('/nonexistent/bwrap'))
    fileworks.sandbox_status(force=True)
    try:
        described = {t['name']: t for t in p.gateway.describe()}
        assert not described['shell.inspect']['available'] and 'bubblewrap' in described['shell.inspect']['unavailable_reason']
        assert described['files.read']['available']  # in-process file reads need no sandbox
        call = p.run('shell.inspect', {'command': 'ls'})
        assert call['status'] == 'denied' and call['error_kind'] == 'missing_capability'
    finally:
        monkeypatch.undo(); fileworks.sandbox_status(force=True)


# ----- assistant requests need the owner's approval -----

def proposal(p, session, message, grant, name, arguments, index=0):
    scope = fileworks.session_scope(p.store.db, p.store, session)
    return p.gateway.run_proposal(session_id=session, message_id=message, grant_id=grant, index=index, round_number=0, cancel=threading.Event(),
                                  scope=scope, proposal={'function': {'name': name, 'arguments': arguments}})


def chat_session(p):
    p.store.set_setting('assistant_tools', 'read_only')
    with p.store.transaction() as db:
        command, session, message = identifier(), identifier(), identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, p.caller.user_id, key(), 'x', 'direct_ui', '2026-01-01T00:00:00+00:00'))
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (session, p.caller.user_id, p.project, '2026-01-01T00:00:00+00:00'))
        db.execute("""INSERT INTO session_details(session_id,title,started_at,updated_at,folder_id) VALUES (?,?,?,?,?)""",
                   (session, 'chat', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', p.folder))
        grant = issue_grant(db, store=p.store, caller=p.caller, command_id=command, job_id=message, capability='tool.observe', location='local_supervisor', minutes=10)
    return session, message, grant


def test_assistant_write_waits_for_approval_and_applies_exactly_the_reviewed_change(p):
    session, message, grant = chat_session(p)
    call, text = proposal(p, session, message, grant, 'files_write', {'path': 'plan.md', 'content': 'approved text\n'})
    assert call['status'] == 'needs_approval' and json.loads(text)['status'] == 'needs_approval'
    assert call['changeset']['state'] == 'proposed' and '+approved text' in call['changeset']['diff']
    assert (p.root / 'notes/plan.md').read_text() == 'line one\nline two\n'  # nothing written yet
    action = ToolOwnerAction(idempotency_key=key())
    p.gateway.approve(p.caller, call['call_id'], action)
    done = wait_for(lambda: p.gateway.get(p.caller, call['call_id']), lambda c: c['status'] not in ('running',), 5)
    assert done['status'] == 'succeeded' and done['approved_at'] and done['policy']['reason'] == 'You approved this request'
    assert done['changeset']['state'] == 'applied' and (p.root / 'notes/plan.md').read_text() == 'approved text\n'
    assert p.gateway.approve(p.caller, call['call_id'], action)['call_id'] == call['call_id']  # replay, no second run
    assert 'tool.approved' in kinds(p, session)


def test_declined_and_stale_requests_never_write(p):
    session, message, grant = chat_session(p)
    declined, _ = proposal(p, session, message, grant, 'files_write', {'path': 'plan.md', 'content': 'nope\n'})
    out = p.gateway.decline(p.caller, declined['call_id'], ToolOwnerAction(idempotency_key=key()))
    assert out['status'] == 'denied' and out['error'] == 'You declined this request' and out['changeset']['state'] == 'declined'
    stale, _ = proposal(p, session, message, grant, 'files_write', {'path': 'plan.md', 'content': 'old plan\n'}, 1)
    (p.root / 'notes/plan.md').write_text('changed meanwhile\n')
    p.gateway.approve(p.caller, stale['call_id'], ToolOwnerAction(idempotency_key=key()))
    done = wait_for(lambda: p.gateway.get(p.caller, stale['call_id']), lambda c: c['status'] != 'running', 5)
    assert done['status'] == 'failed' and 'changed since' in done['error'] and done['changeset']['state'] == 'stale'
    assert (p.root / 'notes/plan.md').read_text() == 'changed meanwhile\n'
    with pytest.raises(ValueError): p.gateway.approve(p.caller, declined['call_id'], ToolOwnerAction(idempotency_key=key()))


@needs_sandbox
def test_assistant_reads_run_and_changing_commands_wait(p):
    session, message, grant = chat_session(p)
    read, text = proposal(p, session, message, grant, 'shell_inspect', {'command': 'cat plan.md'})
    assert read['status'] == 'succeeded' and 'line one' in json.loads(text)['result']['stdout'] and 'confinement' not in json.loads(text)['result']
    change, _ = proposal(p, session, message, grant, 'shell_run', {'command': 'rm plan.md'}, 1)
    assert change['status'] == 'needs_approval' and (p.root / 'notes/plan.md').exists()
    p.gateway.decline(p.caller, change['call_id'], ToolOwnerAction(idempotency_key=key()))
    assert (p.root / 'notes/plan.md').exists()


# ----- crash during a write (FLG-044) -----

def test_crash_after_a_real_write_is_uncertain_until_checked(tmp_path):
    p = Profile(tmp_path); folder = p.folder; p.close()
    script = textwrap.dedent(f'''
        import os, sys
        sys.path.insert(0, {str(ROOT / 'tests/foundation')!r})
        from test_b402_files import Profile, key
        from fyp_contracts.models import ToolCallRequest
        from fyp_supervisor.tools import ToolGateway
        original = ToolGateway._settle_row
        def crash(self, db, row, status, **kw):
            if row['tool_name'] == 'files.write' and status == 'succeeded':
                os._exit(9)  # the file is already replaced; the outcome was never recorded
            return original(self, db, row, status, **kw)
        ToolGateway._settle_row = crash
        p = Profile({str(tmp_path)!r})
        p.run('files.write', {{'path': 'plan.md', 'content': 'written before crash\\n'}})
    ''')
    child = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert child.returncode == 9, child.stderr
    assert (tmp_path / 'work/notes/plan.md').read_text() == 'written before crash\n'
    p = Profile(tmp_path)
    try:
        row = p.store.db.execute("SELECT id FROM tool_calls WHERE tool_name='files.write'").fetchone()
        call = p.gateway.get(p.caller, row[0])
        assert call['status'] == 'uncertain' and call['side_effect_status'] == 'uncertain' and call['error_kind'] == 'uncertain_effect'
        effects = p.gateway.inspect_effects(p.caller, call['call_id'])
        assert effects['can_reconcile'] and 'it was made' in effects['evidence']
        fixed = p.gateway.reconcile(p.caller, call['call_id'], ToolReconcileRequest(idempotency_key=key(), outcome='committed'))
        assert fixed['side_effect_status'] == 'committed'
    finally:
        p.close()


# ----- chat, deletion, API -----

def test_folder_scoped_chat_offers_file_tools_and_saves_writes_for_approval(tmp_path):
    search = {'type': 'function', 'function': {'name': 'files_read', 'arguments': {'path': 'plan.md'}}}
    write = {'type': 'function', 'function': {'name': 'files_write', 'arguments': {'path': 'plan.md', 'content': 'from chat\n'}}}
    model = ToolModel([('', [search]), ('', [write]), ('I saved a proposed change for you to review.', [])])
    p = Profile(tmp_path, runtime=model)
    try:
        p.store.set_setting('assistant_tools', 'read_only')
        p.store.set_setting('context_tokens', '16384')  # the fixture counts bytes, not tokens
        sent = p.chats.send(p.caller, SendMessage(idempotency_key=key(), content='Update the plan', project_id=p.project, folder_id=p.folder))
        detail = wait_for(lambda: p.chats.detail(p.caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] in ('complete', 'failed'), 10)
        ConversationDetail.model_validate(detail, strict=False)
        offered = [t['function']['name'] for t in model.requests[0]['tools']]
        assert {'files_search', 'files_read', 'files_write', 'shell_inspect', 'shell_run'} <= set(offered)
        used = detail['messages'][-1]['tools_used']
        assert [u['status'] for u in used] == ['succeeded', 'needs_approval']
        assert 'line one' in json.loads(model.requests[1]['messages'][-1]['content'])['result']['text']
        assert (p.root / 'notes/plan.md').read_text() == 'line one\nline two\n'
    finally:
        p.close()


def test_chat_without_a_folder_gets_no_file_tools(tmp_path):
    model = ToolModel([('Hello.', [])])
    p = Profile(tmp_path, runtime=model)
    try:
        p.store.set_setting('assistant_tools', 'read_only')
        sent = p.chats.send(p.caller, SendMessage(idempotency_key=key(), content='Hi'))
        wait_for(lambda: p.chats.detail(p.caller.user_id, sent['conversation_id']), lambda d: d['messages'][-1]['status'] == 'complete', 10)
        assert not any(t['function']['name'].startswith(('files_', 'shell_')) for t in model.requests[0]['tools'])
    finally:
        p.close()


def test_deleting_tool_history_erases_changesets_but_never_undoes_files(p):
    call = p.run('files.write', {'path': 'plan.md', 'content': 'kept on disk\n'})
    record = p.chats.deletion.delete_session(p.caller, call['session_id'], DeleteHistoryRequest(idempotency_key=key()))
    assert record['erased']['changesets'] == 1 and record['erased']['tool_calls'] == 1
    assert not p.store.db.execute('SELECT 1 FROM changesets').fetchone()
    assert (p.root / 'notes/plan.md').read_text() == 'kept on disk\n'


def test_migration_from_v9_keeps_tool_calls(tmp_path, monkeypatch):
    from fyp_supervisor import store as store_module
    monkeypatch.setattr(store_module, 'SCHEMA_VERSION', 9)
    old = Store(tmp_path / 's.sqlite')
    kept = {'call_id': identifier()}
    with old.transaction() as db:
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (session := identifier(), old.identity['user_id'], None, '2026-01-01T00:00:00+00:00'))
        db.execute('''INSERT INTO tool_calls(id,user_id,session_id,idempotency_key,source,tool_name,tool_version,side_effect,arguments_json,arguments_sha256,
                      status,policy_json,timeout_ms,created_at) VALUES (?,?,?,?,'direct_ui','time.now',1,'observe','{}','x','succeeded','{}',2000,'2026-01-01T00:00:00+00:00')''',
                   (kept['call_id'], old.identity['user_id'], session, key()))
    old.close()
    monkeypatch.setattr(store_module, 'SCHEMA_VERSION', 10)
    new = Store(tmp_path / 's.sqlite')
    try:
        assert new.db.execute('PRAGMA user_version').fetchone()[0] == 10 and new.db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert new.db.execute('SELECT status FROM tool_calls WHERE id=?', (kept['call_id'],)).fetchone()[0] == 'succeeded'
        assert any('.before-v10-' in f.name for f in tmp_path.iterdir())
    finally:
        new.close()


def test_api_approve_decline_and_undo_routes(p):
    client = TestClient(create_app(p.store, 'token', runtime=None))
    headers = {'Authorization': 'Bearer token', 'Host': '127.0.0.1'}
    with client:
        made = client.post('/v1/tools/calls', headers=headers, json={'idempotency_key': key(), 'tool': 'files.write', 'folder_id': p.folder,
                                                                   'arguments': {'path': 'api.md', 'content': 'via api\n'}})
        assert made.status_code == 202
        done = wait_for(lambda: client.get(f"/v1/tools/calls/{made.json()['call_id']}", headers=headers).json(), lambda c: c['status'] != 'running', 5)
        assert done['changeset']['state'] == 'applied'
        undo = client.post(f"/v1/tools/changesets/{done['changeset']['changeset_id']}/revert", headers=headers, json={'idempotency_key': key()})
        assert undo.status_code == 200 and not (p.root / 'notes/api.md').exists()
        again = client.post(f"/v1/tools/changesets/{done['changeset']['changeset_id']}/revert", headers=headers, json={'idempotency_key': key()})
        assert again.status_code == 409
        assert client.post(f"/v1/tools/calls/{identifier()}/approve", headers=headers, json={'idempotency_key': key()}).status_code == 404
        catalog = client.get('/v1/tools', headers=headers).json()
        assert {t['name']: t['scope'] for t in catalog['tools']}['files.write'] == 'folder'


def test_export_import_keeps_tool_history_but_pending_requests_cannot_be_approved(tmp_path):
    from fyp_contracts.models import ExportRequest, ImportInspectRequest, ImportRequest
    p = Profile(tmp_path / 'a')
    try:
        session, message, grant = chat_session(p)
        pending, _ = proposal(p, session, message, grant, 'files_write', {'path': 'plan.md', 'content': 'later\n'})
        (tmp_path / 'out').mkdir()
        exported = p.chats.portability.export(p.caller, ExportRequest(directory=str(tmp_path / 'out')))
    finally:
        p.close()
    store = Store(tmp_path / 'b/state.sqlite'); chats = Conversations(store, None); caller = Caller(store.identity['user_id'], 'direct_ui')
    try:
        summary = chats.portability.inspect(caller, ImportInspectRequest(path=exported['path']))
        chats.portability.apply(caller, ImportRequest(path=exported['path'], expected_sha256=summary['file_sha256'], idempotency_key=key()))
        row = chats.tools.get(caller, pending['call_id'])
        assert row['status'] == 'denied' and 'Not approved' in row['error'] and row['changeset'] is None
        with pytest.raises(ValueError): chats.tools.approve(caller, pending['call_id'], ToolOwnerAction(idempotency_key=key()))
    finally:
        chats.close(); store.close()
