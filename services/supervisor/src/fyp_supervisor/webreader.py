"""Dedicated web reader connector (B404).

A public-web workflow through the same gateway as every other tool:

- Profile: a dedicated reader with no cookies, no saved sign-ins, no browser
  data and no access to the owner's files. Nothing from the owner's browsers is
  ever read or reused.
- Destinations: https only. The assistant may read sites the owner allowed;
  any other site needs the owner's approval of that exact request. Redirects
  must stay on the same site or an allowed one.
- Network safety: the host name is resolved here, private, loopback, link-local
  and other non-public addresses are refused, and the fetch is pinned to the
  checked address (no DNS rebinding). Proxies from the environment are ignored.
- Confinement: curl runs under the system sandbox with network but no user
  files, a cleared environment and a private process tree that is killed on
  stop or time limit. Size and time are bounded.
- Visibility: results, events and traces name the destination, the address
  contacted, the bytes received and every redirect.
Page text is untrusted data for the model, never instructions.
"""
import hashlib
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from fyp_contracts.models import now

CURL = Path('/usr/bin/curl')
USER_AGENT = 'PersonalAssistantReader/1 (dedicated profile; no cookies; no sign-in)'
PROFILE = {'name': 'Dedicated reader', 'cookies': 'none', 'sign_in': 'none', 'browser_data': 'none', 'files': 'none', 'user_agent': USER_AGENT}
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 3
MODEL_TEXT_CHARS = 12000
STORED_EXCERPT_CHARS = 1500
# Tests point the reader at a loopback server; the product never does.
ALLOW_PRIVATE_FOR_TESTS = False
ALLOW_HTTP_FOR_TESTS = False
HOST = re.compile(r'^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$')


class ReaderError(ValueError):
    pass


def clean_host(raw):
    """A site name the owner can allow: a lowercase DNS name, never an address."""
    host = (raw or '').strip().lower().rstrip('.')
    if host.startswith('www.'): host = host[4:]
    try:
        host = host.encode('idna').decode('ascii')
    except UnicodeError:
        raise ReaderError('That is not a valid site name')
    if not HOST.match(host): raise ReaderError('Enter a site name like example.com (no https:// or path)')
    try:
        ipaddress.ip_address(host); raise ReaderError('Allow sites by name, not by address')
    except ValueError as exc:
        if isinstance(exc, ReaderError): raise
    return host


def parse_url(raw):
    if not isinstance(raw, str) or len(raw) > 2000 or any(c in raw for c in '\x00\r\n\t '):
        raise ReaderError('That is not a usable web address')
    parts = urlsplit(raw.strip())
    allowed = ('https', 'http') if ALLOW_HTTP_FOR_TESTS else ('https',)
    if parts.scheme not in allowed: raise ReaderError('Only https web addresses can be read')
    if parts.username or parts.password: raise ReaderError('Web addresses with sign-in details are refused')
    host = (parts.hostname or '').lower()
    if not host: raise ReaderError('That web address has no site')
    if not ALLOW_PRIVATE_FOR_TESTS:
        try:
            ipaddress.ip_address(host); raise ReaderError('Sites must be named, not given as an address')
        except ValueError as exc:
            if isinstance(exc, ReaderError): raise
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    return {'url': parts.geturl(), 'scheme': parts.scheme, 'host': host.encode('idna').decode('ascii') if not host[0].isdigit() else host, 'port': port}


def site_allowed(db, host):
    sites = [r[0] for r in db.execute('SELECT host FROM connector_sites')]
    return any(host == s or host.endswith('.' + s) for s in sites)


def sites_digest(db):
    sites = sorted(r[0] for r in db.execute('SELECT host FROM connector_sites'))
    return hashlib.sha256(json.dumps(sites).encode()).hexdigest()


def destination(store, db, args):
    """(allowed_by_owner_list, host); raises ReaderError for an unusable address."""
    target = parse_url(args['url'])
    return site_allowed(db, target['host']), target['host']


def resolve(ctx, host, port):
    """Resolve once, with a bound, and refuse non-public addresses."""
    found = {}
    def work():
        try:
            found['infos'] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            found['error'] = exc
    thread = threading.Thread(target=work, daemon=True); thread.start()
    end = time.monotonic() + 8
    while thread.is_alive() and time.monotonic() < end:
        ctx.check(); thread.join(.05)
    from fyp_supervisor.tools import ToolFailure
    if thread.is_alive() or 'error' in found: raise ToolFailure('The site name could not be found', kind='missing_data')
    for family, _, _, _, address in found['infos']:
        ip = ipaddress.ip_address(address[0])
        public = not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)
        if public or ALLOW_PRIVATE_FOR_TESTS:
            return str(ip)
    raise ToolFailure('That site points to a private or local address, which the reader never contacts', kind='denied')


class _Text(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'svg', 'template', 'iframe', 'head'}
    BLOCK = {'p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'tr', 'section', 'article', 'header', 'footer', 'pre', 'blockquote', 'ul', 'ol', 'table'}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.depth, self.parts, self.title, self.in_title, self.links = base, 0, [], '', False, []

    def handle_starttag(self, tag, attrs):
        if tag == 'title': self.in_title = True
        elif tag in self.SKIP: self.depth += 1
        elif tag in self.BLOCK: self.parts.append('\n')
        if tag == 'a' and len(self.links) < 20:
            href = dict(attrs).get('href')
            if href:
                url = urljoin(self.base, href)
                if url.startswith('https://') and url not in self.links: self.links.append(url[:500])

    def handle_endtag(self, tag):
        if tag == 'title': self.in_title = False
        elif tag in self.SKIP and self.depth: self.depth -= 1
        elif tag in self.BLOCK: self.parts.append('\n')

    def handle_data(self, data):
        if self.in_title: self.title += data
        elif not self.depth: self.parts.append(data)


def extract(body, content_type, base):
    text = body.decode('utf-8', errors='replace')
    if 'html' in content_type:
        parser = _Text(base)
        try:
            parser.feed(text); parser.close()
        except Exception:
            pass
        lines = [' '.join(line.split()) for line in ''.join(parser.parts).split('\n')]
        return ' '.join(parser.title.split())[:300], '\n'.join(l for l in lines if l), parser.links
    if content_type.startswith('text/') or 'json' in content_type or 'xml' in content_type:
        return '', text, []
    return '', '', []


def _fetch_once(ctx, target, ip):
    from fyp_supervisor.fileworks import run_confined
    protocol = '=https' if target['scheme'] == 'https' else '=http,https'
    remaining = max(2, int(ctx.deadline - time.monotonic()))
    argv = [str(CURL), '-sS', '--proto', protocol, '--max-redirs', '0', '--noproxy', '*', '--resolve', f"{target['host']}:{target['port']}:{ip}",
            '--max-time', str(remaining), '--max-filesize', str(MAX_BYTES), '-A', USER_AGENT, '-H', 'Accept: text/html,text/plain;q=0.9,*/*;q=0.2',
            '-w', '%{stderr}FYPMETA|%{http_code}|%{size_download}|%{redirect_url}|%{content_type}\\n', '--', target['url']]
    run = run_confined(ctx, argv, writable=False, network=True, limit=MAX_BYTES, raw=True)
    meta = re.search(r'FYPMETA\|(\d{3})\|(\d+)\|([^|\n]*)\|(.*)', run['stderr'])
    from fyp_supervisor.tools import ToolFailure
    if run['exit_code'] != 0 or not meta:
        error = next((line for line in run['stderr'].splitlines() if line.startswith('curl:')), run['stderr'].strip()[:200])
        raise ToolFailure('The site could not be read: ' + (error or f'exit {run["exit_code"]}'), kind='tool_error')
    return int(meta.group(1)), run, meta.group(4).strip().lower(), meta.group(3).strip()


def read(ctx, args):
    """Read one public page with the dedicated profile."""
    from fyp_supervisor.tools import ToolFailure
    target = parse_url(args['url'])
    first_host = target['host']
    redirects, contacted = [], []
    for hop in range(MAX_REDIRECTS + 1):
        ctx.check()
        ip = resolve(ctx, target['host'], target['port'])
        contacted.append({'host': target['host'], 'address': ip})
        status, run, content_type, location = _fetch_once(ctx, target, ip)
        if status in (301, 302, 303, 307, 308):
            if not location: raise ToolFailure(f'The site sent a redirect without a destination ({status})', kind='missing_data')
            following = parse_url(urljoin(target['url'], location))
            with ctx.store.lock:
                allowed = following['host'] == first_host or site_allowed(ctx.store.db, following['host'])
            if not allowed:
                raise ToolFailure(f"The site redirected to {following['host']}, which is not allowed; nothing was read from it", kind='denied')
            redirects.append(following['url'][:500])
            target = following
            continue
        break
    else:
        raise ToolFailure('Too many redirects', kind='tool_error')
    body = run['stdout']  # exact bytes received
    if status >= 400: raise ToolFailure(f'The site answered with status {status}', kind='missing_data')
    title, text, links = extract(body, content_type, target['url'])
    return {'url': args['url'], 'final_url': target['url'], 'status': status, 'content_type': content_type[:100], 'title': title,
            'text': text[:MODEL_TEXT_CHARS], 'text_truncated': len(text) > MODEL_TEXT_CHARS or run['stdout_truncated'], 'links': links,
            'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
            'network': {'destination': first_host, 'contacted': contacted, 'redirects': redirects, 'encrypted': target['scheme'] == 'https',
                        'profile': PROFILE['name'], 'cookies_sent': 0, 'files_visible': 'none'}}


def summarize(result):
    """Tool history keeps the page's identity, size and a short excerpt."""
    kept = {k: v for k, v in result.items() if k != 'text'}
    kept['excerpt'] = result['text'][:STORED_EXCERPT_CHARS]
    return kept


def available():
    if not CURL.is_file(): return False, 'Web reading needs curl (/usr/bin/curl), which is not installed'
    return True, None
