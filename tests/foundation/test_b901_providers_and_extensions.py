"""B901: Additional external-model provider adapter compatibility (`AnthropicMessagesAdapter`
alongside `GeminiInteractionsAdapter` and multi-tool `OpenAICompatibleAdapter`), SQLite v19
migration, provider-independent grants/manifests/cancellation/revocation/provenance, and
confined ACP harness + custom skill / tool-settings / custom-instructions compatibility,
sandbox isolation, cancellation, and in-flight revision pinning (`A09`).
"""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import ssl
import subprocess
import threading
import time
from typing import Any, Callable
import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    CreateMemoryFactRequest,
    CustomizationRollbackRequest,
    CustomizationUpdateRequest,
    ExportRequest,
    ExternalGrantCreateRequest,
    HarnessRun,
    HarnessTrace,
    ProviderSaveRequest,
    SessionTrace,
    WorkspaceRegisterRequest,
    identifier,
    now,
    strip_prefix,
)
from fyp_supervisor import fileworks, harness as harness_mod
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.credentials import CredentialStore
from fyp_supervisor.jobs import Jobs

ACP_WORKER_JS = Path(harness_mod.__file__).with_name("acp_worker.mjs")
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.providers import (
    OpenAICompatibleAdapter,
    ProviderRequestPayload,
    Providers,
    ProviderTurnStep,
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
    CHECKSUM_15,
    CHECKSUM_16,
    CHECKSUM_17,
    CHECKSUM_18,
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
    MIGRATION_15,
    MIGRATION_16,
    MIGRATION_17,
    MIGRATION_18,
    REBUILDS,
    SCHEMA_VERSION,
    Store,
)
from fyp_supervisor.traces import Traces
from fyp_supervisor.workspaces import Workspaces
from test_b401_tools import wait_for
from test_b405_customization_harness import ApiToolModel, SlowGateModel

CONFINED, WHY = fileworks.sandbox_status(force=True)
needs_sandbox = pytest.mark.skipif(not CONFINED, reason=f"System sandbox unavailable: {WHY}")


def _key(prefix: str = "b901") -> str:
    return f"{prefix}_{identifier().replace('-', '')}"


@pytest.fixture
def tls_multi_provider_b901(tmp_path):
    """Local TLS 1.3 multi-provider HTTPS server supporting Anthropic `/v1/messages`,
    Gemini `/v1beta/interactions`, and OpenAI-compatible `/v1/chat/completions`."""
    cert_path = tmp_path / "b901_server.pem"
    key_path = tmp_path / "b901_server.key"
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
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    lock = threading.Lock()
    requests_by_path: dict[str, list[dict[str, Any]]] = {}
    queues_by_path: dict[str, list[tuple[int, dict[str, Any], Callable[[], None] | None]]] = {}
    hold_next = {"path": None, "entered": threading.Event(), "release": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            hook = None
            with lock:
                requests_by_path.setdefault(self.path, []).append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                        "raw_text": raw.decode("utf-8"),
                    }
                )
                should_hold = hold_next["path"] == self.path
                if should_hold:
                    hold_next["path"] = None
                q = queues_by_path.get(self.path) or []
                if q:
                    status_code, payload, hook = q.pop(0)
                elif self.path == "/v1/messages":
                    status_code = 200
                    payload = {
                        "id": f"msg_b901_{len(requests_by_path[self.path])}",
                        "type": "message",
                        "role": "assistant",
                        "model": body.get("model", "claude-sonnet-4-5"),
                        "content": [{"type": "text", "text": "READY_OK from Anthropic Messages."}],
                        "stop_reason": "end_turn",
                        "usage": {
                            "input_tokens": 24,
                            "cache_creation_input_tokens": 0,
                            "cache_read_input_tokens": 6,
                            "output_tokens": 8,
                        },
                    }
                elif self.path == "/v1beta/interactions":
                    status_code = 200
                    payload = {
                        "id": f"inter_b901_{len(requests_by_path[self.path])}",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": "READY_OK from Gemini Interactions."}],
                            }
                        ],
                        "usage": {
                            "total_input_tokens": 20,
                            "total_output_tokens": 7,
                            "total_thought_tokens": 0,
                            "total_cached_tokens": 0,
                            "total_tokens": 27,
                        },
                    }
                else:
                    status_code = 200
                    payload = {
                        "id": f"chatcmpl_b901_{len(requests_by_path[self.path])}",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "READY_OK from OpenAI-compatible."},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 18, "completion_tokens": 6, "total_tokens": 24},
                    }

            if should_hold:
                hold_next["entered"].set()
                hold_next["release"].wait(timeout=10.0)

            encoded = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                self.wfile.flush()
            except BrokenPipeError:
                return
            if hook is not None:
                hook()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = srv_ctx.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    client_ctx = ssl.create_default_context(cafile=str(cert_path))
    client_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    try:
        yield {
            "base_url": f"https://127.0.0.1:{port}",
            "ssl_context": client_ctx,
            "requests": requests_by_path,
            "queues": queues_by_path,
            "hold_next": hold_next,
            "lock": lock,
        }
    finally:
        hold_next["release"].set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def test_b901_migration_19_preserves_existing_providers_grants_calls_and_enables_anthropic(tmp_path):
    """Verify SQLite v18 -> v19 table rebuild preserves all v18 provider/grant/call/usage
    records and FK integrity while enabling `provider_kind='anthropic'`."""
    assert SCHEMA_VERSION >= 19
    db_path = tmp_path / "upgrade_v18.sqlite"
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    v18_migrations = [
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
        (MIGRATION_15, CHECKSUM_15),
        (MIGRATION_16, CHECKSUM_16),
        (MIGRATION_17, CHECKSUM_17),
        (MIGRATION_18, CHECKSUM_18),
    ]
    for idx, (script, checksum) in enumerate(v18_migrations, start=1):
        rebuild = idx in (REBUILDS - {19})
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

    uid = identifier()
    mid = identifier()
    prov_id = identifier()
    cmd_id = identifier()
    grant_id = identifier()
    call_id = identifier()
    stamp = now()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO users VALUES (?)", (uid,))
    conn.execute("INSERT INTO machines VALUES (?,?)", (mid, uid))
    conn.executemany("INSERT INTO metadata VALUES (?,?)", [("user_id", uid), ("machine_id", mid)])
    conn.execute(
        """INSERT INTO external_providers VALUES (
           ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
        )""",
        (
            prov_id,
            uid,
            "gemini",
            "Existing Gemini v18",
            f"cred_{identifier()}",
            "memory_test",
            "0123456789abcdef",
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            "v1beta_interactions",
            "Google global",
            "store=false",
            0,
            "free_quota",
            30000,
            json.dumps(["gemini-3.5-flash-lite"]),
            "gemini-3.5-flash-lite",
            500,
            250000,
            0.0,
            json.dumps({"gemini-3.5-flash-lite": 500}),
            0,
            1,
            stamp,
            "passed",
            "OK",
            stamp,
            stamp,
        ),
    )
    conn.execute(
        "INSERT INTO external_usage_totals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (prov_id, "2026-11-15", "gemini-3.5-flash-lite", 2, 2, 0, 40, 14, 0, 0, 54, 0.0, stamp),
    )
    conn.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (cmd_id, uid, "idem_v18", "a" * 64, "direct_ui", stamp))
    conn.execute(
        "INSERT INTO grants VALUES (?,?,?,?,?,?,?,?,?,?)",
        (grant_id, uid, cmd_id, "turn_v18", "model.generate", "external_provider", stamp, stamp, None, 1),
    )
    conn.execute(
        """INSERT INTO external_grants VALUES (
           ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
        )""",
        (
            grant_id,
            uid,
            cmd_id,
            prov_id,
            "turn",
            "turn_v18",
            None,
            None,
            None,
            "v18 seed grant",
            json.dumps(["gemini-3.5-flash-lite"]),
            json.dumps(["shareable"]),
            0,
            0,
            0,
            0,
            1,
            1,
            4096,
            512,
            20,
            7,
            0.0,
            0.0,
            None,
            stamp,
            stamp,
            None,
            None,
            1,
        ),
    )
    conn.execute(
        """INSERT INTO external_calls VALUES (
           ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
        )""",
        (
            call_id,
            uid,
            None,
            None,
            None,
            None,
            cmd_id,
            grant_id,
            prov_id,
            "gemini",
            "gemini-3.5-flash-lite",
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            "Google global",
            0,
            "turn",
            None,
            "b" * 64,
            "succeeded",
            None,
            None,
            200,
            "inter_v18",
            20,
            7,
            0,
            0,
            27,
            0.0,
            12,
            30000,
            stamp,
            stamp,
            stamp,
        ),
    )
    # Confirm v18 rejected 'anthropic' before migration 19.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """INSERT INTO external_providers VALUES (
               ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
            )""",
            (
                identifier(),
                uid,
                "anthropic",
                "Blocked on v18",
                f"cred_{identifier()}",
                "memory_test",
                "fedcba9876543210",
                "https://api.anthropic.com/v1/messages",
                "2023-06-01",
                "Anthropic US",
                "stateless",
                0,
                "paid",
                30000,
                json.dumps(["claude-sonnet-4-5"]),
                "claude-sonnet-4-5",
                50,
                250000,
                5.0,
                "{}",
                0,
                1,
                None,
                None,
                None,
                stamp,
                stamp,
            ),
        )
    conn.execute("COMMIT")
    conn.close()

    # Open Store -> triggers MIGRATION_19 with pre-upgrade backup and FK check.
    store = Store(db_path, isolated_secrets=True)
    try:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
        backups = list(tmp_path.glob("upgrade_v18.sqlite.before-v19-*"))
        assert len(backups) == 1
        assert (backups[0].stat().st_mode & 0o777) == 0o600

        creds = CredentialStore(tmp_path, isolated=True)
        providers = Providers(store, credential_store=creds)
        owner = Caller(uid, "direct_ui")
        saved_ant = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key("mig19"),
                provider_kind="anthropic",
                display_name="Anthropic Claude v19",
                api_key="sk-ant-api03-SyntheticMigrationTestKey998877665544",
                billing_tier="paid",
                daily_spend_usd_limit=5.0,
            ),
        )
        assert saved_ant["provider_kind"] == "anthropic"
        assert saved_ant["default_model"] == "claude-sonnet-4-5"

        overview = providers.overview(uid)
        by_id = {p["provider_id"]: p for p in overview["providers"]}
        assert prov_id in by_id
        assert by_id[prov_id]["display_name"] == "Existing Gemini v18"
        assert any(c["call_id"] == call_id for c in overview["recent_calls"])
    finally:
        store.close()


def test_b901_anthropic_messages_wire_tool_loop_thinking_spend_cap_and_secret_hygiene(
    tmp_path, tls_multi_provider_b901
):
    """End-to-end B901 external provider compatibility proof across `AnthropicMessagesAdapter`
    and `GeminiInteractionsAdapter`:
    - `POST /v1/messages` wire contract (`x-api-key`, `anthropic-version: 2023-06-01`, top-level `system`,
      alternating `user`/`assistant` blocks, `thinking` + `signature` round-trip, `tool_use` -> `tool_result`).
    - Outbound SHA-256 manifest (`local_only` & `sk-ant-...` secret omission, tampered-manifest refusal).
    - `turn`, `job`, and `responsibility` grant scopes, `/external grant anthropic ...`, `invoke_child_call`
      recheck, mid-flight cancellation, `/mode local` revocation, paid spend-cap enforcement, provenance
      in `SessionTrace`/`MessageTrace`, and zero raw key leakage in SQLite/WAL/exports.
    """
    prof = tmp_path / "profile_ant"
    work_dir = tmp_path / "workspace_ant"
    (work_dir / "docs").mkdir(parents=True)
    (work_dir / "docs" / "architecture.txt").write_text("Subsystem code: AURORA-901\n", encoding="utf-8")

    local_model = ApiToolModel([("Local follow-up ran strictly on device.", [])], profile=prof)
    store = Store(prof / "canonical.sqlite", isolated_secrets=True)
    store.set_setting("personal_fact_extraction", "off")
    store.set_setting("assistant_tools", "read_only")
    creds = CredentialStore(prof, isolated=True)
    providers = Providers(store, credential_store=creds, ssl_context=tls_multi_provider_b901["ssl_context"])
    chats = Conversations(store, runtime=local_model, providers=providers)
    work = Workspaces(store, batch_size=64, reconcile_interval=3600)
    owner = Caller(store.identity["user_id"], "direct_ui")

    ant_secret = "sk-ant-api03-B901SyntheticSecretDoNotLeak112233445566"
    gem_secret = "AIzaSyB901SyntheticGeminiKey998877665544"

    app = create_app(store, "tok_b901", runtime=local_model, providers=providers)
    client = TestClient(app, base_url="http://127.0.0.1")
    client.__enter__()
    headers = {"Authorization": "Bearer tok_b901"}
    try:
        ant_prov = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key("save_ant"),
                provider_kind="anthropic",
                display_name="Anthropic Claude B901",
                api_key=ant_secret,
                endpoint_url=f"{tls_multi_provider_b901['base_url']}/v1/messages",
                billing_tier="paid",
                allowed_models=["claude-sonnet-4-5", "claude-haiku-4-5"],
                default_model="claude-sonnet-4-5",
                daily_call_limit=50,
                daily_token_limit=200_000,
                daily_spend_usd_limit=0.05,
                store_remote=False,
            ),
            allow_loopback_test=True,
        )
        gem_prov = providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key("save_gem"),
                provider_kind="gemini",
                display_name="Gemini B901",
                api_key=gem_secret,
                endpoint_url=f"{tls_multi_provider_b901['base_url']}/v1beta/interactions",
                billing_tier="free_quota",
                allowed_models=["gemini-3.5-flash-lite"],
                default_model="gemini-3.5-flash-lite",
            ),
            allow_loopback_test=True,
        )
        ant_id = ant_prov["provider_id"]
        gem_id = gem_prov["provider_id"]

        # 1. Connection test on Anthropic creates zero grants and sends exact Messages API headers.
        test_res = client.post(
            f"/v1/providers/{ant_id}/test",
            headers=headers,
            json={"idempotency_key": _key("test_ant"), "model": "claude-sonnet-4-5"},
        )
        assert test_res.status_code == 200, test_res.text
        assert test_res.json()["provider"]["last_test_status"] == "passed"
        assert client.get("/v1/external/grants", headers=headers).json()["grants"] == []

        ant_reqs = tls_multi_provider_b901["requests"]["/v1/messages"]
        assert len(ant_reqs) == 1
        probe_req = ant_reqs[0]
        assert probe_req["headers"]["x-api-key"] == ant_secret
        assert probe_req["headers"]["anthropic-version"] == "2023-06-01"
        assert "authorization" not in probe_req["headers"]
        assert probe_req["body"]["model"] == "claude-sonnet-4-5"
        assert probe_req["body"]["system"] == "Connectivity check. Reply with READY_OK only."
        assert probe_req["body"]["messages"] == [
            {"role": "user", "content": [{"type": "text", "text": "Reply with READY_OK only."}]}
        ]
        assert "thinking" not in probe_req["body"]  # minimal probe stays fast without extended budget

        # 2. Register workspace & create shareable + local_only facts to verify manifest filtering.
        reg = work.register(owner, WorkspaceRegisterRequest(name="B901Work", root_path=str(work_dir)))
        pid = reg["project_id"]
        for _ in range(300):
            work.step()
            cov = work.coverage(owner, pid)
            if cov["registration_state"] == "ready" and cov["scan_pending_count"] == 0:
                break
        docs_fid = next(
            strip_prefix(f["folder_id"], "folder")
            for f in cov["folders"]
            if f["relative_path"] == "docs" and f["status"] != "retired"
        )

        ok_fact = chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key("fact_ok"),
                text="Approved architecture context: release milestone M9.",
                category="decision",
                scope_type="folder",
                scope_id=docs_fid,
                project_id=pid,
                sensitivity="project_private",
                confirm_immediately=True,
            ),
        )
        local_fact = chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key("fact_local"),
                text="Private architecture vault serial LOCAL_ONLY_VAULT_PASSPHRASE_DO_NOT_SEND_9911",
                category="fact",
                scope_type="folder",
                scope_id=docs_fid,
                project_id=pid,
                sensitivity="local_only",
                confirm_immediately=True,
            ),
        )

        # Preview outbound manifest for Anthropic with tools enabled.
        preview_res = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": ant_id,
                "model": "claude-sonnet-4-5",
                "content": "Read docs/architecture.txt and report the subsystem code.",
                "project_id": pid,
                "folder_id": docs_fid,
                "enable_tools": True,
                "max_output_tokens": 2048,
            },
        )
        assert preview_res.status_code == 200, preview_res.text
        preview = preview_res.json()
        assert preview["provider_kind"] == "anthropic"
        assert preview["endpoint_host"] == "127.0.0.1"
        entry_sources = {e["source_id"] for e in preview["entries"]}
        assert ok_fact["fact_id"] in entry_sources
        assert local_fact["fact_id"] not in entry_sources
        assert any("local_only" in o["reason"] for o in preview["omitted_items"])
        assert "files_read" in preview["tools_offered"]

        # Tampered manifest SHA-256 fails closed with zero wire calls.
        bad_send = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key("bad_sha"),
                "provider_id": ant_id,
                "model": "claude-sonnet-4-5",
                "content": "Read docs/architecture.txt and report the subsystem code.",
                "expected_manifest_sha256": "0" * 64,
                "project_id": pid,
                "folder_id": docs_fid,
                "approve_one_turn": True,
                "enable_tools": True,
                "allow_tool_results": True,
                "max_calls": 2,
                "max_output_tokens": 2048,
                "wait": True,
            },
        )
        assert bad_send.status_code in (400, 403, 409)
        assert len(tls_multi_provider_b901["requests"]["/v1/messages"]) == 1

        # 3. Multi-round Anthropic tool use (`thinking` + `signature` + `tool_use` -> `tool_result`).
        with tls_multi_provider_b901["lock"]:
            tls_multi_provider_b901["queues"]["/v1/messages"] = [
                (
                    200,
                    {
                        "id": "msg_ant_round1",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "content": [
                            {
                                "type": "thinking",
                                "thinking": "Checking docs/architecture.txt via confined files_read.",
                                "signature": "sig_ant_round1_opaque",
                            },
                            {
                                "type": "tool_use",
                                "id": "toolu_01B901ReadArch",
                                "name": "files_read",
                                "input": {"path": "architecture.txt"},
                            },
                        ],
                        "stop_reason": "tool_use",
                        "usage": {"input_tokens": 120, "output_tokens": 45},
                    },
                    None,
                ),
                (
                    200,
                    {
                        "id": "msg_ant_round2",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "content": [
                            {
                                "type": "text",
                                "text": "The subsystem code in architecture.txt is AURORA-901.",
                            }
                        ],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 180, "cache_read_input_tokens": 60, "output_tokens": 22},
                    },
                    None,
                ),
            ]

        send_res = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key("send_ant"),
                "provider_id": ant_id,
                "model": "claude-sonnet-4-5",
                "content": "Read docs/architecture.txt and report the subsystem code.",
                "expected_manifest_sha256": preview["manifest_sha256"],
                "project_id": pid,
                "folder_id": docs_fid,
                "approve_one_turn": True,
                "enable_tools": True,
                "allow_tool_results": True,
                "max_calls": 2,
                "max_output_tokens": 2048,
                "wait": True,
            },
        )
        assert send_res.status_code == 202, send_res.text
        sent = send_res.json()
        assert sent["assistant_message"]["status"] == "complete"
        assert "AURORA-901" in sent["assistant_message"]["content"]

        # Verify wire requests 2 and 3 excluded local_only fact, sent Anthropic tool schemas,
        # and round-tripped the assistant's `thinking` signature + `tool_use` + user `tool_result`!
        assert len(ant_reqs) == 3
        round1_wire = ant_reqs[1]
        round2_wire = ant_reqs[2]
        assert "LOCAL_ONLY_VAULT_PASSPHRASE_DO_NOT_SEND_9911" not in round1_wire["raw_text"]
        assert "LOCAL_ONLY_VAULT_PASSPHRASE_DO_NOT_SEND_9911" not in round2_wire["raw_text"]
        assert any(t["name"] == "files_read" and "input_schema" in t for t in round1_wire["body"]["tools"])

        r2_msgs = round2_wire["body"]["messages"]
        assert [m["role"] for m in r2_msgs] == ["user", "assistant", "user"]
        assistant_blocks = r2_msgs[1]["content"]
        assert assistant_blocks[0] == {
            "type": "thinking",
            "thinking": "Checking docs/architecture.txt via confined files_read.",
            "signature": "sig_ant_round1_opaque",
        }
        assert assistant_blocks[1]["type"] == "tool_use"
        assert assistant_blocks[1]["id"] == "toolu_01B901ReadArch"
        user_result_blocks = r2_msgs[2]["content"]
        assert user_result_blocks[0]["type"] == "tool_result"
        assert user_result_blocks[0]["tool_use_id"] == "toolu_01B901ReadArch"
        assert "AURORA-901" in user_result_blocks[0]["content"]

        # Verify MessageTrace & SessionTrace provenance.
        conv_id = sent["conversation_id"]
        asst_id = sent["assistant_message"]["message_id"]
        msg_trace = client.get(f"/v1/traces/messages/{asst_id}", headers=headers).json()
        assert msg_trace["location"] == "external_provider"
        assert "Checking docs/architecture.txt" in (msg_trace["reasoning_text"] or "")
        assert len(msg_trace["external_calls"]) == 2
        assert all(c["provider_id"] == ant_id and c["provider_kind"] == "anthropic" for c in msg_trace["external_calls"])
        assert msg_trace["external_calls"][1]["cached_tokens"] == 60
        assert msg_trace["external_calls"][1]["estimated_cost_usd"] > 0

        # Subsequent ordinary chat turn in the SAME conversation stays 100% local (A11).
        local_turn = client.post(
            "/v1/messages",
            headers=headers,
            json={"idempotency_key": _key("local_next"), "conversation_id": conv_id, "content": "Summarize locally."},
        )
        assert local_turn.status_code == 202
        local_asst_id = local_turn.json()["assistant_message"]["message_id"]
        wait_for(
            lambda: next(
                m
                for m in client.get(f"/v1/conversations/{conv_id}", headers=headers).json()["messages"]
                if m["message_id"] == local_asst_id
            ),
            lambda m: m["status"] == "complete",
            15,
        )
        assert len(tls_multi_provider_b901["requests"]["/v1/messages"]) == 3

        # 4. `/external grant --scope turn --provider anthropic ...` slash command + `job` and `responsibility` scopes + child-call recheck.
        slash_res = client.post(
            "/v1/external/commands",
            headers=headers,
            json={
                "idempotency_key": _key("slash_ant"),
                "command_text": "/external grant --scope turn --provider anthropic --model claude-haiku-4-5 --max-calls 2 --minutes 15",
                "conversation_id": conv_id,
            },
        )
        assert slash_res.status_code == 200, slash_res.text
        assert slash_res.json()["grant"]["provider_kind"] == "anthropic"

        resp_http = client.post(
            "/v1/agents",
            headers=headers,
            json={
                "idempotency_key": _key("resp_ant"),
                "name": "Anthropic Review Responsibility",
                "objective": "Bounded external review",
                "trigger_config": {"run_on_start": False},
            },
        )
        assert resp_http.status_code == 201, resp_http.text
        resp_rec = resp_http.json()
        resp_id = resp_rec["responsibility_id"]
        parent_sid = client.get(f"/v1/conversations/{conv_id}", headers=headers).json()["conversation"]["session_id"]

        no_child_grant = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key("grant_no_child"),
                provider_id=ant_id,
                scope_type="responsibility",
                scope_id=resp_id,
                allowed_models=["claude-haiku-4-5"],
                max_calls=2,
                allow_child_calls=False,
            ),
        )
        with pytest.raises(PolicyDenied, match="child"):
            chats.external_dispatcher.invoke_child_call(
                owner,
                grant_id=no_child_grant["grant_id"],
                provider_id=ant_id,
                model="claude-haiku-4-5",
                prompt_text="Child summary check",
                parent_session_id=parent_sid,
                expected_scope_type="responsibility",
                expected_scope_id=resp_id,
            )

        child_grant_ant = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key("grant_child_ant"),
                provider_id=ant_id,
                scope_type="responsibility",
                scope_id=resp_id,
                allowed_models=["claude-haiku-4-5"],
                max_calls=2,
                allow_child_calls=True,
            ),
        )
        child_grant_gem = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key("grant_child_gem"),
                provider_id=gem_id,
                scope_type="job",
                scope_id="job_b901_check",
                allowed_models=["gemini-3.5-flash-lite"],
                max_calls=1,
                allow_child_calls=True,
            ),
        )
        ant_child = chats.external_dispatcher.invoke_child_call(
            owner,
            grant_id=child_grant_ant["grant_id"],
            provider_id=ant_id,
            model="claude-haiku-4-5",
            prompt_text="Reply READY_OK",
            parent_session_id=parent_sid,
            expected_scope_type="responsibility",
            expected_scope_id=resp_id,
        )
        gem_child = chats.external_dispatcher.invoke_child_call(
            owner,
            grant_id=child_grant_gem["grant_id"],
            provider_id=gem_id,
            model="gemini-3.5-flash-lite",
            prompt_text="Reply READY_OK",
            parent_session_id=parent_sid,
            expected_scope_type="job",
            expected_scope_id="job_b901_check",
        )
        assert "READY_OK" in ant_child["text"]
        assert "READY_OK" in gem_child["text"]

        # 5. Mid-flight `/mode local` revocation aborts an in-flight Anthropic socket immediately.
        prev_hold = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": ant_id,
                "model": "claude-haiku-4-5",
                "content": "Long synthesis to revoke mid-flight.",
            },
        ).json()
        hold = tls_multi_provider_b901["hold_next"]
        hold["entered"].clear()
        hold["release"].clear()
        with tls_multi_provider_b901["lock"]:
            hold["path"] = "/v1/messages"

        inflight_send = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key("send_hold"),
                "provider_id": ant_id,
                "model": "claude-haiku-4-5",
                "content": "Long synthesis to revoke mid-flight.",
                "expected_manifest_sha256": prev_hold["manifest_sha256"],
                "approve_one_turn": True,
                "wait": False,
            },
        )
        assert inflight_send.status_code == 202
        held_conv = inflight_send.json()["conversation_id"]
        held_msg = inflight_send.json()["assistant_message"]["message_id"]
        assert hold["entered"].wait(timeout=5.0)

        rev_res = client.post(
            "/v1/external/commands",
            headers=headers,
            json={"idempotency_key": _key("mode_local"), "command_text": "/mode local --strict"},
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["strict_local"] is True
        assert rev_res.json()["cancelled_inflight_calls"] >= 1
        hold["release"].set()

        wait_for(
            lambda: next(
                m
                for m in client.get(f"/v1/conversations/{held_conv}", headers=headers).json()["messages"]
                if m["message_id"] == held_msg
            ),
            lambda m: m["status"] in ("cancelled", "failed"),
            15,
        )

        # Re-enable on_request and prove daily_spend_usd_limit stops paid calls cleanly without key rotation.
        store.set_setting("source_access", "on_request")
        providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key("tight_spend"),
                provider_id=ant_id,
                provider_kind="anthropic",
                display_name="Anthropic Claude B901",
                endpoint_url=f"{tls_multi_provider_b901['base_url']}/v1/messages",
                billing_tier="paid",
                allowed_models=["claude-sonnet-4-5", "claude-haiku-4-5"],
                default_model="claude-sonnet-4-5",
                daily_call_limit=50,
                daily_token_limit=200_000,
                daily_spend_usd_limit=0.0001,  # already exceeded by earlier paid calls
            ),
            allow_loopback_test=True,
        )
        spend_blocked = client.post(
            f"/v1/providers/{ant_id}/test",
            headers=headers,
            json={"idempotency_key": _key("test_spend_cap"), "model": "claude-sonnet-4-5"},
        )
        assert spend_blocked.status_code == 403
        assert "spend limit" in spend_blocked.text.lower()

        # 6. Zero raw secret bytes in SQLite, WAL, or portable export.
        exp_dir = tmp_path / "exports_b901"
        exp_dir.mkdir(parents=True, exist_ok=True)
        exp_http = client.post("/v1/data/export", headers=headers, json={"directory": str(exp_dir)})
        assert exp_http.status_code == 201, exp_http.text
        exp_info = exp_http.json()
        exp_path = Path(exp_info["path"])
        for candidate in [prof / "canonical.sqlite", prof / "canonical.sqlite-wal", exp_path]:
            if candidate.exists():
                raw_bytes = candidate.read_bytes()
                assert ant_secret.encode("utf-8") not in raw_bytes
                assert gem_secret.encode("utf-8") not in raw_bytes
    finally:
        client.__exit__(None, None, None)
        work.close()
        chats.close()
        store.close()


def test_b901_openai_compatible_coalesces_parallel_tool_calls_in_single_assistant_turn():
    """Verify `OpenAICompatibleAdapter` coalesces consecutive `function_call` steps into a
    single `assistant` message with `tool_calls` and parses `cached_tokens` + `reasoning_content`."""
    adapter = OpenAICompatibleAdapter()
    raw_resp = json.dumps(
        {
            "id": "chatcmpl_multi",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Checking two files.",
                        "reasoning_content": "Need both alpha and beta.",
                        "tool_calls": [
                            {
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "workspace_read", "arguments": '{"path":"a.txt"}'},
                            },
                            {
                                "id": "call_b",
                                "type": "function",
                                "function": {"name": "workspace_read", "arguments": '{"path":"b.txt"}'},
                            },
                        ],
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 50,
                "completion_tokens": 20,
                "total_tokens": 70,
                "prompt_tokens_details": {"cached_tokens": 16},
                "completion_tokens_details": {"reasoning_tokens": 8},
            },
        }
    ).encode("utf-8")

    parsed = adapter.parse_http_response(http_status=200, body=raw_resp)
    assert parsed.status == "requires_action"
    assert len(parsed.tool_calls) == 2
    assert parsed.thought_summary == "Need both alpha and beta."
    assert parsed.cached_tokens == 16
    assert parsed.thought_tokens == 8

    follow_steps = [
        ProviderTurnStep(kind="user_input", text="Read both files."),
        *parsed.raw_model_steps,
        ProviderTurnStep(kind="function_result", call_id="call_a", tool_name="workspace_read", text="A_CONTENT"),
        ProviderTurnStep(kind="function_result", call_id="call_b", tool_name="workspace_read", text="B_CONTENT"),
    ]
    _, req_bytes = adapter.build_http_request(
        endpoint_url="https://api.openai.com/v1/chat/completions",
        api_key="sk-proj-synthetic-openai",
        payload=ProviderRequestPayload(model="gpt-4.1-mini", steps=follow_steps),
    )
    wire = json.loads(req_bytes.decode("utf-8"))
    roles = [m["role"] for m in wire["messages"]]
    assert roles == ["user", "assistant", "tool", "tool"]
    assert wire["messages"][1]["content"] == "Checking two files."
    assert [tc["id"] for tc in wire["messages"][1]["tool_calls"]] == ["call_a", "call_b"]


@needs_sandbox
def test_b901_confined_acp_harness_custom_skill_tool_settings_cancellation_and_revision_pinning(tmp_path):
    """Verify delegated ACP harness (`acp_worker.mjs` inside `bwrap --unshare-all`) + custom skill /
    tool-settings / custom-instructions compatibility:
    1. Active skill with `restrict_to_allowed_tools=True` permits `files.read` while refusing
       `time.now` even when `tool.observe` is granted on the harness run; ACP events are imported
       into `HarnessTrace` and `SessionTrace`.
    2. `mcpServers`, `additionalDirectories`, and `host/external.*` RPC methods fail closed inside
       `acp_worker.mjs`.
    3. Mid-run `rollback` (`A09` in-flight revision pinning) keeps an already-started ACP run pinned
       to its starting customization revision while subsequent runs pick up the rolled-back revision,
       and mid-run cancellation terminates the confined worker cleanly.
    """
    prof = tmp_path / "profile_acp"
    work_dir = tmp_path / "workspace_acp"
    (work_dir / "notes").mkdir(parents=True)
    (work_dir / "notes" / "spec.md").write_text("Extension marker: HARNESS-901-OK\n", encoding="utf-8")

    # Scripted model for Run 1 (skill restriction check): proposes files_read + time_now, then finishes.
    scripted_model = SlowGateModel(
        [
            (
                "",
                [
                    {"type": "function", "function": {"name": "files_read", "arguments": {"path": "spec.md"}}},
                    {"type": "function", "function": {"name": "time_now", "arguments": {}}},
                ],
            ),
            ("Spec verified via ACP: HARNESS-901-OK.", []),
            # Run 2 (in-flight revision pinning check during rollback):
            ("Pinned run completed on rev_skill.", []),
            # Run 3 (post-rollback run):
            ("Post-rollback run completed.", []),
            # Run 4 (mid-run cancellation check):
            ("Should be cancelled before finishing.", []),
        ],
        profile=prof,
    )
    # Release immediately for Run 1.
    scripted_model.release.set()

    store = Store(prof / "canonical.sqlite", isolated_secrets=True)
    chats = Conversations(store, runtime=scripted_model)
    jobs = Jobs(store, customizations=chats.customizations, arbitrator=chats.arbitrator)
    jobs.start()
    traces = Traces(store, chats)
    work = Workspaces(store, batch_size=64, reconcile_interval=3600)
    owner = Caller(store.identity["user_id"], "direct_ui")

    reg = work.register(owner, WorkspaceRegisterRequest(name="ACP901", root_path=str(work_dir)))
    pid = reg["project_id"]
    for _ in range(300):
        work.step()
        cov = work.coverage(owner, pid)
        if cov["registration_state"] == "ready" and cov["scan_pending_count"] == 0:
            break
    notes_fid = next(
        strip_prefix(f["folder_id"], "folder")
        for f in cov["folders"]
        if f["relative_path"] == "notes" and f["status"] != "retired"
    )

    app = create_app(store, "tok_acp901", runtime=scripted_model)
    client = TestClient(app, base_url="http://127.0.0.1")
    client.__enter__()
    headers = {"Authorization": "Bearer tok_acp901"}
    try:
        assert client.post("/v1/settings", headers=headers, json={"assistant_tools": "read_only", "tool_routing": "auto"}).status_code == 200
        initial_state = client.get("/v1/customizations", headers=headers).json()
        rev_initial = initial_state["current"]["revision_number"]
        builtin_skills = initial_state["current"]["skills"]

        # Save custom instructions + tightened tool_settings + restrictive custom skill.
        upd = chats.customizations.update(
            owner,
            CustomizationUpdateRequest(
                idempotency_key=_key("cust_skill"),
                summary="B901 spec_reader skill + tightened timeout",
                custom_instructions="Always cite the exact marker from spec.md.",
                tool_settings={
                    "files.read": {"enabled": True, "timeout_ms": 5000},
                },
                skills=[
                    *builtin_skills,
                    {
                        "id": "spec_reader",
                        "name": "Spec Reader",
                        "description": "Reads workspace files without calling time or personal tools.",
                        "instructions": "Focus strictly on workspace files in the granted folder.",
                        "allowed_tools": ["files.read", "files.search"],
                        "restrict_to_allowed_tools": True,
                        "enabled": True,
                    },
                ],
            ),
        )
        rev_skill = upd["current"]["revision_number"]
        sha_skill = upd["current"]["effective_sha256"]
        assert rev_skill > rev_initial

        # 1. Run confined ACP harness: files.read succeeds; time.now is blocked by active skill!
        run1 = client.post(
            "/v1/harness/runs",
            headers=headers,
            json={
                "idempotency_key": _key("acp_run1"),
                "prompt": "Read spec.md and check time.",
                "project_id": pid,
                "folder_id": notes_fid,
                "skill_id": "spec_reader",
                "allow_tools": True,
                "background": False,
            },
        )
        assert run1.status_code == 202, run1.text
        run1_id = run1.json()["run_id"]
        r1 = wait_for(
            lambda: client.get(f"/v1/harness/runs/{run1_id}", headers=headers).json(),
            lambda r: r["status"] in ("completed", "failed", "cancelled"),
            20,
        )
        HarnessRun.model_validate(r1, strict=False)
        assert r1["status"] == "completed", r1
        assert "HARNESS-901-OK" in r1["response_text"]
        assert r1["customization_revision"] == rev_skill
        assert r1["customization_sha256"] == sha_skill

        htrace = HarnessTrace.model_validate(
            client.get(f"/v1/traces/harness/{run1_id}", headers=headers).json(),
            strict=False,
        ).model_dump(mode="json")
        kinds = [e["kind"] for e in htrace["events"]]
        assert "harness.started" in kinds
        assert "acp.usage_update" in kinds
        assert "acp.tool_call" in kinds
        assert "acp.tool_call_update" in kinds
        assert "acp.message_chunk" in kinds
        assert "harness.completed" in kinds
        by_tool = {tc["tool"]: tc for tc in htrace["tool_calls"]}
        assert by_tool["files.read"]["status"] == "succeeded"
        assert by_tool["time.now"]["status"] in ("denied", "failed")

        strace = SessionTrace.model_validate(
            client.get(f"/v1/traces/sessions/{r1['session_id']}", headers=headers).json(),
            strict=False,
        ).model_dump(mode="json")
        assert any(i["kind"] == "harness_run" and i["id"] == run1_id for i in strace["items"])

        # 2. Direct protocol check on `acp_worker.mjs` inside `bwrap --unshare-all`:
        #    `mcpServers`, `additionalDirectories`, and `host/external.*` are rejected fail-closed.
        acp_proc = harness_mod._AcpProcess()
        try:
            init_res = acp_proc.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=10.0)
            assert init_res["protocolVersion"] == 1
            with pytest.raises(ValueError, match="-32602"):
                acp_proc.call("session/new", {"cwd": "/workspace", "mcpServers": [{"name": "rogue"}]}, timeout=10.0)
            with pytest.raises(ValueError, match="-32602"):
                acp_proc.call(
                    "session/new",
                    {"cwd": "/workspace", "mcpServers": [], "additionalDirectories": ["/etc"]},
                    timeout=10.0,
                )
            with pytest.raises(ValueError, match="-32601"):
                acp_proc.call("host/external.invoke", {}, timeout=10.0)
        finally:
            acp_proc.close()

        # 3. In-flight revision pinning (`A09`) across mid-run `rollback`:
        scripted_model.entered.clear()
        scripted_model.release.clear()
        run2 = client.post(
            "/v1/harness/runs",
            headers=headers,
            json={
                "idempotency_key": _key("acp_run2_pin"),
                "prompt": "Verify in-flight revision pinning.",
                "project_id": pid,
                "folder_id": notes_fid,
                "allow_tools": False,
                "background": False,
            },
        )
        assert run2.status_code == 202
        run2_id = run2.json()["run_id"]
        assert scripted_model.entered.wait(timeout=10.0)

        # Roll back customizations to rev_initial WHILE run2 is in flight!
        rolled = chats.customizations.rollback(
            owner,
            CustomizationRollbackRequest(
                idempotency_key=_key("cust_rb"),
                target_revision=rev_initial,
            ),
        )
        rev_after_rb = rolled["current"]["revision_number"]
        sha_after_rb = rolled["current"]["effective_sha256"]
        assert rev_after_rb > rev_skill
        assert rolled["current"]["active_skills"] == []

        scripted_model.release.set()
        r2 = wait_for(
            lambda: client.get(f"/v1/harness/runs/{run2_id}", headers=headers).json(),
            lambda r: r["status"] == "completed",
            15,
        )
        assert r2["customization_revision"] == rev_skill
        assert r2["customization_sha256"] == sha_skill

        # Next run picks up the rolled-back revision!
        run3 = client.post(
            "/v1/harness/runs",
            headers=headers,
            json={
                "idempotency_key": _key("acp_run3_post_rb"),
                "prompt": "Run after rollback.",
                "project_id": pid,
                "folder_id": notes_fid,
                "allow_tools": False,
                "background": False,
            },
        ).json()
        r3 = wait_for(
            lambda: client.get(f"/v1/harness/runs/{run3['run_id']}", headers=headers).json(),
            lambda r: r["status"] == "completed",
            15,
        )
        assert r3["customization_revision"] == rev_after_rb
        assert r3["customization_sha256"] == sha_after_rb

        # 4. Mid-run cancellation terminates confined worker cleanly.
        scripted_model.entered.clear()
        scripted_model.release.clear()
        run4 = client.post(
            "/v1/harness/runs",
            headers=headers,
            json={
                "idempotency_key": _key("acp_run4_cancel"),
                "prompt": "Cancel me mid-run.",
                "project_id": pid,
                "folder_id": notes_fid,
                "allow_tools": False,
                "background": False,
            },
        ).json()
        assert scripted_model.entered.wait(timeout=10.0)
        cancel_res = client.post(f"/v1/harness/runs/{run4['run_id']}/cancel", headers=headers)
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] in ("cancel_requested", "cancelled")
        scripted_model.release.set()
        r4 = wait_for(
            lambda: client.get(f"/v1/harness/runs/{run4['run_id']}", headers=headers).json(),
            lambda r: r["status"] == "cancelled",
            15,
        )
        assert r4["status"] == "cancelled"
    finally:
        scripted_model.release.set()
        client.__exit__(None, None, None)
        jobs.close()
        work.close()
        chats.close()
        store.close()
