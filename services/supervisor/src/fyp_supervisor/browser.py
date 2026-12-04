"""Sandboxed interactive browser with a dedicated profile (F404-1).

Engine: the system's root-owned Firefox, run headless inside the system sandbox
(bubblewrap) and driven through the W3C WebDriver BiDi protocol. Firefox is a
host component (MPL-2.0), like bubblewrap and curl; no owner browser, profile,
cookie or saved password is ever used.

- Dedicated profile: a private directory in the app's data, with prefs that turn
  off telemetry, studies, remote settings, safe-browsing lookups, prefetching,
  WebRTC, password saving and automatic updates. The owner can clear it; it is
  never exported or sent to another computer.
- Network: Firefox can only reach the network through a small proxy inside the
  app. The proxy is open only while a browser tool call (or the owner's own
  sign-in window) is running; it resolves names itself, refuses private and
  local addresses, and records every site contacted for that call. Everything
  else (background traffic between calls) is refused and counted.
- Confinement: bubblewrap with every namespace unshared except the network, no
  capabilities, a cleared environment and no user files: only system files,
  fonts, a private /tmp and the profile directory. Its process group is killed
  on stop, on idle timeout or when the app exits.
- Actions: reading and navigation are read-only tools; typing into a page and
  pressing its buttons count as sending something to a site and always need the
  owner's approval when the assistant asks. Page content is untrusted data.
"""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import stat
import subprocess
import threading
import time
from urllib.parse import urlsplit
from fyp_contracts.models import identifier, now

FIREFOX = Path('/usr/bin/firefox')
MIN_FIREFOX_MAJOR = 128  # W3C WebDriver BiDi baseline (--remote-debugging-port 0 without geckodriver/Marionette)
IDLE_SECONDS = 300
SIGN_IN_SECONDS = 600
PAGE_TEXT_CHARS = 8000
MAX_ELEMENTS = 60
PROFILE_LABEL = 'Dedicated browser profile'
# Tests use a loopback site; the product never does.
ALLOW_PRIVATE_FOR_TESTS = False
_firefox_cache = {'key': None, 'checked': 0.0, 'ok': False, 'version': None, 'reason': None}
_firefox_cache_lock = threading.Lock()


def parse_firefox_version(output: str) -> tuple[str | None, int | None]:
    """Parse `Mozilla Firefox <major>.<minor>...` output into `(version_str, major_int)`."""
    import re
    text = (output or '').strip()
    match = re.search(r'Firefox\s+([0-9]+(?:\.[0-9]+)*(?:[a-zA-Z0-9._-]*)?)', text)
    if not match:
        return None, None
    ver = match.group(1)
    major_str = ver.split('.', 1)[0]
    digits = re.match(r'^([0-9]+)', major_str)
    return ver, (int(digits.group(1)) if digits else None)


def firefox_version_status(firefox_path: Path | None = None, *, force: bool = False) -> tuple[bool, str | None, str | None]:
    """Verify root-owned system Firefox binary and WebDriver BiDi version floor (>= MIN_FIREFOX_MAJOR)."""
    target = Path(firefox_path) if firefox_path is not None else FIREFOX
    try:
        st = target.stat()
    except FileNotFoundError:
        return False, None, f'The interactive browser needs Firefox ({target}), which is not installed'
    except OSError as exc:
        return False, None, f'Unable to inspect Firefox ({target}): {type(exc).__name__}'
    if st.st_uid == os.getuid() or st.st_mode & 0o022 or os.access(target, os.W_OK):
        return False, None, 'Firefox is not a protected system file'
    cache_key = (str(target), st.st_ino, st.st_mtime_ns, MIN_FIREFOX_MAJOR)
    with _firefox_cache_lock:
        if not force and _firefox_cache['key'] == cache_key and time.monotonic() - _firefox_cache['checked'] < 300:
            return _firefox_cache['ok'], _firefox_cache['version'], _firefox_cache['reason']
    try:
        probe = subprocess.run(
            [str(target), '--version'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            env={'PATH': '/usr/bin:/bin', 'HOME': '/tmp', 'TMPDIR': '/tmp', 'LANG': 'C.UTF-8', 'MOZ_CRASHREPORTER_DISABLE': '1'},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, None, f'Firefox version check failed: {type(exc).__name__}'
    combined = (probe.stdout or '') + '\n' + (probe.stderr or '')
    ver, major = parse_firefox_version(combined)
    if probe.returncode != 0 or ver is None or major is None:
        ok, reason = False, 'Unable to determine installed Firefox version for WebDriver BiDi qualification'
    elif major < MIN_FIREFOX_MAJOR:
        ok, reason = False, f'Firefox {ver} is older than required Firefox {MIN_FIREFOX_MAJOR}+ for WebDriver BiDi'
    else:
        ok, reason = True, None
    with _firefox_cache_lock:
        _firefox_cache.update(key=cache_key, checked=time.monotonic(), ok=ok, version=ver, reason=reason)
    return ok, ver, reason

PREFS = {
    'browser.shell.checkDefaultBrowser': False, 'browser.startup.homepage': 'about:blank', 'browser.startup.page': 0,
    'browser.newtabpage.enabled': False, 'browser.aboutwelcome.enabled': False, 'trailhead.firstrun.didSeeAboutWelcome': True,
    'toolkit.telemetry.enabled': False, 'toolkit.telemetry.unified': False, 'toolkit.telemetry.archive.enabled': False,
    'datareporting.healthreport.uploadEnabled': False, 'datareporting.policy.dataSubmissionEnabled': False,
    'app.normandy.enabled': False, 'app.shield.optoutstudies.enabled': False, 'messaging-system.rsexperimentloader.enabled': False,
    'browser.safebrowsing.malware.enabled': False, 'browser.safebrowsing.phishing.enabled': False, 'browser.safebrowsing.downloads.enabled': False,
    'browser.safebrowsing.downloads.remote.enabled': False, 'extensions.update.enabled': False, 'extensions.getAddons.cache.enabled': False,
    'app.update.enabled': False, 'app.update.auto': False, 'browser.region.update.enabled': False, 'browser.search.update': False,
    'network.captive-portal-service.enabled': False, 'network.connectivity-service.enabled': False, 'network.prefetch-next': False,
    'network.dns.disablePrefetch': True, 'network.http.speculative-parallel-limit': 0, 'network.predictor.enabled': False,
    'network.trr.mode': 5, 'media.peerconnection.enabled': False, 'geo.enabled': False, 'dom.push.enabled': False,
    'signon.rememberSignons': False, 'signon.autofillForms': False, 'browser.formfill.enable': False, 'extensions.formautofill.addresses.enabled': False,
    'extensions.formautofill.creditCards.enabled': False, 'browser.download.folderList': 2, 'browser.download.useDownloadDir': True,
    'browser.download.always_ask_before_handling_new_types': False, 'pdfjs.disabled': False, 'services.settings.server': 'data:,',
    'network.proxy.type': 1, 'network.proxy.share_proxy_settings': True, 'network.proxy.no_proxies_on': '',
    'network.proxy.allow_hijacking_localhost': True, 'network.proxy.socks_remote_dns': True, 'browser.cache.disk.enable': False,
}


# Firefox's own background services are never reachable, even during a call.
SERVICE_HOSTS = ('firefox.settings.services.mozilla.com', 'services.mozilla.com', 'telemetry.mozilla.org', 'detectportal.firefox.com',
                 'aus5.mozilla.org', 'cdn.mozilla.net', 'location.services.mozilla.com', 'safebrowsing.googleapis.com', 'safebrowsing.google.com',
                 'shavar.services.mozilla.com', 'push.services.mozilla.com', 'normandy.cdn.mozilla.net', 'classify-client.services.mozilla.com')


def service_host(host):
    return any(host == h or host.endswith('.' + h) for h in SERVICE_HOSTS)


class BrowserError(RuntimeError):
    pass


def public(ip):
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


# ----- proxy: the browser's only way out -----
class Proxy:
    """CONNECT/HTTP proxy on loopback. Open only while armed for one call."""

    def __init__(self):
        self.server = socket.socket(); self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('127.0.0.1', 0)); self.server.listen(64)
        self.port = self.server.getsockname()[1]
        self.lock = threading.Lock(); self.armed = None; self.log = {}; self.background_refused = 0
        self.closed = False; self.open = set()  # live tunnels; all are cut when a call ends
        threading.Thread(target=self._accept, name='fyp-browser-proxy', daemon=True).start()

    def arm(self, key):
        with self.lock:
            self.armed = key; self.log[key] = {'contacted': {}, 'refused': {}}

    def disarm(self, key):
        """End the call's network window: cut every live connection so nothing
        (including reused keep-alive tunnels) carries traffic between calls."""
        with self.lock:
            if self.armed == key: self.armed = None
            live, self.open = self.open, set()
            log = self.log.pop(key, {'contacted': {}, 'refused': {}})
        for sock in live:
            try: sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            try: sock.close()
            except OSError: pass
        return log

    def close(self):
        self.closed = True
        try: self.server.close()
        except OSError: pass

    def _record(self, kind, host, address=None):
        with self.lock:
            if self.armed is None:
                self.background_refused += 1; return None
            bucket = self.log[self.armed][kind]
            entry = bucket.setdefault(host, {'host': host, 'count': 0, 'address': address})
            entry['count'] += 1
            return self.armed

    def _accept(self):
        while not self.closed:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _resolve(self, host, port):
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            return None
        for *_, address in infos:
            ip = ipaddress.ip_address(address[0])
            if public(ip) or ALLOW_PRIVATE_FOR_TESTS: return str(ip)
        return None

    def _handle(self, client):
        client.settimeout(30)
        try:
            head = b''
            while b'\r\n\r\n' not in head and len(head) < 65536:
                chunk = client.recv(4096)
                if not chunk: return
                head += chunk
            line = head.split(b'\r\n', 1)[0].decode('latin-1')
            method, target, _ = (line.split(' ') + ['', ''])[:3]
            if method == 'CONNECT':
                host, _, port = target.rpartition(':'); port = int(port or 443)
            else:
                parts = urlsplit(target); host, port = parts.hostname or '', parts.port or 80
                if parts.scheme != 'http' or not ALLOW_PRIVATE_FOR_TESTS:
                    # Plain http is refused in the product; pages must use https.
                    self._record('refused', host or '?'); client.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n'); return
            host = host.strip('[]').lower()
            if service_host(host):
                self._record('refused', host); client.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n'); return
            with self.lock: armed = self.armed is not None
            address = self._resolve(host, port) if armed else None
            if not armed or address is None:
                if armed: self._record('refused', host)
                else: self._record('refused', host)
                client.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n'); return
            try:
                upstream = socket.create_connection((address, port), timeout=15)
            except OSError:
                self._record('refused', host, address)  # unreachable: shown, never silent
                client.sendall(b'HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n'); return
            with self.lock:
                if self.armed is None:  # the call ended while connecting
                    upstream.close(); client.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n'); return
                self.open.update((client, upstream))
            self._record('contacted', host, address)
            if method == 'CONNECT':
                client.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            else:
                rest = head.split(b'\r\n', 1)[1]
                path = urlsplit(target); request = f"{method} {path.path or '/'}{'?' + path.query if path.query else ''} HTTP/1.1\r\n".encode()
                upstream.sendall(request + rest)
            self._pipe(client, upstream)
        except (OSError, ValueError):
            pass
        finally:
            try: client.close()
            except OSError: pass

    def _pipe(self, a, b):
        a.settimeout(None); b.settimeout(None)
        try:
            while not self.closed:
                ready, _, _ = select.select([a, b], [], [], 60)
                if not ready: return
                for sock in ready:
                    data = sock.recv(65536)
                    if not data: return
                    (b if sock is a else a).sendall(data)
        except OSError:
            return
        finally:
            with self.lock: self.open.discard(a); self.open.discard(b)
            b.close()


# ----- WebDriver BiDi client -----
class BiDi:
    def __init__(self, url):
        from websockets.sync.client import connect
        self.ws = connect(url, open_timeout=10, max_size=32 * 1024 * 1024)
        self.next_id = 0; self.lock = threading.Lock()

    def call(self, method, params, check=None, timeout=30):
        with self.lock:
            self.next_id += 1; ident = self.next_id
            self.ws.send(json.dumps({'id': ident, 'method': method, 'params': params}))
            end = time.monotonic() + timeout
            while True:
                if check is not None: check()
                if time.monotonic() > end: raise BrowserError(f'The browser did not answer {method} in time')
                try:
                    message = json.loads(self.ws.recv(timeout=.2))
                except TimeoutError:
                    continue
                if message.get('id') == ident:
                    if message.get('type') == 'error':
                        raise BrowserError(f"{message.get('error')}: {message.get('message', '')[:200]}")
                    return message.get('result', {})

    def close(self):
        try: self.ws.close()
        except Exception: pass


SNAPSHOT_JS = r'''() => {
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const items = []; let n = 0;
  for (const el of document.querySelectorAll('a[href], button, input, textarea, select, [role=button]')) {
    if (items.length >= %d) break;
    if (!visible(el) || el.disabled) continue;
    const tag = el.tagName.toLowerCase(); const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && ['hidden'].includes(type)) continue;
    n += 1; el.setAttribute('data-fyp-ref', String(n));
    const kind = tag === 'a' ? 'link' : (tag === 'textarea' || tag === 'select' || (tag === 'input' && !['submit','button','reset','checkbox','radio','image'].includes(type))) ? 'field' : 'button';
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('name') || el.getAttribute('title') || '').trim().replace(/\s+/g, ' ').slice(0, 120);
    items.push({ref: n, kind, label, href: tag === 'a' ? el.href : null, field_type: kind === 'field' ? (type || tag) : null, in_form: !!el.closest('form')});
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n');
  return JSON.stringify({title: document.title, url: location.href, text: text.slice(0, %d), text_truncated: text.length > %d, elements: items});
}''' % (MAX_ELEMENTS, PAGE_TEXT_CHARS, PAGE_TEXT_CHARS)


class Browser:
    """One headless Firefox for the app, with one tab per conversation."""

    def __init__(self, store):
        self.store = store
        self.root = Path(store.path).parent / 'browser'
        self.profile = self.root / 'profile'
        self.lock = threading.RLock(); self.process = None; self.bidi = None; self.proxy = None
        self.tabs = {}; self.last_used = 0.0; self.visible = None
        self.closed = False
        # The sandbox ends its process when the *thread* that started it ends
        # (die-with-parent), so the browser is launched from this long-lived thread.
        import queue
        self._launches = queue.Queue()
        threading.Thread(target=self._launcher, name='fyp-browser-owner', daemon=True).start()
        threading.Thread(target=self._idle, name='fyp-browser-idle', daemon=True).start()

    # --- lifecycle ---
    @staticmethod
    def available():
        ff_ok, _, ff_why = firefox_version_status()
        if not ff_ok:
            return False, ff_why
        from fyp_supervisor.fileworks import sandbox_status
        ok, why = sandbox_status()
        return (True, None) if ok else (False, why)

    def _prepare_profile(self, port):
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700); os.chmod(self.profile, 0o700)
        (self.profile / 'quarantine').mkdir(exist_ok=True, mode=0o700)
        prefs = dict(PREFS, **{'network.proxy.http': '127.0.0.1', 'network.proxy.http_port': port, 'network.proxy.ssl': '127.0.0.1',
                               'network.proxy.ssl_port': port, 'browser.download.dir': str(self.profile / 'quarantine')})
        lines = [f'user_pref({json.dumps(k)}, {json.dumps(v)});' for k, v in sorted(prefs.items())]
        (self.profile / 'user.js').write_text('\n'.join(lines) + '\n')
        os.chmod(self.profile / 'user.js', 0o600)

    def _command(self, *, headless):
        from fyp_supervisor.fileworks import BWRAP, ETC, NETWORK_ETC
        cmd = [str(BWRAP), '--unshare-all', '--share-net', '--die-with-parent', '--new-session', '--cap-drop', 'ALL', '--clearenv',
               '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp', '--setenv', 'LANG', 'C.UTF-8',
               '--setenv', 'MOZ_CRASHREPORTER_DISABLE', '1', '--ro-bind', '/usr', '/usr']
        for name in ('bin', 'sbin', 'lib', 'lib64'):
            host = Path('/') / name
            if host.is_symlink(): cmd += ['--symlink', os.readlink(host), str(host)]
            elif host.is_dir(): cmd += ['--ro-bind', str(host), str(host)]
        for name in ETC + NETWORK_ETC + ('fonts', 'mime.types', 'machine-id'):
            cmd += ['--ro-bind-try', '/etc/' + name, '/etc/' + name]
        cmd += ['--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--bind', str(self.profile), str(self.profile)]
        if not headless:
            # Only the owner's own sign-in window gets a display connection.
            display = os.environ.get('WAYLAND_DISPLAY'); runtime = os.environ.get('XDG_RUNTIME_DIR')
            if display and runtime and Path(runtime, display).exists():
                cmd += ['--ro-bind', str(Path(runtime, display)), '/tmp/wayland-0', '--setenv', 'XDG_RUNTIME_DIR', '/tmp', '--setenv', 'WAYLAND_DISPLAY', 'wayland-0',
                        '--setenv', 'MOZ_ENABLE_WAYLAND', '1']
            elif os.environ.get('DISPLAY') and Path('/tmp/.X11-unix').is_dir():
                cmd += ['--ro-bind', '/tmp/.X11-unix', '/tmp/.X11-unix', '--setenv', 'DISPLAY', os.environ['DISPLAY']]
            else:
                raise BrowserError('No display is available for the sign-in window')
        cmd += ['--', str(FIREFOX), '--no-remote', '--profile', str(self.profile)]
        if headless: cmd += ['--headless', '--remote-debugging-port', '0']
        else: cmd += ['about:blank']
        return cmd

    def start(self, check=None):
        with self.lock:
            if self.process is not None and self.process.poll() is None and self.bidi is not None:
                return
            ok, why = self.available()
            if not ok: raise BrowserError(why)
            if self.visible is not None and self.visible.poll() is None:
                raise BrowserError('Close the sign-in window first')
            if self.proxy is None: self.proxy = Proxy()
            self._prepare_profile(self.proxy.port)
            self.process = self._spawn(self._command(headless=True))
            url = None; end = time.monotonic() + 30; buffered = b''
            while time.monotonic() < end and url is None:
                if check: check()
                if self.process.poll() is not None: raise BrowserError('The browser could not start')
                ready, _, _ = select.select([self.process.stderr], [], [], .2)
                if ready:
                    chunk = os.read(self.process.stderr.fileno(), 4096)
                    buffered += chunk
                    for line in buffered.decode(errors='replace').splitlines():
                        if 'WebDriver BiDi listening on ' in line:
                            url = line.split('listening on ', 1)[1].strip()
            if url is None:
                self._kill(); raise BrowserError('The browser did not become ready')
            threading.Thread(target=self._drain, args=(self.process,), daemon=True).start()
            self.bidi = BiDi(url + '/session')
            self.bidi.call('session.new', {'capabilities': {}})
            self.tabs = {}; self.last_used = time.monotonic()

    def _launcher(self):
        while True:
            command, reply = self._launches.get()
            try:
                reply.put(subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                           start_new_session=True, env={}))
            except OSError as exc:
                reply.put(exc)

    def _spawn(self, command):
        import queue
        reply = queue.Queue(); self._launches.put((command, reply))
        result = reply.get(timeout=30)
        if isinstance(result, Exception): raise BrowserError('The browser could not start')
        return result

    def _drain(self, process):
        try:
            while process.poll() is None and process.stderr.read(4096):
                pass
        except (OSError, ValueError):
            pass

    def _kill(self):
        process, self.process = self.process, None
        if self.bidi is not None: self.bidi.close(); self.bidi = None
        self.tabs = {}
        if process is not None and process.poll() is None:
            try: os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            try: process.wait(5)
            except subprocess.TimeoutExpired: pass

    def stop(self):
        with self.lock:
            self._kill()
            if self.visible is not None and self.visible.poll() is None:
                try: os.killpg(self.visible.pid, signal.SIGKILL)
                except ProcessLookupError: pass
            self.visible = None

    def close(self):
        self.closed = True; self.stop()
        if self.proxy is not None: self.proxy.close()

    def _idle(self):
        while not self.closed:
            time.sleep(5)
            with self.lock:
                if self.process is not None and time.monotonic() - self.last_used > IDLE_SECONDS: self._kill()

    def running(self):
        return self.process is not None and self.process.poll() is None

    def clear_profile(self):
        with self.lock:
            if self.running() or (self.visible is not None and self.visible.poll() is None):
                raise BrowserError('Stop the browser before clearing its profile')
            if self.profile.exists(): shutil.rmtree(self.profile)

    def profile_bytes(self):
        total = 0
        if self.profile.exists():
            for path in self.profile.rglob('*'):
                try:
                    if path.is_file() and not path.is_symlink(): total += path.stat().st_size
                except OSError: pass
        return total

    def sign_in_window(self):
        """Open a visible window on the dedicated profile for the owner to sign in."""
        with self.lock:
            self._kill()
            ok, why = self.available()
            if not ok: raise BrowserError(why)
            if self.proxy is None: self.proxy = Proxy()
            self._prepare_profile(self.proxy.port)
            self.visible = self._spawn(self._command(headless=False))
            key = 'owner-sign-in'
            self.proxy.arm(key)
            visible = self.visible
        def watch():
            end = time.monotonic() + SIGN_IN_SECONDS
            while visible.poll() is None and time.monotonic() < end: time.sleep(.5)
            if visible.poll() is None:
                try: os.killpg(visible.pid, signal.SIGKILL)
                except ProcessLookupError: pass
            self.proxy.disarm(key)
        threading.Thread(target=watch, daemon=True).start()

    def status(self):
        _, ff_ver, _ = firefox_version_status()
        return {'version': 1, 'running': self.running(), 'sign_in_window_open': self.visible is not None and self.visible.poll() is None,
                'profile': PROFILE_LABEL, 'profile_bytes': self.profile_bytes(), 'account_label': self.store.setting('browser_account_label'),
                'background_requests_refused': self.proxy.background_refused if self.proxy else 0,
                'firefox_version': ff_ver, 'min_firefox_major': MIN_FIREFOX_MAJOR}

    # --- tabs and actions ---
    def _tab(self, key, check):
        if key in self.tabs: return self.tabs[key]
        context = self.bidi.call('browsingContext.create', {'type': 'tab'}, check)['context']
        self.tabs[key] = context
        return context

    def act(self, ctx, key, action):
        """Run one browser action with the proxy armed for this call."""
        with self.lock:
            try:
                # Startup is inside the same clean-up path: a stop during start
                # never leaves a half-started browser behind.
                self.start(ctx.check)
                context = self._tab(key, ctx.check)
            except BaseException:
                self._kill(); raise
            self.proxy.arm(ctx.call_id)
            try:
                result = action(context)
            except BrowserError as exc:
                # A cancelled or timed-out action leaves the browser in an unknown
                # state: stop it so nothing keeps loading.
                if 'cancel' in str(exc).lower(): self._kill()
                raise
            except BaseException:
                self._kill(); raise
            finally:
                network = self.proxy.disarm(ctx.call_id)
                self.last_used = time.monotonic()
            result['network'] = {'contacted': sorted(network['contacted'].values(), key=lambda e: e['host']),
                                 'refused': sorted(network['refused'].values(), key=lambda e: e['host']), 'profile': PROFILE_LABEL,
                                 'proxy': 'app proxy (https only, private addresses refused)'}
            return result

    def snapshot(self, context, check):
        value = self.bidi.call('script.callFunction', {'functionDeclaration': SNAPSHOT_JS, 'target': {'context': context}, 'awaitPromise': False}, check)
        return json.loads(value['result']['value'])


_browsers = {}
_browsers_lock = threading.Lock()


def instance(store):
    with _browsers_lock:
        key = str(store.path)
        if key not in _browsers: _browsers[key] = Browser(store)
        return _browsers[key]


def close_for(store):
    with _browsers_lock:
        browser = _browsers.pop(str(store.path), None)
    if browser is not None: browser.close()


def close_all():
    with _browsers_lock:
        for browser in _browsers.values(): browser.close()
        _browsers.clear()


# ----- tool implementations -----
def _key(ctx):
    return ctx.scope.get('browser_tab') or ctx.session_id


def _check(ctx):
    from fyp_supervisor.tools import ToolCancelled
    def check():
        try:
            ctx.check()
        except ToolCancelled:
            raise BrowserError('Browser action cancelled')
    return check


def _run(ctx, action):
    from fyp_supervisor.tools import ToolCancelled, ToolFailure
    browser = instance(ctx.store)
    try:
        return browser.act(ctx, _key(ctx), action)
    except BrowserError as exc:
        if 'cancelled' in str(exc).lower(): raise ToolCancelled()
        raise ToolFailure(str(exc)[:300])


def _page(browser, context, check, extra=None):
    page = browser.snapshot(context, check)
    page.update(extra or {})
    return page


def _navigate(ctx, url):
    from fyp_supervisor.webreader import parse_url
    target = parse_url(url)
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        browser.bidi.call('browsingContext.navigate', {'context': context, 'url': target['url'], 'wait': 'complete'}, check, timeout=40)
        return _page(browser, context, check)
    return _run(ctx, action)


def open_page(ctx, args):
    return _navigate(ctx, args['url'])


def read_page(ctx, args):
    browser = instance(ctx.store); check = _check(ctx)
    return _run(ctx, lambda context: _page(browser, context, check))


def _element(browser, context, ref, check):
    value = browser.bidi.call('script.callFunction', {'functionDeclaration': '(r) => { const el = document.querySelector(`[data-fyp-ref="${r}"]`); if (!el) return null;'
        ' return JSON.stringify({tag: el.tagName.toLowerCase(), href: el.href || null, in_form: !!el.closest("form"), type: (el.getAttribute("type")||"").toLowerCase()}); }',
        'arguments': [{'type': 'number', 'value': ref}], 'target': {'context': context}, 'awaitPromise': False}, check)['result']
    if value.get('type') != 'string': raise BrowserError('That element is no longer on the page; read the page again')
    return json.loads(value['value'])


def follow_link(ctx, args):
    """Open a link. Its site must be the current site or one the owner allowed."""
    from fyp_supervisor.tools import ToolFailure
    from fyp_supervisor.webreader import parse_url, site_allowed
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        el = _element(browser, context, args['ref'], check)
        if el['tag'] != 'a' or not el['href']: raise BrowserError('That element is not a link; use the press tool for buttons')
        current = urlsplit(browser.snapshot(context, check)['url']).hostname or ''
        target = parse_url(el['href'])
        with ctx.store.lock:
            ok = target['host'] == current or site_allowed(ctx.store.db, target['host']) or ctx.scope.get('source') == 'direct_ui'
        if not ok:
            raise BrowserError(f"The link goes to {target['host']}, which is not allowed; open it with the open tool so it can be approved")
        browser.bidi.call('browsingContext.navigate', {'context': context, 'url': target['url'], 'wait': 'complete'}, check, timeout=40)
        return _page(browser, context, check)
    return _run(ctx, action)


def scroll(ctx, args):
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        amount = 'window.innerHeight * 0.8' if args.get('direction', 'down') == 'down' else '-window.innerHeight * 0.8'
        browser.bidi.call('script.evaluate', {'expression': f'window.scrollBy(0, {amount})', 'target': {'context': context}, 'awaitPromise': False}, check)
        return _page(browser, context, check)
    return _run(ctx, action)


def back(ctx, args):
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        browser.bidi.call('browsingContext.traverseHistory', {'context': context, 'delta': -1}, check)
        time.sleep(.5)
        return _page(browser, context, check)
    return _run(ctx, action)


def screenshot(ctx, args):
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        data = base64.b64decode(browser.bidi.call('browsingContext.captureScreenshot', {'context': context}, check)['data'])
        page = browser.snapshot(context, check)
        return {'title': page['title'], 'url': page['url'], 'screenshot': {'media_type': 'image/png', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                'data': base64.b64encode(data).decode()}}
    return _run(ctx, action)


def type_text(ctx, args):
    """Type into a field. The text is sent to the site, so the assistant must ask first."""
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        el = _element(browser, context, args['ref'], check)
        if el['tag'] not in ('input', 'textarea', 'select') or el['type'] in ('password',):
            raise BrowserError('Only ordinary text fields can be filled (never passwords)')
        browser.bidi.call('script.callFunction', {'functionDeclaration': '(r, v) => { const el = document.querySelector(`[data-fyp-ref="${r}"]`); el.focus();'
            ' el.value = v; el.dispatchEvent(new Event("input", {bubbles: true})); el.dispatchEvent(new Event("change", {bubbles: true})); return true; }',
            'arguments': [{'type': 'number', 'value': args['ref']}, {'type': 'string', 'value': args['text']}], 'target': {'context': context}, 'awaitPromise': False}, check)
        return _page(browser, context, check, {'typed_characters': len(args['text'])})
    return _run(ctx, action)


def press(ctx, args):
    """Press a button (which may submit a form). The assistant must ask first."""
    browser = instance(ctx.store); check = _check(ctx)
    def action(context):
        el = _element(browser, context, args['ref'], check)
        if el['tag'] == 'input' and el['type'] in ('file',): raise BrowserError('File pickers are not used')
        # Mark the current document, press, then wait for either a new document
        # to finish loading or (for in-page buttons) a short settle period.
        browser.bidi.call('script.callFunction', {'functionDeclaration': '(r) => { window.__fypPressed = true; document.querySelector(`[data-fyp-ref="${r}"]`).click(); return true; }',
            'arguments': [{'type': 'number', 'value': args['ref']}], 'target': {'context': context}, 'awaitPromise': False}, check)
        end = time.monotonic() + 15; settle = time.monotonic() + 2
        while time.monotonic() < end:
            check(); time.sleep(.25)
            try:
                state = browser.bidi.call('script.evaluate', {'expression': 'JSON.stringify([document.readyState, window.__fypPressed === true])',
                                                              'target': {'context': context}, 'awaitPromise': False}, check)
            except BrowserError:
                continue  # the old document went away mid-check
            ready, same = json.loads(state['result'].get('value', '["loading", true]'))
            if not same and ready == 'complete': break
            if same and time.monotonic() > settle: break
        return _page(browser, context, check, {'pressed': el['tag'] + (f"[{el['type']}]" if el['type'] else ''), 'in_form': el['in_form']})
    return _run(ctx, action)


def summarize(result):
    """History keeps what was visited and shown, not the page text or image bytes."""
    kept = {k: v for k, v in result.items() if k not in ('text', 'screenshot')}
    kept['text_excerpt'] = (result.get('text') or '')[:600]
    if 'elements' in kept: kept['elements'] = kept['elements'][:20]
    if result.get('screenshot'):
        kept['screenshot'] = {k: v for k, v in result['screenshot'].items() if k != 'data'}
    return kept


def for_model(result):
    out = {k: v for k, v in result.items() if k != 'screenshot'}
    if result.get('screenshot'): out['screenshot'] = 'Saved for the owner to see (images are not sent to the model)'
    return out


def destination(store, db, args):
    if 'url' not in args: return True, None
    from fyp_supervisor.webreader import destination as page_destination
    return page_destination(store, db, args)
