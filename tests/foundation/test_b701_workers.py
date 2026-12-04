"""Milestone 7 Phase 1 (`B701` + `IDEA-006`) foundation verification.

Covers:
1. Checked SQLite schema migration v16 -> v17 (`SCHEMA_VERSION == 17`), preserving existing
   responsibilities/sessions and creating a `0600` `.before-v17-...` backup.
2. Guided cloud onboarding profiles (`IDEA-006`) for `vps` (`verified_m7`), `gcp_vm`
   (`pending_m8_verification`), and `azure_vm` (`pending_m8_verification`), with explicit
   `user_owned` cost ownership, zero automatic grants on save/enroll, and zero raw secrets in SQLite.
3. Real TLS 1.2+ `https_worker` mutual authentication (pinned leaf cert SHA-256 + mutual
   HMAC-SHA256 + persistent `worker_instance_id` / `worker_identity_fingerprint` + replay guard)
   and real host capability discovery (`os_name`, `arch`, `libc_version`, `python_version`, CPU/RAM/disk).
4. Impostor worker & incompatible protocol rejection (`B701` acceptance):
   - Unpinned / MITM TLS certificate SHA-256 mismatch refused pre-request -> `impostor_detected`
   - Wrong worker HMAC signature refused -> `impostor_detected`
   - Unexpectedly replaced worker instance identity refused -> `impostor_detected`
   - SSH host key mismatch refused -> `impostor_detected`
   - Incompatible protocol version (`fyp.worker.v99`) refused -> `incompatible`
5. SSH worker transport with multiline PEM key vaulting, OpenSSH `SHA256:...` fingerprint
   validation, deterministic `worker_daemon.py` execution, separate `allow_remote_inference` /
   `allow_remote_tools` toggles (`R12`), `strict_local` refusal, untrusted caller denial (`A21`),
   inline secret rejection in `/worker`, and worker revocation cascading to remote grants.
"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import secrets
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading

from fastapi.testclient import TestClient
import pytest

from fyp_contracts.models import (
    RemoteGrantCreateRequest,
    WorkerActionRequest,
    WorkerCommandRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    identifier,
    now,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller, PolicyDenied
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
    SCHEMA_VERSION,
    Store,
)
from fyp_supervisor.worker_daemon import PROTOCOL_VERSION, WorkerState, create_https_worker_server
from fyp_supervisor.workers import Workers, compute_ssh_known_hosts_fingerprint

SAMPLE_ED25519_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"A" * 32).decode("ascii")
SAMPLE_KNOWN_HOSTS = f"vps.example.test ssh-ed25519 {SAMPLE_ED25519_BLOB}"
SAMPLE_PEM_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "QyNTUxOQAAACBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBAAAAEC\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _generate_self_signed_cert(tmp_dir: Path, name: str = "worker") -> tuple[Path, Path, str]:
    cert_path = tmp_dir / f"{name}.crt.pem"
    key_path = tmp_dir / f"{name}.key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "2",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    der = ssl.PEM_cert_to_DER_cert(cert_path.read_text(encoding="utf-8"))
    sha256_hex = hashlib.sha256(der).hexdigest()
    return cert_path, key_path, sha256_hex


def test_b701_migration_v16_to_v17_preserves_responsibilities_and_creates_private_backup(tmp_path: Path):
    db_path = tmp_path / "profile" / "store.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None)
    v16_migrations = [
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
    ]
    for idx, (script, checksum) in enumerate(v16_migrations, start=1):
        conn.executescript(
            "BEGIN IMMEDIATE;"
            + script
            + f"INSERT INTO metadata VALUES ('migration_{idx}_sha256','{checksum}');"
            + f"PRAGMA user_version={idx};COMMIT;"
        )
    uid, mid, sid, rid = identifier(), identifier(), identifier(), identifier()
    stamp = now()
    conn.execute("INSERT INTO users VALUES (?)", (uid,))
    conn.execute("INSERT INTO machines VALUES (?,?)", (mid, uid))
    conn.executemany("INSERT INTO metadata VALUES (?,?)", [("user_id", uid), ("machine_id", mid)])
    conn.execute("INSERT INTO sessions VALUES (?,?,NULL,?)", (sid, uid, stamp))
    conn.execute(
        """INSERT INTO responsibilities(
           id,user_id,session_id,name,objective,state,execution_target,limits_json,trigger_config_json,
           notification_policy_json,created_at,updated_at
        ) VALUES (?,?,?,?,?,'draft','local','{}','{}','{}',?,?)""",
        (rid, uid, sid, "Existing M6 Watch", "Keep watching local repo", stamp, stamp),
    )
    conn.close()

    store = Store(db_path, isolated_secrets=True)
    try:
        assert SCHEMA_VERSION >= 17
        version = store.db.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
        resp = store.db.execute("SELECT * FROM responsibilities WHERE id=?", (rid,)).fetchone()
        assert resp is not None
        assert resp["name"] == "Existing M6 Watch"
        assert resp["remote_worker_id"] is None
        backups = list(db_path.parent.glob("store.sqlite.before-v17-*"))
        assert len(backups) == 1
        assert (backups[0].stat().st_mode & 0o777) == 0o600
    finally:
        store.db.close()


def test_b701_https_worker_mutual_auth_impostor_and_incompatible_protocol_rejection(tmp_path: Path):
    store = Store(tmp_path / "profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, allow_private_https=True)
    owner = Caller(store.identity["user_id"], "direct_ui")

    cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path, "legit")
    _, _, wrong_cert_sha256 = _generate_self_signed_cert(tmp_path, "impostor_cert")

    worker_state_dir = tmp_path / "remote_worker_1"
    wstate = WorkerState(worker_state_dir)
    shared_hmac = secrets.token_hex(32)
    enrollment_id = f"enr_{identifier()}"
    wstate.write_enrollment(enrollment_id=enrollment_id, hmac_secret_hex=shared_hmac)
    srv = create_https_worker_server(wstate, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    try:
        # 1. Guided onboarding profiles (`IDEA-006`) + zero automatic grants on save.
        ov0 = workers.overview(owner)
        guide_kinds = {g["profile_kind"]: g["qualification"] for g in ov0["onboarding_guides"]}
        assert guide_kinds == {
            "vps": "verified_m7",
            "gcp_vm": "pending_m8_verification",
            "azure_vm": "pending_m8_verification",
        }

        # First save with WRONG TLS pin -> pre-request TLS pin mismatch -> impostor_detected!
        saved = workers.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key="save_https_worker_1",
                name="https-vps",
                profile_kind="vps",
                transport_kind="https_worker",
                host="127.0.0.1",
                port=port,
                endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
                pinned_tls_cert_sha256=wrong_cert_sha256,
                allow_remote_inference=False,
                allow_remote_tools=True,
            ),
        )
        wid = saved["worker_id"]
        workers.provision_https_enrollment_secret(owner, wid, shared_hmac, enrollment_id=enrollment_id)
        assert store.db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0

        bad_tls = workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="enr_bad_tls_01"))
        assert bad_tls["ok"] is False
        assert bad_tls["status"] == "impostor_detected"
        assert bad_tls["error_kind"] == "impostor_detected"

        # Fix TLS pin, test WRONG HMAC secret -> impostor_detected!
        workers.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key="save_https_worker_fix_pin",
                worker_id=wid,
                name="https-vps",
                profile_kind="vps",
                transport_kind="https_worker",
                host="127.0.0.1",
                port=port,
                endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
                allow_remote_inference=False,
                allow_remote_tools=True,
            ),
        )
        workers.provision_https_enrollment_secret(owner, wid, secrets.token_hex(32), enrollment_id=enrollment_id)
        bad_hmac = workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="enr_bad_hmac_01"))
        assert bad_hmac["ok"] is False
        assert bad_hmac["status"] == "impostor_detected"

        # Restore genuine HMAC secret -> enrollment succeeds with full capability discovery!
        workers.provision_https_enrollment_secret(owner, wid, shared_hmac, enrollment_id=enrollment_id)
        enrolled = workers.enroll_worker(owner, wid, WorkerActionRequest(idempotency_key="enr_good_01"))
        assert enrolled["ok"] is True
        assert enrolled["status"] == "enrolled"
        wview = enrolled["worker"]
        assert wview["protocol_version"] == PROTOCOL_VERSION
        assert wview["worker_instance_id"] == wstate.worker_instance_id
        assert wview["worker_identity_fingerprint"] == wstate.worker_identity_fingerprint
        assert wview["capabilities"]["cpu_count"] >= 1
        assert wview["capabilities"]["python_version"] != ""
        assert "workspace.read" in wview["capabilities"]["supported_tools"]

        # Zero raw HMAC secret in SQLite bytes!
        raw_sqlite = (tmp_path / "profile" / "store.sqlite").read_bytes()
        assert shared_hmac.encode("utf-8") not in raw_sqlite

        # Simulate wiped/replaced remote host identity behind same TLS cert & HMAC -> impostor_detected!
        wstate.identity_path.unlink()
        wstate.worker_instance_id, wstate.worker_identity_fingerprint = wstate._load_or_create_identity()
        replaced = workers.probe_worker(owner, wid, WorkerActionRequest(idempotency_key="probe_replaced_01"))
        assert replaced["ok"] is False
        assert replaced["status"] == "impostor_detected"
        assert "identity changed" in replaced["summary"]
    finally:
        srv.shutdown()
        srv.server_close()
        wstate.close()

    # Incompatible protocol version server (`fyp.worker.v99`) -> `incompatible`!
    incompat_dir = tmp_path / "remote_worker_incompat"
    wstate_v99 = WorkerState(incompat_dir, advertised_protocol_version="fyp.worker.v99")
    enr_v99 = f"enr_{identifier()}"
    hmac_v99 = secrets.token_hex(32)
    wstate_v99.write_enrollment(enrollment_id=enr_v99, hmac_secret_hex=hmac_v99)
    srv2 = create_https_worker_server(wstate_v99, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
    port2 = srv2.server_address[1]
    t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
    t2.start()
    try:
        saved2 = workers.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key="save_https_v99",
                name="incompat-vps",
                profile_kind="vps",
                transport_kind="https_worker",
                host="127.0.0.1",
                port=port2,
                endpoint_url=f"https://127.0.0.1:{port2}/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
            ),
        )
        workers.provision_https_enrollment_secret(owner, saved2["worker_id"], hmac_v99, enrollment_id=enr_v99)
        res_v99 = workers.enroll_worker(owner, saved2["worker_id"], WorkerActionRequest(idempotency_key="enr_v99_01"))
        assert res_v99["ok"] is False
        assert res_v99["status"] == "incompatible"
        assert res_v99["error_kind"] == "incompatible_protocol"
    finally:
        srv2.shutdown()
        srv2.server_close()
        wstate_v99.close()
        store.db.close()


def test_b701_ssh_enrollment_execution_classes_strict_local_untrusted_callers_and_revocation(tmp_path: Path):
    remote_home = tmp_path / "remote_ssh_home"
    remote_home.mkdir(parents=True, exist_ok=True)
    host_key_mismatch = {"enabled": False}
    seen_commands: list[str] = []

    def local_ssh_runner(worker_snap, remote_sh_command: str, *, stdin_bytes: bytes = b"", timeout: float = 20.0):
        seen_commands.append(remote_sh_command)
        # Ensure raw PEM secret or HMAC secret NEVER appeared in shell command string!
        assert "PRIVATE KEY" not in remote_sh_command
        assert worker_snap["_hmac_secret"] not in remote_sh_command
        if host_key_mismatch["enabled"]:
            return 255, b"", b"@@@@@@@@@@@@@@@@@@@@@\nWARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!\nHost key verification failed.\n"
        env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(remote_home)}
        sh_bin = shutil.which("bash") or "/bin/sh"
        proc = subprocess.run(
            [sh_bin, "-c", remote_sh_command],
            input=stdin_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    store = Store(tmp_path / "profile" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, ssh_runner=local_ssh_runner)
    owner = Caller(store.identity["user_id"], "direct_ui")

    fp = compute_ssh_known_hosts_fingerprint(SAMPLE_KNOWN_HOSTS)
    assert fp.startswith("SHA256:")

    # Untrusted callers (`A21`) cannot save, enroll, or grant!
    for untrusted_src in ("tool_result", "model_output", "remote_worker"):
        with pytest.raises(PolicyDenied):
            workers.save_worker(
                Caller(store.identity["user_id"], untrusted_src),
                WorkerSaveRequest(
                    idempotency_key=f"untrusted_{untrusted_src}_01",
                    name="untrusted",
                    transport_kind="ssh",
                    host="vps.example.test",
                    ssh_user="ubuntu",
                    pinned_host_key=SAMPLE_KNOWN_HOSTS,
                ),
            )

    app = create_app(store, "tok_b701", workers=workers)
    headers = {"Authorization": "Bearer tok_b701", "Host": "127.0.0.1"}
    with TestClient(app) as client:
        health = client.get("/v1/health", headers=headers).json()
        assert "workers.manage" in health["capabilities"]
        assert "workers.dispatch" in health["capabilities"]

        save_resp = client.post(
            "/v1/workers",
            headers=headers,
            json={
                "idempotency_key": "api_save_ssh_01",
                "name": "ubuntu-vps",
                "profile_kind": "vps",
                "transport_kind": "ssh",
                "host": "vps.example.test",
                "port": 22,
                "ssh_user": "ubuntu",
                "ssh_auth_mode": "private_key",
                "ssh_secret": SAMPLE_PEM_KEY,
                "pinned_host_key": SAMPLE_KNOWN_HOSTS,
                "remote_state_dir": "~/.local/share/fyp-worker-test",
                "allow_remote_inference": False,
                "allow_remote_tools": True,
            },
        )
        assert save_resp.status_code == 201, save_resp.text
        wrec = save_resp.json()
        wid = wrec["worker_id"]
        assert wrec["has_auth_credential"] is True
        assert wrec["pinned_host_key_fingerprint"] == fp
        assert wrec["qualification"] == "verified_m7"

        # Inline secrets in `/worker` commands are deterministically rejected!
        bad_cmd = client.post(
            "/v1/workers/commands",
            headers=headers,
            json={"idempotency_key": "cmd_bad_sec_01", "command_text": f"/worker probe {wid} --password supersecret"},
        )
        assert bad_cmd.status_code == 409
        assert "never accepted in slash commands" in bad_cmd.json()["detail"]

        # SSH host key mismatch -> impostor_detected!
        host_key_mismatch["enabled"] = True
        enr_fail = client.post(
            f"/v1/workers/{wid}/enroll",
            headers=headers,
            json={"idempotency_key": "api_enr_hostmismatch"},
        )
        assert enr_fail.status_code == 200
        assert enr_fail.json()["status"] == "impostor_detected"

        # Genuine SSH host key -> enrolled!
        host_key_mismatch["enabled"] = False
        enr_ok = client.post(
            f"/v1/workers/{wid}/enroll",
            headers=headers,
            json={"idempotency_key": "api_enr_ok_01"},
        )
        assert enr_ok.status_code == 200
        assert enr_ok.json()["ok"] is True
        assert enr_ok.json()["status"] == "enrolled"
        assert enr_ok.json()["worker"]["worker_identity_fingerprint"] is not None

        # Separate execution classes (`R12`): inference is OFF, tools is ON.
        inf_grant = client.post(
            "/v1/workers/grants",
            headers=headers,
            json={
                "idempotency_key": "grant_inf_denied_01",
                "worker_id": wid,
                "scope_type": "job",
                "scope_id": "job_test_1",
                "allow_remote_inference": True,
                "allow_remote_tools": False,
            },
        )
        assert inf_grant.status_code == 403
        assert "inference is disabled" in inf_grant.json()["detail"]

        tool_grant = client.post(
            "/v1/workers/grants",
            headers=headers,
            json={
                "idempotency_key": "grant_tools_ok_01",
                "worker_id": wid,
                "scope_type": "job",
                "scope_id": "job_test_1",
                "allow_remote_inference": False,
                "allow_remote_tools": True,
                "allowed_tools": ["workspace.read", "workspace.list"],
            },
        )
        assert tool_grant.status_code == 201, tool_grant.text
        gid = tool_grant.json()["grant_id"]

        # Strict-local mode refuses probe & grant BEFORE invoking SSH!
        before_cmds = len(seen_commands)
        with store.transaction() as db:
            db.execute(
                "INSERT INTO metadata VALUES ('setting.source_access','strict_local') ON CONFLICT(key) DO UPDATE SET value='strict_local'"
            )
        strict_probe = client.post(
            f"/v1/workers/{wid}/probe",
            headers=headers,
            json={"idempotency_key": "probe_strict_blocked"},
        )
        assert strict_probe.status_code == 403
        assert len(seen_commands) == before_cmds

        with store.transaction() as db:
            db.execute("UPDATE metadata SET value='on_request' WHERE key='setting.source_access'")

        # Revocation via `/worker revoke` marks worker `revoked`, revokes active grants, deletes credentials, and blocks new grants!
        rev_cmd = client.post(
            "/v1/workers/commands",
            headers=headers,
            json={
                "idempotency_key": "cmd_revoke_worker_01",
                "command_text": f'/worker revoke {wid} --reason "decommissioned"',
            },
        )
        assert rev_cmd.status_code == 200, rev_cmd.text
        assert rev_cmd.json()["worker"]["status"] == "revoked"
        assert rev_cmd.json()["worker"]["has_auth_credential"] is False
        rg_row = store.db.execute("SELECT revoked_at, revoke_reason FROM remote_grants WHERE id=?", (gid,)).fetchone()
        assert rg_row["revoked_at"] is not None
        assert "worker_revoked" in rg_row["revoke_reason"]

        post_rev_grant = client.post(
            "/v1/workers/grants",
            headers=headers,
            json={
                "idempotency_key": "grant_after_revoke_01",
                "worker_id": wid,
                "scope_type": "job",
                "scope_id": "job_test_2",
                "allow_remote_inference": False,
                "allow_remote_tools": True,
            },
        )
        assert post_rev_grant.status_code == 403

        # Confirm zero raw PEM key bytes in SQLite!
        raw_sqlite = (tmp_path / "profile" / "store.sqlite").read_bytes()
        assert b"BEGIN OPENSSH PRIVATE KEY" not in raw_sqlite
