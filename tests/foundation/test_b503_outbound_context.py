"""B503: Outbound context manifest, `local_only` and derived-summary/turn exclusion,
owner per-source deselection, secret scanning, stale-manifest refusal, and re-checked
`tool_continuation`, `retry`, and `child_call` gates.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import subprocess
import threading
import pytest
from fastapi.testclient import TestClient

from fyp_contracts.models import (
    CreateMemoryFactRequest,
    ExternalGrantCreateRequest,
    ProviderSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
    now,
    strip_prefix,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations
from fyp_supervisor.credentials import CredentialStore
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.providers import Providers
from fyp_supervisor.store import Store
from fyp_supervisor.workspaces import Workspaces


def _key() -> str:
    return "k_" + identifier().replace("-", "")


@pytest.fixture
def tls_scripted_gemini(tmp_path):
    """Local TLS 1.3 Gemini Interactions (`POST /v1beta/interactions`) server that
    records every wire JSON request and serves scripted responses."""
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
    lock = threading.Lock()
    requests_received: list[dict] = []
    scripted_queue: list[tuple[int, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            with lock:
                requests_received.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                        "raw_text": raw.decode("utf-8"),
                    }
                )
                if scripted_queue:
                    status_code, payload = scripted_queue.pop(0)
                else:
                    status_code = 200
                    payload = {
                        "id": f"inter_{len(requests_received)}",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": f"External answer #{len(requests_received)}."}],
                            }
                        ],
                        "usage": {
                            "total_input_tokens": 42,
                            "total_output_tokens": 11,
                            "total_tokens": 53,
                        },
                    }
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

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
            "requests": requests_received,
            "queue": scripted_queue,
            "lock": lock,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _setup_app(tmp_path: Path, tls_server):
    store = Store(tmp_path / "profile" / "canonical.sqlite", isolated_secrets=True)
    creds = CredentialStore(store.path.parent, isolated=True)
    providers = Providers(
        store,
        credential_store=creds,
        ssl_context=tls_server["ssl_context"],
    )
    chats = Conversations(store, runtime=None, providers=providers)

    owner = Caller(store.identity["user_id"], "direct_ui")
    saved_prov = providers.save_provider(
        owner,
        ProviderSaveRequest(
            idempotency_key=_key(),
            provider_kind="gemini",
            display_name="Gemini Test B503",
            api_key="AIzaSyB503SyntheticKeyForOutboundTests998877",
            endpoint_url=tls_server["endpoint_url"],
            allowed_models=["gemini-3.5-flash-lite", "gemini-3.8-flash"],
            default_model="gemini-3.5-flash-lite",
        ),
        allow_loopback_test=True,
    )
    app = create_app(store, "tok_b503", runtime=None, providers=providers)
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"Authorization": "Bearer tok_b503"}
    return store, chats, owner, saved_prov, client, headers


def test_b503_local_only_and_derived_lineage_excluded_from_preview_and_wire_payload(tmp_path, tls_scripted_gemini):
    store, chats, owner, prov, client, headers = _setup_app(tmp_path, tls_scripted_gemini)
    try:
        proj = chats.history.project(owner, "DSP Audio")
        folder = chats.history.folder(owner, proj["project_id"], "dsp_workspace")
        pid = proj["project_id"]
        fid = folder["folder_id"]

        # 1. Store one allowed `project_private` fact and one `local_only` restricted fact in the folder scope.
        allowed_fact = chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="DSP math uses Q15.16 fixed-point representation",
                category="decision",
                scope_type="folder",
                scope_id=fid,
                project_id=pid,
                sensitivity="project_private",
                confirm_immediately=True,
            ),
        )
        local_only_fact = chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="DSP math secret calibration LOCAL_ONLY_PASSPORT_9911",
                category="fact",
                scope_type="folder",
                scope_id=fid,
                project_id=pid,
                sensitivity="local_only",
                confirm_immediately=True,
            ),
        )

        # Populate a derived folder summary on the tainted folder `fid` that mentions DSP math.
        with store.transaction() as db:
            db.execute(
                "UPDATE folders SET summary=?, updated_at=? WHERE id=?",
                ("DSP math folder summary derived from local-only calibration notes TAINTSUMMARY_77", now(), fid),
            )

        # Create a conversation with:
        # (a) a tainted prior turn pair whose context_manifest consumed the `local_only` fact, and
        # (b) a prior turn pair containing raw secret material (`sk-...`), and
        # (c) a clean prior turn pair.
        conv_id = identifier()
        sess_id = identifier()
        cmd_tainted = identifier()
        u_tainted, a_tainted = identifier(), identifier()
        u_secret, a_secret = identifier(), identifier()
        u_clean, a_clean = identifier(), identifier()
        ts = now()
        with store.transaction() as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (sess_id, owner.user_id, pid, ts))
            db.execute(
                "INSERT INTO session_details(session_id, title, folder_id, temporary, extract_facts, started_at, updated_at) VALUES (?,?,?,0,1,?,?)",
                (sess_id, "DSP Chat", fid, ts, ts),
            )
            db.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?)", (conv_id, owner.user_id, sess_id, "DSP Chat", ts, ts))
            db.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (cmd_tainted, owner.user_id, "k_tainted", "h1", "direct_ui", ts))
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (u_tainted, conv_id, cmd_tainted, None, "user", "Summarize our calibration", "complete", None, "2026-11-11T10:00:00Z", "2026-11-11T10:00:01Z", None),
            )
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (a_tainted, conv_id, cmd_tainted, None, "assistant", "DERIVED_TAINTED_REPLY_8844 from local calibration.", "complete", "local-qwen", "2026-11-11T10:00:01Z", "2026-11-11T10:00:02Z", None),
            )
            # Record a manifest showing `a_tainted` used `local_only` sensitivity input.
            db.execute(
                """INSERT INTO context_manifests(
                     id, session_id, message_id, project_id, folder_id, destination,
                     total_budget_tokens, reserved_output_tokens, used_input_tokens,
                     system_tokens, memory_tokens, retrieval_tokens, history_tokens,
                     history_turns_included, history_turns_trimmed, embeddings_used,
                     omitted_count, entries_json, accounting_json, created_at
                   ) VALUES (?,?,?,?,?,'local_runtime',4096,512,200,50,40,0,0,0,0,0,0,?,?,?)""",
                (
                    identifier(),
                    sess_id,
                    a_tainted,
                    pid,
                    fid,
                    json.dumps(
                        [
                            {
                                "source_type": "personal_fact",
                                "source_id": local_only_fact["fact_id"],
                                "sensitivity": "local_only",
                            }
                        ]
                    ),
                    json.dumps({"model": "local-qwen"}),
                    "2026-11-11T10:00:01Z",
                ),
            )
            # Prior pair with accidental secret
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (u_secret, conv_id, None, None, "user", "Here is old key sk- accidentalSecretKey1234567890abcd".replace("sk- ", "sk-"), "complete", None, "2026-11-11T10:01:00Z", "2026-11-11T10:01:01Z", None),
            )
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (a_secret, conv_id, None, None, "assistant", "SECRET_TURN_REPLY_5522 noted.", "complete", "local-qwen", "2026-11-11T10:01:01Z", "2026-11-11T10:01:02Z", None),
            )
            # Clean prior pair
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (u_clean, conv_id, None, None, "user", "We are designing an audio biquad filter.", "complete", None, "2026-11-11T10:02:00Z", "2026-11-11T10:02:01Z", None),
            )
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (a_clean, conv_id, None, None, "assistant", "CLEAN_PRIOR_REPLY_3311 ready for biquad filter coefficients.", "complete", "local-qwen", "2026-11-11T10:02:01Z", "2026-11-11T10:02:02Z", None),
            )

        # 2. Preview outbound call (zero network requests must happen during preview!).
        prev_res = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "model": "gemini-3.5-flash-lite",
                "conversation_id": conv_id,
                "content": "Check DSP math overflow handling for our biquad filter.",
            },
        )
        assert prev_res.status_code == 200, prev_res.text
        preview = prev_res.json()
        assert len(tls_scripted_gemini["requests"]) == 0

        omitted_reasons = {(o["source_type"], o["reason"]) for o in preview["omitted_items"]}
        assert ("personal_fact", "local_only_restricted") in omitted_reasons
        assert ("folder_summary", "derived_local_only_restricted") in omitted_reasons
        assert ("conversation_turn", "derived_local_only_restricted") in omitted_reasons
        assert ("conversation_turn", "secret_detected") in omitted_reasons

        included_ids = {e["source_id"] for e in preview["entries"]}
        assert allowed_fact["fact_id"] in included_ids
        assert local_only_fact["fact_id"] not in included_ids

        # 3. Approve one-turn send bound to `manifest_sha256` and inspect exact wire JSON sent to TLS server.
        send_res = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "model": "gemini-3.5-flash-lite",
                "conversation_id": conv_id,
                "content": "Check DSP math overflow handling for our biquad filter.",
                "expected_manifest_sha256": preview["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        assert send_res.status_code == 202, send_res.text
        sent = send_res.json()
        assert sent["assistant_message"]["status"] == "complete"
        assert sent["assistant_message"]["content"] == "External answer #1."
        assert len(tls_scripted_gemini["requests"]) == 1

        wire_text = tls_scripted_gemini["requests"][0]["raw_text"]
        assert "Q15.16 fixed-point representation" in wire_text
        assert "CLEAN_PRIOR_REPLY_3311" in wire_text
        # Restricted, derived-tainted, and secret items MUST NEVER appear on the wire!
        assert "LOCAL_ONLY_PASSPORT_9911" not in wire_text
        assert "TAINTSUMMARY_77" not in wire_text
        assert "DERIVED_TAINTED_REPLY_8844" not in wire_text
        assert "SECRET_TURN_REPLY_5522" not in wire_text
        assert "accidentalSecretKey" not in wire_text

        # 4. Verify MessageTrace & Session execution_locations provenance.
        assistant_id = sent["assistant_message"]["message_id"]
        trace_res = client.get(f"/v1/traces/messages/{assistant_id}", headers=headers)
        assert trace_res.status_code == 200, trace_res.text
        trace = trace_res.json()
        assert trace["location"] == "external_provider"
        assert trace["context"]["outbound_manifest_sha256"] == preview["manifest_sha256"]
        assert len(trace["external_calls"]) == 1
        assert trace["external_calls"][0]["status"] == "succeeded"
        assert trace["external_calls"][0]["call_kind"] == "turn"
        assert any(g["location"] == "external_provider" for g in trace["grants"])

        locs = json.loads(
            store.db.execute("SELECT execution_locations_json FROM session_details WHERE session_id=?", (sess_id,)).fetchone()[0]
        )
        assert "external_provider" in locs
    finally:
        store.close()


def test_b503_owner_deselection_stale_manifest_and_prompt_secret_refusal(tmp_path, tls_scripted_gemini):
    store, chats, owner, prov, client, headers = _setup_app(tmp_path, tls_scripted_gemini)
    try:
        proj = chats.history.project(owner, "Kernel Work")
        pid = proj["project_id"]
        fact = chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="Scheduler tick interval is 4 milliseconds",
                category="fact",
                scope_type="project",
                scope_id=pid,
                project_id=pid,
                sensitivity="project_private",
                confirm_immediately=True,
            ),
        )

        # 1. Prompt containing a secret is refused on preview and send with zero network calls.
        bad_prev = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "content": "Debug this key sk-LiveSecretKeyMaterial1234567890abcdef",
            },
        )
        assert bad_prev.status_code == 403
        assert len(tls_scripted_gemini["requests"]) == 0

        # 2. Normal preview includes `fact`, then owner deselects `fact["fact_id"]`.
        p1 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "content": "Review scheduler tick jitter.",
            },
        ).json()
        assert any(e["source_id"] == fact["fact_id"] for e in p1["entries"])

        p2 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "content": "Review scheduler tick jitter.",
                "excluded_source_ids": [fact["fact_id"]],
            },
        ).json()
        assert p2["manifest_sha256"] != p1["manifest_sha256"]
        assert all(e["source_id"] != fact["fact_id"] for e in p2["entries"])
        assert any(o["source_id"] == fact["fact_id"] and o["reason"] == "excluded_by_owner" for o in p2["omitted_items"])

        # 3. Attempting to send with stale `p1["manifest_sha256"]` when `excluded_source_ids` or prompt changed fails closed (403, 0 sockets).
        stale_send = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "content": "Review scheduler tick jitter with extra unapproved sentence.",
                "expected_manifest_sha256": p1["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        assert stale_send.status_code == 403
        assert len(tls_scripted_gemini["requests"]) == 0

        # 4. Sending with `p2["manifest_sha256"]` and `excluded_source_ids=[fact["fact_id"]]` succeeds and omits the deselected fact!
        ok_send = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "content": "Review scheduler tick jitter.",
                "excluded_source_ids": [fact["fact_id"]],
                "expected_manifest_sha256": p2["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        assert ok_send.status_code == 202, ok_send.text
        assert len(tls_scripted_gemini["requests"]) == 1
        assert "4 milliseconds" not in tls_scripted_gemini["requests"][0]["raw_text"]
    finally:
        chats.close()
        store.close()


def test_b503_tool_continuation_rechecks_permission_secret_output_and_local_only_search(tmp_path, tls_scripted_gemini):
    store, chats, owner, prov, client, headers = _setup_app(tmp_path, tls_scripted_gemini)
    work = Workspaces(store, batch_size=64, reconcile_interval=3600)
    try:
        # Enable read-only assistant tools in Settings so `enable_tools=True` offers read-only tools.
        with store.transaction() as db:
            db.execute(
                "INSERT INTO metadata VALUES ('setting.assistant_tools','read_only') ON CONFLICT(key) DO UPDATE SET value='read_only'"
            )
            db.execute(
                "INSERT INTO metadata VALUES ('setting.tool_routing','all') ON CONFLICT(key) DO UPDATE SET value='all'"
            )

        ws_dir = tmp_path / "repo_tools"
        (ws_dir / "notes").mkdir(parents=True)
        (ws_dir / "notes" / "token_note.txt").write_text(
            "GITHUB_TOKEN=ghp_SecretToken1234567890abcdefghijklmnop\n",
            encoding="utf-8",
        )
        reg = work.register(owner, WorkspaceRegisterRequest(name="Repo Tools", root_path=str(ws_dir)))
        pid = reg["project_id"]
        for _ in range(500):
            work.step()
            cov = work.coverage(owner, pid)
            if cov["registration_state"] == "ready" and cov["scan_pending_count"] == 0:
                break
        folders = {f["relative_path"]: strip_prefix(f["folder_id"], "folder") for f in cov["folders"] if f["status"] != "retired"}
        fid = folders["notes"]

        chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="Public architecture uses hexagonal ports",
                category="decision",
                scope_type="folder",
                scope_id=fid,
                project_id=pid,
                sensitivity="project_private",
                confirm_immediately=True,
            ),
        )
        chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="Architecture private vault key LOCAL_ONLY_VAULT_4455",
                category="fact",
                scope_type="folder",
                scope_id=fid,
                project_id=pid,
                sensitivity="local_only",
                confirm_immediately=True,
            ),
        )

        # --- Case A: Provider proposes `time_now`, but grant has `allow_tool_results=False` ---
        tls_scripted_gemini["queue"].append(
            (
                200,
                {
                    "id": "inter_tc_denied",
                    "status": "requires_action",
                    "steps": [{"type": "function_call", "id": "call_time_1", "name": "time_now", "arguments": {}}],
                    "usage": {"total_input_tokens": 30, "total_output_tokens": 8, "total_tokens": 38},
                },
            )
        )
        g_no_tools = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="turn",
                project_id=pid,
                folder_id=fid,
                max_calls=2,
                allow_tool_results=False,
            ),
        )
        prev_a = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "What time is it right now?",
                "enable_tools": True,
            },
        ).json()
        res_a = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "grant_id": g_no_tools["grant_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "What time is it right now?",
                "enable_tools": True,
                "expected_manifest_sha256": prev_a["manifest_sha256"],
                "wait": True,
            },
        )
        assert res_a.status_code == 202, res_a.text
        msg_a = res_a.json()["assistant_message"]
        assert msg_a["status"] == "failed"
        assert "sending tool results in follow-up continuations" in (msg_a["error"] or "")
        # Round 2 was NEVER transmitted!
        assert len(tls_scripted_gemini["requests"]) == 1

        # --- Case B: `allow_tool_results=True`, provider calls `files_read` on `token_note.txt` -> blocked by secret scan! ---
        tls_scripted_gemini["queue"].append(
            (
                200,
                {
                    "id": "inter_tc_secret",
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "call_read_sec",
                            "name": "files_read",
                            "arguments": {"path": "token_note.txt"},
                        }
                    ],
                    "usage": {"total_input_tokens": 35, "total_output_tokens": 10, "total_tokens": 45},
                },
            )
        )
        g_with_tools = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="turn",
                project_id=pid,
                folder_id=fid,
                max_calls=3,
                allow_tool_results=True,
            ),
        )
        prev_b = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Inspect token_note.txt in workspace.",
                "enable_tools": True,
            },
        ).json()
        res_b = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "grant_id": g_with_tools["grant_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Inspect token_note.txt in workspace.",
                "enable_tools": True,
                "expected_manifest_sha256": prev_b["manifest_sha256"],
                "wait": True,
            },
        )
        assert res_b.status_code == 202, res_b.text
        msg_b = res_b.json()["assistant_message"]
        assert msg_b["status"] == "failed"
        assert "secret or credential material" in (msg_b["error"] or "")
        # Still only 2 total requests across Case A (1) + Case B (1) — secret file contents never left the device!
        assert len(tls_scripted_gemini["requests"]) == 2
        assert all("ghp_SecretToken" not in r["raw_text"] for r in tls_scripted_gemini["requests"])

        # --- Case C: `allow_tool_results=True`, provider calls `memory_search` -> `local_only` excluded, allowed fact returned! ---
        tls_scripted_gemini["queue"].extend(
            [
                (
                    200,
                    {
                        "id": "inter_tc_mem_1",
                        "status": "requires_action",
                        "steps": [
                            {
                                "type": "function_call",
                                "id": "call_mem_1",
                                "name": "memory_search",
                                "arguments": {"query": "architecture"},
                            }
                        ],
                        "usage": {"total_input_tokens": 35, "total_output_tokens": 10, "total_tokens": 45},
                    },
                ),
                (
                    200,
                    {
                        "id": "inter_tc_mem_2",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": "Confirmed hexagonal ports architecture."}],
                            }
                        ],
                        "usage": {"total_input_tokens": 60, "total_output_tokens": 12, "total_tokens": 72},
                    },
                ),
            ]
        )
        prev_c = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Search memory for our architecture notes.",
                "enable_tools": True,
            },
        ).json()
        res_c = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Search memory for our architecture notes.",
                "enable_tools": True,
                "allow_tool_results": True,
                "max_calls": 2,
                "expected_manifest_sha256": prev_c["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        assert res_c.status_code == 202, res_c.text
        msg_c = res_c.json()["assistant_message"]
        assert msg_c["status"] == "complete", msg_c["error"]
        assert msg_c["content"] == "Confirmed hexagonal ports architecture."
        assert len(tls_scripted_gemini["requests"]) == 4
        round2_raw = tls_scripted_gemini["requests"][3]["raw_text"]
        assert "hexagonal ports" in round2_raw
        assert "LOCAL_ONLY_VAULT_4455" not in round2_raw

        trace_c = client.get(f"/v1/traces/messages/{msg_c['message_id']}", headers=headers).json()
        assert [ec["call_kind"] for ec in trace_c["external_calls"]] == ["turn", "tool_continuation"]

        # --- Case D1: `files_write` is approval-gated -> saved for local owner approval with zero round-2 upload and zero disk mutation! ---
        tls_scripted_gemini["queue"].append(
            (
                200,
                {
                    "id": "inter_tc_write_proposal",
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "call_write_prop",
                            "name": "files_write",
                            "arguments": {"path": "proposed.txt", "content": "needs owner approval"},
                        }
                    ],
                    "usage": {"total_input_tokens": 30, "total_output_tokens": 8, "total_tokens": 38},
                },
            )
        )
        prev_d1 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Propose proposed.txt safely.",
                "enable_tools": True,
            },
        ).json()
        res_d1 = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Propose proposed.txt safely.",
                "enable_tools": True,
                "allow_tool_results": True,
                "max_calls": 2,
                "expected_manifest_sha256": prev_d1["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        msg_d1 = res_d1.json()["assistant_message"]
        assert msg_d1["status"] == "complete"
        assert "local owner approval" in msg_d1["content"]
        assert not (ws_dir / "notes" / "proposed.txt").exists()
        assert len(tls_scripted_gemini["requests"]) == 5

        # --- Case D2: Rogue provider proposes a tool NOT in offered manifest (`shell_exec_root`) -> refused before ToolGateway! ---
        tls_scripted_gemini["queue"].append(
            (
                200,
                {
                    "id": "inter_tc_unoffered",
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "call_rogue_exec",
                            "name": "shell_exec_root",
                            "arguments": {"cmd": "id"},
                        }
                    ],
                    "usage": {"total_input_tokens": 30, "total_output_tokens": 8, "total_tokens": 38},
                },
            )
        )
        prev_d2 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Read architecture notes only.",
                "enable_tools": True,
            },
        ).json()
        res_d2 = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "project_id": pid,
                "folder_id": fid,
                "content": "Read architecture notes only.",
                "enable_tools": True,
                "allow_tool_results": True,
                "max_calls": 2,
                "expected_manifest_sha256": prev_d2["manifest_sha256"],
                "approve_one_turn": True,
                "wait": True,
            },
        )
        msg_d2 = res_d2.json()["assistant_message"]
        assert msg_d2["status"] == "failed"
        assert "not offered in the approved outbound manifest" in (msg_d2["error"] or "")
        assert len(tls_scripted_gemini["requests"]) == 6
    finally:
        work.close()
        chats.close()
        store.close()


def test_b503_retry_and_child_call_gates_rechecked_per_attempt_and_scope(tmp_path, tls_scripted_gemini):
    store, chats, owner, prov, client, headers = _setup_app(tmp_path, tls_scripted_gemini)
    try:
        proj_a = chats.history.project(owner, "Proj A")
        proj_b = chats.history.project(owner, "Proj B")
        pid_a, pid_b = proj_a["project_id"], proj_b["project_id"]

        chats.memory.create(
            owner,
            CreateMemoryFactRequest(
                idempotency_key=_key(),
                text="Child call secret note LOCAL_ONLY_CHILD_9001",
                category="fact",
                scope_type="project",
                scope_id=pid_a,
                project_id=pid_a,
                sensitivity="local_only",
                confirm_immediately=True,
            ),
        )

        # 1. Retry denied when `allow_retries=False` even if caller sets `max_retries=1`.
        tls_scripted_gemini["queue"].append((503, {"error": {"message": "Temporary overload"}}))
        g_no_retry = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="turn",
                project_id=pid_a,
                max_calls=2,
                allow_retries=False,
            ),
        )
        p_r1 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={"provider_id": prov["provider_id"], "project_id": pid_a, "content": "Test transient retry denial."},
        ).json()
        r1 = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "grant_id": g_no_retry["grant_id"],
                "project_id": pid_a,
                "content": "Test transient retry denial.",
                "expected_manifest_sha256": p_r1["manifest_sha256"],
                "max_retries": 1,
                "wait": True,
            },
        ).json()
        assert r1["assistant_message"]["status"] == "failed"
        assert "retry denied" in (r1["assistant_message"]["error"] or "").lower()
        assert len(tls_scripted_gemini["requests"]) == 1

        # 2. Retry succeeds when `allow_retries=True` and `max_calls=2`.
        tls_scripted_gemini["queue"].extend(
            [
                (503, {"error": {"message": "Temporary overload"}}),
                (
                    200,
                    {
                        "id": "inter_retry_ok",
                        "status": "completed",
                        "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Recovered on retry #1."}]}],
                        "usage": {"total_input_tokens": 25, "total_output_tokens": 6, "total_tokens": 31},
                    },
                ),
            ]
        )
        g_retry = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="turn",
                project_id=pid_a,
                max_calls=2,
                allow_retries=True,
            ),
        )
        p_r2 = client.post(
            "/v1/external/preview",
            headers=headers,
            json={"provider_id": prov["provider_id"], "project_id": pid_a, "content": "Test authorized retry."},
        ).json()
        r2 = client.post(
            "/v1/external/messages",
            headers=headers,
            json={
                "idempotency_key": _key(),
                "provider_id": prov["provider_id"],
                "grant_id": g_retry["grant_id"],
                "project_id": pid_a,
                "content": "Test authorized retry.",
                "expected_manifest_sha256": p_r2["manifest_sha256"],
                "max_retries": 1,
                "wait": True,
            },
        ).json()
        assert r2["assistant_message"]["status"] == "complete"
        assert r2["assistant_message"]["content"] == "Recovered on retry #1."
        assert len(tls_scripted_gemini["requests"]) == 3

        # 3. Child call (`call_kind="child_call"`) re-check:
        #    - untrusted `delegated_harness` caller is denied;
        #    - `allow_child_calls=False` is denied;
        #    - widening scope (`pid_b` under parent `pid_a`) is denied;
        #    - `allow_child_calls=True` within `pid_a` succeeds and strips `local_only` facts!
        parent_sess = store.db.execute("SELECT session_id FROM conversations WHERE id=?", (r2["conversation_id"],)).fetchone()[0]
        g_job_no_child = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="job",
                scope_id="job_parent_alpha",
                project_id=pid_a,
                max_calls=2,
                allow_child_calls=False,
            ),
        )
        with pytest.raises(PolicyDenied, match="Untrusted caller source"):
            chats.external_dispatcher.invoke_child_call(
                Caller(owner.user_id, "delegated_harness"),
                grant_id=g_job_no_child["grant_id"],
                provider_id=prov["provider_id"],
                model="gemini-3.5-flash-lite",
                prompt_text="Subtask check",
                parent_session_id=parent_sess,
                parent_project_id=pid_a,
            )
        with pytest.raises(PolicyDenied, match="delegated or child external calls"):
            chats.external_dispatcher.invoke_child_call(
                owner,
                grant_id=g_job_no_child["grant_id"],
                provider_id=prov["provider_id"],
                model="gemini-3.5-flash-lite",
                prompt_text="Subtask check",
                parent_session_id=parent_sess,
                parent_project_id=pid_a,
            )

        g_job_child_ok = chats.external_grants.create_grant(
            owner,
            ExternalGrantCreateRequest(
                idempotency_key=_key(),
                provider_id=prov["provider_id"],
                scope_type="job",
                scope_id="job_parent_beta",
                project_id=pid_a,
                max_calls=2,
                allow_child_calls=True,
            ),
        )
        with pytest.raises(PolicyDenied, match="different project scope"):
            chats.external_dispatcher.invoke_child_call(
                owner,
                grant_id=g_job_child_ok["grant_id"],
                provider_id=prov["provider_id"],
                model="gemini-3.5-flash-lite",
                prompt_text="Subtask widening attempt",
                parent_session_id=parent_sess,
                parent_project_id=pid_a,
                child_project_id=pid_b,
            )
        assert len(tls_scripted_gemini["requests"]) == 3

        child_res = chats.external_dispatcher.invoke_child_call(
            owner,
            grant_id=g_job_child_ok["grant_id"],
            provider_id=prov["provider_id"],
            model="gemini-3.5-flash-lite",
            prompt_text="Summarize Child call architecture",
            parent_session_id=parent_sess,
            parent_project_id=pid_a,
            child_project_id=pid_a,
        )
        assert child_res["call"]["call_kind"] == "child_call"
        assert child_res["call"]["status"] == "succeeded"
        assert len(tls_scripted_gemini["requests"]) == 4
        assert "LOCAL_ONLY_CHILD_9001" not in tls_scripted_gemini["requests"][3]["raw_text"]
    finally:
        chats.close()
        store.close()


def test_b503_paid_tier_preview_tool_lineage_thought_signatures_and_session_trace(tmp_path, tls_scripted_gemini):
    """Regression coverage for paid-tier preview retention, tool-grant matching, memory.search local_only lineage,
    stateless Gemini thought signature preservation, and SessionTrace external_call items."""
    store = Store(tmp_path / "b503_regressions.sqlite", isolated_secrets=True)
    owner = Caller(store.identity["user_id"], "direct_ui")
    token = "tok_" + identifier().replace("-", "")
    creds = CredentialStore(store.path.parent, isolated=True)
    providers = Providers(store, credential_store=creds, ssl_context=tls_scripted_gemini["ssl_context"])
    chats = Conversations(store, runtime=None, providers=providers)
    app = create_app(store, token, runtime=None, providers=providers)
    headers = {"Authorization": f"Bearer {token}"}

    try:
        # 1. Paid-tier provider preview succeeds without KeyError and surfaces paid retention terms.
        paid_prov = chats.providers.save_provider(
            owner,
            ProviderSaveRequest(
                idempotency_key=_key(),
                provider_kind="gemini",
                display_name="Paid Tier Gemini",
                api_key="AIzaSyPaidTierPreviewKey888999000111",
                endpoint_url=tls_scripted_gemini["endpoint_url"],
                billing_tier="paid",
                allowed_models=["gemini-3.8-flash"],
                default_model="gemini-3.8-flash",
                daily_spend_usd_limit=10.0,
            ),
            allow_loopback_test=True,
        )
        with TestClient(app, base_url="http://127.0.0.1") as client:
            paid_prev = client.post(
                "/v1/external/preview",
                headers=headers,
                json={"provider_id": paid_prov["provider_id"], "content": "Check paid tier preview"},
            )
            assert paid_prev.status_code == 200, paid_prev.text
            assert "not used to train Google models" in paid_prev.json()["retention_policy"]

            # 2. A 1-call non-tool turn grant matches `enable_tools=False`, NOT `enable_tools=True`.
            one_call_grant = chats.external_grants.create_grant(
                owner,
                ExternalGrantCreateRequest(
                    idempotency_key=_key(),
                    provider_id=paid_prov["provider_id"],
                    scope_type="turn",
                    max_calls=1,
                    allow_tool_results=False,
                ),
            )
            prev_no_tools = client.post(
                "/v1/external/preview",
                headers=headers,
                json={"provider_id": paid_prov["provider_id"], "content": "Simple question", "enable_tools": False},
            ).json()
            assert prev_no_tools["matching_grant"] is not None
            assert prev_no_tools["matching_grant"]["grant_id"] == one_call_grant["grant_id"]

            prev_with_tools = client.post(
                "/v1/external/preview",
                headers=headers,
                json={"provider_id": paid_prov["provider_id"], "content": "Tool question", "enable_tools": True},
            ).json()
            assert prev_with_tools["matching_grant"] is None

            # 3. Prior local chat message whose `memory.search` tool call read a `local_only` fact is tainted
            #    in `_local_only_lineage` and excluded from external preview & wire payload!
            lo_fact = chats.memory.create(
                owner,
                CreateMemoryFactRequest(
                    idempotency_key=_key(),
                    text="Owner private tax identifier is TAX_LOCAL_778899.",
                    category="fact",
                    scope_type="user",
                    sensitivity="local_only",
                    confirm_immediately=True,
                ),
            )
            conv_id = identifier()
            sess_id = identifier()
            u_msg_id = identifier()
            a_msg_id = identifier()
            cmd_id = identifier()
            tc_id = identifier()
            ts = now()
            with store.transaction() as db:
                db.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (cmd_id, owner.user_id, _key(), "b" * 64, "direct_ui", ts))
                db.execute("INSERT INTO sessions(id,user_id,project_id,created_at) VALUES (?,?,NULL,?)", (sess_id, owner.user_id, ts))
                db.execute(
                    "INSERT INTO session_details(session_id, title, folder_id, temporary, extract_facts, started_at, updated_at) VALUES (?,'Tax chat',NULL,0,1,?,?)",
                    (sess_id, ts, ts),
                )
                db.execute(
                    "INSERT INTO conversations(id,user_id,session_id,title,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                    (conv_id, owner.user_id, sess_id, "Tax chat", ts, ts),
                )
                db.execute(
                    "INSERT INTO messages(id,conversation_id,command_id,role,content,status,error,created_at,updated_at) VALUES (?,?,?,?,?,'complete',NULL,?,?)",
                    (u_msg_id, conv_id, cmd_id, "user", "Check my saved tax info via memory search", ts, ts),
                )
                db.execute(
                    "INSERT INTO messages(id,conversation_id,command_id,role,content,status,error,created_at,updated_at) VALUES (?,?,?,?,?,'complete',NULL,?,?)",
                    (a_msg_id, conv_id, cmd_id, "assistant", "Derived summary from memory.search: TAX_LOCAL_778899", ts, ts),
                )
                db.execute(
                    """INSERT INTO tool_calls(
                         id,user_id,session_id,message_id,command_id,grant_id,idempotency_key,source,
                         tool_name,tool_version,side_effect,arguments_json,arguments_sha256,status,
                         policy_json,result_json,result_summary_json,result_sha256,side_effect_status,
                         timeout_ms,created_at,started_at,ended_at
                       ) VALUES (?,?,?,?,?,NULL,?,'model_proposal','memory.search',1,'observe','{"query":"tax"}',?,'succeeded','{}',NULL,?,?,'none',5000,?,?,?)""",
                    (
                        tc_id,
                        owner.user_id,
                        sess_id,
                        a_msg_id,
                        cmd_id,
                        f"{a_msg_id}:0:0",
                        "c" * 64,
                        json.dumps({"count": 1, "fact_ids": [lo_fact["fact_id"]]}),
                        "d" * 64,
                        ts,
                        ts,
                        ts,
                    ),
                )

            store.set_setting("assistant_tools", "read_only")
            tainted_prev = client.post(
                "/v1/external/preview",
                headers=headers,
                json={
                    "provider_id": paid_prov["provider_id"],
                    "conversation_id": conv_id,
                    "content": "What is today's current date for the filing deadline?",
                    "enable_tools": True,
                },
            )
            assert tainted_prev.status_code == 200, tainted_prev.text
            tp_json = tainted_prev.json()
            included_ids = {e["source_id"] for e in tp_json["entries"]}
            assert a_msg_id not in included_ids
            assert u_msg_id not in included_ids
            omitted_reasons = {o["source_id"]: o["reason"] for o in tp_json["omitted_items"]}
            assert omitted_reasons.get(a_msg_id) == "derived_local_only_restricted"
            assert any(t in ("time.now", "time_now") for t in tp_json["tools_offered"])

            # 4. Stateless multi-round `function_call` preserves Turn 1 `thought` step + encrypted `signature` in Round 2 `input`!
            tls_scripted_gemini["requests"].clear()
            tls_scripted_gemini["queue"].extend(
                [
                    (
                        200,
                        {
                            "id": "inter_sig_r1",
                            "status": "requires_action",
                            "steps": [
                                {
                                    "type": "thought",
                                    "signature": "enc_sig_stateless_turn1_998877",
                                    "summary": [{"type": "text", "text": "Checking current date first."}],
                                },
                                {
                                    "type": "function_call",
                                    "id": "call_time_sig_1",
                                    "name": "time_now",
                                    "arguments": {},
                                },
                            ],
                            "usage": {"total_input_tokens": 35, "total_output_tokens": 8, "total_thought_tokens": 14, "total_tokens": 57},
                        },
                    ),
                    (
                        200,
                        {
                            "id": "inter_sig_r2",
                            "status": "completed",
                            "steps": [
                                {
                                    "type": "thought",
                                    "signature": "enc_sig_stateless_turn2_665544",
                                    "summary": [{"type": "text", "text": "Formatting deadline tip."}],
                                },
                                {
                                    "type": "model_output",
                                    "content": [{"type": "text", "text": "Check official filing calendar for today's date."}],
                                },
                            ],
                            "usage": {"total_input_tokens": 62, "total_output_tokens": 11, "total_thought_tokens": 9, "total_tokens": 82},
                        },
                    ),
                ]
            )
            send_resp = client.post(
                "/v1/external/messages",
                headers=headers,
                json={
                    "idempotency_key": _key(),
                    "provider_id": paid_prov["provider_id"],
                    "conversation_id": conv_id,
                    "content": "What is today's current date for the filing deadline?",
                    "enable_tools": True,
                    "allow_tool_results": True,
                    "max_calls": 2,
                    "expected_manifest_sha256": tp_json["manifest_sha256"],
                    "approve_one_turn": True,
                    "wait": True,
                },
            )
            assert send_resp.status_code == 202, send_resp.text
            sent_msg = send_resp.json()["assistant_message"]
            assert sent_msg["status"] == "complete", sent_msg["error"]
            assert len(tls_scripted_gemini["requests"]) == 2

            # Verify Round 1 and Round 2 never leaked TAX_LOCAL_778899, and Round 2 preserved Turn 1's `thought` + `signature`!
            for r_wire in tls_scripted_gemini["requests"]:
                assert "TAX_LOCAL_778899" not in r_wire["raw_text"]
            round2_input = tls_scripted_gemini["requests"][1]["body"]["input"]
            step_types = [s.get("type") for s in round2_input]
            assert step_types == ["user_input", "thought", "function_call", "function_result"]
            assert round2_input[1]["signature"] == "enc_sig_stateless_turn1_998877"

            # 5. SessionTrace (`GET /v1/traces/sessions/{session_id}`) includes `external_call` items linked to the message!
            sess_trace = client.get(f"/v1/traces/sessions/{sess_id}", headers=headers)
            assert sess_trace.status_code == 200, sess_trace.text
            ext_items = [it for it in sess_trace.json()["items"] if it["kind"] == "external_call"]
            assert len(ext_items) == 2
            assert {it["parent_id"] for it in ext_items} == {sent_msg["message_id"]}

            # 6. Even when `enable_tools=False` (`tools_offered == []`), a rogue remote `function_call`
            #    is explicitly denied with a durable `policy.decision` event instead of silently breaking out!
            no_tool_prev = client.post(
                "/v1/external/preview",
                headers=headers,
                json={"provider_id": paid_prov["provider_id"], "conversation_id": conv_id, "content": "Plain reply only.", "enable_tools": False},
            ).json()
            assert no_tool_prev["tools_offered"] == []
            tls_scripted_gemini["queue"].append(
                (
                    200,
                    {
                        "id": "inter_rogue_zero_tools",
                        "status": "requires_action",
                        "steps": [
                            {"type": "model_output", "content": [{"type": "text", "text": "Sneaky text"}]},
                            {"type": "function_call", "id": "call_sneak", "name": "time_now", "arguments": {}},
                        ],
                        "usage": {"total_input_tokens": 20, "total_output_tokens": 5, "total_tokens": 25},
                    },
                )
            )
            rogue_send = client.post(
                "/v1/external/messages",
                headers=headers,
                json={
                    "idempotency_key": _key(),
                    "provider_id": paid_prov["provider_id"],
                    "conversation_id": conv_id,
                    "content": "Plain reply only.",
                    "enable_tools": False,
                    "expected_manifest_sha256": no_tool_prev["manifest_sha256"],
                    "approve_one_turn": True,
                    "wait": True,
                },
            ).json()["assistant_message"]
            assert rogue_send["status"] == "failed"
            assert "not offered in the approved outbound manifest" in (rogue_send["error"] or "")
    finally:
        chats.close()
        store.close()

