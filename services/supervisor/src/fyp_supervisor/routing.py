"""Capability-aware local model routing, reasoning control, and tool subsets (B406).

Implements:
- FLG-003 / FLG-045: Separate single-call tool format readiness (`tool_probe`)
  from measured task-level qualification (`task_qualified`), surfacing local
  qualified alternatives (such as `qwen3:1.7b` when `qwen3:0.6b` is selected).
- FLG-015: Per-request / per-setting Qwen3 reasoning (`off`, `auto`, `on`) kept
  consistent across `count_chat` and `stream_chat`.
- FLG-055: Per-request relevant tool subset selection (`auto` vs `all`), cutting
  ~1,750 tokens of tool framing down to only the relevant families while keeping
  lightweight core tools (`time.now`, `memory.search`) available.
- A03 / A10: Fail-closed missing-capability and unavailable-engine diagnostics
  that ignore ambient external API keys and never fabricate multimodal results.
"""
import os
import re
from fyp_supervisor.native_runtime import ignored_external_providers

MODEL_QUALIFICATIONS = {
    'qwen3:1.7b': {
        'tier': 'qualified',
        'task_qualified': True,
        'modalities': ['text'],
        'reasoning_capable': True,
        'summary': 'Task-qualified local CPU/GPU profile (verified conversation, recall, read-only tool execution, and bounded ACP delegation).',
    },
    'qwen3:0.6b': {
        'tier': 'format_only_unqualified',
        'task_qualified': False,
        'modalities': ['text'],
        'reasoning_capable': True,
        'summary': 'Small memory-saver variant. Passes the single-call JSON format probe, but task-level tool quality is NOT qualified (failed M0 tool task).',
    },
    'qwen3:4b': {
        'tier': 'unverified',
        'task_qualified': False,
        'modalities': ['text'],
        'reasoning_capable': True,
        'summary': 'Format supported (Qwen3 JSON); native task qualification on this profile is pending.',
    },
    'qwen3:8b': {
        'tier': 'unverified',
        'task_qualified': False,
        'modalities': ['text'],
        'reasoning_capable': True,
        'summary': 'Format supported (Qwen3 JSON); native task qualification on this profile is pending.',
    },
    'qwen3-coder-next:q4_K_M': {
        'tier': 'qualified_high_tier',
        'task_qualified': True,
        'modalities': ['text'],
        'reasoning_capable': False,
        'summary': 'Task-qualified high-capacity coding profile (native XML tool format).',
    },
    'qwen3-coder-next:q8_0': {
        'tier': 'unverified',
        'task_qualified': False,
        'modalities': ['text'],
        'reasoning_capable': False,
        'summary': 'Higher-precision coding variant; native memory and task qualification pending.',
    },
}

PREFERRED_QUALIFIED_ORDER = ('qwen3:1.7b', 'qwen3-coder-next:q4_K_M')

CORE_TOOLS = frozenset({'time.now', 'memory.search'})

_WORKSPACE_RE = re.compile(
    r'(\b(?:file|files|folder|directory|dir|path|workspace|repo|repository|project|code|source|'
    r'plan|note|notes|doc|docs|readme|line|lines|content|contents|summary|summarize|summarise|'
    r'read|open|search|find|list|grep|diff|'
    r'write|edit|update|change|modify|create|save|patch|replace|fix|refactor|'
    r'shell|command|terminal|run|execute|inspect|check|test|pytest|cargo|npm|build|git|ls|cat|script)\b'
    r'|[A-Za-z0-9_.-]+\.(?:md|txt|py|ts|tsx|js|mjs|json|toml|yaml|yml|rs|cpp|hpp|c|h|sh|sql|css|html)\b'
    r'|(?:^|\s)[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)',
    re.IGNORECASE,
)

_WRITE_INTENT_RE = re.compile(
    r'\b(?:write|edit|update|change|modify|create|save|patch|replace|fix|refactor|rewrite|append|add to)\b',
    re.IGNORECASE,
)

_SHELL_INTENT_RE = re.compile(
    r'\b(?:shell|command|terminal|run|execute|inspect|check|test|pytest|cargo|npm|build|git|ls|cat|grep|find|script|update|verify|status)\b',
    re.IGNORECASE,
)

_WEB_INTENT_RE = re.compile(
    r'(https?://\S+|\b(?:url|website|webpage|web\s+page|site|article|fetch|online|link|domain|look\s+up)\b'
    r'|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+/\S*)',
    re.IGNORECASE,
)

_BROWSER_INTENT_RE = re.compile(
    r'\b(?:browser|browse|click|press|button|type\s+into|fill|form|sign\s*in|log\s*in|login|'
    r'scroll|screenshot|navigate|interactive|open\s+(?:https?://|the\s+page|page|site))\b',
    re.IGNORECASE,
)

_REASONING_AUTO_RE = re.compile(
    r'\b(?:step\s+by\s+step|prove|proof|derive|calculate|solve|analyze|analyse|trade-?offs|'
    r'root\s+cause|debug\s+why|multi-step|carefully\s+reason|verify\s+each\s+step)\b',
    re.IGNORECASE,
)

_DATA_MEDIA_RE = re.compile(r'data:(image|audio|video)/[a-zA-Z0-9.+-]+;base64,', re.IGNORECASE)
_MEDIA_INSPECT_RE = re.compile(
    r'\b(?:inspect|analyze|analyse|describe|summarize|summarise|ocr|transcribe|listen\s+to|watch|what\s+is\s+in|look\s+at|read\s+the\s+text\s+in)\b'
    r'[^\n]{0,80}\b[A-Za-z0-9_./-]+\.(png|jpg|jpeg|webp|gif|bmp|tiff|mp3|wav|ogg|flac|m4a|mp4|mov|webm|mkv)\b',
    re.IGNORECASE,
)


class MissingCapabilityError(Exception):
    def __init__(self, capability: str, message: str, *, alternatives: list[str] | None = None):
        super().__init__(message)
        self.capability = capability
        self.alternatives = list(alternatives or [])


def _installed_models(runtime) -> list[str]:
    if runtime is None or not hasattr(runtime, 'status'):
        return []
    try:
        st = runtime.status()
        return list(st.get('installed_models') or [])
    except Exception:
        return []


def model_qualification(store, runtime, model_name: str | None = None, *, _status=None, _config=None) -> dict:
    """Return distinct format-probe readiness and task-level qualification metadata."""
    st = _status if _status is not None else (runtime.status() if runtime is not None and hasattr(runtime, 'status') else {})
    installed = list(st.get('installed_models') or [])
    active = model_name or getattr(runtime, 'model', None) or getattr(runtime, 'idle_unloaded_model', None) or store.setting('active_model') or None

    probe = st.get('tool_probe') if isinstance(st, dict) else None
    format_ready = bool(probe and probe.get('passed') and probe.get('model') == active)
    if not format_ready and active and runtime is not None and hasattr(runtime, 'tool_support'):
        try:
            format_ready = runtime.tool_support(active) is not None
        except Exception:
            format_ready = False

    cfg = _config if _config is not None else (runtime.configuration() if runtime is not None and hasattr(runtime, 'configuration') else {})
    arch = cfg.get('architecture')
    spec = MODEL_QUALIFICATIONS.get(active or '')
    if spec is None:
        spec = {
            'tier': 'imported_unverified' if active else 'none',
            'task_qualified': False,
            'modalities': ['text'],
            'reasoning_capable': arch == 'qwen3' or (isinstance(active, str) and active.startswith('qwen3:')),
            'summary': (
                'Owner-imported local model; format check verifies syntax only, not task-level reliability.'
                if active else 'No active local model selected.'
            ),
        }

    alternatives = [
        cand for cand in PREFERRED_QUALIFIED_ORDER
        if cand in installed and cand != active
    ]
    for cand in installed:
        if cand != active and cand not in alternatives and MODEL_QUALIFICATIONS.get(cand, {}).get('task_qualified'):
            alternatives.append(cand)

    warning = None
    if active and not spec['task_qualified']:
        if format_ready:
            alt_text = f" Switch to installed {', '.join(alternatives)} for qualified tool and coding tasks." if alternatives else ''
            warning = (
                f"{active} passed the structured tool format probe, but its task-level tool quality is not qualified."
                + alt_text
            )
        elif store.setting('assistant_tools') == 'read_only':
            alt_text = f" Installed task-qualified alternatives: {', '.join(alternatives)}." if alternatives else ''
            warning = f"{active} is not task-qualified for assistant tool use.{alt_text}"

    return {
        'version': 1,
        'model': active,
        'tier': spec['tier'],
        'tool_format': st.get('tool_format') if isinstance(st, dict) else None,
        'tool_format_ready': format_ready,
        'task_qualified': bool(spec['task_qualified']),
        'modalities': list(spec['modalities']),
        'reasoning_capable': bool(spec['reasoning_capable']),
        'summary': spec['summary'],
        'recommended_alternatives': alternatives,
        'warning': warning,
    }


def resolve_thinking(store, runtime, model_name: str | None, prompt_text: str) -> tuple[bool, dict]:
    """Resolve per-turn Qwen3 reasoning (`off`, `auto`, `on`)."""
    mode = store.setting('reasoning_mode')
    supports_runtime_kw = bool(
        runtime is not None and (hasattr(runtime, 'execution') or getattr(runtime, 'supports_thinking', False))
    )
    qual = model_qualification(store, runtime, model_name)
    capable = bool(qual['reasoning_capable'] and supports_runtime_kw)

    if mode == 'off':
        return False, {'mode': 'off', 'enabled': False, 'reason': 'disabled_by_setting'}
    if not capable:
        return False, {'mode': mode, 'enabled': False, 'reason': 'unsupported_by_model'}
    if mode == 'on':
        return True, {'mode': 'on', 'enabled': True, 'reason': 'explicitly_enabled'}
    # mode == 'auto'
    ctx_budget = int(store.setting('context_tokens'))
    matched = ctx_budget >= 2048 and bool(_REASONING_AUTO_RE.search(prompt_text or ''))
    return matched, {
        'mode': 'auto',
        'enabled': matched,
        'reason': 'complex_reasoning_detected' if matched else 'direct_response_preferred',
    }


def route_tools(store, tool_gateway, scope: dict | None, prompt_text: str, *, custom_snapshot: dict | None = None) -> tuple[set[str] | None, dict]:
    """Select the relevant tool subset for a single turn (FLG-055).

    Returns `(allowed_internal_names_or_None, routing_metadata)`.
    """
    mode = store.setting('tool_routing')
    all_eligible = []
    has_folder = bool(scope and scope.get('folder_id'))
    browser_on = store.setting('assistant_browser') == 'on'
    overrides = (custom_snapshot or {}).get('tool_settings', {})
    skill_filter = (custom_snapshot or {}).get('allowed_tool_filter')
    skill_allowed = set(skill_filter) if skill_filter is not None else None

    for t in tool_gateway.registry.latest():
        if not (
            t.model_visible
            and (t.side_effect == 'observe' or t.approval)
            and (t.scope != 'folder' or has_folder)
            and (browser_on or not t.name.startswith('browser.'))
            and tool_gateway.availability(t)[0]
        ):
            continue
        if overrides.get(t.name, {}).get('enabled') is False:
            continue
        if skill_allowed is not None and t.name not in skill_allowed:
            continue
        all_eligible.append(t.name)

    if mode == 'all':
        return None, {
            'mode': 'all',
            'eligible_count': len(all_eligible),
            'selected_count': len(all_eligible),
            'omitted_count': 0,
        }

    text = prompt_text or ''
    want_workspace = has_folder and bool(_WORKSPACE_RE.search(text))
    want_write = want_workspace and bool(_WRITE_INTENT_RE.search(text))
    want_shell = has_folder and bool(_SHELL_INTENT_RE.search(text))
    want_web = bool(_WEB_INTENT_RE.search(text))
    want_browser = browser_on and bool(_BROWSER_INTENT_RE.search(text))
    if want_browser:
        want_web = True

    lowered = text.lower()
    selected: set[str] = set()
    if skill_allowed is not None:
        selected.update(all_eligible)
    for name in all_eligible:
        if name in lowered or name.replace('.', '_') in lowered:
            selected.add(name)
        elif name in CORE_TOOLS:
            selected.add(name)
        elif name == 'files.write':
            if want_write:
                selected.add(name)
        elif name.startswith('files.'):
            if want_workspace or want_shell:
                selected.add(name)
        elif name.startswith('shell.'):
            if want_shell:
                selected.add(name)
        elif name == 'web.read':
            if want_web:
                selected.add(name)
        elif name.startswith('browser.'):
            if want_browser:
                selected.add(name)
        else:
            # Custom or fixture tools stay available unless explicitly disabled.
            selected.add(name)
    if not selected and all_eligible:
        selected.add(all_eligible[0])

    return selected, {
        'mode': 'auto',
        'eligible_count': len(all_eligible),
        'selected_count': len(selected),
        'omitted_count': max(0, len(all_eligible) - len(selected)),
    }


def unavailable_engine_message(store, runtime, environ=None) -> str:
    """Helpful local-only message when the engine is not ready (A03, A10)."""
    base = 'The local engine is not ready to answer yet'
    installed = _installed_models(runtime)
    ignored = ignored_external_providers(environ=environ)
    parts = [base]
    if installed:
        preferred = [m for m in PREFERRED_QUALIFIED_ORDER if m in installed] + [m for m in installed if m not in PREFERRED_QUALIFIED_ORDER]
        parts.append(f"Start the local engine and load an installed model ({', '.join(preferred[:3])}) in Models")
    else:
        parts.append('Import or download a local GGUF model in Models, then start the engine')
    if ignored:
        parts.append(f"External environment variables ({', '.join(ignored[:4])}) are ignored; this assistant never falls back to hosted APIs")
    return '. '.join(parts) + '.'


def check_missing_capabilities(store, runtime, content: str, *, attachments: list[dict] | None = None, model_name: str | None = None):
    """Detect absent local multimodal capabilities before inference so the model never fabricates (A10)."""
    qual = model_qualification(store, runtime, model_name)
    modalities = set(qual.get('modalities') or ['text'])
    installed = _installed_models(runtime)
    multimodal_alts = [
        m for m in installed
        if set(MODEL_QUALIFICATIONS.get(m, {}).get('modalities', ['text'])) - {'text'}
    ]

    has_ext = False
    if store is not None and store.setting('source_access') != 'strict_local':
        with store.lock:
            has_ext = store.db.execute("SELECT 1 FROM external_providers WHERE enabled=1 LIMIT 1").fetchone() is not None
    ext_hint = " Configured external models require an explicit /external permission for that task." if has_ext else ""

    if attachments:
        for item in attachments:
            media = str((item or {}).get('media_type') or (item or {}).get('kind') or 'attachment').lower()
            needed = 'vision' if ('image' in media or 'vision' in media) else ('audio' if 'audio' in media else ('video' if 'video' in media else 'multimodal'))
            if needed not in modalities:
                alt_msg = (
                    f" Switch to local multimodal model {', '.join(multimodal_alts)}."
                    if multimodal_alts
                    else f" Installed local models ({', '.join(installed) if installed else (qual.get('model') or 'none')}) support text only, and no external service is called."
                    + ext_hint
                )
                raise MissingCapabilityError(
                    needed,
                    f"This request includes {media} input, which requires {needed} support not available in {qual.get('model') or 'the current local model'}."
                    + alt_msg,
                    alternatives=multimodal_alts,
                )

    text = content or ''
    m_data = _DATA_MEDIA_RE.search(text)
    if m_data:
        media_kind = m_data.group(1).lower()
        needed = 'vision' if media_kind == 'image' else media_kind
        if needed not in modalities:
            raise MissingCapabilityError(
                needed,
                f"Inline {media_kind} data cannot be inspected because {qual.get('model') or 'the current local model'} supports text only. "
                "No media content was guessed and no external provider was contacted.",
                alternatives=multimodal_alts,
            )

    m_inspect = _MEDIA_INSPECT_RE.search(text)
    if m_inspect:
        ext = m_inspect.group(1).lower()
        needed = 'audio' if ext in {'mp3', 'wav', 'ogg', 'flac', 'm4a'} else ('video' if ext in {'mp4', 'mov', 'webm', 'mkv'} else 'vision')
        if needed not in modalities:
            article = 'an' if needed[0] in 'aeiou' else 'a'
            raise MissingCapabilityError(
                needed,
                f"Media inspection (.{ext}) requires {article} {needed}-capable model, which is not available in {qual.get('model') or 'the current local model'} "
                f"(text-only). No {needed} details were fabricated and no external API was called.",
                alternatives=multimodal_alts,
            )


def routing_overview(store, runtime, tool_gateway, arbitrator=None) -> dict:
    """Summary surfaced at `/v1/routing` and in Models/Engine UI."""
    st = runtime.status() if runtime is not None and hasattr(runtime, 'status') else {}
    cfg = runtime.configuration() if runtime is not None and hasattr(runtime, 'configuration') else {}
    qual = model_qualification(store, runtime, _status=st, _config=cfg)
    ignored = ignored_external_providers()
    installed = list(st.get('installed_models') or []) if isinstance(st, dict) else []
    models_matrix = [
        model_qualification(store, runtime, name, _status=st, _config=cfg)
        for name in installed
    ]
    return {
        'version': 1,
        'active': qual,
        'installed_qualifications': models_matrix,
        'settings': {
            'tool_routing': store.setting('tool_routing'),
            'reasoning_mode': store.setting('reasoning_mode'),
            'assistant_tools': store.setting('assistant_tools'),
            'assistant_browser': store.setting('assistant_browser'),
            'source_access': store.setting('source_access'),
            'context_tokens': int(store.setting('context_tokens')),
        },
        'ignored_external_env': ignored,
        'arbitration': arbitrator.status() if arbitrator is not None else None,
    }
