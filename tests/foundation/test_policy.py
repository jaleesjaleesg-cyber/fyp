from datetime import datetime, timedelta, timezone
import pytest
from fyp_supervisor.policy import Caller, PolicyDenied, evaluate, require_owner, issue_local_grant, Gateway
from fyp_contracts.models import identifier, now
from fyp_supervisor.store import Store


def valid():
    return {"user_id": "owner", "job_id": "job", "capability": "synthetic.run", "location": "local_process",
            "policy_version": 1, "revoked_at": None, "expires_at": (datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()}


def test_untrusted_text_and_foreign_identity_cannot_issue_grants():
    for source in ["model", "tool_result", "imported_memory", "worker", "remote", "file"]:
        with pytest.raises(PolicyDenied):
            require_owner(Caller("owner", source), "owner")
    with pytest.raises(PolicyDenied):
        require_owner(Caller("foreign", "direct_ui"), "owner")
    require_owner(Caller("owner", "direct_ui"), "owner")


@pytest.mark.parametrize("changes", [{"job_id": "other"}, {"user_id": "foreign"}, {"revoked_at": "now"},
                                   {"expires_at": "2000-01-01T00:00:00+00:00"}, {"policy_version": 2},
                                   {"location": "remote_colab"}, {"capability": "shell.exec"}])
def test_grants_cannot_expand_scope(changes):
    grant = dict(valid(), **changes)
    assert not evaluate(grant, user_id="owner", job_id="job", capability="synthetic.run", location="local_process")[0]


def test_default_denial_for_models_network_and_unregistered_tools():
    for cap, location in [("model.generate", "local_process"), ("file.read", "local_process"),
                          ("synthetic.run", "remote_colab"), ("shell.exec", "local_process")]:
        assert not evaluate(valid(), user_id="owner", job_id="job", capability=cap, location=location)[0]
    assert evaluate(valid(), user_id="owner", job_id="job", capability="synthetic.run", location="local_process")[0]


def test_real_grant_and_gateway_revocation_prevent_execution(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    session, command, job = identifier(), identifier(), identifier()
    owner = store.identity["user_id"]
    with store.transaction() as db:
        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (session, owner, None, now()))
        db.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (command, owner, "test-command", "hash", "direct_ui", now()))
        with pytest.raises(PolicyDenied):
            issue_local_grant(db, store=store, caller=Caller(owner, "tool_result"), command_id=command, job_id=job)
        grant = issue_local_grant(db, store=store, caller=Caller(owner, "direct_ui"), command_id=command, job_id=job)
        db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (job, session, owner, grant, command, "queued", 0, 10, 100, now(), now(), None))
    executed = []
    gateway = Gateway(store)
    # Nonregistered capabilities never execute even with a valid grant.
    with pytest.raises(PolicyDenied):
        gateway.execute(job_id=job, capability="shell.exec", location="local_process", operation=lambda *args: executed.append(True))
    assert not executed
    gateway.execute(job_id=job, capability="synthetic.run", location="local_process", operation=lambda *args: executed.append(True))
    assert len(executed) == 1
    with store.transaction() as db:
        db.execute("UPDATE grants SET revoked_at=? WHERE id=?", (now(), grant))
    with pytest.raises(PolicyDenied):
        gateway.execute(job_id=job, capability="synthetic.run", location="local_process", operation=lambda *args: executed.append(True))
    assert len(executed) == 1
    assert store.events()[-1]["data"]["allowed"] is False
    store.close()
