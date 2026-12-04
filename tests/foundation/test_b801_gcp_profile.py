"""Milestone 8 Phase 1 (`B801`) — Google Cloud Compute Engine VM Worker Profile verification.

Covers:
1. Checked SQLite schema migration v17 -> v18 (`SCHEMA_VERSION >= 18`), backfilling existing
   `vps` (`profile_configured=1`, `verified_live_vps`) and bare M7 `gcp_vm`/`azure_vm` drafts
   (`profile_configured=0`, `pending_live_vm`), creating `worker_diagnostics`, and writing a
   `0600` `.before-v18-...` backup.
2. `gcp_vm` profile validation, cost/lifecycle rules (`cost_owner='user_owned'`,
   `vm_lifecycle_policy='preserve_existing_vm'`, `budget_alert_acknowledged=True`), and strict
   separation from Google Gemini / Vertex AI hosted inference adapters (`B402` / `R12`).
3. Host bootstrap script (`deploy/gcp/bootstrap_gcp_vm.sh`), GCE DMI platform attestation
   (`detected_platform == 'gcp_compute_engine'`), cross-provider DMI mismatch refusal (`A17`:
   Azure DMI on `gcp_vm` -> `status='incompatible'`, `error_kind='incompatible_provider'`), and
   honest `pending_live_vm` tracking on loopback/simulated hosts.
4. Full `gcp_vm` continuity & failure-path acceptance (`E06`, `A17`–`A20`, `A22`, `A24`) over
   pinned SSH + real `worker_daemon.py` with `Store.close()` laptop-off execution, non-destructive
   `revoke_worker` (`preserve_existing_vm`), and `scripts/verify_b801_live_gcp.py` clean exit `2`.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import ssl
import subprocess
import sys
import threading
from typing import Any

from fastapi.testclient import TestClient

from fyp_contracts.models import (
    AgentCommandRequest,
    AgentTriggerConfig,
    CloudVmProfileConfig,
    CreateResponsibilityRequest,
    DeleteHistoryRequest,
    ExportRequest,
    HistoryFolderRequest,
    HistoryProjectRequest,
    RemoteAgentMoveRequest,
    RemoteChangesetResolveRequest,
    RemoteDispatchActionRequest,
    RemoteDispatchCreateRequest,
    RemoteGrantCreateRequest,
    RemoteSnapshotPreviewRequest,
    StopAllRequest,
    WorkerActionRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
    identifier,
    now,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller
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
    SCHEMA_VERSION,
    Store,
)
from fyp_supervisor.worker_daemon import WorkerState, create_https_worker_server
from fyp_supervisor.workers import Workers

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_ED25519_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"G" * 32).decode("ascii")
SAMPLE_GCE_KNOWN_HOSTS = f"gce-vm.example.test ssh-ed25519 {SAMPLE_ED25519_BLOB}"
SAMPLE_PEM_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "QyNTUxOQAAACGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGAAAAEC\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _idk(prefix: str) -> str:
    return f"b801_{prefix}_{secrets.token_hex(6)}"


def _write_dmi_fixture(root: Path, *, sys_vendor: str, product_name: str, chassis_asset_tag: str = "") -> Path:
    dmi = root / f"dmi_{secrets.token_hex(6)}"
    dmi.mkdir(parents=True, exist_ok=True)
    (dmi / "sys_vendor").write_text(sys_vendor + "\n", encoding="utf-8")
    (dmi / "product_name").write_text(product_name + "\n", encoding="utf-8")
    if chassis_asset_tag:
        (dmi / "chassis_asset_tag").write_text(chassis_asset_tag + "\n", encoding="utf-8")
    return dmi


def _generate_self_signed_cert(tmp_dir: Path, name: str = "gce_worker") -> tuple[Path, Path, str]:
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
    return cert_path, key_path, hashlib.sha256(der).hexdigest()


def _make_dmi_ssh_runner(expected_host_key: str, dmi_dir: Path, *, blocked_flag: dict[str, bool] | None = None):
    def _runner(
        worker_snap: dict[str, Any],
        remote_sh_command: str,
        *,
        stdin_bytes: bytes = b"",
        timeout: float = 20.0,
    ) -> tuple[int, bytes, bytes]:
        if blocked_flag and blocked_flag.get("offline"):
            raise ConnectionError("Simulated GCE network / IAP tunnel unreachable")
        pinned = (worker_snap.get("pinned_host_key") or "").strip()
        if pinned != expected_host_key.strip():
            return (255, b"", b"Host key verification failed.\r\n")
        env = dict(os.environ)
        env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '/usr/bin:/bin')}"
        env["FYP_WORKER_DMI_DIR"] = str(dmi_dir)
        proc = subprocess.run(
            ["/bin/sh", "-c", remote_sh_command],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        return (proc.returncode, proc.stdout, proc.stderr)

    return _runner


def _register_workspace(client: TestClient, headers: dict[str, str], name: str, ws_root: Path) -> tuple[str, str]:
    proj = client.post(
        "/v1/history/projects",
        headers=headers,
        json=HistoryProjectRequest(name=name).model_dump(mode="json"),
    ).json()
    folder = client.post(
        "/v1/history/folders",
        headers=headers,
        json=HistoryFolderRequest(project_id=proj["project_id"], relative_path=".").model_dump(mode="json"),
    ).json()
    reg = client.post(
        "/v1/workspaces",
        headers=headers,
        json=WorkspaceRegisterRequest(
            project_id=proj["project_id"],
            name=name,
            root_path=str(ws_root),
            custom_exclusions=[],
        ).model_dump(mode="json"),
    )
    assert reg.status_code == 202, reg.text
    for _ in range(50):
        cov = client.get(f"/v1/workspaces/{proj['project_id']}", headers=headers).json()
        if cov.get("registration_state") != "scanning" and int(cov.get("pending_count", 0)) == 0:
            break
    return proj["project_id"], folder["folder_id"]


def test_b801_migration_v17_to_v18_backfills_worker_profiles_and_private_backup(tmp_path: Path):
    db_path = tmp_path / "profile" / "store.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None)
    v17_migrations = [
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
    ]
    for idx, (script, checksum) in enumerate(v17_migrations, start=1):
        conn.executescript(
            "BEGIN IMMEDIATE;"
            + script
            + f"INSERT INTO metadata VALUES ('migration_{idx}_sha256','{checksum}');"
            + f"PRAGMA user_version={idx};COMMIT;"
        )
    uid, mid = identifier(), identifier()
    w_vps, w_gcp, w_az = identifier(), identifier(), identifier()
    stamp = now()
    conn.execute("INSERT INTO users VALUES (?)", (uid,))
    conn.execute("INSERT INTO machines VALUES (?,?)", (mid, uid))
    conn.executemany("INSERT INTO metadata VALUES (?,?)", [("user_id", uid), ("machine_id", mid)])
    for wid, wname, pkind, qual, st in (
        (w_vps, "M7 VPS", "vps", "verified_m7", "enrolled"),
        (w_gcp, "M7 GCP Draft", "gcp_vm", "pending_m8_verification", "draft"),
        (w_az, "M7 Azure Draft", "azure_vm", "pending_m8_verification", "draft"),
    ):
        conn.execute(
            """INSERT INTO remote_workers(
               id,user_id,name,profile_kind,qualification,transport_kind,host,port,
               ssh_user,ssh_auth_mode,remote_state_dir,hmac_credential_ref,enrollment_id,status,created_at,updated_at
            ) VALUES (?,?,?,?,?,'ssh','example.test',22,'ubuntu','agent','~/.fyp',?,?,?,?,?)""",
            (wid, uid, wname, pkind, qual, f"cred_hmac_{wid[:8]}", f"enr_{wid}", st, stamp, stamp),
        )
    conn.close()

    store = Store(db_path, isolated_secrets=True)
    try:
        assert SCHEMA_VERSION >= 18
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
        backups = list(db_path.parent.glob("store.sqlite.before-v18-*"))
        assert len(backups) == 1
        assert (backups[0].stat().st_mode & 0o777) == 0o600

        rows = {
            r["id"]: r
            for r in store.db.execute(
                "SELECT id, profile_kind, profile_configured, live_verification_status, cloud_profile_json FROM remote_workers"
            ).fetchall()
        }
        assert rows[w_vps]["profile_configured"] == 1
        assert rows[w_vps]["live_verification_status"] == "verified_live_vps"
        assert rows[w_gcp]["profile_configured"] == 0
        assert rows[w_gcp]["live_verification_status"] == "pending_live_vm"
        assert rows[w_az]["profile_configured"] == 0
        assert rows[w_az]["live_verification_status"] == "pending_live_vm"
        assert store.db.execute("SELECT count(*) FROM worker_diagnostics").fetchone()[0] == 0
    finally:
        store.close()


def test_b801_gcp_profile_validation_boundaries_and_gemini_separation(tmp_path: Path):
    db_path = tmp_path / "profile" / "store.sqlite"
    store = Store(db_path, isolated_secrets=True)
    vault = MemoryCredentialVault()
    gce_dmi = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")
    workers = Workers(store, credentials=vault, ssh_runner=_make_dmi_ssh_runner(SAMPLE_GCE_KNOWN_HOSTS, gce_dmi))
    token = "b801-val-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    try:
        with TestClient(app) as client:
            ov0 = client.get("/v1/workers", headers=headers).json()
            guides = {g["profile_kind"]: g for g in ov0["onboarding_guides"]}
            gcp_guide = guides["gcp_vm"]
            assert gcp_guide["profile_implemented"] is True
            assert gcp_guide["live_verification_status"] == "pending_live_vm"
            assert gcp_guide["vm_lifecycle_rule"] == "preserve_existing_vm"
            assert gcp_guide["host_bootstrap_script"] == "deploy/gcp/bootstrap_gcp_vm.sh"
            assert gcp_guide["systemd_unit_path"] == "deploy/gcp/fyp-worker-gcp.service"
            assert "gemini" in gcp_guide["separate_inference_boundary"].lower()

            base_kwargs = {
                "name": "GCE Validation Host",
                "profile_kind": "gcp_vm",
                "transport_kind": "ssh",
                "host": "gce-vm.example.test",
                "port": 22,
                "ssh_user": "ubuntu",
                "ssh_auth_mode": "private_key",
                "ssh_secret": SAMPLE_PEM_KEY,
                "pinned_host_key": SAMPLE_GCE_KNOWN_HOSTS,
                "remote_state_dir": str(tmp_path / "gce_state"),
            }

            invalid_profiles = [
                # Missing/invalid zone
                {"gcp_zone": "", "gcp_instance_name": "fyp-vm-1"},
                {"gcp_zone": "US-CENTRAL1-A", "gcp_instance_name": "fyp-vm-1"},
                {"gcp_zone": "us-central1", "gcp_instance_name": "fyp-vm-1"},
                # Missing/invalid instance name
                {"gcp_zone": "us-central1-a", "gcp_instance_name": ""},
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "Invalid_Upper"},
                # Secret or invalid project slug
                {
                    "gcp_zone": "us-central1-a",
                    "gcp_instance_name": "fyp-vm-1",
                    "gcp_project_ref": "AIzaSySecretKey123456789012345678901234",
                },
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "gcp_project_ref": "bad"},
                # Cross-provider Azure fields or ingress on GCE
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "azure_region": "eastus"},
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "ingress_mode": "azure_bastion_tunnel"},
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "ingress_mode": "pinned_https"},
                # Coupling with hosted Gemini / Vertex AI inference forbidden
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "hosted_inference_coupled": True},
                # Unacknowledged budget ownership forbidden
                {"gcp_zone": "us-central1-a", "gcp_instance_name": "fyp-vm-1", "budget_alert_acknowledged": False},
            ]
            for idx, bad_cp in enumerate(invalid_profiles):
                resp = client.post(
                    "/v1/workers",
                    headers=headers,
                    json={
                        **base_kwargs,
                        "idempotency_key": _idk(f"bad_{idx}"),
                        "cloud_profile": {
                            "version": 1,
                            "vm_lifecycle_policy": "preserve_existing_vm",
                            "hosted_inference_coupled": False,
                            "budget_alert_acknowledged": True,
                            **bad_cp,
                        },
                    },
                )
                assert resp.status_code in (400, 403, 409, 422), f"Case {idx} unexpectedly succeeded: {resp.text}"

            # Destructive vm_lifecycle_policy rejected at contract/validation boundary
            destr = client.post(
                "/v1/workers",
                headers=headers,
                json={
                    **base_kwargs,
                    "idempotency_key": _idk("bad_destr"),
                    "cloud_profile": {
                        "version": 1,
                        "gcp_zone": "us-central1-a",
                        "gcp_instance_name": "fyp-vm-1",
                        "vm_lifecycle_policy": "delete_vm_on_revoke",
                    },
                },
            )
            assert destr.status_code in (400, 403, 409, 422)

            # Valid GCE profile saves cleanly with zero hosted Gemini/Vertex coupling and zero raw secrets in SQLite
            good = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("good_gcp"),
                    **base_kwargs,
                    cloud_profile=CloudVmProfileConfig(
                        gcp_project_ref="my-gce-proj-01",
                        gcp_zone="us-central1-a",
                        gcp_instance_name="fyp-gce-worker-01",
                        ingress_mode="gcp_iap_tunnel",
                    ),
                ).model_dump(mode="json"),
            )
            assert good.status_code == 201, good.text
            g_body = good.json()
            assert g_body["profile_configured"] is True
            assert g_body["live_verification_status"] == "pending_live_vm"
            assert g_body["cost_owner"] == "user_owned"
            assert g_body["allow_remote_inference"] is False
            assert g_body["allow_remote_tools"] is False
            assert g_body["cloud_profile"]["gcp_zone"] == "us-central1-a"
            assert g_body["cloud_profile"]["gcp_instance_name"] == "fyp-gce-worker-01"
            assert g_body["cloud_profile"]["service_unit_name"] == "fyp-worker-gcp.service"
            assert g_body["cloud_profile"]["hosted_inference_coupled"] is False
            assert g_body["cloud_profile"]["vm_lifecycle_policy"] == "preserve_existing_vm"

            # Enrolling GCE worker never touches external_providers / external_grants (Gemini adapter boundary)
            enr = client.post(
                f"/v1/workers/{g_body['worker_id']}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_good"), start_daemon=False).model_dump(mode="json"),
            ).json()
            assert enr["ok"] is True
            assert enr["worker"]["capabilities"]["detected_platform"] == "gcp_compute_engine"
            assert store.db.execute("SELECT count(*) FROM external_providers").fetchone()[0] == 0
            assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0
            assert store.db.execute("SELECT count(*) FROM remote_grants").fetchone()[0] == 0

            # Enable tools, issue grant, then change gcp_instance_name -> resets to 'draft' and revokes grant
            owner = Caller(store.identity["user_id"], "direct_ui")
            client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("enable_tools"),
                    worker_id=g_body["worker_id"],
                    **base_kwargs,
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        gcp_project_ref="my-gce-proj-01",
                        gcp_zone="us-central1-a",
                        gcp_instance_name="fyp-gce-worker-01",
                        ingress_mode="gcp_iap_tunnel",
                    ),
                ).model_dump(mode="json"),
            )
            grant = workers.create_grant(
                owner,
                RemoteGrantCreateRequest(
                    idempotency_key=_idk("grant"),
                    worker_id=g_body["worker_id"],
                    scope_type="job",
                    scope_id=identifier(),
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                ),
            )
            assert grant["revoked_at"] is None

            changed = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("change_inst"),
                    worker_id=g_body["worker_id"],
                    **base_kwargs,
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        gcp_project_ref="my-gce-proj-01",
                        gcp_zone="europe-west1-b",
                        gcp_instance_name="fyp-gce-worker-02",
                        ingress_mode="gcp_iap_tunnel",
                    ),
                ).model_dump(mode="json"),
            ).json()
            assert changed["status"] == "draft"
            rev_row = store.db.execute(
                "SELECT revoked_at, revoke_reason FROM remote_grants WHERE id=?", (grant["grant_id"],)
            ).fetchone()
            assert rev_row["revoked_at"] is not None
            assert rev_row["revoke_reason"] == "worker_target_or_pin_changed"

            # Verify zero raw PEM secret in SQLite or WAL
            for db_file in (db_path, Path(f"{db_path}-wal")):
                if db_file.exists():
                    assert b"GGGGGGGGGGGGGGGGGGGG" not in db_file.read_bytes()
    finally:
        store.close()


def test_b801_host_bootstrap_script_and_cross_provider_dmi_attestation(tmp_path: Path):
    bootstrap = ROOT / "deploy/gcp/bootstrap_gcp_vm.sh"
    assert bootstrap.is_file()
    gce_dmi = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")
    azure_dmi = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag="7783-7084-3265-9085-8269-3286-77",
    )

    # 1. Host bootstrap succeeds on GCE DMI and installs 0700 state dir + 0600 systemd unit
    boot_state = tmp_path / "boot_state"
    boot_systemd = tmp_path / "boot_systemd"
    ok_boot = subprocess.run(
        [
            str(bootstrap),
            "--state-dir",
            str(boot_state),
            "--systemd-dir",
            str(boot_systemd),
            "--dmi-dir",
            str(gce_dmi),
            "--host-label",
            "gce-vm.example.test",
            "--allow-root",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert ok_boot.returncode == 0, ok_boot.stderr
    assert "gce_attested:         1" in ok_boot.stdout
    assert (boot_state.stat().st_mode & 0o777) == 0o700
    unit_installed = boot_systemd / "fyp-worker-gcp.service"
    assert unit_installed.is_file()
    assert (unit_installed.stat().st_mode & 0o777) == 0o600
    assert str(boot_state) in unit_installed.read_text(encoding="utf-8")

    # Host bootstrap refuses Azure DMI when run without --allow-non-gce
    bad_boot = subprocess.run(
        [
            str(bootstrap),
            "--state-dir",
            str(tmp_path / "bad_boot"),
            "--systemd-dir",
            str(tmp_path / "bad_sd"),
            "--dmi-dir",
            str(azure_dmi),
            "--allow-root",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_boot.returncode == 3
    assert "does not match Google Compute Engine" in bad_boot.stderr

    # 2. A17 cross-provider DMI mismatch refusal: Azure VM DMI rejected when enrolling as `gcp_vm`
    store = Store(tmp_path / "cross" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    owner = Caller(store.identity["user_id"], "direct_ui")
    workers_mismatch = Workers(
        store,
        credentials=vault,
        allow_private_https=True,
        ssh_runner=_make_dmi_ssh_runner(SAMPLE_GCE_KNOWN_HOSTS, azure_dmi),
    )
    try:
        saved_mis = workers_mismatch.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key=_idk("mis_save"),
                name="Mislabeled Azure Host",
                profile_kind="gcp_vm",
                cloud_profile=CloudVmProfileConfig(gcp_zone="us-central1-a", gcp_instance_name="wrong-cloud-vm"),
                transport_kind="ssh",
                host="gce-vm.example.test",
                port=22,
                ssh_user="ubuntu",
                ssh_auth_mode="agent",
                pinned_host_key=SAMPLE_GCE_KNOWN_HOSTS,
                remote_state_dir=str(tmp_path / "mis_state"),
            ),
        )
        enr_mis = workers_mismatch.enroll_worker(
            owner, saved_mis["worker_id"], WorkerActionRequest(idempotency_key=_idk("mis_enr"), start_daemon=False)
        )
        assert enr_mis["ok"] is False
        assert enr_mis["status"] == "incompatible"
        assert enr_mis["error_kind"] == "incompatible_provider"
        assert "azure" in (enr_mis["summary"] or "").lower()

        # 3. Real TLS 1.2+ `https_worker` with GCE DMI succeeds and keeps `pending_live_vm` on loopback
        cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path)
        https_state = WorkerState(tmp_path / "https_gce_state", dmi_dir=gce_dmi)
        saved_tls = workers_mismatch.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key=_idk("tls_save"),
                name="Pinned HTTPS GCE Worker",
                profile_kind="gcp_vm",
                cloud_profile=CloudVmProfileConfig(
                    gcp_zone="europe-west1-b",
                    gcp_instance_name="gce-tls-worker-01",
                    ingress_mode="pinned_https",
                ),
                transport_kind="https_worker",
                host="127.0.0.1",
                port=443,
                endpoint_url="https://127.0.0.1:443/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
                remote_state_dir=str(tmp_path / "https_gce_state"),
            ),
        )
        w_row = store.db.execute("SELECT * FROM remote_workers WHERE id=?", (saved_tls["worker_id"],)).fetchone()
        hmac_secret = vault.get(w_row["hmac_credential_ref"])
        https_state.write_enrollment(enrollment_id=w_row["enrollment_id"], hmac_secret_hex=hmac_secret)
        srv = create_https_worker_server(https_state, host="127.0.0.1", port=0, certfile=cert_path, keyfile=key_path)
        port = srv.server_address[1]
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()
        try:
            updated_tls = workers_mismatch.save_worker(
                owner,
                WorkerSaveRequest(
                    idempotency_key=_idk("tls_save_port"),
                    worker_id=saved_tls["worker_id"],
                    name="Pinned HTTPS GCE Worker",
                    profile_kind="gcp_vm",
                    cloud_profile=CloudVmProfileConfig(
                        gcp_zone="europe-west1-b",
                        gcp_instance_name="gce-tls-worker-01",
                        ingress_mode="pinned_https",
                    ),
                    transport_kind="https_worker",
                    host="127.0.0.1",
                    port=port,
                    endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
                    pinned_tls_cert_sha256=cert_sha256,
                    remote_state_dir=str(tmp_path / "https_gce_state"),
                ),
            )
            enr_tls = workers_mismatch.enroll_worker(
                owner, updated_tls["worker_id"], WorkerActionRequest(idempotency_key=_idk("tls_enr"))
            )
            assert enr_tls["ok"] is True
            assert enr_tls["status"] == "enrolled"
            assert enr_tls["worker"]["capabilities"]["detected_platform"] == "gcp_compute_engine"
            assert enr_tls["worker"]["capabilities"]["dmi_vendor"] == "Google"
            # Loopback 127.0.0.1 must never falsely mark live cloud VM verified!
            assert enr_tls["worker"]["live_verification_status"] == "pending_live_vm"
        finally:
            srv.shutdown()
            srv.server_close()
            https_state.close()
    finally:
        store.close()


def test_b801_gcp_ssh_e06_continuity_a18_a19_a20_a22_a24_and_non_destructive_revoke(tmp_path: Path):
    db_path = tmp_path / "laptop" / "store.sqlite"
    vault = MemoryCredentialVault()
    remote_state_dir = tmp_path / "remote_gce_vm_state"
    sibling_vm_workload = tmp_path / "existing_user_vm_service.txt"
    sibling_vm_workload.write_text("existing user-owned GCE workload must stay untouched\n", encoding="utf-8")

    ws_root = tmp_path / "workspace"
    ws_root.mkdir(parents=True)
    (ws_root / "roadmap.md").write_text("# GCE Continuity\nRun remote worker on Compute Engine.\n", encoding="utf-8")
    (ws_root / ".env").write_text("GCP_LOCAL_SECRET=NEVER_UPLOAD_801\n", encoding="utf-8")

    gce_dmi = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")
    net_flag = {"offline": False}
    ssh_runner = _make_dmi_ssh_runner(SAMPLE_GCE_KNOWN_HOSTS, gce_dmi, blocked_flag=net_flag)
    token = "b801-e06-token"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    def _open_laptop():
        st = Store(db_path, isolated_secrets=True)
        wk = Workers(st, credentials=vault, ssh_runner=ssh_runner)
        ap = create_app(st, token, workers=wk)
        return st, wk, ap

    store, workers, app = _open_laptop()
    try:
        with TestClient(app) as client:
            gce = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_gce"),
                    name="Owner GCE Ubuntu VM",
                    profile_kind="gcp_vm",
                    cloud_profile=CloudVmProfileConfig(
                        gcp_project_ref="owner-gce-dev-01",
                        gcp_zone="us-central1-a",
                        gcp_instance_name="fyp-gce-ubuntu-01",
                        ingress_mode="ssh_direct",
                    ),
                    transport_kind="ssh",
                    host="gce-vm.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_GCE_KNOWN_HOSTS,
                    remote_state_dir=str(remote_state_dir),
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            ).json()
            worker_id = gce["worker_id"]

            enr = client.post(
                f"/v1/workers/{worker_id}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_gce"), start_daemon=False).model_dump(mode="json"),
            ).json()
            assert enr["ok"] is True
            assert enr["worker"]["capabilities"]["detected_platform"] == "gcp_compute_engine"

            proj_id, folder_id = _register_workspace(client, headers, "GCE Project", ws_root)

            # Preview snapshot (includes roadmap.md, excludes .env)
            obj_e06 = "Inspect roadmap.md and update it while laptop Store is closed"
            snap = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_e06"),
                    worker_id=worker_id,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_e06,
                ).model_dump(mode="json"),
            ).json()
            assert "roadmap.md" in [f["relative_path"] for f in snap["files"]]
            assert ".env" not in [f["relative_path"] for f in snap["files"]]

            # Move recurring responsibility to GCE VM (`fencing_token == 1`) + dispatch job
            resp_rec = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("create_agent"),
                    name="GCE Repo Monitor",
                    objective="Check roadmap status periodically",
                    project_id=proj_id,
                    folder_id=folder_id,
                    allowed_tools=["files.read"],
                    trigger_config=AgentTriggerConfig(interval_seconds=1, min_wakeup_seconds=1),
                ).model_dump(mode="json"),
            ).json()
            rid = resp_rec["responsibility_id"]

            moved = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("move_gce"),
                    responsibility_id=rid,
                    worker_id=worker_id,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            ).json()
            moved_disp_id = moved["dispatch_id"]
            assert moved["fencing_token"] == 1

            disp_e06 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_e06"),
                    worker_id=worker_id,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective=obj_e06,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read", "workspace.write"],
                    lease_seconds=300,
                    remote_actions=[
                        {"tool": "workspace.read", "path": "roadmap.md"},
                        {"tool": "workspace.write", "path": "roadmap.md", "content": "# GCE Continuity\nUpdated on GCE.\n"},
                    ],
                ).model_dump(mode="json"),
            ).json()
            e06_dispatch_id = disp_e06["dispatch_id"]

        # Close laptop Store ("laptop off") while GCE WorkerState executes independently!
        store.close()
        w_state = WorkerState(remote_state_dir, dmi_dir=gce_dmi)
        try:
            tick1 = w_state.execute_pending_work()
            by_d1 = {o["dispatch_id"]: o["outcome"] for o in tick1["outcomes"]}
            assert by_d1[e06_dispatch_id] == "succeeded"
            assert by_d1[moved_disp_id] == "checkpointed"

            with w_state.transaction() as wdb:
                wdb.execute(
                    "UPDATE worker_wakeups SET eligible_at_epoch=0 WHERE dispatch_id=? AND state='scheduled'",
                    (moved_disp_id,),
                )
            tick2 = w_state.execute_pending_work()
            by_d2 = {o["dispatch_id"]: o["outcome"] for o in tick2["outcomes"]}
            assert by_d2[moved_disp_id] == "skipped_unchanged"
        finally:
            w_state.close()

        # Edit local roadmap.md before sync to trigger A19 conflict preservation (`conflict_local_modified`)
        (ws_root / "roadmap.md").write_text("# GCE Continuity\nEdited locally while laptop offline.\n", encoding="utf-8")

        store, workers, app = _open_laptop()
        with TestClient(app) as client:
            synced = client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_1")).model_dump(mode="json"),
            ).json()
            assert synced["events_imported"] >= 2
            assert synced["conflicts_detected"] == 1
            ov1 = client.get("/v1/workers", headers=headers).json()
            cs_list = [c for c in ov1["changesets"] if c["dispatch_id"] == e06_dispatch_id]
            assert len(cs_list) == 1
            assert cs_list[0]["conflict_status"] == "conflict_local_modified"

            # Explicit keep_local preserves local file
            kept = client.post(
                f"/v1/workers/changesets/{cs_list[0]['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key=_idk("keep_local"), resolution="keep_local"
                ).model_dump(mode="json"),
            )
            assert kept.status_code == 200 and kept.json()["resolution_state"] == "kept_local"
            assert "Edited locally" in (ws_root / "roadmap.md").read_text(encoding="utf-8")

            # A18: Missing laptop-only dependency -> waiting_input (missing_dependency)
            obj_a18 = "Sign artifact with laptop hardware token"
            snap_a18 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_a18"),
                    worker_id=worker_id,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_a18,
                ).model_dump(mode="json"),
            ).json()
            disp_a18 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_a18"),
                    worker_id=worker_id,
                    snapshot_id=snap_a18["snapshot_id"],
                    expected_manifest_sha256=snap_a18["manifest_sha256"],
                    expected_snapshot_sha256=snap_a18["snapshot_sha256"],
                    session_id=snap_a18["session_id"],
                    objective=obj_a18,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                    required_laptop_paths=["/home/owner/laptop_usb_dongle.pem"],
                    remote_actions=[{"tool": "workspace.read", "path": "roadmap.md"}],
                ).model_dump(mode="json"),
            ).json()
            w_state = WorkerState(remote_state_dir, dmi_dir=gce_dmi)
            try:
                w_state.execute_pending_work()
            finally:
                w_state.close()
            client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_a18")).model_dump(mode="json"),
            )
            d_a18 = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}[
                disp_a18["dispatch_id"]
            ]
            assert d_a18["remote_status"] == "waiting_input"
            assert "/home/owner/laptop_usb_dongle.pem" in (d_a18["missing_dependency"] or "")

            # A20: Lost-ack reconciliation + reclaim fencing
            obj_a20 = "Read roadmap once despite lost IAP ack"
            snap_a20 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_a20"),
                    worker_id=worker_id,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_a20,
                ).model_dump(mode="json"),
            ).json()

            def _drop_ack(_did: str) -> None:
                workers._post_submit_fault_hook = None
                raise ConnectionError("Simulated GCE IAP tunnel drop after worker commit")

            workers._post_submit_fault_hook = _drop_ack
            disp_a20 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_a20"),
                    worker_id=worker_id,
                    snapshot_id=snap_a20["snapshot_id"],
                    expected_manifest_sha256=snap_a20["manifest_sha256"],
                    expected_snapshot_sha256=snap_a20["snapshot_sha256"],
                    session_id=snap_a20["session_id"],
                    objective=obj_a20,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                ).model_dump(mode="json"),
            ).json()
            assert disp_a20["submission_state"] == "ack_uncertain"

            rec_a20 = client.post(
                f"/v1/workers/dispatches/{disp_a20['dispatch_id']}/reconcile",
                headers=headers,
                json=RemoteDispatchActionRequest(idempotency_key=_idk("rec_a20")).model_dump(mode="json"),
            ).json()
            assert rec_a20["submission_state"] == "acknowledged"

            reclaimed = client.post(
                "/v1/agents/commands",
                headers=headers,
                json=AgentCommandRequest(
                    idempotency_key=_idk("reclaim_gce"),
                    command=f"/agent reclaim {rid}",
                ).model_dump(mode="json"),
            ).json()
            assert reclaimed["responsibility"]["execution_target"] == "local"
            assert reclaimed["responsibility"]["remote_worker_id"] is None
            fence_row = store.db.execute(
                "SELECT current_fencing_token, owner_location FROM remote_task_fences WHERE logical_task_id=?",
                (moved["logical_task_id"],),
            ).fetchone()
            assert fence_row["current_fencing_token"] == 2
            assert fence_row["owner_location"] == "reclaimed_local"

            # A22: Offline session deletion -> pending_remote_ack -> acknowledged on reconnect sync
            net_flag["offline"] = True
            del_res = client.post(
                f"/v1/history/sessions/{snap_a18['session_id']}/delete",
                headers=headers,
                json=DeleteHistoryRequest(idempotency_key=_idk("del_offline")).model_dump(mode="json"),
            ).json()
            assert del_res["remote_sync_state"] == "pending_remote_ack"
            net_flag["offline"] = False
            sync_del = client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_del")).model_dump(mode="json"),
            ).json()
            assert sync_del["deletions_acknowledged"] == 1

            # A24: Offline /stop all + lease expiry
            snap_short = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_short"),
                    worker_id=worker_id,
                    objective="Expiring GCE job",
                ).model_dump(mode="json"),
            ).json()
            disp_short = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_short"),
                    worker_id=worker_id,
                    snapshot_id=snap_short["snapshot_id"],
                    expected_manifest_sha256=snap_short["manifest_sha256"],
                    expected_snapshot_sha256=snap_short["snapshot_sha256"],
                    session_id=snap_short["session_id"],
                    objective="Expiring GCE job",
                    lease_seconds=30,
                ).model_dump(mode="json"),
            ).json()
            snap_long = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_long"),
                    worker_id=worker_id,
                    objective="Cancelable GCE job",
                ).model_dump(mode="json"),
            ).json()
            disp_long = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_long"),
                    worker_id=worker_id,
                    snapshot_id=snap_long["snapshot_id"],
                    expected_manifest_sha256=snap_long["manifest_sha256"],
                    expected_snapshot_sha256=snap_long["snapshot_sha256"],
                    session_id=snap_long["session_id"],
                    objective="Cancelable GCE job",
                    lease_seconds=300,
                ).model_dump(mode="json"),
            ).json()

            net_flag["offline"] = True
            stop_res = client.post(
                "/v1/agents/stop-all",
                headers=headers,
                json=StopAllRequest(idempotency_key=_idk("stop_all"), reason="gce_offline_stop").model_dump(mode="json"),
            )
            assert stop_res.status_code == 200
            expired_iso = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            with store.transaction() as db:
                db.execute("UPDATE remote_dispatches SET lease_expires_at=? WHERE id=?", (expired_iso, disp_short["dispatch_id"]))
            d_after_stop = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}
            assert d_after_stop[disp_short["dispatch_id"]]["cancel_state"] == "lease_expired"
            assert d_after_stop[disp_long["dispatch_id"]]["cancel_state"] == "cancel_requested_pending_ack"

            net_flag["offline"] = False
            sync_stop = client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_stop")).model_dump(mode="json"),
            ).json()
            assert sync_stop["cancellations_confirmed"] >= 1
            d_settled = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}
            assert d_settled[disp_long["dispatch_id"]]["cancel_state"] == "confirmed_cancelled"

            # Export portability check + non-destructive revoke (`preserve_existing_vm`)
            export_dir = tmp_path / "exports"
            export_dir.mkdir(parents=True)
            exp_path = Path(
                client.post(
                    "/v1/data/export",
                    headers=headers,
                    json=ExportRequest(directory=str(export_dir)).model_dump(mode="json"),
                ).json()["path"]
            )
            assert b"GGGGGGGGGGGGGGGGGGGG" not in exp_path.read_bytes()

            rev = client.post(
                f"/v1/workers/{worker_id}/revoke",
                headers=headers,
                json=WorkerRevokeRequest(idempotency_key=_idk("revoke"), reason="owner_done_b801").model_dump(mode="json"),
            ).json()
            assert rev["status"] == "revoked"
            assert sibling_vm_workload.is_file()
            assert remote_state_dir.is_dir()

        # Live verifier CLI exits cleanly with code 2 when unconfigured and refuses tender/.env
        cli_unconfigured = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_b801_live_gcp.py")],
            env={k: v for k, v in os.environ.items() if k != "FYP_LIVE_GCP_ENV"},
            text=True,
            capture_output=True,
            check=False,
        )
        assert cli_unconfigured.returncode == 2
        assert "FYP_LIVE_GCP_ENV" in cli_unconfigured.stderr

        cli_forbidden = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_b801_live_gcp.py"), "--env-file", "/home/goraya/Desktop/tender/.env"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert cli_forbidden.returncode != 0
        assert "Refusing to read unrelated application .env" in cli_forbidden.stderr
    finally:
        store.close()
