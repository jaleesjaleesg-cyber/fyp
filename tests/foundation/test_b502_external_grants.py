"""B502: manual external commands (`/external ...`, `/mode local`), scoped
`turn`/`job`/`responsibility` grants with concrete scope isolation, model allowlists,
expiry, call/token/spend caps, continuation gates, prompt-injection denial, and
mid-flight revocation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import subprocess
import threading
import time
import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    AttachmentHint,
    ExternalCommandRequest,
    ExternalGrantCreateRequest,
    ExternalGrantRevokeRequest,
    HistoryFolderRequest,
    HistoryProjectRequest,
    ProviderSaveRequest,
    SendMessage,
    identifier,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.credentials import CredentialStore
from fyp_supervisor.external import ExternalGrants, is_external_slash_command, parse_external_command
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.providers import ProviderCallError, ProviderRequestPayload, ProviderTurnStep, Providers
from fyp_supervisor.routing import MissingCapabilityError, check_missing_capabilities
from fyp_supervisor.store import Store


def _key() -> str:
    return "k_" + identifier().replace("-", "")


@pytest.fixture
def tls_slow_gemini(tmp_path):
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
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    entered = threading.Event()
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            entered.set()
            release.wait(timeout=8.0)
            resp = json.dumps(
                {
                    "id": "inter_slow_502",
                    "status": "completed",
                    "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Delayed external answer."}]}],
                    "usage": {"total_input_tokens": 12, "total_output_tokens": 5, "total_tokens": 17},
                }
            ).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            except OSError:
                return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    client_ctx = ssl.create_default_context(cafile=str(cert_path))
    port = server.server_address[1]
    try:
        yield {
            "endpoint_url": f"https://127.0.0.1:{port}/v1beta/interactions",
            "ssl_context": client_ctx,
            "entered": entered,
            "release": release,
        }
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _setup_store_and_provider(tmp_path: Path, *, endpoint_url: str | None = None, tls_server=None):
    store = Store(tmp_path / "profile" / "canonical.sqlite", isolated_secrets=True)
    creds = CredentialStore(store.path.parent, isolated=True)
    providers = Providers(
        store,
        credential_store=creds,
        ssl_context=tls_server["ssl_context"] if tls_server else None,
    )
    owner = Caller(store.identity["user_id"], "direct_ui")
    saved = providers.save_provider(
        owner,
        ProviderSaveRequest(
            idempotency_key=_key(),
            provider_kind="gemini",
            display_name="Gemini Primary",
            api_key="AIzaSyB502UnitTestSyntheticKey99887766",
            endpoint_url=endpoint_url,
            allowed_models=["gemini-3.5-flash-lite", "gemini-3.8-flash"],
            default_model="gemini-3.5-flash-lite",
        ),
        allow_loopback_test=bool(tls_server),
    )
    return store, providers, owner, saved


def test_b502_saved_connection_and_capability_suggestion_create_zero_grants(tmp_path):
    store, providers, owner, saved = _setup_store_and_provider(tmp_path)
    try:
        grants_mgr = ExternalGrants(store, providers)
        # 1. Saving a provider creates zero rows in `grants` and `external_grants`.
        assert store.db.execute("SELECT count(*) FROM grants WHERE location='external_provider'").fetchone()[0] == 0
        assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0
        assert grants_mgr.overview(owner.user_id)["grants"] == []

        # 2. A local model capability gap (`missing_capability` for image attachment) suggests local/explicit routes
        #    without minting any external grant or opening any socket.
        with pytest.raises(MissingCapabilityError) as exc_info:
            check_missing_capabilities(
                store,
                None,
                "Describe this diagram",
                attachments=[{"kind": "image", "name": "diagram.png", "media_type": "image/png", "byte_size": 4096}],
                model_name="qwen3:1.7b",
            )
        assert "no external service is called" in str(exc_info.value).lower()
        assert "explicit /external permission" in str(exc_info.value).lower()
        assert store.db.execute("SELECT count(*) FROM grants WHERE location='external_provider'").fetchone()[0] == 0
        assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0

        # 3. Direct evaluation without a grant always denies.
        ok, reason, view = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=None,
            expected_scope_type="turn",
            expected_scope_id="turn_abc",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
        )
        assert ok is False
        assert view is None
        assert "no external permission grant" in reason.lower()
    finally:
        store.close()


def test_b502_slash_command_parser_validation_and_secret_rejection(tmp_path):
    store, providers, owner, saved = _setup_store_and_provider(tmp_path)
    try:
        grants_mgr = ExternalGrants(store, providers)
        conv = Conversations(store, runtime=None, providers=providers)
        proj = conv.history.project(owner, "Robotics")
        folder = conv.history.folder(owner, proj["project_id"], "firmware")

        assert is_external_slash_command("/mode local") is True
        assert is_external_slash_command("  /external run --model gemini-3.5-flash-lite  ") is True
        assert is_external_slash_command("Explain /external commands to me") is False

        # Valid `/external run` with project/folder/model/scope/limits
        cmd_res = grants_mgr.execute_command(
            owner,
            ExternalCommandRequest(
                idempotency_key=_key(),
                command_text=(
                    '/external run --provider "Gemini Primary" --model gemini-3.8-flash '
                    '--project Robotics --folder firmware --scope responsibility --scope-id resp_fw_audit '
                    '--minutes 30 --max-calls 3 --max-input-tokens 8192 --max-output-tokens 1024 '
                    '--allow-tools --allow-retries --task "Audit motor controller loop"'
                ),
            ),
        )
        assert cmd_res["action"] == "grant_issued"
        grant = cmd_res["grant"]
        assert grant["scope_type"] == "responsibility"
        assert grant["scope_id"] == "resp_fw_audit"
        assert grant["project_id"] == proj["project_id"]
        assert grant["folder_id"] == folder["folder_id"]
        assert grant["allowed_models"] == ["gemini-3.8-flash"]
        assert grant["max_calls"] == 3
        assert grant["allow_tool_results"] is True
        assert grant["allow_retries"] is True
        assert grant["allow_child_calls"] is False

        # Reject credential flags and pasted API keys BEFORE persisting anything
        before_cmds = store.db.execute("SELECT count(*) FROM commands").fetchone()[0]
        with pytest.raises(ValueError, match="Credentials are never accepted"):
            parse_external_command("/external run --api-key something")
        with pytest.raises(ValueError, match="Credentials are never accepted"):
            grants_mgr.execute_command(
                owner,
                ExternalCommandRequest(
                    idempotency_key=_key(),
                    command_text="/external run --task 'Use key AIzaSyB502UnitTestSyntheticKey99887766 now'",
                ),
            )
        assert store.db.execute("SELECT count(*) FROM commands").fetchone()[0] == before_cmds

        # Reject wildcard scopes, missing job/responsibility IDs, bad quotes, unknown flags
        for bad_cmd in (
            "/external grant --scope job --scope-id '*'",
            "/external grant --scope responsibility",
            "/external grant --minutes 0",
            "/external grant --max-calls 999",
            "/external unknown-sub",
            "/mode cloud",
            "/external grant --task 'unclosed quote",
        ):
            with pytest.raises(ValueError):
                grants_mgr.execute_command(
                    owner,
                    ExternalCommandRequest(idempotency_key=_key(), command_text=bad_cmd),
                )

        # Submitting `/external ...` or `/mode local` to the local chat endpoint (`Conversations.send`) is deterministically refused
        with pytest.raises(ValueError, match="/v1/external/commands"):
            conv.send(owner, SendMessage(idempotency_key=_key(), content="/mode local"))
        with pytest.raises(ValueError, match="/v1/external/commands"):
            conv.send(owner, SendMessage(idempotency_key=_key(), content="/external grant --model gemini-3.5-flash-lite"))
    finally:
        store.close()


def test_b502_scope_isolation_allowlists_limits_expiry_and_continuation_gates(tmp_path):
    store, providers, owner, saved = _setup_store_and_provider(tmp_path)
    try:
        grants_mgr = ExternalGrants(store, providers)
        manifest_hash = "b" * 64

        turn_grant = grants_mgr.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=saved["provider_id"],
                scope_type="turn",
                scope_id="turn_001",
                allowed_models=["gemini-3.5-flash-lite"],
                minutes=5,
                max_calls=1,
                max_input_tokens=500,
                max_output_tokens=200,
                max_spend_usd=0.05,
                approved_manifest_sha256=manifest_hash,
            ),
        )
        gid = turn_grant["grant_id"]

        # 1. Exact scope + model + manifest passes
        ok, _, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            call_kind="turn",
            estimated_input_tokens=120,
            requested_output_tokens=128,
            manifest_sha256=manifest_hash,
            sensitivities=("project_private",),
        )
        assert ok is True

        # 2. Scope mismatch (different turn ID or job/responsibility) fails
        for wrong_type, wrong_id in (("turn", "turn_002"), ("job", "turn_001"), ("responsibility", "resp_1")):
            ok2, reason2, _ = grants_mgr.evaluate_grant(
                store.db,
                user_id=owner.user_id,
                grant_id=gid,
                expected_scope_type=wrong_type,
                expected_scope_id=wrong_id,
                provider_id=saved["provider_id"],
                model="gemini-3.5-flash-lite",
                manifest_sha256=manifest_hash,
            )
            assert ok2 is False
            assert "scope mismatch" in reason2.lower()

        # 3. Model not in grant allowlist fails (even though provider allows gemini-3.8-flash)
        ok_model, reason_model, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.8-flash",
            manifest_sha256=manifest_hash,
        )
        assert ok_model is False
        assert "model allowlist" in reason_model.lower()

        # 4. Tampered manifest hash fails
        ok_man, reason_man, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            requested_output_tokens=128,
            manifest_sha256="c" * 64,
        )
        assert ok_man is False
        assert "manifest" in reason_man.lower()

        # 5. Tool continuation, retry, child call, local_only, and secret all denied by default
        for kind in ("tool_continuation", "retry", "child_call"):
            ok_k, _, _ = grants_mgr.evaluate_grant(
                store.db,
                user_id=owner.user_id,
                grant_id=gid,
                expected_scope_type="turn",
                expected_scope_id="turn_001",
                provider_id=saved["provider_id"],
                model="gemini-3.5-flash-lite",
                call_kind=kind,
                requested_output_tokens=128,
                manifest_sha256=manifest_hash,
            )
            assert ok_k is False

        ok_lo, _, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            requested_output_tokens=128,
            manifest_sha256=manifest_hash,
            sensitivities=("local_only",),
        )
        assert ok_lo is False

        ok_sec, reason_sec, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            requested_output_tokens=128,
            manifest_sha256=manifest_hash,
            sensitivities=("secret",),
        )
        assert ok_sec is False
        assert "secret" in reason_sec.lower()

        # 6. Token budgets and expiry enforced
        ok_tok, _, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            estimated_input_tokens=600,
            requested_output_tokens=128,
            manifest_sha256=manifest_hash,
        )
        assert ok_tok is False

        future = datetime.now(timezone.utc) + timedelta(minutes=10)
        ok_exp, reason_exp, _ = grants_mgr.evaluate_grant(
            store.db,
            user_id=owner.user_id,
            grant_id=gid,
            expected_scope_type="turn",
            expected_scope_id="turn_001",
            provider_id=saved["provider_id"],
            model="gemini-3.5-flash-lite",
            requested_output_tokens=128,
            manifest_sha256=manifest_hash,
            at=future,
        )
        assert ok_exp is False
        assert "expired" in reason_exp.lower()
    finally:
        store.close()


def test_b502_untrusted_callers_and_prompt_injection_denied(tmp_path):
    store, providers, owner, saved = _setup_store_and_provider(tmp_path)
    try:
        grants_mgr = ExternalGrants(store, providers)
        legit = grants_mgr.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=saved["provider_id"],
                scope_type="turn",
                scope_id="turn_legit",
            ),
        )
        for bad_caller in (
            Caller(owner.user_id, "model"),
            Caller(owner.user_id, "tool_result"),
            Caller(owner.user_id, "imported_memory"),
            Caller(owner.user_id, "file"),
            Caller(owner.user_id, "delegated_harness"),
            Caller(identifier(), "direct_ui"),
        ):
            with pytest.raises(PolicyDenied):
                grants_mgr.create_grant(
                    bad_caller,
                    ExternalGrantCreateRequest(
                        idempotency_key=_key(),
                        provider_id=saved["provider_id"],
                        scope_type="turn",
                    ),
                )
            with pytest.raises(PolicyDenied):
                grants_mgr.execute_command(
                    bad_caller,
                    ExternalCommandRequest(
                        idempotency_key=_key(),
                        command_text="/external grant --model gemini-3.5-flash-lite",
                    ),
                )
            with pytest.raises(PolicyDenied):
                grants_mgr.revoke_grant(
                    bad_caller,
                    legit["grant_id"],
                    ExternalGrantRevokeRequest(idempotency_key=_key()),
                )

        # Only the 1 legitimate owner grant exists and remains active.
        rows = grants_mgr.overview(owner.user_id)["grants"]
        assert len(rows) == 1
        assert rows[0]["grant_id"] == legit["grant_id"]
        assert rows[0]["status"] == "active"
    finally:
        store.close()


def test_b502_http_routes_and_midflight_revocation_and_mode_local(tmp_path, tls_slow_gemini):
    store, providers, owner, saved = _setup_store_and_provider(
        tmp_path,
        endpoint_url=tls_slow_gemini["endpoint_url"],
        tls_server=tls_slow_gemini,
    )
    token = "tok_b502_http_secret"
    app = create_app(store, token, runtime=None, providers=providers)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            health = client.get("/v1/health", headers=headers).json()
            assert "external.grants" in health["capabilities"]

            # Create grant via HTTP `/v1/external/commands`
            cmd_resp = client.post(
                "/v1/external/commands",
                headers=headers,
                json={
                    "idempotency_key": _key(),
                    "command_text": "/external grant --model gemini-3.5-flash-lite --scope job --scope-id job_inflight_1 --max-calls 2",
                },
            )
            assert cmd_resp.status_code == 200, cmd_resp.text
            grant_id = cmd_resp.json()["grant"]["grant_id"]

            # Launch an in-flight external provider call bound to `grant_id`
            outcome: dict[str, Exception | None] = {"exc": None}

            def _worker():
                try:
                    providers.invoke_authorized(
                        user_id=owner.user_id,
                        provider_id=saved["provider_id"],
                        grant_id=grant_id,
                        call_kind="turn",
                        payload=ProviderRequestPayload(
                            model="gemini-3.5-flash-lite",
                            system_instruction="Be concise.",
                            steps=[ProviderTurnStep(kind="user_input", text="Wait for revocation.")],
                            max_output_tokens=64,
                        ),
                        manifest_id=identifier(),
                        expected_outbound_inputs_sha256="a" * 64,
                    )
                except ProviderCallError as exc:
                    outcome["exc"] = exc

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            assert tls_slow_gemini["entered"].wait(timeout=3.0), "TLS test server never received request"

            # Execute `/mode local` over HTTP while the provider call is mid-flight!
            t0 = time.monotonic()
            mode_resp = client.post(
                "/v1/external/commands",
                headers=headers,
                json={"idempotency_key": _key(), "command_text": "/mode local"},
            )
            assert mode_resp.status_code == 200, mode_resp.text
            body = mode_resp.json()
            assert body["action"] == "mode_local"
            assert body["strict_local"] is True
            assert grant_id in body["revoked_grant_ids"]
            assert body["cancelled_inflight_calls"] >= 1

            t.join(timeout=2.0)
            elapsed = time.monotonic() - t0
            assert not t.is_alive(), "In-flight provider thread did not abort on /mode local"
            assert elapsed < 1.5
            assert isinstance(outcome["exc"], ProviderCallError)
            assert outcome["exc"].error_kind == "revoked"

            # Call row is recorded as `revoked`, grant is `revoked`, and strict_local blocks new grants
            overview = client.get("/v1/external/grants", headers=headers).json()
            assert overview["strict_local"] is True
            assert overview["grants"][0]["status"] == "revoked"

            denied = client.post(
                "/v1/external/grants",
                headers=headers,
                json={"idempotency_key": _key(), "provider_id": saved["provider_id"], "scope_type": "turn"},
            )
            assert denied.status_code == 403
    finally:
        store.close()
