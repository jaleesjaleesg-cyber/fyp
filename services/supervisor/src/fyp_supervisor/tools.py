"""Typed tool registry and execution gateway (B401; file/command tools B402).

Every tool declares a stable name/version, an input schema, its filesystem and
network access, a time limit, how it is cancelled and what kind of side effect
it has. The gateway is the only path that runs a tool. It validates arguments
and permissions immediately before each call, records a durable call row and
content-free events, and reports one of a fixed set of outcomes. A model's tool
request is a proposal, never authority: it runs only within a grant the owner's
own command issued, and tool output is task data, never a policy update.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
import time
from fyp_contracts.models import identifier, now, MemoryQueryRequest
from fyp_supervisor.policy import ENABLED, PolicyDenied, evaluate, issue_grant, require_owner

SIDE_EFFECTS = ('observe', 'local_edit', 'external_communication', 'publication', 'deletion', 'spending')
EFFECT_LABELS = {'observe': 'Only reads', 'local_edit': 'Makes local changes that can be undone',
                 'external_communication': 'Sends messages or data to others', 'publication': 'Publishes content',
                 'deletion': 'Can change or delete files', 'spending': 'Spends money'}
TERMINAL = ('denied', 'invalid', 'succeeded', 'failed', 'timed_out', 'cancelled', 'interrupted', 'uncertain')
FILESYSTEM = ('none', 'folder_read', 'folder_write')
APPROVAL_HOURS = 24
ACTIVE = ('running', 'cancel_requested')
LOCATION = 'local_supervisor'
MAX_RUNNING = 4
ARGUMENT_BYTES = 8192
EMPTY_SCHEMA = {'type': 'object', 'properties': {}, 'additionalProperties': False}
RESULT_BYTES = 65536
GRACE_SECONDS = 1.0


class ToolCancelled(Exception):
    """Raised by a tool that stopped because of cancellation or its time limit."""
    def __init__(self, effect='none'):
        super().__init__('Stopped'); self.effect = effect


class ToolFailure(Exception):
    """A tool's own reported failure: kind is tool_error or missing_data."""
    def __init__(self, message, *, kind='tool_error', effect='none'):
        super().__init__(message); self.kind = kind; self.effect = effect


class ToolBusy(RuntimeError):
    pass


@dataclass
class ToolContext:
    call_id: str
    session_id: str
    user_id: str
    cancel: threading.Event
    deadline: float
    store: object
    scope: dict = field(default_factory=dict)

    def check(self):
        """Cooperative cancellation point: stop when cancelled or out of time."""
        if self.cancel.is_set() or time.monotonic() >= self.deadline:
            raise ToolCancelled()

    def wait(self, seconds):
        end = min(self.deadline, time.monotonic() + seconds)
        while time.monotonic() < end:
            self.check()
            self.cancel.wait(min(.05, max(0, end - time.monotonic())))
        self.check()


@dataclass(frozen=True)
class Tool:
    name: str
    version: int
    title: str
    description: str
    side_effect: str
    input_schema: dict
    run: object
    timeout_ms: int = 5000
    filesystem: str = 'none'
    network: tuple = ()
    cancellation: str = 'cooperative'
    result_retention: str = 'full'  # 'summary' keeps only content-free metadata durably
    summarize: object = None
    inspect: object = None
    model_visible: bool = True
    owner_invocable: bool = True
    scope: str = 'none'              # 'folder': runs only inside one registered workspace folder
    sandboxed: bool = False          # runs commands under the verified system sandbox
    approval: bool = False           # an assistant request is saved for the owner to approve
    prepare: object = None           # (ctx, args) -> preview recorded when approval is needed
    for_model: object = None         # (result) -> the smaller result a model sees
    argument_bytes: int = ARGUMENT_BYTES
    destination: object = None       # (store, db, args) -> (allowed by the owner's site list, host)
    available_check: object = None   # () -> (available, reason) for host components it needs

    def __post_init__(self):
        if self.side_effect not in SIDE_EFFECTS: raise ValueError('Unknown side-effect class')
        if self.network:
            # B404: only owner-allowed sites, from a sandbox that sees no files.
            if self.network != ('owner_allowed_sites',) or not self.sandboxed or self.scope != 'none' or self.filesystem != 'none' or self.destination is None:
                raise ValueError('Network tools may reach only owner-allowed sites from a sandbox without file access')
        if self.filesystem not in FILESYSTEM or (self.filesystem != 'none') != (self.scope == 'folder'):
            raise ValueError('File access must be limited to one scoped folder')
        if self.filesystem == 'folder_write' and self.side_effect == 'observe':
            raise ValueError('A tool that can write files cannot be read-only')
        check_schema(self.input_schema)

    @property
    def capability(self):
        return 'tool.' + self.side_effect

    def declaration(self):
        """OpenAI-style function declaration offered to a local model."""
        return {'type': 'function', 'function': {'name': self.wire_name, 'description': self.description, 'parameters': self.input_schema}}

    @property
    def wire_name(self):
        return self.name.replace('.', '_')

    def describe(self, *, available=True, reason=None):
        return {'version': 1, 'name': self.name, 'tool_version': self.version, 'title': self.title, 'description': self.description,
                'side_effect': self.side_effect, 'side_effect_label': EFFECT_LABELS[self.side_effect], 'capability': self.capability,
                'location': LOCATION, 'filesystem': self.filesystem, 'network': list(self.network), 'timeout_ms': self.timeout_ms,
                'cancellation': self.cancellation, 'result_retention': self.result_retention, 'model_visible': self.model_visible,
                'owner_invocable': self.owner_invocable, 'input_schema': self.input_schema, 'available': available, 'unavailable_reason': reason,
                'scope': self.scope, 'needs_approval_from_assistant': self.approval}


# ----- declared input schemas (bounded JSON Schema subset) -----
TYPES = {'string': str, 'integer': int, 'number': (int, float), 'boolean': bool}
SCHEMA_KEYS = {'type', 'description', 'enum', 'minimum', 'maximum', 'minLength', 'maxLength'}


def check_schema(schema):
    if (schema.get('type') != 'object' or set(schema) - {'type', 'properties', 'required', 'additionalProperties'}
            or schema.get('additionalProperties') is not False):
        raise ValueError('Tool inputs must be a closed object schema')
    for key, spec in schema.get('properties', {}).items():
        if not key.isidentifier() or spec.get('type') not in TYPES or set(spec) - SCHEMA_KEYS:
            raise ValueError('Unsupported tool input declaration')
        if spec['type'] == 'string' and 'maxLength' not in spec and 'enum' not in spec:
            raise ValueError('String inputs need a length limit')
    if set(schema.get('required', [])) - set(schema.get('properties', {})):
        raise ValueError('Required inputs must be declared')


def validate_arguments(schema, arguments, limit=ARGUMENT_BYTES):
    if not isinstance(arguments, dict): raise ValueError('Arguments must be an object')
    if len(json.dumps(arguments, ensure_ascii=False).encode()) > limit: raise ValueError('Arguments are too large')
    properties = schema.get('properties', {})
    unknown = sorted(set(arguments) - set(properties))
    if unknown: raise ValueError('Unexpected argument: ' + unknown[0][:64])
    for key in schema.get('required', []):
        if key not in arguments: raise ValueError('Missing argument: ' + key)
    for key, value in arguments.items():
        spec = properties[key]; kind = spec['type']
        if isinstance(value, bool) and kind != 'boolean' or not isinstance(value, TYPES[kind]):
            raise ValueError(f'{key} must be a {kind}')
        if 'enum' in spec and value not in spec['enum']: raise ValueError(f'{key} is not one of the allowed values')
        if kind == 'string' and not (spec.get('minLength', 0) <= len(value) <= spec.get('maxLength', 10**9)):
            raise ValueError(f'{key} has an unsupported length')
        if kind in ('integer', 'number') and not (spec.get('minimum', -10**18) <= value <= spec.get('maximum', 10**18)):
            raise ValueError(f'{key} is outside the allowed range')
    return arguments


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ----- built-in product tools (all read-only, in-process, no file/network access) -----
def _time_now(ctx, args):
    ctx.check()
    local = datetime.now().astimezone()
    return {'utc': datetime.now(timezone.utc).replace(microsecond=0).isoformat(), 'local': local.replace(microsecond=0).isoformat(),
            'timezone': local.tzname() or '', 'utc_offset': local.strftime('%z'), 'weekday': local.strftime('%A')}


def _memory_search(ctx, args):
    ctx.check()
    from fyp_supervisor.policy import Caller
    request = MemoryQueryRequest(query=args['query'], project_id=ctx.scope.get('project_id'), folder_id=ctx.scope.get('folder_id'))
    caller = Caller(ctx.user_id, 'direct_ui')
    exclude_local_only = bool(ctx.scope.get('exclude_local_only'))
    with ctx.store.lock:
        entries, _ = ctx.scope['context'].select(ctx.store.db, caller, request, exclude_session=ctx.session_id)
    # Only active facts the owner confirmed, in this scope and not forgotten (the
    # same filters as chat context), are eligible. External turns without
    # `allow_local_only` also exclude `local_only` facts here.
    facts = [
        {
            'fact_id': e['source_id'],
            'topic': e['title_or_label'],
            'text': e['excerpt'],
            'sensitivity': e.get('sensitivity', 'user_private'),
        }
        for e in entries
        if e['source_type'] == 'personal_fact' and not (exclude_local_only and e.get('sensitivity') == 'local_only')
    ][:args.get('limit', 5)]
    ctx.check()
    res = {'facts': facts, 'count': len(facts)}
    if not facts:
        res['note'] = 'No saved personal facts matched; answer general or math questions directly.'
    return res


def _memory_summary(result):
    # Fact text stays in Memory, where forgetting erases it; the call keeps IDs only.
    return {'count': result['count'], 'fact_ids': [f['fact_id'] for f in result['facts']]}


def _wait(ctx, args):
    ctx.wait(args['milliseconds'] / 1000)
    return {'waited_ms': args['milliseconds']}


BUILTIN = (
    Tool('time.now', 1, 'Current date and time', 'Get the current date, time, weekday and time zone of this computer.', 'observe',
         {'type': 'object', 'properties': {}, 'additionalProperties': False}, _time_now, timeout_ms=2000),
    Tool('memory.search', 1, 'Search remembered facts',
         'Search facts the owner approved and saved in Memory for this conversation scope.', 'observe',
         {'type': 'object', 'properties': {'query': {'type': 'string', 'minLength': 1, 'maxLength': 200, 'description': 'Words to look for'},
                                           'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'description': 'Most facts to return'}},
          'required': ['query'], 'additionalProperties': False}, _memory_search, timeout_ms=5000,
         result_retention='summary', summarize=_memory_summary),
    Tool('diagnostics.wait', 1, 'Wait (check)', 'Wait for a number of milliseconds, to check time limits and stopping.', 'observe',
         {'type': 'object', 'properties': {'milliseconds': {'type': 'integer', 'minimum': 10, 'maximum': 30000, 'description': 'How long to wait'}},
          'required': ['milliseconds'], 'additionalProperties': False}, _wait, timeout_ms=10000, model_visible=False),
)


def _web_read():
    from fyp_supervisor import webreader
    return webreader.read


def _web_destination():
    from fyp_supervisor import webreader
    return webreader.destination


def _web_summary():
    from fyp_supervisor import webreader
    return webreader.summarize


def _browser_tools():
    from fyp_supervisor import browser as b
    ref = {'type': 'integer', 'minimum': 1, 'maximum': 1000, 'description': 'Element number from the last page read'}
    common = dict(network=('owner_allowed_sites',), sandboxed=True, destination=b.destination, available_check=b.Browser.available,
                  result_retention='summary', summarize=b.summarize, for_model=b.for_model, timeout_ms=45000)
    page = 'Returns the page title, address, text and numbered links, buttons and fields.'
    return (
        Tool('browser.open', 1, 'Open a page in the browser', 'Open an https page in the dedicated browser (separate profile; no access to your files). ' + page, 'observe',
             {'type': 'object', 'properties': {'url': {'type': 'string', 'minLength': 8, 'maxLength': 2000, 'description': 'https web address'}},
              'required': ['url'], 'additionalProperties': False}, b.open_page, approval=True, **common),
        Tool('browser.read', 1, 'Read the browser page', 'Read the page currently open in the dedicated browser. ' + page, 'observe', EMPTY_SCHEMA, b.read_page, **common),
        Tool('browser.follow', 1, 'Follow a link', 'Open a numbered link on the current page (same site or an allowed one). ' + page, 'observe',
             {'type': 'object', 'properties': {'ref': ref}, 'required': ['ref'], 'additionalProperties': False}, b.follow_link, **common),
        Tool('browser.scroll', 1, 'Scroll the page', 'Scroll the current page up or down. ' + page, 'observe',
             {'type': 'object', 'properties': {'direction': {'type': 'string', 'enum': ['down', 'up'], 'description': 'down or up'}},
              'additionalProperties': False}, b.scroll, **common),
        Tool('browser.back', 1, 'Go back', 'Go back to the previous page. ' + page, 'observe', EMPTY_SCHEMA, b.back, **common),
        Tool('browser.screenshot', 1, 'Take a screenshot', 'Save a picture of the current page for the owner to see.', 'observe', EMPTY_SCHEMA, b.screenshot, **common),
        Tool('browser.type', 1, 'Type into a field', 'Type text into a numbered field on the current page (never a password). The site receives it.', 'external_communication',
             {'type': 'object', 'properties': {'ref': ref, 'text': {'type': 'string', 'maxLength': 2000, 'description': 'Text to type'}},
              'required': ['ref', 'text'], 'additionalProperties': False}, b.type_text, approval=True, **common),
        Tool('browser.press', 1, 'Press a button', 'Press a numbered button on the current page, which may submit a form to the site.', 'external_communication',
             {'type': 'object', 'properties': {'ref': ref}, 'required': ['ref'], 'additionalProperties': False}, b.press, approval=True, **common),
    )


def _file_tools():
    from fyp_supervisor import fileworks as fw
    path = {'type': 'string', 'minLength': 1, 'maxLength': 1000, 'description': 'Path relative to the folder'}
    command = {'type': 'string', 'minLength': 1, 'maxLength': 2000, 'description': 'Shell command'}
    return (
        Tool('files.search', 1, 'Find files', 'Find files in the current folder by name pattern (like *.md) or by text they contain.', 'observe',
             {'type': 'object', 'properties': {'name': {'type': 'string', 'maxLength': 200, 'description': 'File name pattern'},
                                               'text': {'type': 'string', 'maxLength': 200, 'description': 'Text to look for'},
                                               'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'description': 'Most files to list'}},
              'additionalProperties': False}, fw.files_search, timeout_ms=20000, filesystem='folder_read', scope='folder', sandboxed=True),
        Tool('files.read', 1, 'Read a file', 'Read lines of a text file in the current folder.', 'observe',
             {'type': 'object', 'properties': {'path': path, 'start_line': {'type': 'integer', 'minimum': 1, 'maximum': 10000000, 'description': 'First line'},
                                               'max_lines': {'type': 'integer', 'minimum': 1, 'maximum': 400, 'description': 'Most lines'}},
              'required': ['path'], 'additionalProperties': False}, fw.files_read, timeout_ms=5000, filesystem='folder_read', scope='folder',
             result_retention='summary', summarize=fw.files_read_summary),
        Tool('shell.inspect', 1, 'Run a read-only command', 'Run a shell command that can read the current folder but cannot change it or use the network.',
             'observe', {'type': 'object', 'properties': {'command': command}, 'required': ['command'], 'additionalProperties': False},
             fw._shell(False, 'none'), timeout_ms=30000, filesystem='folder_read', scope='folder', sandboxed=True, for_model=fw.shell_for_model),
        Tool('files.write', 1, 'Write a file', 'Create or replace a text file in the current folder. Each write can be undone.', 'local_edit',
             {'type': 'object', 'properties': {'path': path, 'content': {'type': 'string', 'maxLength': 32000, 'description': 'New file content'},
                                               'mode': {'type': 'string', 'enum': ['create', 'replace'], 'description': 'create a new file or replace one'}},
              'required': ['path', 'content'], 'additionalProperties': False}, fw.files_write, timeout_ms=10000, filesystem='folder_write', scope='folder',
             approval=True, prepare=fw.plan_write, inspect=fw.inspect_write, argument_bytes=36000),
        Tool('web.read', 1, 'Read a web page', 'Read the text of one public https web page with a dedicated reader (no cookies, no sign-in, no files).',
             'observe', {'type': 'object', 'properties': {'url': {'type': 'string', 'minLength': 8, 'maxLength': 2000, 'description': 'https web address'}},
                         'required': ['url'], 'additionalProperties': False}, _web_read(), timeout_ms=30000, network=('owner_allowed_sites',), sandboxed=True,
             approval=True, destination=_web_destination(), result_retention='summary', summarize=_web_summary()),
        Tool('shell.run', 1, 'Run a command', 'Run a shell command that can change files in the current folder (never the network or other folders).',
             'deletion', {'type': 'object', 'properties': {'command': command}, 'required': ['command'], 'additionalProperties': False},
             fw._shell(True, 'uncertain'), timeout_ms=120000, filesystem='folder_write', scope='folder', sandboxed=True, approval=True,
             for_model=fw.shell_for_model),
    )


class _Preview:
    """Context for preparing an approval preview: reads only, no deadline."""
    def __init__(self, store, scope):
        self.store, self.scope, self.call_id = store, scope, None
    def check(self):
        pass


class Registry:
    def __init__(self, tools=None):
        tools = BUILTIN + _file_tools() + _browser_tools() if tools is None else tools
        self.tools = {}
        for tool in tools: self.register(tool)

    def register(self, tool):
        key = (tool.name, tool.version)
        if key in self.tools: raise ValueError('Tool version already registered')
        if any(t.wire_name == tool.wire_name and t.name != tool.name for t in self.tools.values()):
            raise ValueError('Tool wire name collides with another tool')
        self.tools[key] = tool

    def get(self, name, version=None):
        matches = [t for (n, v), t in self.tools.items() if n == name and (version is None or v == version)]
        return max(matches, key=lambda t: t.version) if matches else None

    def by_wire_name(self, wire):
        matches = [t for t in self.tools.values() if t.wire_name == wire]
        return max(matches, key=lambda t: t.version) if matches else None

    def latest(self):
        return [self.get(name) for name in sorted({n for n, _ in self.tools})]


def model_tools_enabled(store):
    return store.setting('assistant_tools') == 'read_only'


class ToolGateway:
    """describe / authorize / execute / cancel / inspect_effects for every tool."""

    def __init__(self, store, *, context=None, registry=None):
        self.store, self.context = store, context
        self.registry = registry or Registry()
        self.lock = threading.Lock()
        self.running = {}  # call_id -> cancel Event
        self.recover()

    # ----- describe -----
    def availability(self, tool):
        if (tool.capability, LOCATION) not in ENABLED:
            return False, f'{EFFECT_LABELS[tool.side_effect]}: this kind of action is not available yet'
        if tool.network and self.store.setting('source_access') == 'strict_local':
            return False, 'Strict local mode blocks network access'
        if tool.network:
            from fyp_supervisor.webreader import available
            ok, why = (tool.available_check or available)()
            if not ok: return False, why
        if tool.sandboxed:
            from fyp_supervisor.fileworks import sandbox_status
            available, reason = sandbox_status()
            if not available: return False, reason
        return True, None

    def describe(self):
        out = []
        for tool in self.registry.latest():
            available, reason = self.availability(tool)
            out.append(tool.describe(available=available, reason=reason))
        return out

    def model_declarations(self, scope=None, *, custom_snapshot=None, allowed_names=None):
        """Tools a model may propose: read-only ones run under the reply's grant;
        approval tools are only saved for the owner. Folder tools need a folder."""
        has_folder = bool(scope and scope.get('folder_id'))
        # The browser's eight declarations cost about 800 tokens of a small
        # model's context, so they are offered only when the owner turns them on.
        browser = self.store.setting('assistant_browser') == 'on'
        overrides = (custom_snapshot or {}).get('tool_settings', {})
        skill_filter = (custom_snapshot or {}).get('allowed_tool_filter')
        skill_allowed = set(skill_filter) if skill_filter is not None else None
        routed_allowed = set(allowed_names) if allowed_names is not None else None
        out = []
        for t in self.registry.latest():
            if not (t.model_visible and (t.side_effect == 'observe' or t.approval)
                    and (t.scope != 'folder' or has_folder)
                    and (browser or not t.name.startswith('browser.'))
                    and self.availability(t)[0]):
                continue
            if overrides.get(t.name, {}).get('enabled') is False:
                continue
            if skill_allowed is not None and t.name not in skill_allowed:
                continue
            if routed_allowed is not None and t.name not in routed_allowed:
                continue
            out.append(t.declaration())
        return out

    # ----- recovery -----
    def recover(self):
        """A call that was running when the service stopped never silently succeeds.

        Read-only calls are marked interrupted (nothing changed). Calls that could
        change something are marked uncertain until checked or confirmed."""
        with self.store.transaction() as db:
            for row in db.execute(f"SELECT * FROM tool_calls WHERE status IN {ACTIVE}").fetchall():
                if row['side_effect'] == 'observe':
                    self._settle_row(db, row, 'interrupted', error_kind='interrupted', error='The app stopped while this tool was running', effect='none')
                else:
                    self._settle_row(db, row, 'uncertain', error_kind='uncertain_effect',
                                     error='The app stopped while this tool was running; check whether its change was made', effect='uncertain')

    # ----- authorize -----
    def authorize(self, db, tool, *, source, grant_id, scope_id, at=None, site_allowed=True, host=None, custom_snapshot=None, responsibility_allowed_tools=None):
        """Deterministic decision immediately before invocation. Returns (allowed, reason, error_kind)."""
        if (tool.capability, LOCATION) not in ENABLED:
            return False, self.availability(tool)[1], 'missing_capability'
        available, reason = self.availability(tool)
        if not available: return False, reason, 'missing_capability'
        if source == 'model_proposal':
            if not tool.model_visible: return False, 'This tool is not offered to the assistant', 'denied'
            if responsibility_allowed_tools is not None:
                if tool.name not in responsibility_allowed_tools:
                    return False, 'This tool is outside the responsibility’s saved allowed tools', 'denied'
            elif not model_tools_enabled(self.store):
                return False, 'Assistant tool use is turned off', 'denied'
            if tool.name.startswith('browser.') and self.store.setting('assistant_browser') != 'on':
                return False, 'The browser is not turned on for the assistant', 'denied'
            if custom_snapshot:
                ovr = custom_snapshot.get('tool_settings', {}).get(tool.name, {})
                if ovr.get('enabled') is False:
                    return False, 'This tool is turned off in your customization settings', 'denied'
                skill_filter = custom_snapshot.get('allowed_tool_filter')
                if skill_filter is not None and tool.name not in skill_filter:
                    return False, 'This tool is outside the active skill’s allowed tools', 'denied'
                if ovr.get('require_approval') is True and tool.side_effect == 'observe':
                    return False, f'Needs your approval: {tool.title.lower()} (required by your customization)', 'needs_approval'
            if tool.destination is not None and not site_allowed:
                # Reading a site the owner has not allowed is saved for approval.
                return False, f'Needs your approval: read {host}, a site you have not allowed', 'needs_approval'
            if tool.side_effect != 'observe':
                if tool.approval:
                    # Never run: the exact request is kept for the owner to approve.
                    return False, f'Needs your approval: {EFFECT_LABELS[tool.side_effect].lower()}', 'needs_approval'
                return False, f'Needs your permission: {EFFECT_LABELS[tool.side_effect].lower()}. The assistant may only use read-only tools', 'denied'
        elif not tool.owner_invocable:
            return False, 'This tool can only be used by the assistant', 'denied'
        grant = db.execute('SELECT * FROM grants WHERE id=?', (grant_id,)).fetchone() if grant_id else None
        allowed, why = evaluate(grant, user_id=self.store.identity['user_id'], job_id=scope_id, capability=tool.capability, location=LOCATION, at=at)
        return allowed, (why if allowed else 'Not permitted: ' + why.lower()), None if allowed else 'denied'

    # ----- records -----
    def _event(self, db, row, kind, **extra):
        return self.store.event(db, session_id=row['session_id'], job_id=None, kind=kind,
                         data={'call_id': row['id'], 'tool': row['tool_name'], 'tool_version': row['tool_version'], 'side_effect': row['side_effect'],
                               'source': row['source'], **extra})

    def _settle_row(self, db, row, status, *, error_kind=None, error=None, effect='none', result=None, reconciliation=None):
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        stored = summary = None
        if result is not None and isinstance(result, dict) and isinstance(result.get('screenshot'), dict) and result['screenshot'].get('data'):
            # Images are kept as private artifacts of the call, not in its history row.
            import base64
            data = base64.b64decode(result['screenshot']['data'])
            db.execute('INSERT INTO tool_artifacts(id,call_id,session_id,media_type,sha256,byte_size,content,created_at) VALUES (?,?,?,?,?,?,?,?)',
                       (identifier(), row['id'], row['session_id'], result['screenshot'].get('media_type', 'image/png'), hashlib.sha256(data).hexdigest(), len(data), data, now()))
        if result is not None:
            kept = tool.summarize(result) if tool is not None and tool.result_retention == 'summary' else result
            encoded = json.dumps(kept, ensure_ascii=False)
            if len(encoded.encode()) > RESULT_BYTES:
                status, error_kind, error, result = 'failed', 'tool_error', 'The tool returned too much data', None
            elif tool is not None and tool.result_retention == 'summary':
                summary = tool.summarize(result)
            else:
                stored = result
        if effect == 'uncertain' and status not in ('uncertain', 'timed_out'):
            status, error_kind = 'uncertain', 'uncertain_effect'
        db.execute('''UPDATE tool_calls SET status=?,error_kind=?,error=?,side_effect_status=?,result_json=?,result_summary_json=?,
                      result_sha256=?,ended_at=?,reconciliation=COALESCE(?,reconciliation) WHERE id=?''',
                   (status, error_kind, error[:300] if error else None, effect, json.dumps(stored) if stored is not None else None,
                    json.dumps(summary) if summary is not None else None, digest(result) if result is not None else None, now(), reconciliation, row['id']))
        event = self._event(db, row, 'tool.' + status, status=status, error_kind=error_kind, side_effect_status=effect)
        self._link_folder(db, row, status, effect, event)

    def _link_folder(self, db, row, status, effect, event):
        """Tool work in a registered folder appears in its history and .session file."""
        if not row['folder_id'] or self.context is None: return
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        title = tool.title if tool else row['tool_name']
        changed = effect in ('committed', 'reverted', 'uncertain') or (row['side_effect'] != 'observe' and status == 'succeeded')
        kind = ('modified' if changed else 'observed') if status == 'succeeded' else ('failed' if status in ('failed', 'timed_out', 'uncertain', 'interrupted') else 'attempted')
        outcome = {'succeeded': 'succeeded', 'cancelled': 'cancelled', 'interrupted': 'interrupted', 'uncertain': 'mixed'}.get(status, 'failed')
        self.context.history._link(db, row['session_id'], row['folder_id'], event, kind, outcome, f'Tool: {title} ({status.replace("_", " ")})',
                                   1, int(outcome in ('failed', 'mixed')), int(status == 'succeeded'))

    def _insert(self, db, *, tool, name, version, source, session_id, message_id, command_id, grant_id, key, arguments, scope_id, unreadable=None, scope=None, custom_snapshot=None, responsibility_allowed_tools=None):
        """Validate and authorize, then commit the call row before anything runs."""
        call_id = identifier(); stamp = now()
        status, error_kind, error, allowed, reason = 'running', None, None, False, ''
        folder, plan, host, site_ok = None, None, None, True
        if unreadable is not None:
            status, error_kind, error, reason = 'invalid', 'invalid_arguments', 'Unreadable tool request: ' + unreadable, 'The request could not be read'
        elif tool is None:
            status, error_kind, error, reason = 'invalid', 'unknown_tool', 'There is no tool with that name and version', 'Unknown tool'
        else:
            try:
                validate_arguments(tool.input_schema, arguments, tool.argument_bytes)
                if tool.destination is not None:
                    site_ok, host = tool.destination(self.store, db, arguments)
            except ValueError as exc:
                status, error_kind, error, reason = 'invalid', 'invalid_arguments', str(exc), 'Arguments did not match the tool declaration'
            else:
                if tool.scope == 'folder':
                    from fyp_supervisor.fileworks import folder_scope, ScopeError
                    try:
                        if not (scope or {}).get('folder_id'): raise ScopeError('Choose a project folder for this tool')
                        folder = folder_scope(db, self.store, scope['folder_id'])
                    except ScopeError as exc:
                        status, error_kind, error, reason = 'denied', 'missing_data', str(exc), str(exc)
                if status == 'running':
                    allowed, reason, kind = self.authorize(db, tool, source=source, grant_id=grant_id, scope_id=scope_id, site_allowed=site_ok, host=host, custom_snapshot=custom_snapshot, responsibility_allowed_tools=responsibility_allowed_tools)
                    if kind == 'needs_approval':
                        status = 'needs_approval'
                        if tool.prepare is not None:
                            # The owner reviews exactly what would change; nothing is touched now.
                            try:
                                plan = tool.prepare(_Preview(self.store, folder or {}), arguments)
                            except (ValueError, ToolFailure, OSError) as exc:
                                status, error_kind, error, reason = 'invalid', 'invalid_arguments', str(exc)[:300], 'The change could not be prepared'
                    elif not allowed: status, error_kind, error = 'denied', kind, reason
        if status == 'running':
            with self.lock:
                if len(self.running) >= MAX_RUNNING: raise ToolBusy('Too many tools are running; try again shortly')
        side_effect = tool.side_effect if tool else 'observe'
        stored_args = arguments if isinstance(arguments, dict) and len(json.dumps(arguments, ensure_ascii=False).encode()) <= (tool.argument_bytes if tool else ARGUMENT_BYTES) else {}
        policy = {'version': 1, 'allowed': allowed, 'reason': reason[:300], 'capability': tool.capability if tool else None, 'location': LOCATION, 'policy_version': 1}
        open_status = status in ('running', 'needs_approval')
        configuration = None
        effective_timeout = tool.timeout_ms if tool else 0
        if tool is not None:
            ovr = (custom_snapshot or {}).get('tool_settings', {}).get(tool.name, {})
            if ovr.get('timeout_ms') is not None:
                effective_timeout = max(500, min(tool.timeout_ms, int(ovr['timeout_ms'])))
            effective_approval = bool(tool.approval or ovr.get('require_approval'))
            from fyp_supervisor.traces import record_configuration, tool_configuration
            sandbox = ({'engine': 'bubblewrap', 'path': '/usr/bin/bwrap', 'network': 'site connection only' if tool.network else 'none',
                        'namespaces': 'all unshared except network' if tool.network else 'all unshared'} if tool.sandboxed else None)
            extra = {}
            if tool.network:
                from fyp_supervisor.webreader import PROFILE, sites_digest
                extra.update({'profile': PROFILE, 'sites_sha256': sites_digest(db), 'https_only': True, 'private_addresses': 'refused'})
            if custom_snapshot:
                extra['customization_revision'] = custom_snapshot['revision_number']
                extra['customization_sha256'] = custom_snapshot['effective_sha256']
            cfg_body = tool_configuration(tool, sandbox, extra or None)
            cfg_body['timeout_ms'] = effective_timeout
            cfg_body['approval_required_for_assistant'] = effective_approval
            configuration = record_configuration(db, 'tool', cfg_body)
        db.execute('''INSERT INTO tool_calls(id,user_id,session_id,message_id,command_id,grant_id,idempotency_key,source,tool_name,tool_version,
                      side_effect,arguments_json,arguments_sha256,status,error_kind,error,policy_json,side_effect_status,timeout_ms,created_at,started_at,ended_at,
                      project_id,folder_id,configuration_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'none',?,?,?,?,?,?,?)''',
                   (call_id, self.store.identity['user_id'], session_id, message_id, command_id, grant_id, key, source, name[:64], version or 0,
                    side_effect, json.dumps(stored_args, ensure_ascii=False), digest(stored_args), status, error_kind, error[:300] if error else None,
                    json.dumps(policy), effective_timeout, stamp, stamp if status == 'running' else None, None if open_status else stamp,
                    folder['project_id'] if folder else None, folder['folder_id'] if folder else None, configuration))
        if plan is not None:
            from fyp_supervisor.fileworks import record_changeset
            record_changeset(db, folder, session_id, call_id, plan, 'proposed')
        row = db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone()
        run_meta = {'run_id': scope_id} if message_id is None and source == 'model_proposal' and scope_id else {}
        self.store.event(db, session_id=session_id, job_id=None, kind='policy.decision',
                         data={'allowed': allowed, 'capability': policy['capability'], 'location': LOCATION, 'reason': reason[:300], 'call_id': call_id, **run_meta})
        self._event(db, row, 'tool.started' if status == 'running' else 'tool.' + status, status=status, error_kind=error_kind,
                    **({'destination': host} if host else {}), **run_meta)
        if status == 'running':
            with self.lock: self.running[call_id] = threading.Event()
        return row

    # ----- execute -----
    def _invoke(self, row, cancel, scope):
        """Run one committed call to its recorded outcome. Returns the final row."""
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        arguments = json.loads(row['arguments_json'])
        effective_timeout = row['timeout_ms'] or tool.timeout_ms
        with self.lock: own = self.running.get(row['id'])
        stop = threading.Event()
        if row['folder_id']:
            # Re-resolve the folder right before running: paused, replaced or
            # excluded folders are refused even after approval.
            from fyp_supervisor.fileworks import folder_scope, ScopeError
            try:
                with self.store.lock: scope = folder_scope(self.store.db, self.store, row['folder_id'])
            except ScopeError as exc:
                with self.store.transaction() as db:
                    current = db.execute('SELECT * FROM tool_calls WHERE id=?', (row['id'],)).fetchone()
                    self._settle_row(db, current, 'failed', error_kind='missing_data', error=str(exc))
                    final = db.execute('SELECT * FROM tool_calls WHERE id=?', (row['id'],)).fetchone()
                with self.lock: self.running.pop(row['id'], None)
                return final, None
        ctx = ToolContext(row['id'], row['session_id'], row['user_id'], stop, time.monotonic() + effective_timeout / 1000, self.store,
                          {**scope, 'context': self.context, 'source': row['source'],
                           # The owner's own browser actions share one tab; each conversation has its own.
                           'browser_tab': 'owner' if row['source'] == 'direct_ui' else row['session_id']})
        outcome = {}
        def work():
            try:
                outcome['result'] = tool.run(ctx, arguments)
            except ToolCancelled as exc:
                outcome['cancelled'] = exc.effect
            except ToolFailure as exc:
                outcome['failure'] = exc
            except ValueError as exc:  # Path and scope refusals (ScopeError) before anything changed.
                outcome['failure'] = ToolFailure(str(exc)[:300], kind='missing_data')
            except Exception:  # A defect in a tool is a failure, never success.
                outcome['failure'] = ToolFailure('The tool failed unexpectedly', effect='none' if tool.side_effect == 'observe' else 'uncertain')
        worker = threading.Thread(target=work, name='fyp-tool-' + tool.name, daemon=True)
        worker.start()
        deadline = ctx.deadline
        requested = lambda: (own is not None and own.is_set()) or (cancel is not None and cancel.is_set())
        while worker.is_alive():
            if requested() or time.monotonic() >= deadline: stop.set()
            if stop.is_set():
                worker.join(GRACE_SECONDS); break
            worker.join(.05)
        timed_out = time.monotonic() >= deadline and not requested()
        with self.store.transaction() as db:
            current = db.execute('SELECT * FROM tool_calls WHERE id=?', (row['id'],)).fetchone()
            requested = current['status'] == 'cancel_requested' or (cancel is not None and cancel.is_set())
            if worker.is_alive():
                # The tool ignored its stop request. Effects of a read-only tool are
                # nil; anything else may still happen and must be checked.
                effect = 'none' if tool.side_effect == 'observe' else 'uncertain'
                status = 'timed_out' if timed_out else ('cancelled' if effect == 'none' else 'uncertain')
                self._settle_row(db, current, status, error_kind='timeout' if timed_out else ('cancelled' if effect == 'none' else 'uncertain_effect'),
                                 error='The tool did not stop in time' + ('' if effect == 'none' else '; check whether its change was made'), effect=effect)
                threading.Thread(target=self._late, args=(row['id'], worker, outcome), daemon=True).start()
            elif 'result' in outcome:
                effect = 'none' if tool.side_effect == 'observe' else 'committed'
                self._settle_row(db, current, 'succeeded', effect=effect, result=outcome['result'],
                                 reconciliation='Finished before it could be stopped' if requested else None)
            elif 'cancelled' in outcome:
                if timed_out:
                    self._settle_row(db, current, 'timed_out', error_kind='timeout', error=f'Stopped at its {effective_timeout / 1000:g}-second time limit', effect=outcome['cancelled'])
                else:
                    self._settle_row(db, current, 'cancelled', error_kind='cancelled', error='Stopped on request', effect=outcome['cancelled'])
            else:
                failure = outcome.get('failure') or ToolFailure('The tool failed unexpectedly')
                self._settle_row(db, current, 'failed', error_kind=failure.kind, error=str(failure), effect=failure.effect)
            final = db.execute('SELECT * FROM tool_calls WHERE id=?', (row['id'],)).fetchone()
        with self.lock: self.running.pop(row['id'], None)
        return final, outcome.get('result')

    def _late(self, call_id, worker, outcome):
        """Record what an abandoned tool actually did once it finally returns."""
        worker.join(600)
        if worker.is_alive(): return
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone()
            if row is None or row['reconciled_at']: return
            if 'result' in outcome:
                effect, note = ('none', 'Finished after its time limit; the result was not used') if row['side_effect'] == 'observe' \
                    else ('committed', 'Finished after its time limit; its change was made')
            else:
                effect = getattr(outcome.get('failure'), 'effect', None) or outcome.get('cancelled') or 'none'
                note = 'Stopped after its time limit' + ('' if effect == 'none' else '; its change may have been made')
            db.execute('UPDATE tool_calls SET side_effect_status=?,reconciliation=?,reconciled_at=? WHERE id=?', (effect, note, now(), call_id))
            self._event(db, row, 'tool.late_result', side_effect_status=effect)

    def run_proposal(self, *, session_id, message_id, grant_id, proposal, index, round_number, cancel, scope, owner_id=None, custom_snapshot=None, responsibility_allowed_tools=None):
        """Execute one model proposal under the message or delegated run's own tool grant.

        Returns (record, text for the model). Denials and failures are reported
        back to the model as data; nothing here can widen the grant."""
        function = proposal.get('function', proposal) if isinstance(proposal, dict) else {}
        wire = str(function.get('name', ''))[:64]
        arguments = function.get('arguments', {})
        tool = self.registry.by_wire_name(wire)
        scope_id = owner_id or message_id
        key = f'{scope_id}:{round_number}:{index}'
        with self.store.transaction() as db:
            existing = db.execute('SELECT * FROM tool_calls WHERE session_id=? AND idempotency_key=?', (session_id, key)).fetchone()
            if existing is not None:
                return self.view(existing), self.model_text(existing, None)
            try:
                row = self._insert(db, tool=tool, name=tool.name if tool else wire, version=tool.version if tool else 0, source='model_proposal',
                                   session_id=session_id, message_id=message_id, command_id=None, grant_id=grant_id, key=key,
                                   arguments=arguments, scope_id=scope_id, scope=scope, custom_snapshot=custom_snapshot,
                                   responsibility_allowed_tools=responsibility_allowed_tools)
            except ToolBusy as exc:
                return None, json.dumps({'status': 'failed', 'error': str(exc)})
        result = None
        if row['status'] == 'running':
            row, result = self._invoke(row, cancel, scope)
        return self.view(row), self.model_text(row, result)

    def record_unreadable(self, *, session_id, message_id, error, round_number, owner_id=None):
        """A model output that looked like a tool request but could not be read."""
        scope_id = owner_id or message_id
        with self.store.transaction() as db:
            key = f'{scope_id}:{round_number}:unreadable'
            if db.execute('SELECT 1 FROM tool_calls WHERE session_id=? AND idempotency_key=?', (session_id, key)).fetchone(): return
            self._insert(db, tool=None, name='unreadable_request', version=0, source='model_proposal', session_id=session_id, message_id=message_id,
                         command_id=None, grant_id=None, key=key, arguments={}, scope_id=scope_id, unreadable=error[:200])

    def model_text(self, row, result):
        """What the model sees: untrusted task data with an explicit status."""
        payload = {'status': row['status']}
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        if row['status'] == 'succeeded':
            value = result if result is not None else json.loads(row['result_json'] or 'null')
            payload['result'] = tool.for_model(value) if tool is not None and tool.for_model and value is not None else value
        elif row['status'] == 'needs_approval':
            payload['message'] = 'Saved for the owner to review. It has not run; do not say it is done.'
        elif row['error']: payload['error'] = row['error']
        return json.dumps(payload, ensure_ascii=False)

    def call(self, caller, request, *, background=True):
        """A direct owner request to run a tool (its own command, grant and session)."""
        require_owner(caller, self.store.identity['user_id'])
        body = request.model_dump(mode='json', exclude={'idempotency_key'})
        request_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        tool = self.registry.get(request.tool, request.tool_version)
        with self.store.transaction() as db:
            existing = db.execute('SELECT * FROM commands WHERE user_id=? AND idempotency_key=?', (caller.user_id, request.idempotency_key)).fetchone()
            if existing:
                if existing['request_sha256'] != request_hash: raise ValueError('Idempotency key reused with different input')
                row = db.execute('SELECT * FROM tool_calls WHERE command_id=?', (existing['id'],)).fetchone()
                if row is None: raise ValueError('Idempotency key already used for another command')
                return self.view(row)
            command, session, scope_id, stamp = identifier(), identifier(), identifier(), now()
            db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, caller.user_id, request.idempotency_key, request_hash, 'direct_ui', stamp))
            project = (db.execute('SELECT project_id FROM folders WHERE id=?', (str(request.folder_id),)).fetchone() or [None])[0] if request.folder_id else None
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (session, caller.user_id, project, stamp))
            title = 'Tool: ' + (tool.title if tool else request.tool)[:60]
            db.execute('''INSERT INTO session_details(session_id,title,started_at,updated_at,execution_locations_json,participants_json,extract_facts)
                          VALUES (?,?,?,?,'["local_supervisor"]','["user","tool"]',0)''', (session, title, stamp, stamp))
            if request.folder_id and project:
                db.execute('UPDATE session_details SET folder_id=? WHERE session_id=?', (str(request.folder_id), session))
            grant = None
            if tool is not None and (tool.capability, LOCATION) in ENABLED:
                grant = issue_grant(db, store=self.store, caller=caller, command_id=command, job_id=scope_id,
                                    capability=tool.capability, location=LOCATION, minutes=5)
            row = self._insert(db, tool=tool, name=tool.name if tool else request.tool, version=tool.version if tool else (request.tool_version or 0),
                               source='direct_ui', session_id=session, message_id=None, command_id=command, grant_id=grant,
                               key=request.idempotency_key, arguments=request.arguments, scope_id=scope_id,
                               scope={'folder_id': str(request.folder_id)} if request.folder_id else None)
        if row['status'] != 'running':
            return self.view(row)
        if background:
            threading.Thread(target=self._invoke, args=(row, None, {}), name='fyp-tool-call', daemon=True).start()
            return self.view(row)
        return self.view(self._invoke(row, None, {})[0])

    # ----- cancel -----
    def cancel(self, caller, call_id):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Tool call not found')
            if row['status'] == 'running':
                db.execute("UPDATE tool_calls SET status='cancel_requested' WHERE id=?", (call_id,))
                self._event(db, row, 'tool.cancel_requested', status='cancel_requested')
            row = db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone()
        with self.lock: event = self.running.get(call_id)
        if event is not None: event.set()
        return self.view(row)

    def cancel_message(self, message_id):
        """Stopping a reply stops the tools it started."""
        with self.store.lock:
            ids = [r[0] for r in self.store.db.execute(f"SELECT id FROM tool_calls WHERE message_id=? AND status IN {ACTIVE}", (message_id,))]
        with self.lock:
            for call_id in ids:
                if call_id in self.running: self.running[call_id].set()

    def cancel_owner(self, owner_id):
        """Stopping an agent or delegated run stops any tools it started."""
        prefix = f"{owner_id}:"
        with self.store.transaction() as db:
            rows = db.execute(
                f"SELECT * FROM tool_calls WHERE idempotency_key LIKE ? AND status IN {ACTIVE}",
                (prefix + "%",),
            ).fetchall()
            ids = [r["id"] for r in rows]
            for r in rows:
                if r["status"] == "running":
                    db.execute("UPDATE tool_calls SET status='cancel_requested' WHERE id=?", (r["id"],))
                    self._event(db, r, "tool.cancel_requested", status="cancel_requested")
        with self.lock:
            for call_id in ids:
                if call_id in self.running:
                    self.running[call_id].set()
        return len(ids)

    def cancel_all_running(self):
        """Emergency stop-all: cancel every running or pending-approval tool call."""
        with self.store.transaction() as db:
            rows = db.execute("SELECT * FROM tool_calls WHERE status='running'").fetchall()
            ids = [r["id"] for r in rows]
            for r in rows:
                db.execute("UPDATE tool_calls SET status='cancel_requested' WHERE id=?", (r["id"],))
                self._event(db, r, "tool.cancel_requested", status="cancel_requested")
        with self.lock:
            for call_id, ev in list(self.running.items()):
                ev.set()
        return len(ids)

    # ----- owner approval of an assistant request -----
    def _owner_command(self, db, caller, request, purpose):
        request_hash = hashlib.sha256(json.dumps(purpose, sort_keys=True).encode()).hexdigest()
        existing = db.execute('SELECT * FROM commands WHERE user_id=? AND idempotency_key=?', (caller.user_id, request.idempotency_key)).fetchone()
        if existing:
            if existing['request_sha256'] != request_hash: raise ValueError('Idempotency key reused with different input')
            return None
        command = identifier()
        db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (command, caller.user_id, request.idempotency_key, request_hash, 'direct_ui', now()))
        return command

    def approve(self, caller, call_id, request):
        """Run exactly the request the assistant made, under the owner's own command."""
        require_owner(caller, self.store.identity['user_id'])
        with self.store.transaction() as db:
            command = self._owner_command(db, caller, request, {'approve': call_id})
            row = db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Tool call not found')
            if command is None: return self.view(row)
            if row['status'] != 'needs_approval': raise ValueError('This request is no longer waiting for approval')
            tool = self.registry.get(row['tool_name'], row['tool_version'])
            if tool is None: raise ValueError('That tool is no longer available')
            if datetime.fromisoformat(row['created_at']) < datetime.now(timezone.utc) - timedelta(hours=APPROVAL_HOURS):
                self._settle_row(db, row, 'denied', error_kind='denied', error='This request expired before it was approved')
                db.execute("UPDATE changesets SET state='declined' WHERE call_id=?", (call_id,))
                raise ValueError('This request expired before it was approved')
            with self.lock:
                if len(self.running) >= MAX_RUNNING: raise ToolBusy('Too many tools are running; try again shortly')
            grant = issue_grant(db, store=self.store, caller=caller, command_id=command, job_id=call_id, capability=tool.capability, location=LOCATION, minutes=10)
            allowed, reason, kind = self.authorize(db, tool, source='direct_ui', grant_id=grant, scope_id=call_id)
            if not allowed:
                self._settle_row(db, row, 'denied', error_kind=kind or 'denied', error=reason)
                return self.view(db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone())
            policy = {'version': 1, 'allowed': True, 'reason': 'You approved this request', 'capability': tool.capability, 'location': LOCATION, 'policy_version': 1}
            db.execute("UPDATE tool_calls SET status='running',command_id=?,grant_id=?,policy_json=?,started_at=?,approved_at=? WHERE id=?",
                       (command, grant, json.dumps(policy), now(), now(), call_id))
            row = db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone()
            self.store.event(db, session_id=row['session_id'], job_id=None, kind='policy.decision',
                             data={'allowed': True, 'capability': tool.capability, 'location': LOCATION, 'reason': 'Approved by the owner', 'call_id': call_id})
            self._event(db, row, 'tool.approved', status='running')
            with self.lock: self.running[call_id] = threading.Event()
        threading.Thread(target=self._invoke, args=(row, None, {}), name='fyp-tool-approved', daemon=True).start()
        return self.view(row)

    def decline(self, caller, call_id, request):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.transaction() as db:
            command = self._owner_command(db, caller, request, {'decline': call_id})
            row = db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Tool call not found')
            if command is not None:
                if row['status'] != 'needs_approval': raise ValueError('This request is no longer waiting for approval')
                self._settle_row(db, row, 'denied', error_kind='denied', error='You declined this request')
                db.execute("UPDATE changesets SET state='declined',after_content=NULL WHERE call_id=?", (call_id,))
            return self.view(db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone())

    def revert(self, caller, changeset_id, request):
        """Undo an applied write while the file is still exactly as it was written."""
        require_owner(caller, self.store.identity['user_id'])
        from fyp_supervisor.fileworks import folder_scope, revert_changeset, ScopeError
        with self.store.transaction() as db:
            command = self._owner_command(db, caller, request, {'revert': changeset_id})
            change = db.execute('SELECT c.* FROM changesets c JOIN tool_calls t ON t.id=c.call_id WHERE c.id=? AND t.user_id=?', (changeset_id, caller.user_id)).fetchone()
            if change is None: raise KeyError('Change not found')
            row = db.execute('SELECT * FROM tool_calls WHERE id=?', (change['call_id'],)).fetchone()
            if command is None: return self.view(row)
            if change['state'] != 'applied': raise ValueError('Only an applied change can be undone')
            try:
                revert_changeset(self.store, folder_scope(db, self.store, change['folder_id']), change)
            except ScopeError as exc:
                raise ValueError(str(exc).replace('this change was prepared', 'it was written'))
            db.execute("UPDATE changesets SET state='reverted',reverted_at=?,revert_command_id=? WHERE id=?", (now(), command, changeset_id))
            db.execute("UPDATE tool_calls SET side_effect_status='reverted',reconciliation='You undid this change',reconciled_at=? WHERE id=?", (now(), row['id']))
            row = db.execute('SELECT * FROM tool_calls WHERE id=?', (row['id'],)).fetchone()
            event = self._event(db, row, 'tool.reverted', side_effect_status='reverted')
            self._link_folder(db, row, 'succeeded', 'reverted', event)
            return self.view(row)

    # ----- sites the assistant may read (owner's list; never imported) -----
    def sites(self, caller):
        require_owner(caller, self.store.identity['user_id'])
        from fyp_supervisor.webreader import PROFILE
        with self.store.lock:
            rows = self.store.db.execute('SELECT * FROM connector_sites ORDER BY host').fetchall()
        return {'version': 1, 'profile': PROFILE, 'sites': [{'version': 1, 'host': r['host'], 'added_at': r['added_at']} for r in rows]}

    def change_site(self, caller, request, *, add):
        require_owner(caller, self.store.identity['user_id'])
        from fyp_supervisor.webreader import clean_host
        host = clean_host(request.host)
        with self.store.transaction() as db:
            command = self._owner_command(db, caller, request, {'site': host, 'add': add})
            if command is not None:
                if add:
                    db.execute('INSERT OR IGNORE INTO connector_sites(host,added_at,command_id) VALUES (?,?,?)', (host, now(), command))
                else:
                    db.execute('DELETE FROM connector_sites WHERE host=?', (host,))
        return self.sites(caller)

    # ----- inspect effects / reconcile -----
    def inspect_effects(self, caller, call_id):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            row = self.store.db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
        if row is None: raise KeyError('Tool call not found')
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        evidence = 'This tool only reads; it cannot have changed anything.' if row['side_effect'] == 'observe' else \
            'No automatic check is available for this tool; confirm what happened yourself.'
        if tool is not None and tool.inspect is not None and row['side_effect'] != 'observe':
            try:
                from fyp_supervisor.fileworks import folder_scope
                with self.store.lock:
                    scope = folder_scope(self.store.db, self.store, row['folder_id']) if row['folder_id'] else {}
                    evidence = str(tool.inspect(self.store, scope, row))[:500]
            except Exception: evidence = 'The automatic check failed; confirm what happened yourself.'
        return {'version': 1, 'call_id': row['id'], 'side_effect': row['side_effect'], 'side_effect_status': row['side_effect_status'],
                'status': row['status'], 'reconciliation': row['reconciliation'], 'reconciled_at': row['reconciled_at'], 'evidence': evidence,
                'can_reconcile': row['side_effect_status'] == 'uncertain' and row['reconciled_at'] is None}

    def reconcile(self, caller, call_id, request):
        """The owner records what actually happened for an uncertain effect."""
        require_owner(caller, self.store.identity['user_id'])
        request_hash = hashlib.sha256(json.dumps({'call_id': call_id, 'outcome': request.outcome}).encode()).hexdigest()
        with self.store.transaction() as db:
            existing = db.execute('SELECT * FROM commands WHERE user_id=? AND idempotency_key=?', (caller.user_id, request.idempotency_key)).fetchone()
            row = db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Tool call not found')
            if existing:
                if existing['request_sha256'] != request_hash: raise ValueError('Idempotency key reused with different input')
                return self.view(row)
            if row['side_effect_status'] != 'uncertain' or row['reconciled_at']: raise ValueError('Only an unchecked uncertain change can be confirmed')
            db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?)', (identifier(), caller.user_id, request.idempotency_key, request_hash, 'direct_ui', now()))
            note = 'You confirmed the change was made' if request.outcome == 'committed' else 'You confirmed nothing was changed'
            db.execute('UPDATE tool_calls SET side_effect_status=?,reconciliation=?,reconciled_at=? WHERE id=?', (request.outcome, note, now(), call_id))
            self._event(db, row, 'tool.reconciled', side_effect_status=request.outcome)
            return self.view(db.execute('SELECT * FROM tool_calls WHERE id=?', (call_id,)).fetchone())

    # ----- views -----
    def view(self, row):
        tool = self.registry.get(row['tool_name'], row['tool_version'])
        return {'version': 1, 'call_id': row['id'], 'session_id': row['session_id'], 'message_id': row['message_id'], 'source': row['source'],
                'tool': row['tool_name'], 'tool_version': row['tool_version'], 'title': tool.title if tool else row['tool_name'],
                'side_effect': row['side_effect'], 'arguments': json.loads(row['arguments_json']), 'status': row['status'],
                'error_kind': row['error_kind'], 'error': row['error'], 'policy': json.loads(row['policy_json']),
                'result': json.loads(row['result_json']) if row['result_json'] else None,
                'result_summary': json.loads(row['result_summary_json']) if row['result_summary_json'] else None,
                'result_retention': tool.result_retention if tool else 'full', 'side_effect_status': row['side_effect_status'],
                'timeout_ms': row['timeout_ms'], 'created_at': row['created_at'], 'started_at': row['started_at'], 'ended_at': row['ended_at'],
                'reconciliation': row['reconciliation'], 'reconciled_at': row['reconciled_at'],
                'project_id': row['project_id'], 'folder_id': row['folder_id'], 'approved_at': row['approved_at'], 'changeset': self._changeset(row['id']),
                'configuration_sha256': row['configuration_sha256'] if 'configuration_sha256' in row.keys() else None}

    # ----- the dedicated browser (owner controls) -----
    def browser_status(self, caller):
        require_owner(caller, self.store.identity['user_id'])
        from fyp_supervisor.browser import instance, Browser
        status = instance(self.store).status()
        available, reason = Browser.available()
        if available and self.store.setting('source_access') == 'strict_local':
            available, reason = False, 'Strict local mode blocks network access'
        return {**status, 'available': available, 'unavailable_reason': reason}

    def browser_control(self, caller, request, action):
        """stop / clear / sign_in: direct owner commands."""
        require_owner(caller, self.store.identity['user_id'])
        from fyp_supervisor.browser import instance, BrowserError
        browser = instance(self.store)
        with self.store.transaction() as db:
            command = self._owner_command(db, caller, request, {'browser': action, 'label': getattr(request, 'account_label', None)})
        if command is None: return self.browser_status(caller)
        try:
            if action == 'stop':
                browser.stop()
            elif action == 'clear':
                browser.clear_profile()
                self.store.set_setting('browser_account_label', '')
            elif action == 'sign_in':
                if self.store.setting('source_access') == 'strict_local': raise BrowserError('Strict local mode blocks network access')
                browser.sign_in_window()
                self.store.set_setting('browser_account_label', (request.account_label or '').strip())
        except BrowserError as exc:
            raise ValueError(str(exc))
        return self.browser_status(caller)

    def artifact(self, caller, call_id):
        """The screenshot a call saved, for the owner only."""
        require_owner(caller, self.store.identity['user_id'])
        import base64
        with self.store.lock:
            row = self.store.db.execute('''SELECT a.* FROM tool_artifacts a JOIN tool_calls t ON t.id=a.call_id WHERE a.call_id=? AND t.user_id=?
                                           ORDER BY a.created_at DESC LIMIT 1''', (call_id, caller.user_id)).fetchone()
        if row is None: raise KeyError('No image for this call')
        return {'version': 1, 'call_id': call_id, 'media_type': row['media_type'], 'sha256': row['sha256'], 'byte_size': row['byte_size'],
                'data_base64': base64.b64encode(bytes(row['content'])).decode()}

    def _changeset(self, call_id):
        with self.store.lock:
            c = self.store.db.execute('SELECT * FROM changesets WHERE call_id=?', (call_id,)).fetchone()
        if c is None: return None
        return {'version': 1, 'changeset_id': c['id'], 'path': c['relative_path'], 'state': c['state'], 'created_file': c['before_sha256'] is None,
                'before_sha256': c['before_sha256'], 'after_sha256': c['after_sha256'], 'diff': c['diff'], 'diff_truncated': bool(c['diff_truncated']),
                'can_undo': c['state'] == 'applied' and (c['before_sha256'] is None or c['before_content'] is not None)}

    def get(self, caller, call_id):
        require_owner(caller, self.store.identity['user_id'])
        # One consistent read: the call row and its changeset come from the same moment.
        with self.store.lock:
            row = self.store.db.execute('SELECT * FROM tool_calls WHERE id=? AND user_id=?', (call_id, caller.user_id)).fetchone()
            if row is None: raise KeyError('Tool call not found')
            return self.view(row)

    def list(self, caller, *, session_id=None, limit=50):
        require_owner(caller, self.store.identity['user_id'])
        with self.store.lock:
            if session_id:
                rows = self.store.db.execute('SELECT * FROM tool_calls WHERE user_id=? AND session_id=? ORDER BY created_at DESC,id DESC LIMIT ?',
                                             (caller.user_id, session_id, limit)).fetchall()
            else:
                rows = self.store.db.execute('SELECT * FROM tool_calls WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT ?', (caller.user_id, limit)).fetchall()
            return {'version': 1, 'calls': [self.view(r) for r in rows]}

    def for_message(self, db, message_id):
        out = []
        for r in db.execute('SELECT * FROM tool_calls WHERE message_id=? ORDER BY created_at,id', (message_id,)):
            tool = self.registry.get(r['tool_name'], r['tool_version'])
            out.append({'version': 1, 'call_id': r['id'], 'tool': r['tool_name'], 'title': tool.title if tool else r['tool_name'], 'status': r['status']})
        return out
