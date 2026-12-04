"""B501: provider adapter boundary, opaque keyring/0600 vault credential references,
endpoint/residency/retention metadata, TLS transport timeouts & cancellation,
per-key/per-model usage accounting without key rotation, and zero-secret leakage.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import ssl
import stat
import subprocess
import threading
import time
import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    ExportRequest,
    ProviderRemoveRequest,
    ProviderSaveRequest,
    ProviderTestRequest,
    identifier,
    now,
)
from fyp_supervisor import portability
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.credentials import (
    CredentialError,
    CredentialStore,
    ProfileFileVault,
    SecretServiceVault,
    credential_fingerprint,
    new_credential_ref,
    redact_secrets,
    scan_for_secrets,
)
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.providers import (
    ProviderCallError,
    ProviderRequestPayload,
    ProviderTurnStep,
    Providers,
    validate_endpoint_url,
    validate_model_id,
)
from fyp_supervisor.store import (
    CHECKSUM,
    CHECKSUM_2,
    CHECKSUM_3,
    CHECKSUM_4,
    CHECKSUM_5,
    CHECKSUM_6,
    CHECKSUM_7,
    CHECKSUM_8,
    CHECKSUM_9,
    CHECKSUM_10,
    CHECKSUM_11,
    CHECKSUM_12,
    CHECKSUM_13,
    CHECKSUM_14,
    MIGRATION,
    MIGRATION_2,
    MIGRATION_3,
    MIGRATION_4,
    MIGRATION_5,
    MIGRATION_6,
    MIGRATION_7,
    MIGRATION_8,
    MIGRATION_9,
    MIGRATION_10,
    MIGRATION_11,
    MIGRATION_12,
    MIGRATION_13,
    MIGRATION_14,
    REBUILDS,
    SCHEMA_VERSION,
    Store,
)


def _key() -> str:
    return "k_" + identifier().replace("-", "")


def _insert_test_grant(
    store: Store,
    *,
    provider_id: str,
    models: list[str],
    max_calls: int = 5,
    expires_in_s: int = 600,
) -> str:
    grant_id = identifier()
    cmd_id = identifier()
    user_id = store.identity["user_id"]
    created = now()
    expires = (datetime.now(timezone.utc) + timedelta(seconds=expires_in_s)).isoformat().replace("+00:00", "Z")
    with store.transaction() as db:
        db.execute(
            "INSERT INTO commands VALUES (?,?,?,?,?,?)",
            (cmd_id, user_id, _key(), "a" * 64, "direct_ui", created),
        )
        scope_id = identifier()
        db.execute(
            """INSERT INTO grants(id,user_id,command_id,job_id,capability,location,created_at,expires_at,revoked_at,policy_version)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (grant_id, user_id, cmd_id, scope_id, "model.generate", "external_provider", created, expires, None, 1),
        )
        db.execute(
            """INSERT INTO external_grants(
                 id,user_id,command_id,provider_id,scope_type,scope_id,allowed_models_json,
                 max_calls,created_at,expires_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (grant_id, user_id, cmd_id, provider_id, "turn", scope_id, json.dumps(models), max_calls, created, expires),
        )
    return grant_id


@pytest.fixture
def tls_provider_server(tmp_path):
    cert_path = tmp_path / "server.pem"
    key_path = tmp_path / "server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1,DNS:localhost",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    recorded: list[dict] = []
    state = {
        "mode": "gemini_ok",
        "delay_s": 0.0,
        "entered_event": threading.Event(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b""
            try:
                parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except json.JSONDecodeError:
                parsed_body = {}
            recorded.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": parsed_body,
                }
            )
            state["entered_event"].set()
            delay = float(state["delay_s"])
            if delay > 0:
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    time.sleep(0.03)

            mode = state["mode"]
            if mode == "gemini_ok":
                resp = {
                    "id": "inter_test_001",
                    "status": "completed",
                    "model": parsed_body.get("model", "gemini-3.8-flash"),
                    "steps": [
                        {"type": "thought", "summary": [{"type": "text", "text": "Checked concise reasoning."}]},
                        {"type": "model_output", "content": [{"type": "text", "text": "READY_OK"}]},
                    ],
                    "usage": {
                        "total_input_tokens": 18,
                        "total_output_tokens": 6,
                        "total_thought_tokens": 9,
                        "total_cached_tokens": 0,
                        "total_tokens": 33,
                    },
                }
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif mode == "gemini_tool_call":
                resp = {
                    "id": "inter_tool_002",
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "fc_99",
                            "name": "workspace.list",
                            "arguments": {"folder": "notes"},
                        }
                    ],
                    "usage": {"total_input_tokens": 25, "total_output_tokens": 12, "total_thought_tokens": 4, "total_tokens": 41},
                }
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif mode == "openai_ok":
                resp = {
                    "id": "chatcmpl_test_1",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "READY_OK"}}],
                    "usage": {"prompt_tokens": 14, "completion_tokens": 4, "total_tokens": 18},
                }
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif mode == "echo_secret_401":
                leaked_key = self.headers.get("x-goog-api-key") or self.headers.get("Authorization") or ""
                resp = {"error": {"code": 401, "message": f"Upstream rejected key {leaked_key} for project"}}
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif mode == "rate_limit_429":
                resp = {"error": {"code": 429, "message": "Resource exhausted: free tier quota reached"}}
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]

    client_ctx = ssl.create_default_context(cafile=str(cert_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "gemini_url": f"https://127.0.0.1:{port}/v1beta/interactions",
            "openai_url": f"https://127.0.0.1:{port}/v1/chat/completions",
            "ssl_context": client_ctx,
            "recorded": recorded,
            "state": state,
        }
    finally:
        server.shutdown()
        server.server_close()


def test_migration_v14_to_v15_creates_backup_and_provider_tables(tmp_path):
    db_path = tmp_path / "upgrade.sqlite"
    conn = sqlite3.connect(db_path)
    conn.isolation_level = None
    v14_migrations = [
        (MIGRATION, CHECKSUM),
        (MIGRATION_2, CHECKSUM_2),
        (MIGRATION_3, CHECKSUM_3),
        (MIGRATION_4, CHECKSUM_4),
        (MIGRATION_5, CHECKSUM_5),
        (MIGRATION_6, CHECKSUM_6),
        (MIGRATION_7, CHECKSUM_7),
        (MIGRATION_8, CHECKSUM_8),
        (MIGRATION_9, CHECKSUM_9),
        (MIGRATION_10, CHECKSUM_10),
        (MIGRATION_11, CHECKSUM_11),
        (MIGRATION_12, CHECKSUM_12),
        (MIGRATION_13, CHECKSUM_13),
        (MIGRATION_14, CHECKSUM_14),
    ]
    for idx, (script, checksum) in enumerate(v14_migrations, start=1):
        rebuild = idx in REBUILDS
        if rebuild:
            conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(
            "BEGIN IMMEDIATE;"
            + script
            + f"INSERT INTO metadata VALUES ('migration_{idx}_sha256','{checksum}');"
            + f"PRAGMA user_version={idx};"
            + "COMMIT;"
        )
        if rebuild:
            conn.execute("PRAGMA foreign_keys=ON")
    conn.close()

    upgraded = Store(db_path, isolated_secrets=True)
    try:
        assert SCHEMA_VERSION >= 15
        version = upgraded.db.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        backups = list(tmp_path.glob("upgrade.sqlite.before-v15-*"))
        assert len(backups) == 1
        assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
        tables = {
            r[0]
            for r in upgraded.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'external_%'"
            ).fetchall()
        }
        assert tables == {"external_providers", "external_usage_totals", "external_grants", "external_calls"}
        assert upgraded.db.execute("PRAGMA foreign_key_check").fetchone() is None
    finally:
        upgraded.close()


def test_credential_vaults_stdin_keyring_0600_and_redaction(tmp_path, monkeypatch):
    # 1. ProfileFileVault: 0700 dir, 0600 file, zero-wipe + unlink on delete, symlink rejection.
    profile = tmp_path / "profile"
    vault = ProfileFileVault(profile)
    ref = new_credential_ref()
    raw_secret = "AIzaSyUnitVaultSecretKeyValue1234567890"
    assert vault.put(ref, raw_secret, label="Gemini Key") == "profile_vault_0600"
    vault_file = profile / "secrets" / "credentials.json"
    assert stat.S_IMODE((profile / "secrets").stat().st_mode) == 0o700
    assert stat.S_IMODE(vault_file.stat().st_mode) == 0o600
    assert vault.get(ref) == raw_secret
    vault.delete(ref)
    assert not vault_file.exists()
    with pytest.raises(CredentialError):
        vault.get(ref)

    symlink_profile = tmp_path / "sym_profile"
    symlink_profile.mkdir()
    target_dir = tmp_path / "outside"
    target_dir.mkdir()
    (symlink_profile / "secrets").symlink_to(target_dir)
    with pytest.raises(CredentialError):
        ProfileFileVault(symlink_profile).put(new_credential_ref(), raw_secret)

    # 2. SecretServiceVault: passes secret via stdin ONLY (never in argv), keyed by profile_tag + ref.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    keyring_db = tmp_path / "fake_keyring.json"
    argv_log = tmp_path / "argv_log.json"
    stub = bin_dir / "secret-tool"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        f"db_file = pathlib.Path({str(keyring_db)!r})\n"
        f"log_file = pathlib.Path({str(argv_log)!r})\n"
        "logs = json.loads(log_file.read_text()) if log_file.exists() else []\n"
        "logs.append(sys.argv[1:])\n"
        "log_file.write_text(json.dumps(logs))\n"
        "items = json.loads(db_file.read_text()) if db_file.exists() else {}\n"
        "cmd = sys.argv[1]\n"
        "args = [a for a in sys.argv[2:] if not a.startswith('--')]\n"
        "pairs = dict(zip(args[0::2], args[1::2]))\n"
        "k = '|'.join(f'{x}={pairs[x]}' for x in sorted(pairs))\n"
        "if cmd == 'store':\n"
        "    items[k] = sys.stdin.read()\n"
        "    db_file.write_text(json.dumps(items))\n"
        "    sys.exit(0)\n"
        "elif cmd == 'lookup':\n"
        "    if k not in items:\n"
        "        sys.exit(1)\n"
        "    sys.stdout.write(items[k])\n"
        "    sys.exit(0)\n"
        "elif cmd == 'clear':\n"
        "    items.pop(k, None)\n"
        "    db_file.write_text(json.dumps(items))\n"
        "    sys.exit(0)\n"
        "sys.exit(2)\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-bus")

    cstore = CredentialStore(tmp_path / "keyring_profile", isolated=False)
    kref = new_credential_ref()
    ksecret = "AIzaSyKeyringStdinOnlySecret9876543210"
    assert cstore.put(kref, ksecret, label="Gemini Main") == "os_keyring_secret_service"
    assert cstore.get(kref, backend="os_keyring_secret_service") == ksecret
    recorded_argv = json.loads(argv_log.read_text())
    assert ksecret not in json.dumps(recorded_argv)
    cstore.delete(kref, backend="os_keyring_secret_service")
    with pytest.raises(CredentialError):
        cstore.get(kref, backend="os_keyring_secret_service")

    # 3. Redaction and secret pattern scanning.
    noisy = (
        f"Header x-goog-api-key: {ksecret} and url https://example.com/v1?key={raw_secret} "
        "plus Bearer sk-proj-1234567890abcdefghijklmno"
    )
    scrubbed = redact_secrets(noisy, [ksecret])
    assert ksecret not in scrubbed
    assert raw_secret not in scrubbed
    assert "sk-proj-" not in scrubbed
    findings = scan_for_secrets(noisy, [ksecret])
    kinds = {f["kind"] for f in findings}
    assert {"configured_credential", "google_api_key", "api_secret_key", "query_api_key"} <= kinds


def test_endpoint_and_model_validation_blocks_deprecated_insecure_and_private_targets(monkeypatch):
    # Deprecated Gemini models are rejected with actionable guidance.
    for old_model in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.0-pro", "gemini-pro"):
        with pytest.raises(ValueError, match="deprecated"):
            validate_model_id(old_model, provider_kind="gemini")
    assert validate_model_id("gemini-3.8-flash", provider_kind="gemini") == "gemini-3.8-flash"
    assert validate_model_id("gemini-3.5-flash-lite", provider_kind="gemini") == "gemini-3.5-flash-lite"

    # Non-HTTPS, query keys, embedded credentials, localhost, and private IPs are rejected.
    with pytest.raises(ValueError, match="https://"):
        validate_endpoint_url("http://generativelanguage.googleapis.com/v1beta/interactions")
    with pytest.raises(ValueError, match="query"):
        validate_endpoint_url("https://generativelanguage.googleapis.com/v1beta/interactions?key=AIzaSy12345678901234567890")
    with pytest.raises(ValueError, match="credentials"):
        validate_endpoint_url("https://user:secret@generativelanguage.googleapis.com/v1beta/interactions")
    for blocked_host in ("localhost", "127.0.0.1", "10.0.0.8", "192.168.1.5", "169.254.169.254", "[::1]"):
        with pytest.raises(ValueError):
            validate_endpoint_url(f"https://{blocked_host}/v1beta/interactions", allow_loopback_test=False)

    # DNS rebinding check: public hostname resolving to 127.0.0.1 is denied before connect when allow_loopback_test=False.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))],
    )
    from urllib.parse import urlparse
    from fyp_supervisor.providers import _resolve_verified_target

    with pytest.raises(ProviderCallError) as exc_info:
        _resolve_verified_target(
            urlparse("https://rebind.attacker.example/v1beta/interactions"),
            allow_loopback_test=False,
            timeout_s=2.0,
        )
    assert exc_info.value.kind == "denied_destination"


def test_tls_gemini_and_openai_adapters_headers_usage_and_zero_grants(tmp_path, tls_provider_server):
    store = Store(tmp_path / "canonical.sqlite", isolated_secrets=True)
    try:
        providers = Providers(store, ssl_context=tls_provider_server["ssl_context"])
        owner = Caller(store.identity["user_id"], "direct_ui")
        raw_gemini_key = "AIzaSyGeminiTlsSecretKey000111222333444"

        saved = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="My Gemini Free Key",
                api_key=raw_gemini_key,
                endpoint_url=tls_provider_server["gemini_url"],
                billing_tier="free_quota",
                timeout_ms=5000,
            ),
            allow_loopback_test=True,
        )
        pid = saved["provider_id"]
        assert saved["credential_ref"].startswith("cred_")
        assert saved["credential_fingerprint"] == credential_fingerprint(raw_gemini_key)
        assert raw_gemini_key not in json.dumps(saved)
        assert saved["store_remote"] is False
        assert saved["model_daily_call_limits"] == {"gemini-3.8-flash": 20, "gemini-3.5-flash-lite": 500}

        # Saving a provider creates ZERO grants.
        assert store.db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
        assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0

        # Connection test sends x-goog-api-key header, store=false, and creates ZERO grants.
        test_res = providers.test_connection(
            owner,
            pid,
            ProviderTestRequest(idempotency_key=_key(), model="gemini-3.8-flash"),
        )
        assert test_res["provider"]["last_test_status"] == "passed"
        assert test_res["call"]["status"] == "succeeded"
        assert test_res["call"]["total_tokens"] == 33
        assert test_res["call"]["thought_tokens"] == 9
        assert test_res["call"]["estimated_cost_usd"] == 0.0
        assert store.db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
        assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0

        req_seen = tls_provider_server["recorded"][-1]
        assert req_seen["path"] == "/v1beta/interactions"
        assert raw_gemini_key not in req_seen["path"]
        assert req_seen["headers"]["x-goog-api-key"] == raw_gemini_key
        assert req_seen["body"]["store"] is False
        assert req_seen["body"]["model"] == "gemini-3.8-flash"

        # Authorized turn with tool-call parsing & minimal->low thinking level mapping on gemini-3.8-flash.
        tls_provider_server["state"]["mode"] = "gemini_tool_call"
        grant_id = _insert_test_grant(store, provider_id=pid, models=["gemini-3.8-flash", "gemini-3.5-flash-lite"])
        resp, call_view = providers.invoke_authorized(
            user_id=owner.user_id,
            provider_id=pid,
            grant_id=grant_id,
            call_kind="turn",
            payload=ProviderRequestPayload(
                model="gemini-3.8-flash",
                steps=[ProviderTurnStep(kind="user_input", text="Check workspace notes")],
                tools=[{"name": "workspace.list", "description": "List files", "parameters": {"type": "object"}}],
                thinking_level="minimal",
            ),
            manifest_id="man_1",
            expected_outbound_inputs_sha256="b" * 64,
        )
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "workspace.list"
        assert resp.tool_calls[0].arguments == {"folder": "notes"}
        assert call_view["status"] == "succeeded"
        sent_body = tls_provider_server["recorded"][-1]["body"]
        assert sent_body["generation_config"]["thinking_level"] == "low"
        assert sent_body["store"] is False

        # Second independent adapter: OpenAI-compatible over TLS.
        tls_provider_server["state"]["mode"] = "openai_ok"
        oa_saved = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="openai_compatible",
                display_name="Secondary HTTPS Endpoint",
                api_key="sk-test-OpenAiCompatibleKey1234567890",
                endpoint_url=tls_provider_server["openai_url"],
                billing_tier="paid",
                allowed_models=["gpt-4.1-mini"],
                default_model="gpt-4.1-mini",
            ),
            allow_loopback_test=True,
        )
        oa_test = providers.test_connection(
            owner,
            oa_saved["provider_id"],
            ProviderTestRequest(idempotency_key=_key()),
        )
        assert oa_test["call"]["status"] == "succeeded"
        assert oa_test["call"]["total_tokens"] == 18
        assert oa_test["call"]["estimated_cost_usd"] > 0.0
        oa_req = tls_provider_server["recorded"][-1]
        assert oa_req["path"] == "/v1/chat/completions"
        assert oa_req["headers"]["authorization"] == "Bearer sk-test-OpenAiCompatibleKey1234567890"
    finally:
        store.close()


def test_quotas_no_key_rotation_strict_local_timeout_cancellation_and_secret_scrubbing(tmp_path, tls_provider_server):
    db_file = tmp_path / "profile" / "canonical.sqlite"
    store = Store(db_file, isolated_secrets=True)
    try:
        providers = Providers(store, ssl_context=tls_provider_server["ssl_context"])
        owner = Caller(store.identity["user_id"], "direct_ui")
        key_a = "AIzaSyPrimaryQuotaKeyAAAAAAAAAAAAAAAAAA"
        key_b = "AIzaSyBackupUnusedKeyBBBBBBBBBBBBBBBBBB"

        prov_a = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="Gemini Key A",
                api_key=key_a,
                endpoint_url=tls_provider_server["gemini_url"],
                daily_call_limit=5,
                model_daily_call_limits={"gemini-3.8-flash": 1, "gemini-3.5-flash-lite": 5},
                timeout_ms=600,
            ),
            allow_loopback_test=True,
        )
        prov_b = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="Gemini Key B",
                api_key=key_b,
                endpoint_url=tls_provider_server["gemini_url"],
                daily_call_limit=20,
                timeout_ms=2000,
            ),
            allow_loopback_test=True,
        )

        # 1. Upstream 401 echoing raw key -> scrubbed from error & SQLite, counts against Key A's 1-call model cap!
        tls_provider_server["state"]["mode"] = "echo_secret_401"
        failed_test = providers.test_connection(
            owner,
            prov_a["provider_id"],
            ProviderTestRequest(idempotency_key=_key(), model="gemini-3.8-flash"),
        )
        assert failed_test["call"]["status"] == "failed"
        assert failed_test["call"]["error_kind"] == "auth_error"
        assert key_a not in (failed_test["call"]["error"] or "")
        assert "[REDACTED_SECRET]" in (failed_test["call"]["error"] or "")

        # 2. Second call on gemini-3.8-flash on Key A hits the 1-call/day model quota and NEVER rotates to Key B!
        tls_provider_server["state"]["mode"] = "gemini_ok"
        before_count = len(tls_provider_server["recorded"])
        with pytest.raises(PolicyDenied, match="never rotated automatically"):
            providers.test_connection(
                owner,
                prov_a["provider_id"],
                ProviderTestRequest(idempotency_key=_key(), model="gemini-3.8-flash"),
            )
        assert len(tls_provider_server["recorded"]) == before_count
        overview_after = providers.overview(owner.user_id)
        prov_b_view = next(p for p in overview_after["providers"] if p["provider_id"] == prov_b["provider_id"])
        assert prov_b_view["today_usage"]["calls_count"] == 0

        # 3. Timeout enforcement on gemini-3.5-flash-lite (timeout_ms=600, server delays 1.2s).
        tls_provider_server["state"]["delay_s"] = 1.2
        timed_out = providers.test_connection(
            owner,
            prov_a["provider_id"],
            ProviderTestRequest(idempotency_key=_key(), model="gemini-3.5-flash-lite"),
        )
        tls_provider_server["state"]["delay_s"] = 0.0
        assert timed_out["call"]["status"] == "timed_out"
        assert timed_out["call"]["error_kind"] == "timeout"

        # 4. Cooperative mid-flight grant revocation aborts active socket promptly.
        grant_id = _insert_test_grant(store, provider_id=prov_b["provider_id"], models=["gemini-3.8-flash"])
        tls_provider_server["state"]["entered_event"].clear()
        tls_provider_server["state"]["delay_s"] = 5.0
        outcome: dict = {}

        def _worker():
            try:
                providers.invoke_authorized(
                    user_id=owner.user_id,
                    provider_id=prov_b["provider_id"],
                    grant_id=grant_id,
                    call_kind="turn",
                    payload=ProviderRequestPayload(
                        model="gemini-3.8-flash",
                        steps=[ProviderTurnStep(kind="user_input", text="Long call")],
                    ),
                    manifest_id="man_cancel",
                    expected_outbound_inputs_sha256="c" * 64,
                )
            except ProviderCallError as exc:
                outcome["err"] = exc

        t = threading.Thread(target=_worker)
        t.start()
        assert tls_provider_server["state"]["entered_event"].wait(timeout=2.0)
        t0 = time.monotonic()
        cancelled_n = providers.cancel_for_grant(grant_id, reason="revoked")
        t.join(timeout=2.0)
        tls_provider_server["state"]["delay_s"] = 0.0
        assert cancelled_n == 1
        assert not t.is_alive()
        assert (time.monotonic() - t0) < 1.5
        assert outcome["err"].kind == "revoked"

        # 5. Strict-local mode blocks connection tests and authorized calls with zero sockets opened.
        store.set_setting("source_access", "strict_local")
        recorded_before_strict = len(tls_provider_server["recorded"])
        with pytest.raises(PolicyDenied, match="Strict local mode"):
            providers.test_connection(owner, prov_b["provider_id"], ProviderTestRequest(idempotency_key=_key()))
        with pytest.raises(PolicyDenied, match="Strict local mode"):
            providers.invoke_authorized(
                user_id=owner.user_id,
                provider_id=prov_b["provider_id"],
                grant_id=grant_id,
                call_kind="turn",
                payload=ProviderRequestPayload(
                    model="gemini-3.8-flash",
                    steps=[ProviderTurnStep(kind="user_input", text="Blocked by strict_local")],
                ),
                manifest_id="man_strict",
                expected_outbound_inputs_sha256="d" * 64,
            )
        assert len(tls_provider_server["recorded"]) == recorded_before_strict

        # 6. Zero raw secret bytes anywhere in canonical SQLite, WAL, events, or portable exports.
        export_dir = tmp_path / "exports"
        export_dir.mkdir()
        conv = Conversations(store, None)
        try:
            exp_res = conv.portability.export(owner, ExportRequest(directory=str(export_dir)))
        finally:
            conv.close()
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for artifact in [
            db_file,
            Path(exp_res["path"]),
        ]:
            raw_bytes = artifact.read_bytes()
            assert key_a.encode("utf-8") not in raw_bytes
            assert key_b.encode("utf-8") not in raw_bytes
    finally:
        store.close()


def test_http_api_provider_routes_csrf_and_restart_recovery(tmp_path):
    db_path = tmp_path / "api_providers.sqlite"
    store = Store(db_path, isolated_secrets=True)
    token = "tok_" + identifier().replace("-", "")
    app = create_app(store, token)
    headers = {"Authorization": f"Bearer {token}"}
    raw_key = "AIzaSyHttpApiRouteSecretKey555666777888"
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            health = client.get("/v1/health", headers=headers)
            assert health.status_code == 200
            assert "providers.manage" in health.json()["capabilities"]

            # Missing Bearer token is rejected on POST /v1/providers.
            unauth = client.post(
                "/v1/providers",
                json={"idempotency_key": _key(), "provider_kind": "gemini", "api_key": raw_key},
            )
            assert unauth.status_code == 401

            # Valid save via API returns opaque credential_ref and zero raw secret chars.
            idem = _key()
            save_resp = client.post(
                "/v1/providers",
                headers=headers,
                json={
                    "idempotency_key": idem,
                    "provider_kind": "gemini",
                    "display_name": "Desktop Gemini Key",
                    "api_key": raw_key,
                },
            )
            assert save_resp.status_code == 200, save_resp.text
            saved = save_resp.json()
            assert raw_key not in save_resp.text
            assert saved["credential_ref"].startswith("cred_")

            # Idempotent replay returns identical provider record.
            replay_resp = client.post(
                "/v1/providers",
                headers=headers,
                json={
                    "idempotency_key": idem,
                    "provider_kind": "gemini",
                    "display_name": "Desktop Gemini Key",
                    "api_key": raw_key,
                },
            )
            assert replay_resp.status_code == 200
            assert replay_resp.json()["provider_id"] == saved["provider_id"]

            # Simulate an interrupted running external_call before restart, then run Conversations(store, None) recovery.
            lingering_call = identifier()
            with store.transaction() as db:
                row = db.execute("SELECT * FROM external_providers WHERE id=?", (saved["provider_id"],)).fetchone()
                Providers(store)._insert_external_call(
                    db,
                    call_id=lingering_call,
                    user_id=store.identity["user_id"],
                    provider_row=row,
                    model="gemini-3.8-flash",
                    call_kind="connection_test",
                    status="running",
                    timeout_ms=5000,
                    created_at=now(),
                    started_at=now(),
                )
            recovered_conv = Conversations(store, None)
            recovered_conv.close()
            recovered = store.db.execute("SELECT status, error_kind FROM external_calls WHERE id=?", (lingering_call,)).fetchone()
            assert recovered["status"] == "failed"
            assert recovered["error_kind"] == "interrupted"

            # Remove provider deletes credential from vault and removes provider row.
            rem_resp = client.post(
                f"/v1/providers/{saved['provider_id']}/remove",
                headers=headers,
                json={"idempotency_key": _key()},
            )
            assert rem_resp.status_code == 200
            assert rem_resp.json()["removed"] is True
            assert not (tmp_path / "secrets" / "credentials.json").exists()
            listed = client.get("/v1/providers", headers=headers).json()
            assert listed["providers"] == []
    finally:
        store.close()


def test_provider_post_flight_revocation_incomplete_probe_and_atomic_caps(tmp_path, tls_provider_server):
    from fyp_supervisor.providers import GEMINI_MODELS, GeminiInteractionsAdapter

    # 1. Model metadata & truncated `incomplete` response fail-closed check.
    assert GEMINI_MODELS["gemini-4-argon"]["thinking_levels"] == ["low", "medium", "high"]
    assert GEMINI_MODELS["gemini-3.8-flash"]["input_usd_per_1m"] == 0.75
    assert GEMINI_MODELS["gemini-3.8-flash"]["output_usd_per_1m"] == 3.75

    adapter = GeminiInteractionsAdapter()
    with pytest.raises(ProviderCallError) as trunc_err:
        adapter.parse_http_response(
            http_status=200,
            body=json.dumps(
                {
                    "id": "inter_trunc_1",
                    "status": "incomplete",
                    "steps": [{"type": "thought", "signature": "sig_123", "summary": [{"type": "text", "text": "thinking..."}]}],
                    "usage": {"total_input_tokens": 12, "total_output_tokens": 0, "total_thought_tokens": 16, "total_tokens": 28},
                }
            ).encode("utf-8"),
        )
    assert trunc_err.value.kind == "incomplete_response"

    db_file = tmp_path / "post_flight.sqlite"
    store = Store(db_file, isolated_secrets=True)
    owner = Caller(store.identity["user_id"], "direct_ui")
    providers = Providers(store, ssl_context=tls_provider_server["ssl_context"])
    try:
        prov = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="Post-Flight Key",
                api_key="AIzaSyPostFlightQuotaKey000111222333",
                endpoint_url=tls_provider_server["gemini_url"],
                billing_tier="paid",
                allowed_models=["gemini-3.8-flash", "gemini-3.5-flash-lite"],
                default_model="gemini-3.8-flash",
                daily_call_limit=50,
                daily_token_limit=100_000,
                daily_spend_usd_limit=5.0,
            ),
            allow_loopback_test=True,
        )

        # 2. `test_connection` sends `Api-Revision: 2026-05-20`, `max_output_tokens=128`, and model-appropriate minimal thinking_level.
        tls_provider_server["recorded"].clear()
        probe_38 = providers.test_connection(owner, prov["provider_id"], ProviderTestRequest(idempotency_key=_key(), model="gemini-3.8-flash"))
        assert probe_38["call"]["status"] == "succeeded"
        req_38 = tls_provider_server["recorded"][-1]
        assert req_38["headers"]["api-revision"] == "2026-05-20"
        assert req_38["body"]["generation_config"]["max_output_tokens"] == 128
        assert req_38["body"]["generation_config"]["thinking_level"] == "low"

        probe_35 = providers.test_connection(owner, prov["provider_id"], ProviderTestRequest(idempotency_key=_key(), model="gemini-3.5-flash-lite"))
        assert probe_35["call"]["status"] == "succeeded"
        req_35 = tls_provider_server["recorded"][-1]
        assert req_35["body"]["generation_config"]["thinking_level"] == "minimal"

        # 3. Post-flight revocation: if the grant is revoked in SQLite right before response commit
        #    (after the remote HTTP 200 response arrives), token/call/spend usage is STILL durably committed once!
        grant_post = _insert_test_grant(store, provider_id=prov["provider_id"], models=["gemini-3.8-flash"], max_calls=3)
        orig_transport = providers._transport_send

        def _transport_then_revoke(**kwargs):
            res = orig_transport(**kwargs)
            with store.transaction() as db:
                ts = now()
                db.execute("UPDATE grants SET revoked_at=? WHERE id=?", (ts, grant_post))
                db.execute("UPDATE external_grants SET revoked_at=?, revoke_reason='late_revoke' WHERE id=?", (ts, grant_post))
            return res

        providers._transport_send = _transport_then_revoke  # type: ignore[method-assign]
        try:
            with pytest.raises(ProviderCallError) as rev_exc:
                providers.invoke_authorized(
                    user_id=owner.user_id,
                    provider_id=prov["provider_id"],
                    grant_id=grant_post,
                    call_kind="turn",
                    payload=ProviderRequestPayload(
                        model="gemini-3.8-flash",
                        steps=[ProviderTurnStep(kind="user_input", text="Count my tokens even if revoked post-flight")],
                    ),
                    manifest_id="man_post_rev",
                    expected_outbound_inputs_sha256="e" * 64,
                )
            assert rev_exc.value.kind == "revoked"
        finally:
            providers._transport_send = orig_transport  # type: ignore[method-assign]

        ec_row = store.db.execute(
            "SELECT status, error_kind, http_status, outbound_sha256, input_tokens, output_tokens, total_tokens FROM external_calls WHERE grant_id=?",
            (grant_post,),
        ).fetchone()
        assert ec_row["status"] == "revoked"
        assert ec_row["error_kind"] == "revoked"
        assert ec_row["http_status"] == 200
        assert ec_row["outbound_sha256"] and ec_row["outbound_sha256"] != "e" * 64
        assert ec_row["total_tokens"] > 0

        g_after = store.db.execute("SELECT calls_used, input_tokens_used, output_tokens_used, spend_used_usd FROM external_grants WHERE id=?", (grant_post,)).fetchone()
        assert g_after["calls_used"] == 1
        assert g_after["input_tokens_used"] == ec_row["input_tokens"]
        assert g_after["output_tokens_used"] > 0
        assert g_after["spend_used_usd"] > 0.0

        # Usage totals incremented once for probe_38 (succeeded) + once for post-flight revoked (failed) = 2 calls on gemini-3.8-flash.
        u_row = store.db.execute(
            "SELECT calls_count, succeeded_count, failed_count FROM external_usage_totals WHERE provider_id=? AND model='gemini-3.8-flash'",
            (prov["provider_id"],),
        ).fetchone()
        assert (u_row["calls_count"], u_row["succeeded_count"], u_row["failed_count"]) == (2, 1, 1)

        # 4. Atomic grant token cap check inside `invoke_authorized` commits durable `status='denied'` + `policy.decision`.
        grant_tight = _insert_test_grant(store, provider_id=prov["provider_id"], models=["gemini-3.8-flash"], max_calls=2)
        with store.transaction() as db:
            db.execute("UPDATE external_grants SET max_output_tokens=64 WHERE id=?", (grant_tight,))
        with pytest.raises(PolicyDenied, match="max_output_tokens"):
            providers.invoke_authorized(
                user_id=owner.user_id,
                provider_id=prov["provider_id"],
                grant_id=grant_tight,
                call_kind="turn",
                payload=ProviderRequestPayload(
                    model="gemini-3.8-flash",
                    steps=[ProviderTurnStep(kind="user_input", text="Too large output cap")],
                    max_output_tokens=512,
                ),
                manifest_id="man_cap_race",
                expected_outbound_inputs_sha256="f" * 64,
            )
        denied_row = store.db.execute(
            "SELECT status, error_kind FROM external_calls WHERE grant_id=?",
            (grant_tight,),
        ).fetchone()
        assert denied_row is not None
        assert denied_row["status"] == "denied"
        assert denied_row["error_kind"] == "quota_exceeded"

        # 5. Per-message cancellation (`cancel_for_message`) only cancels the targeted message's call, not sibling calls on a shared grant.
        with providers._inflight_lock:
            providers._inflight["call_msg_1"] = {"grant_id": "shared_g", "message_id": "msg_1", "conn": None, "cancel_reason": None}
            providers._inflight["call_msg_2"] = {"grant_id": "shared_g", "message_id": "msg_2", "conn": None, "cancel_reason": None}
        try:
            assert providers.cancel_for_message("msg_1", reason="cancelled") == 1
            assert providers._inflight["call_msg_1"]["cancel_reason"] == "cancelled"
            assert providers._inflight["call_msg_2"]["cancel_reason"] is None
        finally:
            with providers._inflight_lock:
                providers._inflight.pop("call_msg_1", None)
                providers._inflight.pop("call_msg_2", None)
    finally:
        store.close()


def test_gemini_free_tier_limits_sync_zero_rpd_guard_and_aq_key_redaction(tmp_path, tls_provider_server):
    """Verifies FLG-072:
    1) `GEMINI_MODELS` free-tier RPM/TPM/RPD presets match the owner-recorded Free Tier snapshot
       (including `0` RPD for `gemini-4-argon` / `gemini-4-carbon`, `20` RPD for `gemini-3.8-flash` / `gemini-3.6-flash`,
       and `500` RPD for `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`).
    2) Saving a `free_quota` Gemini connection with `gemini-4-carbon` assigns `0` daily calls by default
       and fails closed (`0/0 RPD`) before opening any socket.
    3) `scan_for_secrets` and `redact_secrets` detect and scrub modern `AQ.<base64url>` Google API keys
       even before registration in `CredentialStore`."""
    from fyp_supervisor.providers import GEMINI_MODELS

    expected_presets = {
        "gemini-3.8-flash": (5, 250_000, 20),
        "gemini-3.6-flash": (5, 250_000, 20),
        "gemini-3.5-flash-lite": (15, 250_000, 500),
        "gemini-3.1-flash-lite": (15, 250_000, 500),
        "gemini-4-argon": (0, 0, 0),
        "gemini-4-carbon": (0, 0, 0),
    }
    for model_id, (rpm, tpm, rpd) in expected_presets.items():
        spec = GEMINI_MODELS[model_id]
        assert (spec["free_rpm_preset"], spec["free_tpm_preset"], spec["free_daily_calls_preset"]) == (rpm, tpm, rpd)

    limits_file = Path(__file__).resolve().parents[2] / "docs/development/evidence/gemini-free-tier-limits.json"
    if limits_file.is_file():
        recorded = json.loads(limits_file.read_text(encoding="utf-8"))["fyp_adapter_presets"]
        for model_id, (rpm, tpm, rpd) in expected_presets.items():
            assert recorded[model_id] == {"rpm": rpm, "tpm": tpm, "rpd": rpd}

    # Unconfigured modern `AQ.<50-char>` Google API key detection & redaction.
    synthetic_aq = "AQ." + "B501SyntheticModernGoogleKeyToken0123456789abc_XYZ"
    assert len(synthetic_aq) == 53
    findings = scan_for_secrets(f"Do not leak {synthetic_aq} into chat or context!")
    assert any(f["kind"] == "google_api_key" for f in findings)
    scrubbed = redact_secrets(f"Key={synthetic_aq}")
    assert synthetic_aq not in scrubbed
    assert "[REDACTED_SECRET]" in scrubbed

    # Zero-RPD Free Tier model fails closed before network socket.
    store = Store(tmp_path / "zero_rpd.sqlite", isolated_secrets=True)
    owner = Caller(store.identity["user_id"], "direct_ui")
    providers = Providers(store, ssl_context=tls_provider_server["ssl_context"])
    try:
        saved = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="Free Tier Zero-RPD Check",
                api_key=synthetic_aq,
                endpoint_url=tls_provider_server["gemini_url"],
                billing_tier="free_quota",
                allowed_models=["gemini-3.5-flash-lite", "gemini-4-carbon"],
                default_model="gemini-3.5-flash-lite",
            ),
            allow_loopback_test=True,
        )
        assert saved["model_daily_call_limits"]["gemini-3.5-flash-lite"] == 500
        assert saved["model_daily_call_limits"]["gemini-4-carbon"] == 0
        before_reqs = len(tls_provider_server["recorded"])
        with pytest.raises(PolicyDenied, match="0/0 RPD"):
            providers.test_connection(
                owner,
                saved["provider_id"],
                ProviderTestRequest(idempotency_key=_key(), model="gemini-4-carbon"),
            )
        assert len(tls_provider_server["recorded"]) == before_reqs
    finally:
        store.close()


