"""External model provider adapter boundary, endpoint/residency metadata, timeouts, and usage accounting (B501).

Key invariants:
- Saving or testing a provider connection NEVER creates a conversation/job/responsibility grant.
- Raw API keys live only in `CredentialStore` behind opaque `cred_<uuid>` references and are sent
  only in HTTP headers (`x-goog-api-key` / `Authorization`), never in URLs, prompts, events,
  SQLite tables, `.session` files, or portable exports.
- Strict-local mode (`source_access == 'strict_local'`) refuses every external call — including
  connection tests — before opening any socket.
- Each provider connection binds to a single `credential_ref` with explicit per-key / per-model
  daily call, token, and spend limits; there is no automatic key rotation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlparse

from fyp_contracts.models import identifier, now
from fyp_supervisor.credentials import (
    CredentialError,
    CredentialStore,
    credential_fingerprint,
    new_credential_ref,
    redact_secrets,
    validate_credential_ref,
)
from fyp_supervisor.policy import PolicyDenied, require_owner

GEMINI_DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"

DEPRECATED_GEMINI_PREFIXES = (
    "gemini-1.0",
    "gemini-1.5",
    "gemini-2.0",
    "gemini-2.5",
    "gemini-pro",
    "gemini-ultra",
)

GEMINI_MODELS: dict[str, dict[str, Any]] = {
    "gemini-3.8-flash": {
        "id": "gemini-3.8-flash",
        "label": "Gemini 3.8 Flash",
        "summary": "Balanced frontier multimodal & reasoning model (free tier: 5 RPM · 250K TPM · 20 RPD per key).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 20,
        "free_rpm_preset": 5,
        "free_tpm_preset": 250_000,
        "input_usd_per_1m": 0.75,
        "output_usd_per_1m": 3.75,
    },
    "gemini-3.6-flash": {
        "id": "gemini-3.6-flash",
        "label": "Gemini 3.6 Flash",
        "summary": "Multimodal reasoning Flash model (free tier: 5 RPM · 250K TPM · 20 RPD per key).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 20,
        "free_rpm_preset": 5,
        "free_tpm_preset": 250_000,
        "input_usd_per_1m": 0.50,
        "output_usd_per_1m": 3.00,
    },
    "gemini-3.5-flash-lite": {
        "id": "gemini-3.5-flash-lite",
        "label": "Gemini 3.5 Flash-Lite",
        "summary": "Fastest, high-quota multimodal model (free tier: 15 RPM · 250K TPM · 500 RPD per key).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["minimal", "low", "medium", "high"],
        "free_daily_calls_preset": 500,
        "free_rpm_preset": 15,
        "free_tpm_preset": 250_000,
        "input_usd_per_1m": 0.10,
        "output_usd_per_1m": 0.40,
    },
    "gemini-4-argon": {
        "id": "gemini-4-argon",
        "label": "Gemini 4 Argon",
        "summary": "Deep reasoning frontier model for complex analysis (0 free-tier RPD; requires paid tier).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 0,
        "free_rpm_preset": 0,
        "free_tpm_preset": 0,
        "input_usd_per_1m": 2.00,
        "output_usd_per_1m": 12.00,
    },
    "gemini-4-carbon": {
        "id": "gemini-4-carbon",
        "label": "Gemini 4 Carbon",
        "summary": "Coding and agentic reasoning frontier model (0 free-tier RPD; requires paid tier).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["minimal", "low", "medium", "high"],
        "free_daily_calls_preset": 0,
        "free_rpm_preset": 0,
        "free_tpm_preset": 0,
        "input_usd_per_1m": 2.00,
        "output_usd_per_1m": 12.00,
    },
    "gemini-3.1-flash-lite": {
        "id": "gemini-3.1-flash-lite",
        "label": "Gemini 3.1 Flash-Lite",
        "summary": "Lightweight text/multimodal helper model (free tier: 15 RPM · 250K TPM · 500 RPD per key).",
        "context_tokens": 1_048_576,
        "max_output_tokens": 65_536,
        "modalities": ["text", "image", "audio", "video", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["minimal", "low", "medium", "high"],
        "free_daily_calls_preset": 500,
        "free_rpm_preset": 15,
        "free_tpm_preset": 250_000,
        "input_usd_per_1m": 0.10,
        "output_usd_per_1m": 0.40,
    },
}

ANTHROPIC_DEFAULT_ENDPOINT = "https://api.anthropic.com/v1/messages"

ANTHROPIC_MODELS: dict[str, dict[str, Any]] = {
    "claude-sonnet-4-5": {
        "id": "claude-sonnet-4-5",
        "label": "Claude Sonnet 4.5",
        "summary": "Balanced frontier coding, writing, and tool-use model via Anthropic Messages API (paid API billing).",
        "context_tokens": 200_000,
        "max_output_tokens": 64_000,
        "modalities": ["text", "image", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 0,
        "free_rpm_preset": 0,
        "free_tpm_preset": 0,
        "input_usd_per_1m": 3.00,
        "output_usd_per_1m": 15.00,
    },
    "claude-haiku-4-5": {
        "id": "claude-haiku-4-5",
        "label": "Claude Haiku 4.5",
        "summary": "Fast, low-cost Claude model for quick structured tasks and tool use (paid API billing).",
        "context_tokens": 200_000,
        "max_output_tokens": 64_000,
        "modalities": ["text", "image", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 0,
        "free_rpm_preset": 0,
        "free_tpm_preset": 0,
        "input_usd_per_1m": 1.00,
        "output_usd_per_1m": 5.00,
    },
    "claude-opus-4-5": {
        "id": "claude-opus-4-5",
        "label": "Claude Opus 4.5",
        "summary": "Deep reasoning Claude frontier model for high-complexity synthesis (paid API billing).",
        "context_tokens": 200_000,
        "max_output_tokens": 64_000,
        "modalities": ["text", "image", "pdf"],
        "supports_tools": True,
        "supports_thinking": True,
        "thinking_levels": ["low", "medium", "high"],
        "free_daily_calls_preset": 0,
        "free_rpm_preset": 0,
        "free_tpm_preset": 0,
        "input_usd_per_1m": 5.00,
        "output_usd_per_1m": 25.00,
    },
}

PROVIDER_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "provider_kind": "gemini",
        "title": "Google Gemini (Recommended)",
        "recommended": True,
        "api_version": "v1beta_interactions",
        "default_endpoint": GEMINI_DEFAULT_ENDPOINT,
        "endpoint_host": "generativelanguage.googleapis.com",
        "key_setup_host": "aistudio.google.com/apikey",
        "key_setup_instructions": (
            "1. Open Google AI Studio (aistudio.google.com/apikey) and create an API key. "
            "2. Paste the key below — it is stored in your OS keyring (or an owner-only 0600 vault if no keyring is running), never in conversation history or exports. "
            "3. Keep your Free Tier limits (500 RPD / 15 RPM / 250K TPM for Gemini 3.5 Flash-Lite; 20 RPD / 5 RPM / 250K TPM for Gemini 3.8 Flash; Gemini 4 Argon/Carbon have 0 Free Tier RPD) and click Test connection."
        ),
        "residency_region": "Google global AI Studio endpoint (generativelanguage.googleapis.com)",
        "retention_free_quota": (
            "Every request sends store=false to opt out of stored interaction history. "
            "Under Google AI Studio Free Tier terms, prompts and outputs may still be reviewed by Google to improve products unless a paid billing project is attached."
        ),
        "retention_paid": (
            "Every request sends store=false to opt out of 55-day server-side interaction storage. "
            "Under Google Paid Tier terms, prompts and outputs are not used to train Google models."
        ),
        "store_remote": False,
        "default_model": "gemini-3.8-flash",
        "default_allowed_models": ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
        "default_model_daily_call_limits": {
            "gemini-3.8-flash": 20,
            "gemini-3.5-flash-lite": 500,
        },
        "default_daily_call_limit": 520,
        "default_daily_token_limit": 500_000,
        "models": list(GEMINI_MODELS.values()),
    },
    {
        "provider_kind": "anthropic",
        "title": "Anthropic Claude (Messages API)",
        "recommended": False,
        "api_version": "2023-06-01",
        "default_endpoint": ANTHROPIC_DEFAULT_ENDPOINT,
        "endpoint_host": "api.anthropic.com",
        "key_setup_host": "console.anthropic.com/settings/keys",
        "key_setup_instructions": (
            "1. Open Anthropic Console (console.anthropic.com/settings/keys) and create an API key. "
            "2. Paste the key below — it is stored only in your OS keyring or 0600 local vault and sent exclusively in the x-api-key header. "
            "3. Set a daily call/token/spend cap for this key and click Test connection."
        ),
        "residency_region": "Anthropic US/global commercial API endpoint (api.anthropic.com)",
        "retention_free_quota": (
            "Anthropic Messages API is stateless by default (no server-side conversation history stored across calls); commercial API logs follow your Anthropic organization's retention policy."
        ),
        "retention_paid": (
            "Anthropic commercial API terms do not use API inputs or outputs to train models by default; short-term safety retention follows your Anthropic organization settings."
        ),
        "store_remote": False,
        "default_model": "claude-sonnet-4-5",
        "default_allowed_models": ["claude-sonnet-4-5", "claude-haiku-4-5"],
        "default_model_daily_call_limits": {
            "claude-sonnet-4-5": 50,
            "claude-haiku-4-5": 100,
        },
        "default_daily_call_limit": 150,
        "default_daily_token_limit": 500_000,
        "models": list(ANTHROPIC_MODELS.values()),
    },
    {
        "provider_kind": "openai_compatible",
        "title": "OpenAI-Compatible HTTPS Endpoint",
        "recommended": False,
        "api_version": "v1_chat_completions",
        "default_endpoint": "https://api.openai.com/v1/chat/completions",
        "endpoint_host": "api.openai.com",
        "key_setup_host": "platform.openai.com/api-keys",
        "key_setup_instructions": (
            "Provide an HTTPS /v1/chat/completions endpoint, bearer API key, allowed model IDs, and daily call/token/spend limits."
        ),
        "residency_region": "Provider-configured HTTPS endpoint (residency governed by endpoint operator)",
        "retention_free_quota": "Requests send store=false where supported; retention follows the configured endpoint's account policy.",
        "retention_paid": "Requests send store=false where supported; retention follows the configured endpoint's API data-use terms.",
        "store_remote": False,
        "default_model": "gpt-4.1-mini",
        "default_allowed_models": ["gpt-4.1-mini"],
        "default_model_daily_call_limits": {"gpt-4.1-mini": 50},
        "default_daily_call_limit": 50,
        "default_daily_token_limit": 250_000,
        "models": [
            {
                "id": "gpt-4.1-mini",
                "label": "OpenAI-compatible model",
                "summary": "Standard chat-completions model over HTTPS.",
                "context_tokens": 128_000,
                "max_output_tokens": 16_384,
                "modalities": ["text"],
                "supports_tools": True,
                "supports_thinking": False,
                "thinking_levels": [],
                "free_daily_calls_preset": 50,
                "free_rpm_preset": 0,
                "free_tpm_preset": 0,
                "input_usd_per_1m": 0.40,
                "output_usd_per_1m": 1.60,
            }
        ],
    },
)


class ProviderCallError(RuntimeError):
    def __init__(self, kind: str, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status

    @property
    def error_kind(self) -> str:
        return self.kind


@dataclass
class ProviderTurnStep:
    kind: str  # "user_input" | "model_output" | "thought" | "function_call" | "function_result"
    text: str = ""
    call_id: str | None = None
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    is_error: bool = False
    signature: str | None = None
    raw_step: dict[str, Any] | None = None


@dataclass
class ProviderRequestPayload:
    model: str
    steps: list[ProviderTurnStep]
    system_instruction: str = ""
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_output_tokens: int = 1024
    thinking_level: str | None = None
    store_remote: bool = False


@dataclass
class ProviderToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ProviderResponsePayload:
    remote_interaction_id: str | None
    status: str
    text: str
    thought_summary: str
    tool_calls: list[ProviderToolCall]
    input_tokens: int
    output_tokens: int
    thought_tokens: int
    cached_tokens: int
    total_tokens: int
    http_status: int
    raw_model_steps: list[ProviderTurnStep] = field(default_factory=list)


class ProviderAdapter(Protocol):
    provider_kind: str

    def validate_model(self, model: str) -> str: ...
    def build_http_request(
        self,
        *,
        endpoint_url: str,
        api_key: str,
        payload: ProviderRequestPayload,
    ) -> tuple[dict[str, str], bytes]: ...
    def parse_http_response(self, *, http_status: int, body: bytes) -> ProviderResponsePayload: ...
    def estimate_cost_usd(
        self,
        *,
        model: str,
        billing_tier: str,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
    ) -> float: ...


def validate_model_id(raw: str, *, provider_kind: str) -> str:
    model = (raw or "").strip()
    if not model or len(model) > 120 or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in model):
        raise ValueError("Model ID must be 1..120 printable non-whitespace characters")
    lower = model.lower()
    if provider_kind == "gemini":
        if any(lower == p or lower.startswith(p + "-") or lower.startswith(p + ".") for p in DEPRECATED_GEMINI_PREFIXES):
            raise ValueError(
                f"Model '{model}' is deprecated. Choose 'gemini-3.8-flash' (20 free calls/day) or 'gemini-3.5-flash-lite' (500 free calls/day)."
            )
    return model


def validate_endpoint_url(raw_url: str, *, allow_loopback_test: bool = False) -> str:
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    allowed_schemes = {"https", "http"} if allow_loopback_test else {"https"}
    if parsed.scheme not in allowed_schemes:
        raise ValueError("External provider endpoint must use https://")
    if not parsed.hostname:
        raise ValueError("External provider endpoint must include a hostname")
    if parsed.username or parsed.password:
        raise ValueError("External provider endpoint cannot embed credentials in the URL")
    if parsed.fragment:
        raise ValueError("External provider endpoint cannot include URL fragments")
    for k, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if k.lower() in {"key", "api_key", "apikey", "token", "access_token", "secret"}:
            raise ValueError("External provider endpoint cannot pass API keys in URL query parameters")
    host = parsed.hostname.lower()
    if not allow_loopback_test and host in {"localhost", "localhost.localdomain"}:
        raise ValueError("External provider endpoint cannot target localhost")
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and not allow_loopback_test:
        if (
            literal_ip.is_loopback
            or literal_ip.is_private
            or literal_ip.is_link_local
            or literal_ip.is_multicast
            or literal_ip.is_unspecified
            or literal_ip.is_reserved
        ):
            raise ValueError("External provider endpoint must target a public internet host")
    return url


def _resolve_verified_target(parsed_url, *, allow_loopback_test: bool, timeout_s: float) -> tuple[str, int]:
    host = parsed_url.hostname
    port = parsed_url.port or (443 if parsed_url.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ProviderCallError("network_error", f"Could not resolve provider host '{host}'") from exc
    if not infos:
        raise ProviderCallError("network_error", f"No network address found for provider host '{host}'")
    for family, _, _, _, sockaddr in infos:
        ip_text = sockaddr[0]
        ip_obj = ipaddress.ip_address(ip_text.split("%", 1)[0])
        if not allow_loopback_test and (
            ip_obj.is_loopback
            or ip_obj.is_private
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
            or ip_obj.is_reserved
        ):
            raise ProviderCallError(
                "denied_destination",
                f"Refused private or loopback address resolved for external provider '{host}'",
            )
        return ip_text, port
    raise ProviderCallError("network_error", f"No usable address for provider host '{host}'")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects directly to the verified IP while verifying TLS SNI + certificate for `server_host`."""

    def __init__(self, verified_ip: str, port: int, *, server_host: str, timeout: float, ssl_context: ssl.SSLContext) -> None:
        super().__init__(verified_ip, port=port, timeout=timeout, context=ssl_context)
        self._server_host = server_host

    def connect(self) -> None:
        raw_sock = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._server_host)
        except BaseException:
            raw_sock.close()
            raise


class GeminiInteractionsAdapter:
    """Official Google Gemini Interactions REST API (`POST /v1beta/interactions`)."""

    provider_kind = "gemini"

    def validate_model(self, model: str) -> str:
        return validate_model_id(model, provider_kind=self.provider_kind)

    def build_http_request(
        self,
        *,
        endpoint_url: str,
        api_key: str,
        payload: ProviderRequestPayload,
    ) -> tuple[dict[str, str], bytes]:
        model = self.validate_model(payload.model)
        input_steps: list[dict[str, Any]] = []
        for step in payload.steps:
            if isinstance(step.raw_step, dict):
                input_steps.append(dict(step.raw_step))
            elif step.kind == "user_input":
                input_steps.append({"type": "user_input", "content": [{"type": "text", "text": step.text}]})
            elif step.kind == "model_output":
                input_steps.append({"type": "model_output", "content": [{"type": "text", "text": step.text}]})
            elif step.kind == "thought":
                thought_obj: dict[str, Any] = {
                    "type": "thought",
                    "summary": [{"type": "text", "text": step.text}] if step.text else [],
                }
                if step.signature:
                    thought_obj["signature"] = step.signature
                input_steps.append(thought_obj)
            elif step.kind == "function_call":
                input_steps.append(
                    {
                        "type": "function_call",
                        "id": step.call_id or f"call_{identifier()[:8]}",
                        "name": step.tool_name or "unknown",
                        "arguments": step.arguments or {},
                    }
                )
            elif step.kind == "function_result":
                input_steps.append(
                    {
                        "type": "function_result",
                        "call_id": step.call_id or "",
                        "name": step.tool_name or "",
                        "is_error": bool(step.is_error),
                        "result": [{"type": "text", "text": step.text}],
                    }
                )
        gen_cfg: dict[str, Any] = {"max_output_tokens": max(1, min(int(payload.max_output_tokens), 65_536))}
        if payload.thinking_level:
            allowed_levels = GEMINI_MODELS.get(model, {}).get("thinking_levels", ["low", "medium", "high"])
            level = payload.thinking_level
            if level == "minimal" and "minimal" not in allowed_levels:
                level = "low"
            if level in allowed_levels:
                gen_cfg["thinking_level"] = level
                gen_cfg["thinking_summaries"] = "auto"
        body: dict[str, Any] = {
            "model": model,
            "input": input_steps,
            "generation_config": gen_cfg,
            # Privacy default: opt out of server-side stored interaction history.
            "store": bool(payload.store_remote),
        }
        if payload.system_instruction:
            body["system_instruction"] = payload.system_instruction
        if payload.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters") or t.get("input_schema") or {"type": "object", "properties": {}},
                }
                for t in payload.tools
            ]
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Api-Revision": "2026-05-20",
            "x-goog-api-key": api_key,
        }
        return headers, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def parse_http_response(self, *, http_status: int, body: bytes) -> ProviderResponsePayload:
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except json.JSONDecodeError as exc:
            raise ProviderCallError("invalid_response", f"Provider returned invalid JSON (HTTP {http_status})", http_status=http_status) from exc
        if http_status >= 400:
            err_obj = data.get("error") if isinstance(data, dict) else None
            msg = (
                err_obj.get("message")
                if isinstance(err_obj, dict) and isinstance(err_obj.get("message"), str)
                else f"Provider returned HTTP {http_status}"
            )
            if http_status in {401, 403}:
                kind = "auth_error"
            elif http_status == 429:
                kind = "quota_exceeded"
            elif http_status >= 500:
                kind = "provider_unavailable"
            else:
                kind = "provider_error"
            raise ProviderCallError(kind, msg[:400], http_status=http_status)
        if not isinstance(data, dict):
            raise ProviderCallError("invalid_response", "Provider response root must be a JSON object", http_status=http_status)

        status = str(data.get("status") or "completed")
        if status in {"failed", "cancelled"}:
            raise ProviderCallError("provider_error", f"Remote interaction ended with status '{status}'", http_status=http_status)

        text_parts: list[str] = []
        thought_parts: list[str] = []
        tool_calls: list[ProviderToolCall] = []
        raw_model_steps: list[ProviderTurnStep] = []

        # Interactions v1beta canonical `steps` array, plus `outputs` compatibility.
        raw_steps = data.get("steps")
        if isinstance(raw_steps, list):
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                stype = step.get("type")
                if stype == "model_output":
                    step_texts: list[str] = []
                    for part in step.get("content") or []:
                        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                            step_texts.append(part["text"])
                    text_parts.extend(step_texts)
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="model_output",
                            text="".join(step_texts),
                            raw_step=dict(step),
                        )
                    )
                elif stype == "thought":
                    step_thoughts: list[str] = []
                    for part in step.get("summary") or []:
                        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                            step_thoughts.append(part["text"])
                    thought_parts.extend(step_thoughts)
                    sig = str(step["signature"]) if isinstance(step.get("signature"), str) else None
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="thought",
                            text="\n".join(p for p in step_thoughts if p),
                            signature=sig,
                            raw_step=dict(step),
                        )
                    )
                elif stype == "function_call" and isinstance(step.get("name"), str):
                    args = step.get("arguments")
                    cid = str(step.get("id") or f"call_{identifier()[:8]}")
                    cargs = args if isinstance(args, dict) else {}
                    tool_calls.append(
                        ProviderToolCall(
                            call_id=cid,
                            name=step["name"],
                            arguments=cargs,
                        )
                    )
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="function_call",
                            call_id=cid,
                            tool_name=step["name"],
                            arguments=cargs,
                            raw_step={**step, "id": cid, "arguments": cargs},
                        )
                    )
        raw_outputs = data.get("outputs")
        if not text_parts and not tool_calls and isinstance(raw_outputs, list):
            raw_model_steps = []
            for out in raw_outputs:
                if not isinstance(out, dict):
                    continue
                otype = out.get("type")
                if otype == "text" and isinstance(out.get("text"), str):
                    text_parts.append(out["text"])
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="model_output",
                            text=out["text"],
                            raw_step={"type": "model_output", "content": [{"type": "text", "text": out["text"]}]},
                        )
                    )
                elif otype == "thought":
                    out_thoughts: list[str] = []
                    if isinstance(out.get("summary"), str):
                        out_thoughts.append(out["summary"])
                    elif isinstance(out.get("summary"), list):
                        for part in out["summary"]:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                out_thoughts.append(part["text"])
                    thought_parts.extend(out_thoughts)
                    sig = str(out["signature"]) if isinstance(out.get("signature"), str) else None
                    step_dict: dict[str, Any] = {
                        "type": "thought",
                        "summary": [{"type": "text", "text": t} for t in out_thoughts],
                    }
                    if sig:
                        step_dict["signature"] = sig
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="thought",
                            text="\n".join(p for p in out_thoughts if p),
                            signature=sig,
                            raw_step=step_dict,
                        )
                    )
                elif otype == "function_call" and isinstance(out.get("name"), str):
                    args = out.get("arguments")
                    cid = str(out.get("id") or f"call_{identifier()[:8]}")
                    cargs = args if isinstance(args, dict) else {}
                    tool_calls.append(
                        ProviderToolCall(
                            call_id=cid,
                            name=out["name"],
                            arguments=cargs,
                        )
                    )
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="function_call",
                            call_id=cid,
                            tool_name=out["name"],
                            arguments=cargs,
                            raw_step={"type": "function_call", "id": cid, "name": out["name"], "arguments": cargs},
                        )
                    )

        joined_out = "".join(text_parts)
        if status == "incomplete" and not joined_out.strip() and not tool_calls:
            raise ProviderCallError(
                "incomplete_response",
                "Remote interaction reached max_output_tokens before producing output (incomplete)",
                http_status=http_status,
            )

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        input_tokens = max(0, int(usage.get("total_input_tokens") or usage.get("input_tokens") or 0))
        output_tokens = max(0, int(usage.get("total_output_tokens") or usage.get("output_tokens") or 0))
        thought_tokens = max(0, int(usage.get("total_thought_tokens") or usage.get("thought_tokens") or 0))
        cached_tokens = max(0, int(usage.get("total_cached_tokens") or usage.get("cached_tokens") or 0))
        total_tokens = max(
            input_tokens + output_tokens + thought_tokens,
            int(usage.get("total_tokens") or 0),
        )
        remote_id = str(data["id"])[:160] if isinstance(data.get("id"), str) else None
        return ProviderResponsePayload(
            remote_interaction_id=remote_id,
            status=status,
            text=joined_out,
            thought_summary="\n".join(p for p in thought_parts if p),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            cached_tokens=cached_tokens,
            total_tokens=total_tokens,
            http_status=http_status,
            raw_model_steps=raw_model_steps,
        )

    def estimate_cost_usd(
        self,
        *,
        model: str,
        billing_tier: str,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
    ) -> float:
        if billing_tier == "free_quota":
            return 0.0
        spec = GEMINI_MODELS.get(model) or {"input_usd_per_1m": 0.75, "output_usd_per_1m": 3.75}
        billable_out = max(0, output_tokens) + max(0, thought_tokens)
        usd = (max(0, input_tokens) * float(spec["input_usd_per_1m"]) + billable_out * float(spec["output_usd_per_1m"])) / 1_000_000.0
        return round(usd, 8)


class AnthropicMessagesAdapter:
    """Official Anthropic Messages REST API (`POST /v1/messages`, `anthropic-version: 2023-06-01`)."""

    provider_kind = "anthropic"
    API_VERSION = "2023-06-01"

    def validate_model(self, model: str) -> str:
        return validate_model_id(model, provider_kind=self.provider_kind)

    @staticmethod
    def _append_block(messages: list[dict[str, Any]], role: str, block: dict[str, Any]) -> None:
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].append(block)
        else:
            messages.append({"role": role, "content": [block]})

    def build_http_request(
        self,
        *,
        endpoint_url: str,
        api_key: str,
        payload: ProviderRequestPayload,
    ) -> tuple[dict[str, str], bytes]:
        model = self.validate_model(payload.model)
        messages: list[dict[str, Any]] = []
        for idx, step in enumerate(payload.steps):
            if step.kind == "user_input":
                if step.text:
                    self._append_block(messages, "user", {"type": "text", "text": step.text})
            elif step.kind == "function_result":
                self._append_block(
                    messages,
                    "user",
                    {
                        "type": "tool_result",
                        "tool_use_id": step.call_id or f"toolu_{idx + 1}",
                        "content": step.text,
                        "is_error": bool(step.is_error),
                    },
                )
            elif step.kind == "thought":
                if isinstance(step.raw_step, dict) and step.raw_step.get("type") in {"thinking", "redacted_thinking"}:
                    self._append_block(messages, "assistant", dict(step.raw_step))
                elif step.signature:
                    self._append_block(
                        messages,
                        "assistant",
                        {"type": "thinking", "thinking": step.text, "signature": step.signature},
                    )
            elif step.kind == "model_output":
                if step.text:
                    self._append_block(messages, "assistant", {"type": "text", "text": step.text})
            elif step.kind == "function_call":
                self._append_block(
                    messages,
                    "assistant",
                    {
                        "type": "tool_use",
                        "id": step.call_id or f"toolu_{idx + 1}",
                        "name": step.tool_name or "unknown",
                        "input": dict(step.arguments or {}),
                    },
                )

        if not messages:
            messages.append({"role": "user", "content": [{"type": "text", "text": "Hello"}]})
        elif messages[0]["role"] != "user":
            messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(continue)"}]})

        max_tokens = max(1, min(int(payload.max_output_tokens), 64_000))
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if payload.system_instruction:
            body["system"] = payload.system_instruction
        if payload.tools:
            body["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t.get("parameters") or t.get("input_schema") or {"type": "object", "properties": {}},
                }
                for t in payload.tools
            ]

        spec = ANTHROPIC_MODELS.get(model)
        supports_thinking = spec["supports_thinking"] if spec is not None else model.startswith("claude-")
        if supports_thinking and payload.thinking_level in {"low", "medium", "high"} and max_tokens >= 2048:
            budget_map = {"low": 1024, "medium": 2048, "high": 4096}
            budget = min(budget_map[payload.thinking_level], max_tokens - 512)
            if budget >= 1024:
                body["thinking"] = {"type": "enabled", "budget_tokens": budget}

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "anthropic-version": self.API_VERSION,
            "x-api-key": api_key,
        }
        return headers, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def parse_http_response(self, *, http_status: int, body: bytes) -> ProviderResponsePayload:
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except json.JSONDecodeError as exc:
            raise ProviderCallError(
                "invalid_response",
                f"Provider returned invalid JSON (HTTP {http_status})",
                http_status=http_status,
            ) from exc

        if http_status >= 400 or (isinstance(data, dict) and data.get("type") == "error"):
            err = data.get("error") if isinstance(data, dict) else None
            err_type = str(err.get("type") or "") if isinstance(err, dict) else ""
            msg = (
                err.get("message")
                if isinstance(err, dict) and isinstance(err.get("message"), str)
                else f"Provider returned HTTP {http_status}"
            )
            kind = (
                "auth_error"
                if http_status in {401, 403} or err_type in {"authentication_error", "permission_error"}
                else "quota_exceeded"
                if http_status == 429 or err_type == "rate_limit_error"
                else "provider_unavailable"
                if http_status in {500, 502, 503, 504, 529} or err_type in {"overloaded_error", "api_error"}
                else "provider_error"
            )
            raise ProviderCallError(kind, msg[:400], http_status=http_status)

        if not isinstance(data, dict):
            raise ProviderCallError("invalid_response", "Provider response was not a JSON object", http_status=http_status)

        text_parts: list[str] = []
        thought_parts: list[str] = []
        tool_calls: list[ProviderToolCall] = []
        raw_model_steps: list[ProviderTurnStep] = []

        for idx, block in enumerate(data.get("content") or []):
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "thinking":
                thinking_txt = str(block.get("thinking") or "")
                sig = block.get("signature") if isinstance(block.get("signature"), str) else None
                if thinking_txt.strip():
                    thought_parts.append(thinking_txt.strip())
                raw_model_steps.append(
                    ProviderTurnStep(
                        kind="thought",
                        text=thinking_txt,
                        signature=sig,
                        raw_step=dict(block),
                    )
                )
            elif btype == "redacted_thinking":
                raw_model_steps.append(
                    ProviderTurnStep(
                        kind="thought",
                        text="",
                        raw_step=dict(block),
                    )
                )
            elif btype == "text":
                txt = str(block.get("text") or "")
                if txt:
                    text_parts.append(txt)
                    raw_model_steps.append(ProviderTurnStep(kind="model_output", text=txt))
            elif btype == "tool_use":
                cid = str(block.get("id") or f"toolu_{idx + 1}")
                name = str(block.get("name") or "").strip()
                raw_in = block.get("input")
                args = dict(raw_in) if isinstance(raw_in, dict) else {}
                if name:
                    tool_calls.append(ProviderToolCall(call_id=cid, name=name, arguments=args))
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="function_call",
                            call_id=cid,
                            tool_name=name,
                            arguments=args,
                        )
                    )

        stop_reason = str(data.get("stop_reason") or "end_turn")
        joined_text = "\n\n".join(p for p in text_parts if p).strip()
        joined_thought = "\n\n".join(p for p in thought_parts if p).strip()
        if stop_reason == "max_tokens" and not joined_text and not tool_calls:
            raise ProviderCallError(
                "incomplete_response",
                "Anthropic stopped at max_tokens before emitting output",
                http_status=http_status,
            )

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        base_in = max(0, int(usage.get("input_tokens") or 0))
        cache_create = max(0, int(usage.get("cache_creation_input_tokens") or 0))
        cached = max(0, int(usage.get("cache_read_input_tokens") or 0))
        inp = base_in + cache_create
        out = max(0, int(usage.get("output_tokens") or 0))
        tot = inp + cached + out

        status = (
            "requires_action"
            if tool_calls or stop_reason == "tool_use"
            else "incomplete"
            if stop_reason == "max_tokens"
            else "completed"
        )
        remote_id = data.get("id") if isinstance(data.get("id"), str) else None
        return ProviderResponsePayload(
            remote_interaction_id=remote_id[:160] if remote_id else None,
            status=status,
            text=joined_text,
            thought_summary=joined_thought,
            tool_calls=tool_calls,
            input_tokens=inp,
            output_tokens=out,
            thought_tokens=0,
            cached_tokens=cached,
            total_tokens=tot,
            http_status=http_status,
            raw_model_steps=raw_model_steps,
        )

    def estimate_cost_usd(
        self,
        *,
        model: str,
        billing_tier: str,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
    ) -> float:
        if billing_tier == "free_quota":
            return 0.0
        spec = ANTHROPIC_MODELS.get(model)
        in_rate = float(spec["input_usd_per_1m"]) if spec is not None else 3.00
        out_rate = float(spec["output_usd_per_1m"]) if spec is not None else 15.00
        usd = (max(0, input_tokens) * in_rate + max(0, output_tokens + thought_tokens) * out_rate) / 1_000_000.0
        return round(usd, 8)


class OpenAICompatibleAdapter:
    """Provider-independent adapter implementing standard `/v1/chat/completions`."""

    provider_kind = "openai_compatible"

    def validate_model(self, model: str) -> str:
        return validate_model_id(model, provider_kind=self.provider_kind)

    def build_http_request(
        self,
        *,
        endpoint_url: str,
        api_key: str,
        payload: ProviderRequestPayload,
    ) -> tuple[dict[str, str], bytes]:
        model = self.validate_model(payload.model)
        messages: list[dict[str, Any]] = []
        if payload.system_instruction:
            messages.append({"role": "system", "content": payload.system_instruction})
        for idx, step in enumerate(payload.steps):
            if step.kind == "user_input":
                messages.append({"role": "user", "content": step.text})
            elif step.kind == "model_output":
                messages.append({"role": "assistant", "content": step.text})
            elif step.kind == "function_call":
                tc_item = {
                    "id": step.call_id or f"call_{idx + 1}",
                    "type": "function",
                    "function": {
                        "name": step.tool_name or "unknown",
                        "arguments": json.dumps(step.arguments or {}, ensure_ascii=False, separators=(",", ":")),
                    },
                }
                if messages and messages[-1]["role"] == "assistant":
                    messages[-1].setdefault("tool_calls", []).append(tc_item)
                else:
                    messages.append({"role": "assistant", "content": "", "tool_calls": [tc_item]})
            elif step.kind == "function_result":
                messages.append({"role": "tool", "tool_call_id": step.call_id or f"call_{idx + 1}", "content": step.text})
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max(1, min(int(payload.max_output_tokens), 16_384)),
            "store": bool(payload.store_remote),
        }
        if payload.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters") or t.get("input_schema") or {"type": "object", "properties": {}},
                    },
                }
                for t in payload.tools
            ]
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        return headers, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def parse_http_response(self, *, http_status: int, body: bytes) -> ProviderResponsePayload:
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except json.JSONDecodeError as exc:
            raise ProviderCallError("invalid_response", f"Provider returned invalid JSON (HTTP {http_status})", http_status=http_status) from exc
        if http_status >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            msg = err.get("message") if isinstance(err, dict) and isinstance(err.get("message"), str) else f"Provider returned HTTP {http_status}"
            kind = (
                "auth_error"
                if http_status in {401, 403}
                else "quota_exceeded"
                if http_status == 429
                else "provider_unavailable"
                if http_status >= 500
                else "provider_error"
            )
            raise ProviderCallError(kind, msg[:400], http_status=http_status)
        choices = data.get("choices") if isinstance(data, dict) else None
        msg_obj = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        text = str(msg_obj.get("content") or "") if isinstance(msg_obj, dict) else ""
        reasoning = (
            str(msg_obj.get("reasoning_content") or "").strip()
            if isinstance(msg_obj, dict) and isinstance(msg_obj.get("reasoning_content"), str)
            else ""
        )
        tool_calls: list[ProviderToolCall] = []
        raw_model_steps: list[ProviderTurnStep] = []
        if reasoning:
            raw_model_steps.append(ProviderTurnStep(kind="thought", text=reasoning))
        if text:
            raw_model_steps.append(ProviderTurnStep(kind="model_output", text=text))
        for idx, tc in enumerate((msg_obj.get("tool_calls") or []) if isinstance(msg_obj, dict) else []):
            if isinstance(tc, dict) and isinstance(tc.get("function"), dict):
                fn = tc["function"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if isinstance(fn.get("name"), str):
                    cid = str(tc.get("id") or f"call_{idx + 1}")
                    clean_args = args if isinstance(args, dict) else {}
                    tool_calls.append(ProviderToolCall(call_id=cid, name=fn["name"], arguments=clean_args))
                    raw_model_steps.append(
                        ProviderTurnStep(
                            kind="function_call",
                            call_id=cid,
                            tool_name=fn["name"],
                            arguments=clean_args,
                        )
                    )
        usage = data.get("usage") if isinstance(data, dict) and isinstance(data.get("usage"), dict) else {}
        inp = max(0, int(usage.get("prompt_tokens") or 0))
        out = max(0, int(usage.get("completion_tokens") or 0))
        prompt_details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
        comp_details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
        cached = max(0, int(prompt_details.get("cached_tokens") or 0))
        thought_toks = max(0, int(comp_details.get("reasoning_tokens") or 0))
        tot = max(inp + out, int(usage.get("total_tokens") or 0))
        return ProviderResponsePayload(
            remote_interaction_id=str(data.get("id"))[:160] if isinstance(data, dict) and isinstance(data.get("id"), str) else None,
            status="requires_action" if tool_calls else "completed",
            text=text,
            thought_summary=reasoning,
            tool_calls=tool_calls,
            input_tokens=inp,
            output_tokens=out,
            thought_tokens=thought_toks,
            cached_tokens=cached,
            total_tokens=tot,
            http_status=http_status,
            raw_model_steps=raw_model_steps,
        )

    def estimate_cost_usd(
        self,
        *,
        model: str,
        billing_tier: str,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
    ) -> float:
        if billing_tier == "free_quota":
            return 0.0
        return round((max(0, input_tokens) * 0.40 + max(0, output_tokens) * 1.60) / 1_000_000.0, 8)


ADAPTERS: dict[str, ProviderAdapter] = {
    "gemini": GeminiInteractionsAdapter(),
    "anthropic": AnthropicMessagesAdapter(),
    "openai_compatible": OpenAICompatibleAdapter(),
}


def today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Providers:
    """Product-owned external provider registry, credential hygiene, and usage ledger."""

    def __init__(self, store, *, credential_store=None, ssl_context: ssl.SSLContext | None = None) -> None:
        self.store = store
        self.credentials = credential_store if credential_store is not None else CredentialStore(
            store.path.parent, isolated=getattr(store, "isolated_secrets", False)
        )
        self._ssl_context = ssl_context or ssl.create_default_context()
        self._inflight_lock = threading.Lock()
        self._inflight: dict[str, dict[str, Any]] = {}

    def adapter_for(self, provider_kind: str) -> ProviderAdapter:
        if provider_kind not in ADAPTERS:
            raise ValueError(f"Unsupported provider kind: {provider_kind}")
        return ADAPTERS[provider_kind]

    def template_for(self, provider_kind: str) -> dict[str, Any]:
        for item in PROVIDER_TEMPLATES:
            if item["provider_kind"] == provider_kind:
                return item
        raise ValueError(f"Unsupported provider kind: {provider_kind}")

    def _command(self, db, caller, idempotency_key: str, operation: str, payload_for_hash: dict[str, Any]) -> tuple[str, bool]:
        digest = hashlib.sha256(
            json.dumps({"op": operation, "body": payload_for_hash}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        existing = db.execute(
            "SELECT * FROM commands WHERE user_id=? AND idempotency_key=?",
            (caller.user_id, idempotency_key),
        ).fetchone()
        if existing is not None:
            if existing["request_sha256"] != digest:
                raise ValueError("Idempotency key reused with different request parameters")
            return existing["id"], True
        cmd = identifier()
        db.execute(
            "INSERT INTO commands VALUES (?,?,?,?,?,?)",
            (cmd, caller.user_id, idempotency_key, digest, "direct_ui", now()),
        )
        return cmd, False

    def _today_usage_for(self, db, provider_id: str, day: str | None = None) -> dict[str, Any]:
        day_str = day or today_utc()
        rows = db.execute(
            "SELECT * FROM external_usage_totals WHERE provider_id=? AND day_utc=? ORDER BY model",
            (provider_id, day_str),
        ).fetchall()
        by_model: dict[str, dict[str, Any]] = {}
        calls = succeeded = failed = inp = out = thought = cached = tot = 0
        spend = 0.0
        for r in rows:
            by_model[r["model"]] = {
                "calls_count": r["calls_count"],
                "succeeded_count": r["succeeded_count"],
                "failed_count": r["failed_count"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "thought_tokens": r["thought_tokens"],
                "cached_tokens": r["cached_tokens"],
                "total_tokens": r["total_tokens"],
                "estimated_cost_usd": round(float(r["estimated_cost_usd"]), 6),
            }
            calls += int(r["calls_count"])
            succeeded += int(r["succeeded_count"])
            failed += int(r["failed_count"])
            inp += int(r["input_tokens"])
            out += int(r["output_tokens"])
            thought += int(r["thought_tokens"])
            cached += int(r["cached_tokens"])
            tot += int(r["total_tokens"])
            spend += float(r["estimated_cost_usd"])
        return {
            "day_utc": day_str,
            "calls_count": calls,
            "succeeded_count": succeeded,
            "failed_count": failed,
            "input_tokens": inp,
            "output_tokens": out,
            "thought_tokens": thought,
            "cached_tokens": cached,
            "total_tokens": tot,
            "estimated_cost_usd": round(spend, 6),
            "by_model": by_model,
        }

    def view_provider(self, db, row) -> dict[str, Any]:
        validate_credential_ref(row["credential_ref"])
        return {
            "version": 1,
            "provider_id": row["id"],
            "provider_kind": row["provider_kind"],
            "display_name": row["display_name"],
            "credential_ref": row["credential_ref"],
            "credential_backend": row["credential_backend"],
            "credential_fingerprint": row["credential_fingerprint"],
            "endpoint_url": row["endpoint_url"],
            "endpoint_host": urlparse(row["endpoint_url"]).hostname or "",
            "api_version": row["api_version"],
            "residency_region": row["residency_region"],
            "retention_policy": row["retention_policy"],
            "store_remote": bool(row["store_remote"]),
            "billing_tier": row["billing_tier"],
            "timeout_ms": int(row["timeout_ms"]),
            "allowed_models": json.loads(row["allowed_models_json"] or "[]"),
            "default_model": row["default_model"],
            "daily_call_limit": int(row["daily_call_limit"]),
            "daily_token_limit": int(row["daily_token_limit"]),
            "daily_spend_usd_limit": float(row["daily_spend_usd_limit"]),
            "model_daily_call_limits": json.loads(row["model_daily_call_limits_json"] or "{}"),
            "enabled": bool(row["enabled"]),
            "last_tested_at": row["last_tested_at"],
            "last_test_status": row["last_test_status"],
            "last_test_detail": row["last_test_detail"],
            "today_usage": self._today_usage_for(db, row["id"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def view_call(self, row) -> dict[str, Any]:
        return {
            "version": 1,
            "call_id": row["id"],
            "session_id": row["session_id"],
            "message_id": row["message_id"],
            "job_id": row["job_id"],
            "run_id": row["run_id"],
            "grant_id": row["grant_id"],
            "provider_id": row["provider_id"],
            "provider_kind": row["provider_kind"],
            "model": row["model"],
            "endpoint_url": row["endpoint_url"],
            "residency_region": row["residency_region"],
            "store_remote": bool(row["store_remote"]),
            "call_kind": row["call_kind"],
            "manifest_id": row["manifest_id"],
            "outbound_sha256": row["outbound_sha256"],
            "status": row["status"],
            "error_kind": row["error_kind"],
            "error": row["error"],
            "http_status": row["http_status"],
            "remote_interaction_id": row["remote_interaction_id"],
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "thought_tokens": int(row["thought_tokens"]),
            "cached_tokens": int(row["cached_tokens"]),
            "total_tokens": int(row["total_tokens"]),
            "estimated_cost_usd": round(float(row["estimated_cost_usd"]), 6),
            "latency_ms": row["latency_ms"],
            "timeout_ms": int(row["timeout_ms"]),
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
        }

    def overview(self, user_id: str) -> dict[str, Any]:
        strict = self.store.setting("source_access") == "strict_local"
        with self.store.lock:
            db = self.store.db
            rows = db.execute(
                "SELECT * FROM external_providers WHERE user_id=? ORDER BY created_at, rowid",
                (user_id,),
            ).fetchall()
            calls = db.execute(
                "SELECT * FROM external_calls WHERE user_id=? ORDER BY created_at DESC, rowid DESC LIMIT 40",
                (user_id,),
            ).fetchall()
            providers = [self.view_provider(db, r) for r in rows]
        return {
            "version": 1,
            "strict_local": strict,
            "templates": [dict(t) for t in PROVIDER_TEMPLATES],
            "providers": providers,
            "recent_calls": [self.view_call(c) for c in calls],
        }

    def save_provider(self, caller, request, *, allow_loopback_test: bool = False) -> dict[str, Any]:
        """Create or update a provider profile. Never creates any grant."""
        require_owner(caller, self.store.identity["user_id"])
        adapter = self.adapter_for(request.provider_kind)
        template = self.template_for(request.provider_kind)

        raw_models = list(request.allowed_models or template["default_allowed_models"])
        if not raw_models:
            raise ValueError("Allow at least one model ID for this provider connection")
        allowed_models = []
        for item in raw_models:
            validated = adapter.validate_model(item)
            if validated not in allowed_models:
                allowed_models.append(validated)

        default_model = adapter.validate_model(request.default_model or allowed_models[0])
        if default_model not in allowed_models:
            allowed_models.insert(0, default_model)

        model_limits_raw = dict(request.model_daily_call_limits or {})
        if not model_limits_raw and request.provider_kind == "gemini" and request.billing_tier == "free_quota":
            for m in allowed_models:
                preset = GEMINI_MODELS.get(m, {}).get("free_daily_calls_preset")
                if preset is not None:
                    model_limits_raw[m] = int(preset)
        model_limits: dict[str, int] = {}
        for m, limit in model_limits_raw.items():
            validated_m = adapter.validate_model(m)
            n = int(limit)
            if n < 0 or n > 100_000:
                raise ValueError(f"Per-model daily call limit for '{validated_m}' must be 0..100000")
            model_limits[validated_m] = n

        endpoint_url = validate_endpoint_url(
            request.endpoint_url or template["default_endpoint"],
            allow_loopback_test=allow_loopback_test,
        )
        display_name = (request.display_name or template["title"]).strip()
        if not display_name or len(display_name) > 120:
            raise ValueError("Provider display name must be 1..120 characters")
        billing_tier = request.billing_tier
        retention_policy = (
            request.retention_policy.strip()
            if request.retention_policy and request.retention_policy.strip()
            else (template["retention_free_quota"] if billing_tier == "free_quota" else template["retention_paid"])
        )
        residency_region = (
            request.residency_region.strip()
            if request.residency_region and request.residency_region.strip()
            else template["residency_region"]
        )

        # Never hash the raw secret into commands.request_sha256; hash only its fingerprint.
        secret_fp = credential_fingerprint(request.api_key) if request.api_key else None
        safe_hash_payload = {
            "provider_id": str(request.provider_id) if request.provider_id else None,
            "provider_kind": request.provider_kind,
            "display_name": display_name,
            "endpoint_url": endpoint_url,
            "billing_tier": billing_tier,
            "store_remote": bool(request.store_remote),
            "timeout_ms": int(request.timeout_ms),
            "allowed_models": allowed_models,
            "default_model": default_model,
            "daily_call_limit": int(request.daily_call_limit),
            "daily_token_limit": int(request.daily_token_limit),
            "daily_spend_usd_limit": float(request.daily_spend_usd_limit),
            "model_daily_call_limits": model_limits,
            "enabled": bool(request.enabled),
            "key_fp": secret_fp,
        }

        old_cred_to_delete: tuple[str, str] | None = None
        new_cred_written: tuple[str, str] | None = None
        try:
            with self.store.transaction() as db:
                _, replay = self._command(db, caller, request.idempotency_key, "provider_save", safe_hash_payload)
                if replay:
                    target_id = str(request.provider_id) if request.provider_id else None
                    row = (
                        db.execute("SELECT * FROM external_providers WHERE id=? AND user_id=?", (target_id, caller.user_id)).fetchone()
                        if target_id
                        else db.execute(
                            "SELECT * FROM external_providers WHERE user_id=? ORDER BY updated_at DESC LIMIT 1",
                            (caller.user_id,),
                        ).fetchone()
                    )
                    if row is None:
                        raise KeyError("Provider not found")
                    return self.view_provider(db, row)

                stamp = now()
                if request.provider_id is not None:
                    pid = str(request.provider_id)
                    existing = db.execute(
                        "SELECT * FROM external_providers WHERE id=? AND user_id=?",
                        (pid, caller.user_id),
                    ).fetchone()
                    if existing is None:
                        raise KeyError("Provider not found")
                    effective_loopback = bool(existing["allow_loopback_test"] or allow_loopback_test)
                    validate_endpoint_url(endpoint_url, allow_loopback_test=effective_loopback)
                    if request.api_key:
                        cred_ref = new_credential_ref()
                        backend = self.credentials.put(cred_ref, request.api_key, label=f"{display_name} ({pid[:8]})")
                        new_cred_written = (cred_ref, backend)
                        old_cred_to_delete = (existing["credential_ref"], existing["credential_backend"])
                        fp = credential_fingerprint(request.api_key)
                    else:
                        cred_ref = existing["credential_ref"]
                        backend = existing["credential_backend"]
                        fp = existing["credential_fingerprint"]
                    db.execute(
                        """UPDATE external_providers SET provider_kind=?, display_name=?, credential_ref=?,
                           credential_backend=?, credential_fingerprint=?, endpoint_url=?, api_version=?,
                           residency_region=?, retention_policy=?, store_remote=?, billing_tier=?, timeout_ms=?,
                           allowed_models_json=?, default_model=?, daily_call_limit=?, daily_token_limit=?,
                           daily_spend_usd_limit=?, model_daily_call_limits_json=?, enabled=?, updated_at=?
                           WHERE id=? AND user_id=?""",
                        (
                            request.provider_kind,
                            display_name,
                            cred_ref,
                            backend,
                            fp,
                            endpoint_url,
                            template["api_version"],
                            residency_region,
                            retention_policy,
                            int(bool(request.store_remote)),
                            billing_tier,
                            int(request.timeout_ms),
                            json.dumps(allowed_models),
                            default_model,
                            int(request.daily_call_limit),
                            int(request.daily_token_limit),
                            float(request.daily_spend_usd_limit),
                            json.dumps(model_limits, sort_keys=True),
                            int(bool(request.enabled)),
                            stamp,
                            pid,
                            caller.user_id,
                        ),
                    )
                else:
                    if not request.api_key:
                        raise ValueError("Provide an API key when adding a new provider connection")
                    pid = identifier()
                    cred_ref = new_credential_ref()
                    backend = self.credentials.put(cred_ref, request.api_key, label=f"{display_name} ({pid[:8]})")
                    new_cred_written = (cred_ref, backend)
                    fp = credential_fingerprint(request.api_key)
                    db.execute(
                        """INSERT INTO external_providers(
                           id, user_id, provider_kind, display_name, credential_ref, credential_backend,
                           credential_fingerprint, endpoint_url, api_version, residency_region, retention_policy,
                           store_remote, billing_tier, timeout_ms, allowed_models_json, default_model,
                           daily_call_limit, daily_token_limit, daily_spend_usd_limit, model_daily_call_limits_json,
                           allow_loopback_test, enabled, last_tested_at, last_test_status, last_test_detail,
                           created_at, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            pid,
                            caller.user_id,
                            request.provider_kind,
                            display_name,
                            cred_ref,
                            backend,
                            fp,
                            endpoint_url,
                            template["api_version"],
                            residency_region,
                            retention_policy,
                            int(bool(request.store_remote)),
                            billing_tier,
                            int(request.timeout_ms),
                            json.dumps(allowed_models),
                            default_model,
                            int(request.daily_call_limit),
                            int(request.daily_token_limit),
                            float(request.daily_spend_usd_limit),
                            json.dumps(model_limits, sort_keys=True),
                            int(bool(allow_loopback_test)),
                            int(bool(request.enabled)),
                            None,
                            None,
                            None,
                            stamp,
                            stamp,
                        ),
                    )
                saved = db.execute("SELECT * FROM external_providers WHERE id=?", (pid,)).fetchone()
                result = self.view_provider(db, saved)
        except BaseException:
            if new_cred_written is not None:
                self.credentials.delete(new_cred_written[0], backend=new_cred_written[1])
            raise

        if old_cred_to_delete is not None:
            self.credentials.delete(old_cred_to_delete[0], backend=old_cred_to_delete[1])
        return result

    def remove_provider(self, caller, provider_id: str, request) -> dict[str, Any]:
        require_owner(caller, self.store.identity["user_id"])
        cred_to_delete: tuple[str, str] | None = None
        with self.store.transaction() as db:
            _, replay = self._command(
                db, caller, request.idempotency_key, "provider_remove", {"provider_id": provider_id}
            )
            if replay:
                return {"version": 1, "removed": True, "provider_id": provider_id}
            row = db.execute(
                "SELECT * FROM external_providers WHERE id=? AND user_id=?",
                (provider_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Provider not found")
            if db.execute(
                "SELECT 1 FROM external_calls WHERE provider_id=? AND status IN ('running','cancel_requested')",
                (provider_id,),
            ).fetchone():
                raise RuntimeError("Stop running external calls for this provider before removing it")
            stamp = now()
            cred_to_delete = (row["credential_ref"], row["credential_backend"])
            db.execute(
                "UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id IN (SELECT id FROM external_grants WHERE provider_id=?)",
                (stamp, provider_id),
            )
            db.execute("DELETE FROM external_grants WHERE provider_id=?", (provider_id,))
            db.execute("DELETE FROM external_calls WHERE provider_id=?", (provider_id,))
            db.execute("DELETE FROM external_usage_totals WHERE provider_id=?", (provider_id,))
            db.execute("DELETE FROM external_providers WHERE id=?", (provider_id,))
        self.store.flush_erased()
        if cred_to_delete is not None:
            self.credentials.delete(cred_to_delete[0], backend=cred_to_delete[1])
        return {"version": 1, "removed": True, "provider_id": provider_id}

    def _check_provider_quotas(self, db, provider_row, model: str, *, estimated_input_tokens: int = 0) -> None:
        if not provider_row["enabled"]:
            raise PolicyDenied("External provider connection is disabled")
        allowed_models = json.loads(provider_row["allowed_models_json"] or "[]")
        if model not in allowed_models:
            raise PolicyDenied(f"Model '{model}' is not in this provider connection's allowlist")
        usage = self._today_usage_for(db, provider_row["id"])
        if usage["calls_count"] >= int(provider_row["daily_call_limit"]):
            raise PolicyDenied(
                f"Daily call limit reached for '{provider_row['display_name']}' ({usage['calls_count']}/{provider_row['daily_call_limit']} calls today). Keys are never rotated automatically."
            )
        model_limits = json.loads(provider_row["model_daily_call_limits_json"] or "{}")
        if model in model_limits:
            cap_calls = int(model_limits[model])
            used_model_calls = int((usage["by_model"].get(model) or {}).get("calls_count", 0))
            if cap_calls <= 0:
                raise PolicyDenied(
                    f"Model '{model}' has 0 free-tier calls/day on this connection (0/0 RPD). Switch billing tier to paid or choose a free-tier model (e.g. gemini-3.5-flash-lite or gemini-3.8-flash)."
                )
            if used_model_calls >= cap_calls:
                raise PolicyDenied(
                    f"Daily quota limit reached for model '{model}' on this key ({used_model_calls}/{cap_calls} calls today). Keys are never rotated automatically."
                )
        if usage["total_tokens"] + max(0, estimated_input_tokens) > int(provider_row["daily_token_limit"]):
            raise PolicyDenied(
                f"Daily token limit reached for '{provider_row['display_name']}' ({usage['total_tokens']}/{provider_row['daily_token_limit']} tokens today)."
            )
        spend_limit = float(provider_row["daily_spend_usd_limit"])
        if spend_limit > 0.0 and usage["estimated_cost_usd"] >= spend_limit:
            raise PolicyDenied(
                f"Daily spend limit reached for '{provider_row['display_name']}' (${usage['estimated_cost_usd']:.4f}/${spend_limit:.4f} today)."
            )

    def _record_usage_totals(
        self,
        db,
        *,
        provider_id: str,
        model: str,
        succeeded: bool,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
        cached_tokens: int,
        total_tokens: int,
        cost_usd: float,
    ) -> None:
        day = today_utc()
        stamp = now()
        db.execute(
            """INSERT INTO external_usage_totals(
                 provider_id, day_utc, model, calls_count, succeeded_count, failed_count,
                 input_tokens, output_tokens, thought_tokens, cached_tokens, total_tokens,
                 estimated_cost_usd, updated_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(provider_id, day_utc, model) DO UPDATE SET
                 calls_count = calls_count + 1,
                 succeeded_count = succeeded_count + excluded.succeeded_count,
                 failed_count = failed_count + excluded.failed_count,
                 input_tokens = input_tokens + excluded.input_tokens,
                 output_tokens = output_tokens + excluded.output_tokens,
                 thought_tokens = thought_tokens + excluded.thought_tokens,
                 cached_tokens = cached_tokens + excluded.cached_tokens,
                 total_tokens = total_tokens + excluded.total_tokens,
                 estimated_cost_usd = estimated_cost_usd + excluded.estimated_cost_usd,
                 updated_at = excluded.updated_at""",
            (
                provider_id,
                day,
                model,
                1,
                1 if succeeded else 0,
                0 if succeeded else 1,
                max(0, input_tokens),
                max(0, output_tokens),
                max(0, thought_tokens),
                max(0, cached_tokens),
                max(0, total_tokens),
                max(0.0, cost_usd),
                stamp,
            ),
        )

    def _insert_external_call(
        self,
        db,
        *,
        call_id: str,
        user_id: str,
        provider_row,
        model: str,
        call_kind: str,
        status: str,
        timeout_ms: int,
        created_at: str,
        session_id: str | None = None,
        message_id: str | None = None,
        job_id: str | None = None,
        run_id: str | None = None,
        command_id: str | None = None,
        grant_id: str | None = None,
        manifest_id: str | None = None,
        outbound_sha256: str | None = None,
        error_kind: str | None = None,
        error: str | None = None,
        latency_ms: int | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
    ) -> None:
        db.execute(
            """INSERT INTO external_calls(
                 id, user_id, session_id, message_id, job_id, run_id, command_id, grant_id,
                 provider_id, provider_kind, model, endpoint_url, residency_region, store_remote,
                 call_kind, manifest_id, outbound_sha256, status, error_kind, error, http_status,
                 remote_interaction_id, input_tokens, output_tokens, thought_tokens, cached_tokens,
                 total_tokens, estimated_cost_usd, latency_ms, timeout_ms, created_at, started_at, ended_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                call_id,
                user_id,
                session_id,
                message_id,
                job_id,
                run_id,
                command_id,
                grant_id,
                provider_row["id"],
                provider_row["provider_kind"],
                model,
                provider_row["endpoint_url"],
                provider_row["residency_region"],
                int(provider_row["store_remote"]),
                call_kind,
                manifest_id,
                outbound_sha256,
                status,
                error_kind,
                error,
                None,
                None,
                0,
                0,
                0,
                0,
                0,
                0.0,
                latency_ms,
                timeout_ms,
                created_at,
                started_at,
                ended_at,
            ),
        )

    def cancel_call(self, call_id: str, *, reason: str = "cancelled") -> bool:
        with self._inflight_lock:
            entry = self._inflight.get(call_id)
            if entry is None:
                return False
            entry["cancel_reason"] = reason
            conn = entry.get("conn")
            sock = getattr(conn, "sock", None) if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        return True

    def cancel_for_grant(self, grant_id: str, *, reason: str = "revoked") -> int:
        with self._inflight_lock:
            matching = [cid for cid, meta in self._inflight.items() if meta.get("grant_id") == grant_id]
        for cid in matching:
            self.cancel_call(cid, reason=reason)
        return len(matching)

    def cancel_for_message(self, message_id: str, *, reason: str = "cancelled") -> int:
        with self._inflight_lock:
            matching = [cid for cid, meta in self._inflight.items() if meta.get("message_id") == message_id]
        for cid in matching:
            self.cancel_call(cid, reason=reason)
        return len(matching)

    def cancel_for_run(self, run_id: str, *, reason: str = "cancelled") -> int:
        with self._inflight_lock:
            matching = [cid for cid, meta in self._inflight.items() if meta.get("run_id") == run_id]
        for cid in matching:
            self.cancel_call(cid, reason=reason)
        return len(matching)

    def cancel_all(self, *, reason: str = "revoked") -> int:
        with self._inflight_lock:
            matching = list(self._inflight.keys())
        for cid in matching:
            self.cancel_call(cid, reason=reason)
        return len(matching)

    def _transport_send(
        self,
        *,
        call_id: str,
        grant_id: str | None,
        provider_row,
        adapter: ProviderAdapter,
        api_key: str,
        payload: ProviderRequestPayload,
        timeout_ms: int,
    ) -> tuple[ProviderResponsePayload, int, str]:
        parsed = urlparse(provider_row["endpoint_url"])
        timeout_s = max(0.5, min(float(timeout_ms) / 1000.0, 300.0))
        allow_loopback = bool(provider_row["allow_loopback_test"])
        headers, body_bytes = adapter.build_http_request(
            endpoint_url=provider_row["endpoint_url"],
            api_key=api_key,
            payload=payload,
        )
        # Digest of outbound body without API key headers for auditability.
        outbound_sha = hashlib.sha256(body_bytes).hexdigest()

        t0 = time.monotonic()
        verified_ip, port = _resolve_verified_target(parsed, allow_loopback_test=allow_loopback, timeout_s=timeout_s)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        headers = dict(headers)
        headers["Host"] = parsed.netloc

        if parsed.scheme == "https":
            conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
                verified_ip,
                port,
                server_host=parsed.hostname or verified_ip,
                timeout=timeout_s,
                ssl_context=self._ssl_context,
            )
        else:
            conn = http.client.HTTPConnection(verified_ip, port=port, timeout=timeout_s)

        with self._inflight_lock:
            entry = self._inflight.get(call_id)
            if entry is None:
                entry = {"grant_id": grant_id, "message_id": None, "conn": conn, "cancel_reason": None}
                self._inflight[call_id] = entry
            else:
                entry["conn"] = conn
            if entry.get("cancel_reason"):
                reason = entry["cancel_reason"]
                conn.close()
                raise ProviderCallError(reason, f"External call {reason} before transmission")

        try:
            conn.request("POST", path, body=body_bytes, headers=headers)
            response = conn.getresponse()
            raw_resp = response.read(8 * 1024 * 1024)
            http_status = int(response.status)
        except ProviderCallError:
            raise
        except TimeoutError as exc:
            raise ProviderCallError("timeout", f"External provider timed out after {timeout_ms} ms") from exc
        except socket.timeout as exc:
            raise ProviderCallError("timeout", f"External provider timed out after {timeout_ms} ms") from exc
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            with self._inflight_lock:
                cancel_reason = (self._inflight.get(call_id) or {}).get("cancel_reason")
            if cancel_reason == "revoked":
                raise ProviderCallError("revoked", "Permission grant was revoked while external call was in flight") from exc
            if cancel_reason == "cancelled":
                raise ProviderCallError("cancelled", "External call was cancelled by the owner") from exc
            raise ProviderCallError("network_error", f"Network connection to '{parsed.hostname}' failed: {exc}") from exc
        finally:
            try:
                conn.close()
            except OSError:
                pass

        with self._inflight_lock:
            cancel_reason = (self._inflight.get(call_id) or {}).get("cancel_reason")
        if cancel_reason == "cancelled":
            raise ProviderCallError("cancelled", "External call was cancelled", http_status=http_status)
        if cancel_reason == "revoked" and (grant_id is None or http_status >= 400):
            raise ProviderCallError(
                "revoked",
                "Permission grant was revoked before accepting external response",
                http_status=http_status,
            )

        latency_ms = max(1, int((time.monotonic() - t0) * 1000))
        parsed_resp = adapter.parse_http_response(http_status=http_status, body=raw_resp)
        return parsed_resp, latency_ms, outbound_sha

    def test_connection(self, caller, provider_id: str, request) -> dict[str, Any]:
        """One bounded content-free probe call initiated directly by the owner. Creates zero grants."""
        from fyp_supervisor.external import ensure_external_audit_session, record_external_policy_denial

        if caller.source != "direct_ui" or caller.user_id != self.store.identity["user_id"]:
            record_external_policy_denial(
                self.store,
                call_kind="connection_test",
                reason="Only a direct owner action can run an external provider connection test",
                caller_source=caller.source,
            )
        require_owner(caller, self.store.identity["user_id"])
        call_id = identifier()
        secret_for_redaction: list[str] = []

        with self.store.transaction() as db:
            cmd_id, replay = self._command(
                db,
                caller,
                request.idempotency_key,
                "provider_test",
                {"provider_id": provider_id, "model": request.model},
            )
            row = db.execute(
                "SELECT * FROM external_providers WHERE id=? AND user_id=?",
                (provider_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Provider not found")
            if replay:
                prev_call = db.execute(
                    "SELECT * FROM external_calls WHERE command_id=? ORDER BY created_at DESC LIMIT 1",
                    (cmd_id,),
                ).fetchone()
                return {
                    "version": 1,
                    "provider": self.view_provider(db, row),
                    "call": self.view_call(prev_call) if prev_call else None,
                }

            adapter = self.adapter_for(row["provider_kind"])
            model = adapter.validate_model(request.model or row["default_model"])
            timeout_ms = min(int(row["timeout_ms"]), 15_000)
            stamp = now()

            denied_exc: PolicyDenied | None = None
            provider_snapshot: dict[str, Any] = {}

            # Strict-local mode blocks connection tests before touching keyring or sockets.
            if self.store.setting("source_access") == "strict_local":
                reason = "Strict local mode is active; external provider calls and connection tests are disabled."
                audit_sid = ensure_external_audit_session(db, self.store)
                self._insert_external_call(
                    db,
                    call_id=call_id,
                    user_id=caller.user_id,
                    provider_row=row,
                    model=model,
                    call_kind="connection_test",
                    status="denied",
                    timeout_ms=timeout_ms,
                    created_at=stamp,
                    session_id=audit_sid,
                    command_id=cmd_id,
                    error_kind="strict_local",
                    error=reason,
                    latency_ms=0,
                    ended_at=stamp,
                )
                db.execute(
                    "UPDATE external_providers SET last_tested_at=?, last_test_status='denied', last_test_detail=?, updated_at=? WHERE id=?",
                    (stamp, reason, stamp, provider_id),
                )
                self.store.event(
                    db,
                    session_id=audit_sid,
                    job_id=None,
                    kind="policy.decision",
                    data={
                        "allowed": False,
                        "capability": "model.generate",
                        "location": "external_provider",
                        "call_kind": "connection_test",
                        "caller_source": caller.source,
                        "reason": reason,
                    },
                )
                denied_exc = PolicyDenied(reason)
            else:
                try:
                    self._check_provider_quotas(db, row, model, estimated_input_tokens=16)
                except PolicyDenied as exc:
                    reason = str(exc)
                    audit_sid = ensure_external_audit_session(db, self.store)
                    self._insert_external_call(
                        db,
                        call_id=call_id,
                        user_id=caller.user_id,
                        provider_row=row,
                        model=model,
                        call_kind="connection_test",
                        status="denied",
                        timeout_ms=timeout_ms,
                        created_at=stamp,
                        session_id=audit_sid,
                        command_id=cmd_id,
                        error_kind="quota_exceeded",
                        error=reason,
                        latency_ms=0,
                        ended_at=stamp,
                    )
                    db.execute(
                        "UPDATE external_providers SET last_tested_at=?, last_test_status='denied', last_test_detail=?, updated_at=? WHERE id=?",
                        (stamp, reason[:300], stamp, provider_id),
                    )
                    self.store.event(
                        db,
                        session_id=audit_sid,
                        job_id=None,
                        kind="policy.decision",
                        data={
                            "allowed": False,
                            "capability": "model.generate",
                            "location": "external_provider",
                            "call_kind": "connection_test",
                            "caller_source": caller.source,
                            "reason": reason[:300],
                        },
                    )
                    denied_exc = exc
                else:
                    self._insert_external_call(
                        db,
                        call_id=call_id,
                        user_id=caller.user_id,
                        provider_row=row,
                        model=model,
                        call_kind="connection_test",
                        status="running",
                        timeout_ms=timeout_ms,
                        created_at=stamp,
                        command_id=cmd_id,
                        started_at=stamp,
                    )
                    provider_snapshot = dict(row)

        if denied_exc is not None:
            raise denied_exc

        with self._inflight_lock:
            self._inflight[call_id] = {"grant_id": None, "message_id": None, "conn": None, "cancel_reason": None}
        try:
            api_key = self.credentials.get(
                provider_snapshot["credential_ref"],
                backend=provider_snapshot["credential_backend"],
            )
            secret_for_redaction.append(api_key)
            probe_payload = ProviderRequestPayload(
                model=model,
                steps=[ProviderTurnStep(kind="user_input", text="Reply with READY_OK only.")],
                system_instruction="Connectivity check. Reply with READY_OK only.",
                tools=[],
                max_output_tokens=128,
                thinking_level="minimal",
                store_remote=bool(provider_snapshot["store_remote"]),
            )
            resp, latency_ms, outbound_sha = self._transport_send(
                call_id=call_id,
                grant_id=None,
                provider_row=provider_snapshot,
                adapter=adapter,
                api_key=api_key,
                payload=probe_payload,
                timeout_ms=timeout_ms,
            )
            cost_usd = adapter.estimate_cost_usd(
                model=model,
                billing_tier=provider_snapshot["billing_tier"],
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                thought_tokens=resp.thought_tokens,
            )
            ended = now()
            detail = f"Connected to {model} in {latency_ms} ms ({resp.total_tokens} tokens)."
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE external_calls SET outbound_sha256=?, status='succeeded', http_status=?,
                       remote_interaction_id=?, input_tokens=?, output_tokens=?, thought_tokens=?,
                       cached_tokens=?, total_tokens=?, estimated_cost_usd=?, latency_ms=?, ended_at=?
                       WHERE id=?""",
                    (
                        outbound_sha,
                        resp.http_status,
                        resp.remote_interaction_id,
                        resp.input_tokens,
                        resp.output_tokens,
                        resp.thought_tokens,
                        resp.cached_tokens,
                        resp.total_tokens,
                        cost_usd,
                        latency_ms,
                        ended,
                        call_id,
                    ),
                )
                self._record_usage_totals(
                    db,
                    provider_id=provider_id,
                    model=model,
                    succeeded=True,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    thought_tokens=resp.thought_tokens,
                    cached_tokens=resp.cached_tokens,
                    total_tokens=resp.total_tokens,
                    cost_usd=cost_usd,
                )
                db.execute(
                    "UPDATE external_providers SET last_tested_at=?, last_test_status='passed', last_test_detail=?, updated_at=? WHERE id=?",
                    (ended, detail[:300], ended, provider_id),
                )
                updated_provider = db.execute("SELECT * FROM external_providers WHERE id=?", (provider_id,)).fetchone()
                finished_call = db.execute("SELECT * FROM external_calls WHERE id=?", (call_id,)).fetchone()
                return {
                    "version": 1,
                    "provider": self.view_provider(db, updated_provider),
                    "call": self.view_call(finished_call),
                }
        except (CredentialError, ProviderCallError) as exc:
            ended = now()
            known = [*secret_for_redaction, *self.credentials.known_secrets()]
            safe_msg = redact_secrets(str(exc), known)[:300]
            err_kind = exc.kind if isinstance(exc, ProviderCallError) else "credential_error"
            http_status = exc.http_status if isinstance(exc, ProviderCallError) else None
            call_status = (
                "timed_out"
                if err_kind == "timeout"
                else "cancelled"
                if err_kind == "cancelled"
                else "revoked"
                if err_kind == "revoked"
                else "denied"
                if err_kind == "denied_destination"
                else "failed"
            )
            counted = http_status is not None
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE external_calls SET status=?, error_kind=?, error=?, http_status=?, ended_at=? WHERE id=?""",
                    (call_status, err_kind, safe_msg, http_status, ended, call_id),
                )
                if counted:
                    self._record_usage_totals(
                        db,
                        provider_id=provider_id,
                        model=model,
                        succeeded=False,
                        input_tokens=0,
                        output_tokens=0,
                        thought_tokens=0,
                        cached_tokens=0,
                        total_tokens=0,
                        cost_usd=0.0,
                    )
                db.execute(
                    "UPDATE external_providers SET last_tested_at=?, last_test_status='failed', last_test_detail=?, updated_at=? WHERE id=?",
                    (ended, safe_msg, ended, provider_id),
                )
                updated_provider = db.execute("SELECT * FROM external_providers WHERE id=?", (provider_id,)).fetchone()
                finished_call = db.execute("SELECT * FROM external_calls WHERE id=?", (call_id,)).fetchone()
                return {
                    "version": 1,
                    "provider": self.view_provider(db, updated_provider),
                    "call": self.view_call(finished_call),
                }
        finally:
            with self._inflight_lock:
                self._inflight.pop(call_id, None)

    def invoke_authorized(
        self,
        *,
        user_id: str,
        provider_id: str,
        grant_id: str,
        call_kind: str,
        payload: ProviderRequestPayload,
        manifest_id: str,
        expected_outbound_inputs_sha256: str,
        session_id: str | None = None,
        message_id: str | None = None,
        job_id: str | None = None,
        run_id: str | None = None,
        command_id: str | None = None,
        estimated_input_tokens: int = 0,
    ) -> tuple[ProviderResponsePayload, dict[str, Any]]:
        """Execute one bounded external call after the policy/manifest gateway verified authority."""
        from fyp_supervisor.external import ensure_external_audit_session

        call_id = identifier()
        secret_for_redaction: list[str] = []

        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM external_providers WHERE id=? AND user_id=?",
                (provider_id, user_id),
            ).fetchone()
            if row is None:
                raise PolicyDenied("External provider connection not found")
            adapter = self.adapter_for(row["provider_kind"])
            model = adapter.validate_model(payload.model)
            timeout_ms = int(row["timeout_ms"])
            stamp = now()

            denied_exc: PolicyDenied | None = None
            denied_kind: str | None = None
            provider_snapshot: dict[str, Any] = {}

            if self.store.setting("source_access") == "strict_local":
                reason = "Strict local mode is active; external provider calls are disabled."
                denied_kind = "strict_local"
                denied_exc = PolicyDenied(reason)
            else:
                try:
                    self._check_provider_quotas(db, row, model, estimated_input_tokens=estimated_input_tokens)
                except PolicyDenied as exc:
                    denied_kind = "quota_exceeded"
                    denied_exc = exc
                else:
                    # Reserve one call slot against external_grants inside the same transaction so
                    # concurrent or retried calls cannot exceed grant call/token/spend caps.
                    grant_row = db.execute("SELECT * FROM external_grants WHERE id=? AND user_id=?", (grant_id, user_id)).fetchone()
                    base_grant = db.execute("SELECT * FROM grants WHERE id=? AND user_id=?", (grant_id, user_id)).fetchone()
                    if grant_row is None or base_grant is None:
                        denied_kind = "grant_missing"
                        denied_exc = PolicyDenied("External permission grant not found")
                    elif grant_row["revoked_at"] is not None or base_grant["revoked_at"] is not None:
                        denied_kind = "revoked"
                        denied_exc = PolicyDenied("External permission grant was revoked")
                    elif datetime.fromisoformat(grant_row["expires_at"]) <= datetime.now(timezone.utc):
                        denied_kind = "grant_expired"
                        denied_exc = PolicyDenied("External permission grant has expired")
                    elif int(grant_row["calls_used"]) >= int(grant_row["max_calls"]):
                        denied_kind = "quota_exceeded"
                        denied_exc = PolicyDenied(
                            f"External permission grant call limit reached ({grant_row['calls_used']}/{grant_row['max_calls']} calls)"
                        )
                    elif int(grant_row["input_tokens_used"]) + max(0, estimated_input_tokens) > int(grant_row["max_input_tokens"]):
                        denied_kind = "quota_exceeded"
                        denied_exc = PolicyDenied("External permission grant input token budget exceeded")
                    elif max(0, int(payload.max_output_tokens)) > int(grant_row["max_output_tokens"]):
                        denied_kind = "quota_exceeded"
                        denied_exc = PolicyDenied("Requested output tokens exceed external permission grant max_output_tokens")
                    elif float(grant_row["max_spend_usd"]) > 0.0 and float(grant_row["spend_used_usd"]) >= float(grant_row["max_spend_usd"]):
                        denied_kind = "quota_exceeded"
                        denied_exc = PolicyDenied("External permission grant spend cap reached")
                    else:
                        db.execute(
                            "UPDATE external_grants SET calls_used = calls_used + 1 WHERE id=?",
                            (grant_id,),
                        )
                        self._insert_external_call(
                            db,
                            call_id=call_id,
                            user_id=user_id,
                            provider_row=row,
                            model=model,
                            call_kind=call_kind,
                            status="running",
                            timeout_ms=timeout_ms,
                            created_at=stamp,
                            session_id=session_id,
                            message_id=message_id,
                            job_id=job_id,
                            run_id=run_id,
                            command_id=command_id,
                            grant_id=grant_id,
                            manifest_id=manifest_id,
                            outbound_sha256=expected_outbound_inputs_sha256,
                            started_at=stamp,
                        )
                        provider_snapshot = dict(row)

            if denied_exc is not None:
                reason = str(denied_exc)
                target_sid = session_id
                if not target_sid or db.execute("SELECT 1 FROM sessions WHERE id=?", (target_sid,)).fetchone() is None:
                    target_sid = ensure_external_audit_session(db, self.store)
                # Ensure grant_id FK holds even if grant_missing triggered denial.
                valid_gid = (
                    grant_id
                    if db.execute("SELECT 1 FROM external_grants WHERE id=?", (grant_id,)).fetchone() is not None
                    else None
                )
                self._insert_external_call(
                    db,
                    call_id=call_id,
                    user_id=user_id,
                    provider_row=row,
                    model=model,
                    call_kind=call_kind,
                    status="denied",
                    timeout_ms=timeout_ms,
                    created_at=stamp,
                    session_id=target_sid,
                    message_id=message_id,
                    job_id=job_id,
                    run_id=run_id,
                    command_id=command_id,
                    grant_id=valid_gid,
                    manifest_id=manifest_id,
                    outbound_sha256=expected_outbound_inputs_sha256,
                    error_kind=denied_kind or "policy_denied",
                    error=reason[:300],
                    latency_ms=0,
                    ended_at=stamp,
                )
                self.store.event(
                    db,
                    session_id=target_sid,
                    job_id=job_id,
                    kind="policy.decision",
                    data={
                        "allowed": False,
                        "capability": "model.generate",
                        "location": "external_provider",
                        "call_kind": call_kind,
                        "grant_id": grant_id,
                        "message_id": message_id,
                        "run_id": run_id,
                        "reason": reason[:300],
                    },
                )

        if denied_exc is not None:
            raise denied_exc

        payload.store_remote = bool(provider_snapshot["store_remote"])
        post_flight_revoked_err: ProviderCallError | None = None
        result_pair: tuple[ProviderResponsePayload, dict[str, Any]] | None = None
        with self._inflight_lock:
            self._inflight[call_id] = {
                "grant_id": grant_id,
                "message_id": message_id,
                "run_id": run_id,
                "conn": None,
                "cancel_reason": None,
            }
        try:
            try:
                api_key = self.credentials.get(
                    provider_snapshot["credential_ref"],
                    backend=provider_snapshot["credential_backend"],
                )
                secret_for_redaction.append(api_key)
                resp, latency_ms, wire_sha = self._transport_send(
                    call_id=call_id,
                    grant_id=grant_id,
                    provider_row=provider_snapshot,
                    adapter=adapter,
                    api_key=api_key,
                    payload=payload,
                    timeout_ms=timeout_ms,
                )
                cost_usd = adapter.estimate_cost_usd(
                    model=model,
                    billing_tier=provider_snapshot["billing_tier"],
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    thought_tokens=resp.thought_tokens,
                )
                ended = now()
                with self._inflight_lock:
                    inflight_cancel_reason = (self._inflight.get(call_id) or {}).get("cancel_reason")
                with self.store.transaction() as db:
                    # Re-verify grant was not revoked while the network call was in flight!
                    g_after = db.execute("SELECT revoked_at FROM external_grants WHERE id=?", (grant_id,)).fetchone()
                    b_after = db.execute("SELECT revoked_at FROM grants WHERE id=?", (grant_id,)).fetchone()
                    if (
                        inflight_cancel_reason == "revoked"
                        or (g_after and g_after["revoked_at"] is not None)
                        or (b_after and b_after["revoked_at"] is not None)
                    ):
                        db.execute(
                            """UPDATE external_calls SET outbound_sha256=?, status='revoked', error_kind='revoked',
                               error='Permission grant was revoked before response commit', http_status=?,
                               remote_interaction_id=?, input_tokens=?, output_tokens=?, thought_tokens=?,
                               cached_tokens=?, total_tokens=?, estimated_cost_usd=?, latency_ms=?, ended_at=?
                               WHERE id=?""",
                            (
                                wire_sha, resp.http_status, resp.remote_interaction_id,
                                resp.input_tokens, resp.output_tokens, resp.thought_tokens, resp.cached_tokens,
                                resp.total_tokens, cost_usd, latency_ms, ended, call_id,
                            ),
                        )
                        db.execute(
                            """UPDATE external_grants SET
                               input_tokens_used = input_tokens_used + ?,
                               output_tokens_used = output_tokens_used + ?,
                               spend_used_usd = spend_used_usd + ?
                               WHERE id=?""",
                            (resp.input_tokens, resp.output_tokens + resp.thought_tokens, cost_usd, grant_id),
                        )
                        self._record_usage_totals(
                            db, provider_id=provider_id, model=model, succeeded=False,
                            input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                            thought_tokens=resp.thought_tokens, cached_tokens=resp.cached_tokens,
                            total_tokens=resp.total_tokens, cost_usd=cost_usd,
                        )
                        post_flight_revoked_err = ProviderCallError(
                            "revoked",
                            "Permission grant was revoked while external call was running",
                            http_status=resp.http_status,
                        )
                    else:
                        db.execute(
                            """UPDATE external_calls SET outbound_sha256=?, status='succeeded', http_status=?,
                               remote_interaction_id=?, input_tokens=?, output_tokens=?, thought_tokens=?,
                               cached_tokens=?, total_tokens=?, estimated_cost_usd=?, latency_ms=?, ended_at=?
                               WHERE id=?""",
                            (
                                wire_sha, resp.http_status, resp.remote_interaction_id,
                                resp.input_tokens, resp.output_tokens, resp.thought_tokens, resp.cached_tokens,
                                resp.total_tokens, cost_usd, latency_ms, ended, call_id,
                            ),
                        )
                        db.execute(
                            """UPDATE external_grants SET
                               input_tokens_used = input_tokens_used + ?,
                               output_tokens_used = output_tokens_used + ?,
                               spend_used_usd = spend_used_usd + ?
                               WHERE id=?""",
                            (resp.input_tokens, resp.output_tokens + resp.thought_tokens, cost_usd, grant_id),
                        )
                        self._record_usage_totals(
                            db, provider_id=provider_id, model=model, succeeded=True,
                            input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                            thought_tokens=resp.thought_tokens, cached_tokens=resp.cached_tokens,
                            total_tokens=resp.total_tokens, cost_usd=cost_usd,
                        )
                        finished_call = db.execute("SELECT * FROM external_calls WHERE id=?", (call_id,)).fetchone()
                        result_pair = (resp, self.view_call(finished_call))
            except (CredentialError, ProviderCallError) as exc:
                ended = now()
                known = [*secret_for_redaction, *self.credentials.known_secrets()]
                safe_msg = redact_secrets(str(exc), known)[:300]
                err_kind = exc.kind if isinstance(exc, ProviderCallError) else "credential_error"
                http_status = exc.http_status if isinstance(exc, ProviderCallError) else None
                call_status = (
                    "timed_out"
                    if err_kind == "timeout"
                    else "cancelled"
                    if err_kind == "cancelled"
                    else "revoked"
                    if err_kind == "revoked"
                    else "denied"
                    if err_kind == "denied_destination"
                    else "failed"
                )
                with self.store.transaction() as db:
                    db.execute(
                        "UPDATE external_calls SET status=?, error_kind=?, error=?, http_status=?, ended_at=? WHERE id=?",
                        (call_status, err_kind, safe_msg, http_status, ended, call_id),
                    )
                    if http_status is not None:
                        self._record_usage_totals(
                            db, provider_id=provider_id, model=model, succeeded=False,
                            input_tokens=0, output_tokens=0, thought_tokens=0, cached_tokens=0, total_tokens=0, cost_usd=0.0,
                        )
                raise ProviderCallError(err_kind, safe_msg, http_status=http_status) from None

            if post_flight_revoked_err is not None:
                raise post_flight_revoked_err
            assert result_pair is not None
            return result_pair
        finally:
            with self._inflight_lock:
                self._inflight.pop(call_id, None)
