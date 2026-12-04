import json
import sqlite3
import pytest
from pydantic import ValidationError
from fyp_contracts.models import StartCheck, Identity, identifier, now
from fyp_supervisor.store import Store


def test_strict_versioned_records_reject_authority_injection():
    for data in [{"idempotency_key": "abcdefgh", "source": "direct_ui"},
                 {"version": 2, "idempotency_key": "abcdefgh"},
                 {"idempotency_key": "abcdefgh", "steps": "10"},
                 {"idempotency_key": "abcdefgh", "steps": 1000}]:
        with pytest.raises(ValidationError):
            StartCheck.model_validate_json(json.dumps(data))


def test_identity_persists_and_events_outbox_are_atomic(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    first = store.public_identity()
    Identity.model_validate_json(json.dumps(first))
    session = identifier()
    with store.transaction() as db:
        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (session, first["user_id"], None, now()))
    with pytest.raises(RuntimeError):
        with store.transaction() as db:
            store.event(db, session_id=session, job_id=None, kind="test", data={})
            raise RuntimeError("simulated failure before commit")
    assert store.events() == []
    assert store.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0
    with store.transaction() as db:
        store.event(db, session_id=session, job_id=None, kind="test", data={})
    store.close()
    reopened = Store(tmp_path / "state.sqlite")
    assert reopened.public_identity() == first
    assert reopened.events()[0]["session_sequence"] == 1
    assert reopened.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
    reopened.close()


def test_migration_failure_backup_and_newer_version_refusal(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE important (value TEXT)")
        db.execute("INSERT INTO important VALUES ('preserve')")
    with pytest.raises(RuntimeError, match="backup"):
        Store(path)
    backup = next(tmp_path.glob("legacy.sqlite.before-v1-*"))
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT value FROM important").fetchone()[0] == "preserve"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError, match="newer"):
        Store(path)


def test_checked_migration_restore_path(tmp_path):
    path = tmp_path / "state.sqlite"
    store = Store(path)
    identity = store.public_identity()
    backup = tmp_path / "restore.sqlite"
    store.backup(backup)
    store.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE metadata SET value='bad' WHERE key='migration_1_sha256'")
    db.close()
    with pytest.raises(RuntimeError, match="checksum"):
        Store(path)
    # With the service closed, preserve the failed DB before restoring a
    # consistent SQLite backup. No WAL file from a running service is copied.
    path.rename(tmp_path / "failed.sqlite")
    backup.rename(path)
    restored = Store(path)
    assert restored.public_identity() == identity
    restored.close()
