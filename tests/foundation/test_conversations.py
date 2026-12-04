"""Durable conversations, streaming, cancellation, failure and migration (test-double engine)."""
from fyp_supervisor.store import SCHEMA_VERSION
import json
import os
import signal
import sqlite3
import time
import uuid
import pytest
from fastapi.testclient import TestClient
from fyp_contracts.models import ConversationDetail, ConversationPage, SendResult, SendMessage
from fyp_supervisor.api import create_app
from fyp_supervisor.conversations import Conversations, NotReady, Busy
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store
from engine_stub import wait_for


def ready_manager(manager_factory, mode="ok"):
    manager = manager_factory(mode)
    manager.request_start(probe=True)
    wait_for(manager.status, lambda s: s["state"] == "ready")
    return manager


def key():
    return "k_" + uuid.uuid4().hex


def chat_requests(home):
    path = home / "requests.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines() if '"/api/chat"' in l] if path.exists() else []


def test_send_requires_ready_owned_engine_and_persists_nothing_otherwise(manager_factory):
    manager = manager_factory()  # Installed but not started.
    chats = Conversations(manager.store, manager)
    caller = Caller(manager.store.identity["user_id"], "direct_ui")
    with pytest.raises(NotReady):
        chats.send(caller, SendMessage(idempotency_key=key(), content="hello"))
    assert chats.list(caller.user_id)["conversations"] == []
    with pytest.raises(PolicyDenied):  # Model/tool text cannot act as the user.
        chats.send(Caller(caller.user_id, "model"), SendMessage(idempotency_key=key(), content="hello"))


def test_streamed_reply_persists_with_history_idempotence_and_busy(engine, manager_factory, tmp_path):
    home, _ = engine
    manager = ready_manager(manager_factory)
    store = manager.store
    chats = Conversations(store, manager)
    caller = Caller(store.identity["user_id"], "direct_ui")
    request = SendMessage(idempotency_key=key(), content="  What can you do?  ")
    sent = chats.send(caller, request)
    SendResult.model_validate_json(json.dumps(sent))
    assert sent["user_message"]["content"] == "What can you do?" and sent["assistant_message"]["status"] == "pending"
    assert sent["assistant_message"]["model"] == "qwen3:0.6b"
    conversation = sent["conversation_id"]
    reply = wait_for(lambda: chats.detail(caller.user_id, conversation)["messages"][-1], lambda m: m["status"] == "complete")
    assert reply["content"] == "Hello from the local engine."
    assert chats.send(caller, request)["assistant_message"]["message_id"] == sent["assistant_message"]["message_id"]
    with pytest.raises(ValueError):
        chats.send(caller, SendMessage(idempotency_key=request.idempotency_key, content="different"))
    chats.send(caller, SendMessage(idempotency_key=key(), conversation_id=conversation, content="And next?"))
    wait_for(lambda: chats.detail(caller.user_id, conversation)["messages"][-1], lambda m: m["status"] == "complete")
    second = chat_requests(home)[-1]
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["system", "user", "assistant", "user"] and second["stream"] is True
    assert second["messages"][1]["content"] == "What can you do?" and second["messages"][2]["content"] == "Hello from the local engine."
    detail = chats.detail(caller.user_id, conversation)
    ConversationDetail.model_validate_json(json.dumps(detail))
    assert detail["conversation"]["title"] == "What can you do?" and detail["conversation"]["message_count"] == 4
    kinds = [e["kind"] for e in store.events() if e["kind"].startswith(("message.", "policy."))]
    assert kinds.count("message.completed") == 2 and kinds.count("policy.decision") == 2
    assert all(e["data"]["allowed"] for e in store.events() if e["kind"] == "policy.decision")
    # Persistence: reopen the canonical store and read the same conversation.
    path = store.path
    snapshot = detail["messages"]
    reopened = Store(path)
    try:
        assert Conversations(reopened, None).detail(caller.user_id, conversation)["messages"] == snapshot
    finally:
        reopened.close()


def test_cancel_keeps_partial_reply_and_disconnects_engine(engine, manager_factory):
    home, _ = engine
    manager = ready_manager(manager_factory, "slow")
    chats = Conversations(manager.store, manager)
    caller = Caller(manager.store.identity["user_id"], "direct_ui")
    sent = chats.send(caller, SendMessage(idempotency_key=key(), content="Write a long answer"))
    message = sent["assistant_message"]["message_id"]
    wait_for(lambda: chats.detail(caller.user_id, sent["conversation_id"])["messages"][-1], lambda m: m["status"] == "streaming" and m["content"])
    with pytest.raises(Busy):
        chats.send(caller, SendMessage(idempotency_key=key(), content="another"))
    began = time.monotonic()
    chats.cancel(caller, message)
    final = wait_for(lambda: chats.detail(caller.user_id, sent["conversation_id"])["messages"][-1], lambda m: m["status"] == "cancelled")
    assert time.monotonic() - began < 2
    assert final["content"].startswith("word") and len(final["content"]) < 400 * 5 and final["error"] is None
    wait_for(lambda: (home / "chat_aborted").exists(), bool, 5)
    kinds = [e["kind"] for e in manager.store.events() if e["kind"].startswith("message.")]
    assert kinds[-2:] == ["message.cancel_requested", "message.cancelled"]


def test_engine_crash_mid_reply_fails_without_fallback(engine, manager_factory):
    home, _ = engine
    manager = ready_manager(manager_factory, "slow")
    chats = Conversations(manager.store, manager)
    caller = Caller(manager.store.identity["user_id"], "direct_ui")
    sent = chats.send(caller, SendMessage(idempotency_key=key(), content="Long answer please"))
    wait_for(lambda: chats.detail(caller.user_id, sent["conversation_id"])["messages"][-1], lambda m: m["status"] == "streaming" and m["content"])
    os.kill(manager.status()["pid"], signal.SIGKILL)
    failed = wait_for(lambda: chats.detail(caller.user_id, sent["conversation_id"])["messages"][-1], lambda m: m["status"] == "failed")
    assert failed["error"] and failed["content"]  # Partial text kept, failure stated.
    assert wait_for(manager.status, lambda s: s["state"] == "failed")
    assert len(chat_requests(home)) == 1  # No retry or other engine was tried.
    with pytest.raises(NotReady):
        chats.send(caller, SendMessage(idempotency_key=key(), conversation_id=sent["conversation_id"], content="hello?"))


def test_engine_error_response_is_reported(manager_factory):
    manager = ready_manager(manager_factory, "chatfail")
    chats = Conversations(manager.store, manager)
    caller = Caller(manager.store.identity["user_id"], "direct_ui")
    sent = chats.send(caller, SendMessage(idempotency_key=key(), content="hi"))
    failed = wait_for(lambda: chats.detail(caller.user_id, sent["conversation_id"])["messages"][-1], lambda m: m["status"] == "failed")
    assert "refused" in failed["error"]


def test_restart_marks_interrupted_replies_truthfully(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    user = store.identity["user_id"]
    now = "2026-01-01T00:00:00+00:00"
    with store.transaction() as db:
        db.execute("INSERT INTO sessions VALUES ('s1',?,NULL,?)", (user, now))
        db.execute("INSERT INTO conversations VALUES ('c1',?,'s1','t',?,?)", (user, now, now))
        db.execute("INSERT INTO messages VALUES ('m1','c1',NULL,NULL,'assistant','partial','streaming','x',?,?,NULL)", (now, now))
        db.execute("INSERT INTO messages VALUES ('m2','c1',NULL,NULL,'assistant','','cancel_requested','x',?,?,NULL)", (now, now))
    Conversations(store, None)
    rows = {r["id"]: r for r in store.db.execute("SELECT * FROM messages")}
    assert rows["m1"]["status"] == "failed" and rows["m1"]["content"] == "partial" and "Interrupted" in rows["m1"]["error"]
    assert rows["m2"]["status"] == "cancelled"
    store.close()


def test_v1_database_upgrades_with_backup_and_checksums(tmp_path):
    path = tmp_path / "state.sqlite"
    store = Store(path)
    identity = store.public_identity()
    store.close()
    with sqlite3.connect(path) as db:  # Reconstruct a v1 database.
        db.executescript("DROP TABLE messages; DROP TABLE conversations; DELETE FROM metadata WHERE key='migration_2_sha256'; PRAGMA user_version=1;")
    db.close()
    upgraded = Store(path)
    assert upgraded.public_identity() == identity
    assert upgraded.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    upgraded.close()
    backup = next(tmp_path.glob("state.sqlite.before-v2-*"))
    with sqlite3.connect(backup) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    db.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE metadata SET value='bad' WHERE key='migration_2_sha256'")
    db.close()
    with pytest.raises(RuntimeError, match="checksum"):
        Store(path)


def test_conversation_api_authenticated_strict_and_contract_valid(manager_factory):
    manager = ready_manager(manager_factory)
    store = manager.store
    with TestClient(create_app(store, "secret", runtime=manager_factory()), base_url="http://127.0.0.1") as anonymous:
        assert anonymous.get("/v1/conversations").status_code == 401
        assert anonymous.post("/v1/messages", json={"idempotency_key": key(), "content": "hi"}).status_code == 401
    with TestClient(create_app(store, "secret", runtime=manager), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer secret"}) as client:
        for bad in [{"idempotency_key": key(), "content": "x" * 4001}, {"idempotency_key": key(), "content": ""},
                    {"idempotency_key": key(), "content": "hi", "user_id": store.identity["user_id"]},
                    {"idempotency_key": key(), "content": "hi", "source": "direct_ui"}, {"idempotency_key": "bad key!", "content": "hi"},
                    {"idempotency_key": key(), "conversation_id": "not-a-uuid", "content": "hi"}]:
            assert client.post("/v1/messages", json=bad).status_code == 422, bad
        assert client.post("/v1/messages", json={"idempotency_key": key(), "content": "   "}).status_code == 409
        assert client.post("/v1/messages", json={"idempotency_key": key(), "conversation_id": str(uuid.uuid4()), "content": "hi"}).status_code == 404
        sent = client.post("/v1/messages", json={"idempotency_key": key(), "content": "hi"})
        assert sent.status_code == 202
        conversation = sent.json()["conversation_id"]
        wait_for(lambda: client.get(f"/v1/conversations/{conversation}").json()["messages"][-1]["status"], lambda s: s == "complete")
        ConversationDetail.model_validate_json(client.get(f"/v1/conversations/{conversation}").content)
        ConversationPage.model_validate_json(client.get("/v1/conversations").content)
        assert client.get(f"/v1/conversations/{uuid.uuid4()}").status_code == 404
        assert client.post(f"/v1/messages/{uuid.uuid4()}/cancel", json={}).status_code == 404
        assert "model.generate" in client.get("/v1/health").json()["capabilities"]
