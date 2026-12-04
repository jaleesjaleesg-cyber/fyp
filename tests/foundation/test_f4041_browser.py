"""F404-1: the sandboxed interactive browser with a dedicated profile.

Real headless Firefox in the real sandbox, driven over WebDriver BiDi, against
a real local site (test names pinned to loopback). One case uses the real
public internet and runs only with FYP_NETWORK_TESTS=1.
"""
import http.server
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs
import pytest
from fyp_contracts.models import identifier, ToolCallRequest, ToolOwnerAction, SiteRequest, DeleteHistoryRequest
from fyp_supervisor import browser as browser_module, webreader
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.policy import Caller, issue_grant
from fyp_supervisor.store import Store
from fyp_supervisor.traces import Traces
from test_b401_tools import wait_for

ROOT = Path(__file__).resolve().parents[2]
READY = browser_module.Browser.available()[0]
pytestmark = pytest.mark.skipif(not READY, reason='Firefox or the system sandbox is unavailable')
SEEN = []


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, body, headers=()):
        data = body.encode()
        self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
        for k, v in headers: self.send_header(k, v)
        self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        SEEN.append({'method': 'GET', 'path': self.path, 'host': self.headers.get('Host'), 'cookie': self.headers.get('Cookie')})
        port = self.server.server_port
        if self.path == '/home':
            self.reply(f'''<html><head><title>Garden home</title></head><body><h1>Beds F4041</h1>
                <a href="/about">About the garden</a> <a href="http://other.test:{port}/elsewhere">Elsewhere</a>
                <form action="/submit" method="post"><input name="q" placeholder="Search plants"><input type="password" name="pw" placeholder="Password">
                <button type="submit">Search</button></form>
                <script>setTimeout(() => fetch('/beacon'), 1500)</script></body></html>''', [('Set-Cookie', 'garden=F4041; Path=/')])
        elif self.path == '/about':
            self.reply('<html><head><title>About</title></head><body><p>About page F4041</p></body></html>')
        elif self.path == '/slow':
            time.sleep(20); self.reply('<html><body>late</body></html>')
        else:
            self.reply('<html><body>ok</body></html>')

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        body = parse_qs(self.rfile.read(length).decode())
        SEEN.append({'method': 'POST', 'path': self.path, 'form': body})
        self.reply(f"<html><head><title>Results</title></head><body>Results for {body.get('q', [''])[0]}</body></html>")


@pytest.fixture
def site(monkeypatch):
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(browser_module, 'ALLOW_PRIVATE_FOR_TESTS', True)
    monkeypatch.setattr(webreader, 'ALLOW_HTTP_FOR_TESTS', True)
    original = browser_module.Proxy._resolve
    monkeypatch.setattr(browser_module.Proxy, '_resolve', lambda self, host, port: '127.0.0.1' if host.endswith('.test') else original(self, host, port))
    SEEN.clear()
    yield f'http://garden.test:{server.server_port}'
    server.shutdown()


class P:
    def __init__(self, path):
        self.store = Store(path); self.chats = Conversations(self.store, None)
        self.gateway = self.chats.tools; self.caller = Caller(self.store.identity['user_id'], 'direct_ui')

    def run(self, tool, args=None, background=False):
        return self.gateway.call(self.caller, ToolCallRequest(idempotency_key=key(), tool=tool, arguments=args or {}), background=background)

    def close(self):
        self.chats.close(); self.store.close()


@pytest.fixture
def p(tmp_path):
    profile = P(tmp_path / 'p/s.sqlite')
    yield profile
    profile.close()


def key():
    return 'k_' + identifier().replace('-', '')


def element(call, label, kind=None):
    return next(e['ref'] for e in call['result_summary']['elements'] if label in e['label'] and (kind is None or e['kind'] == kind))


def test_owner_browses_follows_goes_back_and_keeps_screenshots_private(p, site):
    opened = p.run('browser.open', {'url': site + '/home'})
    assert opened['status'] == 'succeeded', opened
    page = opened['result_summary']
    assert page['title'] == 'Garden home' and 'Beds F4041' in page['text_excerpt']
    assert {e['host'] for e in page['network']['contacted']} == {'garden.test'} and page['network']['profile'] == 'Dedicated browser profile'
    assert {e['kind'] for e in page['elements']} == {'link', 'field', 'button'}
    followed = p.run('browser.follow', {'ref': element(opened, 'About')})
    assert followed['status'] == 'succeeded' and followed['result_summary']['title'] == 'About'
    back = p.run('browser.back')
    assert back['result_summary']['title'] == 'Garden home'
    shot = p.run('browser.screenshot')
    assert shot['status'] == 'succeeded' and shot['result_summary']['screenshot']['bytes'] > 1000
    image = p.gateway.artifact(p.caller, shot['call_id'])
    assert image['media_type'] == 'image/png' and image['byte_size'] == shot['result_summary']['screenshot']['bytes']
    row = p.store.db.execute('SELECT result_json,result_summary_json FROM tool_calls WHERE id=?', (shot['call_id'],)).fetchone()
    assert row['result_json'] is None and 'data' not in json.loads(row['result_summary_json'])['screenshot']
    config = Traces(p.store, p.chats).session(p.caller, opened['session_id'])['configurations'][0]['body']
    assert config['tool'] == 'browser.open' and config['sandbox']['network'] == 'site connection only'


def test_the_profile_is_dedicated_persistent_and_clearable(p, site):
    p.run('browser.open', {'url': site + '/home'}); p.run('browser.open', {'url': site + '/about'})
    assert SEEN[0]['cookie'] is None and SEEN[-1]['cookie'] == 'garden=F4041'  # its own cookie, kept in its own profile
    status = p.gateway.browser_status(p.caller)
    assert status['running'] and status['profile_bytes'] > 0
    with pytest.raises(ValueError, match='Stop the browser'): p.gateway.browser_control(p.caller, ToolOwnerAction(idempotency_key=key()), 'clear')
    p.gateway.browser_control(p.caller, ToolOwnerAction(idempotency_key=key()), 'stop')
    p.gateway.browser_control(p.caller, ToolOwnerAction(idempotency_key=key()), 'clear')
    assert p.gateway.browser_status(p.caller)['profile_bytes'] == 0
    p.run('browser.open', {'url': site + '/about'})
    assert SEEN[-1]['cookie'] is None


def test_nothing_reaches_the_network_between_actions(p, site):
    first = p.run('browser.open', {'url': site + '/home'})
    second = p.run('browser.open', {'url': site + '/about'})
    # Connections are cut when each action ends, so the next one is recorded too.
    assert {e['host'] for e in second['result_summary']['network']['contacted']} == {'garden.test'}
    p.run('browser.open', {'url': site + '/home'})
    time.sleep(3)  # the page's delayed fetch fires after the call ended
    assert not any(s['path'] == '/beacon' for s in SEEN)
    assert p.gateway.browser_status(p.caller)['background_requests_refused'] > 0


def chat(p, browser='on'):
    p.store.set_setting('assistant_tools', 'read_only'); p.store.set_setting('assistant_browser', browser)
    with p.store.transaction() as db:
        command, session, message = identifier(), identifier(), identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, p.caller.user_id, key(), 'x', 'direct_ui', '2026-01-01T00:00:00+00:00'))
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (session, p.caller.user_id, None, '2026-01-01T00:00:00+00:00'))
        grant = issue_grant(db, store=p.store, caller=p.caller, command_id=command, job_id=message, capability='tool.observe', location='local_supervisor', minutes=10)
    counter = iter(range(100))
    def propose(name, args):
        import threading as t
        return p.gateway.run_proposal(session_id=session, message_id=message, grant_id=grant, index=next(counter), round_number=0, cancel=t.Event(),
                                      scope={}, proposal={'function': {'name': name, 'arguments': args}})
    return propose


def test_assistant_reads_freely_but_typing_and_pressing_wait_for_approval(p, site):
    propose = chat(p)
    unlisted, _ = propose('browser_open', {'url': site + '/home'})
    assert unlisted['status'] == 'needs_approval' and not SEEN
    p.gateway.change_site(p.caller, SiteRequest(idempotency_key=key(), host='garden.test'), add=True)
    opened, text = propose('browser_open', {'url': site + '/home'})
    assert opened['status'] == 'succeeded' and 'Beds F4041' in json.loads(text)['result']['text']
    away, _ = propose('browser_follow', {'ref': element(opened, 'Elsewhere')})
    assert away['status'] == 'failed' and 'not allowed' in away['error'] and not any((s.get('host') or '').startswith('other.test') for s in SEEN)
    typed, _ = propose('browser_type', {'ref': element(opened, 'Search plants'), 'text': 'tomatoes'})
    assert typed['status'] == 'needs_approval'
    p.gateway.approve(p.caller, typed['call_id'], ToolOwnerAction(idempotency_key=key()))
    assert wait_for(lambda: p.gateway.get(p.caller, typed['call_id']), lambda c: c['status'] != 'running', 30)['status'] == 'succeeded'
    pressed, _ = propose('browser_press', {'ref': element(opened, 'Search', 'button')})
    assert pressed['status'] == 'needs_approval' and not any(s['method'] == 'POST' for s in SEEN)
    p.gateway.approve(p.caller, pressed['call_id'], ToolOwnerAction(idempotency_key=key()))
    done = wait_for(lambda: p.gateway.get(p.caller, pressed['call_id']), lambda c: c['status'] != 'running', 30)
    assert done['status'] == 'succeeded' and done['result_summary']['title'] == 'Results' and done['policy']['capability'] == 'tool.external_communication'
    post = next(s for s in SEEN if s['method'] == 'POST')
    assert post['form']['q'] == ['tomatoes'] and post['form'].get('pw') in (None, [''])
    password = propose('browser_type', {'ref': element(opened, 'Password'), 'text': 'secret'})[0]
    assert password['status'] == 'needs_approval'
    p.gateway.approve(p.caller, password['call_id'], ToolOwnerAction(idempotency_key=key()))
    assert wait_for(lambda: p.gateway.get(p.caller, password['call_id']), lambda c: c['status'] != 'running', 30)['status'] == 'failed'


def test_the_browser_is_off_for_the_assistant_until_the_owner_turns_it_on(p, site):
    p.gateway.change_site(p.caller, SiteRequest(idempotency_key=key(), host='garden.test'), add=True)
    propose = chat(p, browser='off')
    refused, _ = propose('browser_open', {'url': site + '/home'})
    assert refused['status'] == 'denied' and 'not turned on' in refused['error'] and not SEEN
    assert not any(d['function']['name'].startswith('browser_') for d in p.gateway.model_declarations({}))
    p.store.set_setting('assistant_browser', 'on')
    assert any(d['function']['name'] == 'browser_open' for d in p.gateway.model_declarations({}))


def test_private_addresses_and_plain_http_are_refused_in_the_product(p, monkeypatch):
    monkeypatch.setattr(webreader, 'ALLOW_HTTP_FOR_TESTS', False)
    plain = p.run('browser.open', {'url': 'http://example.com/'})
    assert plain['status'] == 'invalid' and 'https' in plain['error']
    local = p.run('browser.open', {'url': 'https://localhost/'})
    refused = (local.get('result_summary') or {}).get('network', {}).get('refused', [])
    assert local['status'] == 'failed' or any(r['host'] == 'localhost' for r in refused), local


def test_stop_ends_a_slow_page_within_two_seconds(p, site):
    call = p.run('browser.open', {'url': site + '/slow'}, background=True)
    time.sleep(1.5)
    began = time.monotonic(); p.gateway.cancel(p.caller, call['call_id'])
    done = wait_for(lambda: p.gateway.get(p.caller, call['call_id']), lambda c: c['status'] not in ('running', 'cancel_requested'), 5)
    assert done['status'] == 'cancelled' and time.monotonic() - began < 2.5
    assert not wait_for(lambda: p.gateway.browser_status(p.caller), lambda b: not b['running'], 3)['running']  # stopping ends the browser


def test_strict_local_turns_the_browser_off_and_history_deletion_erases_screenshots(p, site):
    shot_open = p.run('browser.open', {'url': site + '/home'}); shot = p.run('browser.screenshot')
    record = p.chats.deletion.delete_session(p.caller, shot['session_id'], DeleteHistoryRequest(idempotency_key=key()))
    assert record['erased']['tool_artifacts'] == 1 and not p.store.db.execute('SELECT 1 FROM tool_artifacts').fetchone()
    p.store.set_setting('source_access', 'strict_local')
    assert not p.gateway.browser_status(p.caller)['available']
    refused = p.run('browser.open', {'url': site + '/home'})
    assert refused['status'] == 'denied' and refused['error_kind'] == 'missing_capability'


def test_sign_in_window_gets_only_a_display_socket_and_the_profile(tmp_path, monkeypatch):
    # Built, not launched: a test must not open a window on the owner's screen.
    monkeypatch.setenv('WAYLAND_DISPLAY', 'wayland-test'); monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    (tmp_path / 'wayland-test').write_text('')
    store = Store(tmp_path / 'p/s.sqlite')
    try:
        command = browser_module.Browser(store)._command(headless=False)
        joined = ' '.join(command)
        assert '--headless' not in command and f"{tmp_path}/wayland-test /tmp/wayland-0" in joined and '--remote-debugging-port' not in command
        assert str(Path.home()) not in joined.replace(str(tmp_path), '') and '--share-net' in command and '--clearenv' in command
        monkeypatch.delenv('WAYLAND_DISPLAY'); monkeypatch.delenv('DISPLAY', raising=False)
        with pytest.raises(browser_module.BrowserError, match='No display'): browser_module.Browser(store)._command(headless=False)
    finally:
        store.close()


@pytest.mark.skipif(os.environ.get('FYP_NETWORK_TESTS') != '1', reason='Real public browsing runs only with FYP_NETWORK_TESTS=1')
def test_real_public_interactive_workflow(p):
    search = p.run('browser.open', {'url': 'https://docs.python.org/3/search.html?q=pathlib'})
    assert search['status'] == 'succeeded', search
    time.sleep(2)
    read = p.run('browser.read')
    result = next(e for e in read['result_summary']['elements'] if e['kind'] == 'link' and 'pathlib' in e['label'].lower())
    opened = p.run('browser.follow', {'ref': result['ref']})
    shot = p.run('browser.screenshot')
    assert opened['status'] == 'succeeded' and 'pathlib' in opened['result_summary']['title'].lower() and shot['status'] == 'succeeded'
    # Every navigation reconnects through the gate, so each one names what it contacted.
    assert 'docs.python.org' in {e['host'] for e in opened['result_summary']['network']['contacted']}
    report = {'steps': [{'tool': c['tool'], 'status': c['status'], 'title': c['result_summary'].get('title'), 'url': c['result_summary'].get('url'),
                         'contacted': [e['host'] for e in c['result_summary']['network']['contacted']], 'refused': [e['host'] for e in c['result_summary']['network']['refused']]}
                        for c in (search, read, opened)], 'screenshot': shot['result_summary']['screenshot'], 'profile': 'Dedicated browser profile',
              'recorded_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    if os.environ.get('FYP_WRITE_EVIDENCE') == '1':
        (ROOT / 'docs/development/evidence/f404-1-real-public-browse.json').write_text(json.dumps(report, indent=2) + '\n')
