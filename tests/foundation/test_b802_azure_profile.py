"""Milestone 8 Phase 2 (`B802`) — Microsoft Azure Virtual Machine Worker Profile verification.

Covers:
1. `azure_vm` profile validation, bare unconfigured draft refusal (`FLG-084`/`FLG-086`), cost/lifecycle
   rules (`cost_owner='user_owned'`, `vm_lifecycle_policy='preserve_existing_vm'`,
   `budget_alert_acknowledged=True`, free Azure credits support per `IDEA-006`), and strict separation
   from Azure OpenAI / Azure AI Foundry hosted inference adapters (`M5 / B901` & `R12`).
2. Host bootstrap script (`deploy/azure/bootstrap_azure_vm.sh`), Azure Hyper-V DMI chassis attestation
   (`7783-7084-3265-9085-8269-3286-77` & `Microsoft Corporation` / `Virtual Machine`), cross-provider
   DMI mismatch refusal (`A17`: GCE DMI on `azure_vm` -> `status='incompatible'`,
   `error_kind='incompatible_provider'`), and honest `pending_live_vm` tracking on loopback/simulated hosts.
3. Full `azure_vm` continuity & failure-path acceptance (`E06`, `A14`, `A17`–`A20`, `A22`, `A24`) over
   pinned SSH + real `worker_daemon.py` with `Store.close()` laptop-off execution, `apply_remote`
   conflict resolution, non-destructive `revoke_worker` (`preserve_existing_vm`), and
   `scripts/verify_b802_live_azure.py` clean exit `2` + unrelated `.env` refusal.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import secrets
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
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller
from fyp_supervisor.store import Store
from fyp_supervisor.worker_daemon import WorkerState, create_https_worker_server
from fyp_supervisor.workers import Workers

ROOT = Path(__file__).resolve().parents[2]
AZURE_CHASSIS_TAG = "7783-7084-3265-9085-8269-3286-77"
SAMPLE_ED25519_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"Z" * 32).decode("ascii")
SAMPLE_AZURE_KNOWN_HOSTS = f"azure-vm.example.test ssh-ed25519 {SAMPLE_ED25519_BLOB}"
SAMPLE_AZURE_PEM_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "QyNTUxOQAAACZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZAAAAEC\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _idk(prefix: str) -> str:
    return f"b802_{prefix}_{secrets.token_hex(6)}"


def _write_dmi_fixture(root: Path, *, sys_vendor: str, product_name: str, chassis_asset_tag: str = "") -> Path:
    dmi = root / f"dmi_{secrets.token_hex(6)}"
    dmi.mkdir(parents=True, exist_ok=True)
    (dmi / "sys_vendor").write_text(sys_vendor + "\n", encoding="utf-8")
    (dmi / "product_name").write_text(product_name + "\n", encoding="utf-8")
    if chassis_asset_tag:
        (dmi / "chassis_asset_tag").write_text(chassis_asset_tag + "\n", encoding="utf-8")
    return dmi


def _generate_self_signed_cert(tmp_dir: Path, name: str = "azure_worker") -> tuple[Path, Path, str]:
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
            raise ConnectionError("Simulated Azure NSG / Bastion tunnel unreachable")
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


def test_b802_azure_profile_validation_boundaries_and_foundry_separation(tmp_path: Path):
    db_path = tmp_path / "profile" / "store.sqlite"
    store = Store(db_path, isolated_secrets=True)
    vault = MemoryCredentialVault()
    azure_dmi = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )
    workers = Workers(store, credentials=vault, ssh_runner=_make_dmi_ssh_runner(SAMPLE_AZURE_KNOWN_HOSTS, azure_dmi))
    token = "b802-val-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    try:
        with TestClient(app) as client:
            ov0 = client.get("/v1/workers", headers=headers).json()
            guides = {g["profile_kind"]: g for g in ov0["onboarding_guides"]}
            az_guide = guides["azure_vm"]
            assert az_guide["profile_implemented"] is True
            assert az_guide["live_verification_status"] == "pending_live_vm"
            assert az_guide["vm_lifecycle_rule"] == "preserve_existing_vm"
            assert az_guide["host_bootstrap_script"] == "deploy/azure/bootstrap_azure_vm.sh"
            assert az_guide["systemd_unit_path"] == "deploy/azure/fyp-worker-azure.service"
            assert "azure openai" in az_guide["separate_inference_boundary"].lower()

            base_kwargs = {
                "name": "Azure Validation Host",
                "profile_kind": "azure_vm",
                "transport_kind": "ssh",
                "host": "azure-vm.example.test",
                "port": 22,
                "ssh_user": "azureuser",
                "ssh_auth_mode": "private_key",
                "ssh_secret": SAMPLE_AZURE_PEM_KEY,
                "pinned_host_key": SAMPLE_AZURE_KNOWN_HOSTS,
                "remote_state_dir": str(tmp_path / "azure_state"),
            }

            # Bare unconfigured draft (`cloud_profile=None`) saves as draft (`profile_configured=False`)
            # and refuses enrollment until Azure VM fields are configured.
            bare = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(idempotency_key=_idk("bare_az"), **base_kwargs).model_dump(mode="json"),
            )
            assert bare.status_code == 201
            bare_body = bare.json()
            assert bare_body["profile_configured"] is False
            bare_enr = client.post(
                f"/v1/workers/{bare_body['worker_id']}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("bare_enr")).model_dump(mode="json"),
            )
            assert bare_enr.status_code == 403

            invalid_profiles = [
                # Missing/invalid Azure region
                {"azure_region": "", "azure_vm_name": "fyp-az-01"},
                {"azure_region": "east-us-invalid", "azure_vm_name": "fyp-az-01"},
                {"azure_region": "1eastus", "azure_vm_name": "fyp-az-01"},
                # Missing/invalid Azure VM name
                {"azure_region": "eastus", "azure_vm_name": ""},
                {"azure_region": "eastus", "azure_vm_name": "-leading-dash"},
                {"azure_region": "eastus", "azure_vm_name": "trailing-dash-"},
                # Secret or trailing-dot resource group reference
                {
                    "azure_region": "eastus",
                    "azure_vm_name": "fyp-az-01",
                    "azure_resource_group_ref": "AIzaSySecretKey123456789012345678901234",
                },
                {
                    "azure_region": "eastus",
                    "azure_vm_name": "fyp-az-01",
                    "azure_resource_group_ref": "rg-invalid-dot.",
                },
                # Cross-provider GCE fields or GCP IAP ingress on Azure VM
                {"azure_region": "eastus", "azure_vm_name": "fyp-az-01", "gcp_zone": "us-central1-a"},
                {"azure_region": "eastus", "azure_vm_name": "fyp-az-01", "ingress_mode": "gcp_iap_tunnel"},
                {"azure_region": "eastus", "azure_vm_name": "fyp-az-01", "ingress_mode": "pinned_https"},
                # Coupling with Azure OpenAI / Azure AI Foundry forbidden
                {"azure_region": "eastus", "azure_vm_name": "fyp-az-01", "hosted_inference_coupled": True},
                # Unacknowledged Azure Cost Management budget alert forbidden
                {"azure_region": "eastus", "azure_vm_name": "fyp-az-01", "budget_alert_acknowledged": False},
            ]
            for idx, bad_cp in enumerate(invalid_profiles):
                resp = client.post(
                    "/v1/workers",
                    headers=headers,
                    json={
                        **base_kwargs,
                        "idempotency_key": _idk(f"bad_az_{idx}"),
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

            # Destructive vm_lifecycle_policy rejected
            destr = client.post(
                "/v1/workers",
                headers=headers,
                json={
                    **base_kwargs,
                    "idempotency_key": _idk("bad_az_destr"),
                    "cloud_profile": {
                        "version": 1,
                        "azure_region": "eastus",
                        "azure_vm_name": "fyp-az-01",
                        "vm_lifecycle_policy": "deallocate_or_delete_vm",
                    },
                },
            )
            assert destr.status_code in (400, 403, 409, 422)

            # Valid Azure VM profile saves cleanly with normalized region and zero Foundry/OpenAI coupling
            good = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("good_az"),
                    **base_kwargs,
                    cloud_profile=CloudVmProfileConfig(
                        azure_resource_group_ref="rg-fyp-free-credits-01",
                        azure_region="EastUS",
                        azure_vm_name="fyp-azure-vm_01",
                        ingress_mode="azure_bastion_tunnel",
                    ),
                ).model_dump(mode="json"),
            )
            assert good.status_code == 201, good.text
            a_body = good.json()
            assert a_body["profile_configured"] is True
            assert a_body["live_verification_status"] == "pending_live_vm"
            assert a_body["cost_owner"] == "user_owned"
            assert a_body["allow_remote_inference"] is False
            assert a_body["allow_remote_tools"] is False
            assert a_body["cloud_profile"]["azure_region"] == "eastus"
            assert a_body["cloud_profile"]["azure_vm_name"] == "fyp-azure-vm_01"
            assert a_body["cloud_profile"]["azure_resource_group_ref"] == "rg-fyp-free-credits-01"
            assert a_body["cloud_profile"]["service_unit_name"] == "fyp-worker-azure.service"
            assert a_body["cloud_profile"]["hosted_inference_coupled"] is False
            assert a_body["cloud_profile"]["vm_lifecycle_policy"] == "preserve_existing_vm"

            enr = client.post(
                f"/v1/workers/{a_body['worker_id']}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_az_good"), start_daemon=False).model_dump(mode="json"),
            ).json()
            assert enr["ok"] is True
            assert enr["worker"]["capabilities"]["detected_platform"] == "azure_vm"
            assert store.db.execute("SELECT count(*) FROM external_providers").fetchone()[0] == 0
            assert store.db.execute("SELECT count(*) FROM external_grants").fetchone()[0] == 0
            assert store.db.execute("SELECT count(*) FROM remote_grants").fetchone()[0] == 0

            # Enable tools, issue grant, then change azure_vm_name -> resets to 'draft' and revokes grant
            owner = Caller(store.identity["user_id"], "direct_ui")
            client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("enable_az_tools"),
                    worker_id=a_body["worker_id"],
                    **base_kwargs,
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        azure_resource_group_ref="rg-fyp-free-credits-01",
                        azure_region="eastus",
                        azure_vm_name="fyp-azure-vm_01",
                        ingress_mode="azure_bastion_tunnel",
                    ),
                ).model_dump(mode="json"),
            )
            grant = workers.create_grant(
                owner,
                RemoteGrantCreateRequest(
                    idempotency_key=_idk("az_grant"),
                    worker_id=a_body["worker_id"],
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
                    idempotency_key=_idk("change_az_vm"),
                    worker_id=a_body["worker_id"],
                    **base_kwargs,
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        azure_resource_group_ref="rg-fyp-free-credits-01",
                        azure_region="westeurope",
                        azure_vm_name="fyp-azure-vm_02",
                        ingress_mode="azure_nsg_ssh",
                    ),
                ).model_dump(mode="json"),
            ).json()
            assert changed["status"] == "draft"
            rev_row = store.db.execute(
                "SELECT revoked_at, revoke_reason FROM remote_grants WHERE id=?", (grant["grant_id"],)
            ).fetchone()
            assert rev_row["revoked_at"] is not None
            assert rev_row["revoke_reason"] == "worker_target_or_pin_changed"

            for db_file in (db_path, Path(f"{db_path}-wal")):
                if db_file.exists():
                    assert b"ZZZZZZZZZZZZZZZZZZZZ" not in db_file.read_bytes()
    finally:
        store.close()


def test_b802_host_bootstrap_script_and_cross_provider_dmi_attestation(tmp_path: Path):
    bootstrap = ROOT / "deploy/azure/bootstrap_azure_vm.sh"
    assert bootstrap.is_file()
    azure_dmi_chassis = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )
    azure_dmi_vendor_only = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
    )
    gce_dmi = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")

    # 1. Host bootstrap succeeds on both Azure chassis-tag and Microsoft VM DMI fixtures
    for idx, az_dmi in enumerate((azure_dmi_chassis, azure_dmi_vendor_only)):
        boot_state = tmp_path / f"az_boot_state_{idx}"
        boot_systemd = tmp_path / f"az_boot_systemd_{idx}"
        ok_boot = subprocess.run(
            [
                str(bootstrap),
                "--state-dir",
                str(boot_state),
                "--systemd-dir",
                str(boot_systemd),
                "--dmi-dir",
                str(az_dmi),
                "--host-label",
                "azure-vm.example.test",
                "--allow-root",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert ok_boot.returncode == 0, ok_boot.stderr
        assert "azure_attested:       1" in ok_boot.stdout
        assert (boot_state.stat().st_mode & 0o777) == 0o700
        unit_installed = boot_systemd / "fyp-worker-azure.service"
        assert unit_installed.is_file()
        assert (unit_installed.stat().st_mode & 0o777) == 0o600
        assert str(boot_state) in unit_installed.read_text(encoding="utf-8")

    # Host bootstrap refuses GCE DMI when run without --allow-non-azure
    bad_boot = subprocess.run(
        [
            str(bootstrap),
            "--state-dir",
            str(tmp_path / "bad_az_boot"),
            "--systemd-dir",
            str(tmp_path / "bad_az_sd"),
            "--dmi-dir",
            str(gce_dmi),
            "--allow-root",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_boot.returncode == 3
    assert "does not match Microsoft Azure VM" in bad_boot.stderr

    # 2. A17 cross-provider DMI mismatch refusal: GCE DMI rejected when enrolling as `azure_vm`
    store = Store(tmp_path / "cross_az" / "store.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    owner = Caller(store.identity["user_id"], "direct_ui")
    workers_mismatch = Workers(
        store,
        credentials=vault,
        allow_private_https=True,
        ssh_runner=_make_dmi_ssh_runner(SAMPLE_AZURE_KNOWN_HOSTS, gce_dmi),
    )
    try:
        saved_mis = workers_mismatch.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key=_idk("mis_az_save"),
                name="Mislabeled GCE Host",
                profile_kind="azure_vm",
                cloud_profile=CloudVmProfileConfig(azure_region="eastus", azure_vm_name="wrong-cloud-vm"),
                transport_kind="ssh",
                host="azure-vm.example.test",
                port=22,
                ssh_user="azureuser",
                ssh_auth_mode="agent",
                pinned_host_key=SAMPLE_AZURE_KNOWN_HOSTS,
                remote_state_dir=str(tmp_path / "mis_az_state"),
            ),
        )
        enr_mis = workers_mismatch.enroll_worker(
            owner, saved_mis["worker_id"], WorkerActionRequest(idempotency_key=_idk("mis_az_enr"), start_daemon=False)
        )
        assert enr_mis["ok"] is False
        assert enr_mis["status"] == "incompatible"
        assert enr_mis["error_kind"] == "incompatible_provider"
        assert "google compute engine" in (enr_mis["summary"] or "").lower()

        # 3. Real TLS 1.2+ `https_worker` with Azure DMI succeeds and keeps `pending_live_vm` on loopback
        cert_path, key_path, cert_sha256 = _generate_self_signed_cert(tmp_path)
        https_state = WorkerState(tmp_path / "https_az_state", dmi_dir=azure_dmi_chassis)
        saved_tls = workers_mismatch.save_worker(
            owner,
            WorkerSaveRequest(
                idempotency_key=_idk("az_tls_save"),
                name="Pinned HTTPS Azure Worker",
                profile_kind="azure_vm",
                cloud_profile=CloudVmProfileConfig(
                    azure_region="westeurope",
                    azure_vm_name="azure-tls-worker-01",
                    ingress_mode="pinned_https",
                ),
                transport_kind="https_worker",
                host="127.0.0.1",
                port=443,
                endpoint_url="https://127.0.0.1:443/v1/worker/rpc",
                pinned_tls_cert_sha256=cert_sha256,
                remote_state_dir=str(tmp_path / "https_az_state"),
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
                    idempotency_key=_idk("az_tls_save_port"),
                    worker_id=saved_tls["worker_id"],
                    name="Pinned HTTPS Azure Worker",
                    profile_kind="azure_vm",
                    cloud_profile=CloudVmProfileConfig(
                        azure_region="westeurope",
                        azure_vm_name="azure-tls-worker-01",
                        ingress_mode="pinned_https",
                    ),
                    transport_kind="https_worker",
                    host="127.0.0.1",
                    port=port,
                    endpoint_url=f"https://127.0.0.1:{port}/v1/worker/rpc",
                    pinned_tls_cert_sha256=cert_sha256,
                    remote_state_dir=str(tmp_path / "https_az_state"),
                ),
            )
            enr_tls = workers_mismatch.enroll_worker(
                owner, updated_tls["worker_id"], WorkerActionRequest(idempotency_key=_idk("az_tls_enr"))
            )
            assert enr_tls["ok"] is True
            assert enr_tls["status"] == "enrolled"
            assert enr_tls["worker"]["capabilities"]["detected_platform"] == "azure_vm"
            assert enr_tls["worker"]["capabilities"]["dmi_vendor"] == "Microsoft Corporation"
            assert enr_tls["worker"]["live_verification_status"] == "pending_live_vm"
        finally:
            srv.shutdown()
            srv.server_close()
            https_state.close()
    finally:
        store.close()


def test_b802_azure_ssh_e06_continuity_a18_a19_a20_a22_a24_and_non_destructive_revoke(tmp_path: Path):
    db_path = tmp_path / "laptop" / "store.sqlite"
    vault = MemoryCredentialVault()
    remote_state_dir = tmp_path / "remote_azure_vm_state"
    sibling_vm_workload = tmp_path / "existing_user_azure_service.txt"
    sibling_vm_workload.write_text("existing user-owned Azure workload must stay untouched\n", encoding="utf-8")

    ws_root = tmp_path / "workspace"
    ws_root.mkdir(parents=True)
    (ws_root / "runbook.md").write_text("# Azure Continuity\nRun remote worker on Azure VM.\n", encoding="utf-8")
    (ws_root / ".env").write_text("AZURE_LOCAL_SECRET=NEVER_UPLOAD_802\n", encoding="utf-8")

    azure_dmi = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )
    net_flag = {"offline": False}
    ssh_runner = _make_dmi_ssh_runner(SAMPLE_AZURE_KNOWN_HOSTS, azure_dmi, blocked_flag=net_flag)
    token = "b802-e06-token"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    def _open_laptop():
        st = Store(db_path, isolated_secrets=True)
        wk = Workers(st, credentials=vault, ssh_runner=ssh_runner)
        ap = create_app(st, token, workers=wk)
        return st, wk, ap

    store, workers, app = _open_laptop()
    try:
        with TestClient(app) as client:
            az = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_az"),
                    name="Owner Azure Free-Credit VM",
                    profile_kind="azure_vm",
                    cloud_profile=CloudVmProfileConfig(
                        azure_resource_group_ref="rg-owner-azure-free-01",
                        azure_region="eastus",
                        azure_vm_name="fyp-azure-ubuntu-01",
                        ingress_mode="azure_nsg_ssh",
                    ),
                    transport_kind="ssh",
                    host="azure-vm.example.test",
                    port=22,
                    ssh_user="azureuser",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_AZURE_PEM_KEY,
                    pinned_host_key=SAMPLE_AZURE_KNOWN_HOSTS,
                    remote_state_dir=str(remote_state_dir),
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            ).json()
            worker_id = az["worker_id"]

            enr = client.post(
                f"/v1/workers/{worker_id}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_az"), start_daemon=False).model_dump(mode="json"),
            ).json()
            assert enr["ok"] is True
            assert enr["worker"]["capabilities"]["detected_platform"] == "azure_vm"

            proj_id, folder_id = _register_workspace(client, headers, "Azure Project", ws_root)

            obj_e06 = "Inspect runbook.md and update it while laptop Store is closed"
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
            assert "runbook.md" in [f["relative_path"] for f in snap["files"]]
            assert ".env" not in [f["relative_path"] for f in snap["files"]]

            resp_rec = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("create_az_agent"),
                    name="Azure Runbook Monitor",
                    objective="Check runbook status periodically",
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
                    idempotency_key=_idk("move_az"),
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
                    idempotency_key=_idk("disp_az_e06"),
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
                        {"tool": "workspace.read", "path": "runbook.md"},
                        {"tool": "workspace.write", "path": "runbook.md", "content": "# Azure Continuity\nUpdated on Azure VM.\n"},
                    ],
                ).model_dump(mode="json"),
            ).json()
            e06_dispatch_id = disp_e06["dispatch_id"]

        # Close laptop Store ("laptop off") while Azure WorkerState executes independently!
        store.close()
        w_state = WorkerState(remote_state_dir, dmi_dir=azure_dmi)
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

        # Edit local runbook.md before sync to trigger A19 conflict preservation (`conflict_local_modified`)
        (ws_root / "runbook.md").write_text("# Azure Continuity\nEdited locally while laptop offline.\n", encoding="utf-8")

        store, workers, app = _open_laptop()
        with TestClient(app) as client:
            synced = client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_az_1")).model_dump(mode="json"),
            ).json()
            assert synced["events_imported"] >= 2
            assert synced["conflicts_detected"] == 1
            ov1 = client.get("/v1/workers", headers=headers).json()
            cs_list = [c for c in ov1["changesets"] if c["dispatch_id"] == e06_dispatch_id]
            assert len(cs_list) == 1
            assert cs_list[0]["conflict_status"] == "conflict_local_modified"
            # Verify local file was NOT silently overwritten during sync!
            assert "Edited locally" in (ws_root / "runbook.md").read_text(encoding="utf-8")

            # Explicit apply_remote applies the reviewed Azure changeset
            applied = client.post(
                f"/v1/workers/changesets/{cs_list[0]['changeset_id']}/resolve",
                headers=headers,
                json=RemoteChangesetResolveRequest(
                    idempotency_key=_idk("apply_remote"), resolution="apply_remote"
                ).model_dump(mode="json"),
            )
            assert applied.status_code == 200 and applied.json()["resolution_state"] == "applied"
            assert "Updated on Azure VM." in (ws_root / "runbook.md").read_text(encoding="utf-8")

            # A18: Missing laptop-only dependency -> waiting_input (missing_dependency)
            obj_a18 = "Read laptop smartcard certificate"
            snap_a18 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_az_a18"),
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
                    idempotency_key=_idk("disp_az_a18"),
                    worker_id=worker_id,
                    snapshot_id=snap_a18["snapshot_id"],
                    expected_manifest_sha256=snap_a18["manifest_sha256"],
                    expected_snapshot_sha256=snap_a18["snapshot_sha256"],
                    session_id=snap_a18["session_id"],
                    objective=obj_a18,
                    allow_remote_tools=True,
                    allowed_tools=["workspace.read"],
                    required_laptop_paths=["/home/owner/azure_smartcard.pem"],
                    remote_actions=[{"tool": "workspace.read", "path": "runbook.md"}],
                ).model_dump(mode="json"),
            ).json()
            w_state = WorkerState(remote_state_dir, dmi_dir=azure_dmi)
            try:
                w_state.execute_pending_work()
            finally:
                w_state.close()
            client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_az_a18")).model_dump(mode="json"),
            )
            d_a18 = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}[
                disp_a18["dispatch_id"]
            ]
            assert d_a18["remote_status"] == "waiting_input"
            assert "/home/owner/azure_smartcard.pem" in (d_a18["missing_dependency"] or "")

            # A20: Lost-ack reconciliation + reclaim fencing
            obj_a20 = "Read runbook once despite lost Bastion ack"
            snap_a20 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_az_a20"),
                    worker_id=worker_id,
                    project_id=proj_id,
                    folder_id=folder_id,
                    objective=obj_a20,
                ).model_dump(mode="json"),
            ).json()

            def _drop_ack(_did: str) -> None:
                workers._post_submit_fault_hook = None
                raise ConnectionError("Simulated Azure Bastion tunnel drop after worker commit")

            workers._post_submit_fault_hook = _drop_ack
            disp_a20 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_az_a20"),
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
                json=RemoteDispatchActionRequest(idempotency_key=_idk("rec_az_a20")).model_dump(mode="json"),
            ).json()
            assert rec_a20["submission_state"] == "acknowledged"

            reclaimed = client.post(
                "/v1/agents/commands",
                headers=headers,
                json=AgentCommandRequest(
                    idempotency_key=_idk("reclaim_az"),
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
                json=DeleteHistoryRequest(idempotency_key=_idk("del_az_offline")).model_dump(mode="json"),
            ).json()
            assert del_res["remote_sync_state"] == "pending_remote_ack"
            net_flag["offline"] = False
            sync_del = client.post(
                f"/v1/workers/{worker_id}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_az_del")).model_dump(mode="json"),
            ).json()
            assert sync_del["deletions_acknowledged"] == 1

            # A24: Offline /stop all + lease expiry
            snap_short = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_az_short"),
                    worker_id=worker_id,
                    objective="Expiring Azure job",
                ).model_dump(mode="json"),
            ).json()
            disp_short = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_az_short"),
                    worker_id=worker_id,
                    snapshot_id=snap_short["snapshot_id"],
                    expected_manifest_sha256=snap_short["manifest_sha256"],
                    expected_snapshot_sha256=snap_short["snapshot_sha256"],
                    session_id=snap_short["session_id"],
                    objective="Expiring Azure job",
                    lease_seconds=30,
                ).model_dump(mode="json"),
            ).json()
            snap_long = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_az_long"),
                    worker_id=worker_id,
                    objective="Cancelable Azure job",
                ).model_dump(mode="json"),
            ).json()
            disp_long = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_az_long"),
                    worker_id=worker_id,
                    snapshot_id=snap_long["snapshot_id"],
                    expected_manifest_sha256=snap_long["manifest_sha256"],
                    expected_snapshot_sha256=snap_long["snapshot_sha256"],
                    session_id=snap_long["session_id"],
                    objective="Cancelable Azure job",
                    lease_seconds=300,
                ).model_dump(mode="json"),
            ).json()

            net_flag["offline"] = True
            stop_res = client.post(
                "/v1/agents/stop-all",
                headers=headers,
                json=StopAllRequest(idempotency_key=_idk("stop_az_all"), reason="azure_offline_stop").model_dump(mode="json"),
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
                json=WorkerActionRequest(idempotency_key=_idk("sync_az_stop")).model_dump(mode="json"),
            ).json()
            assert sync_stop["cancellations_confirmed"] >= 1
            d_settled = {d["dispatch_id"]: d for d in client.get("/v1/workers", headers=headers).json()["dispatches"]}
            assert d_settled[disp_long["dispatch_id"]]["cancel_state"] == "confirmed_cancelled"

            export_dir = tmp_path / "exports"
            export_dir.mkdir(parents=True)
            exp_path = Path(
                client.post(
                    "/v1/data/export",
                    headers=headers,
                    json=ExportRequest(directory=str(export_dir)).model_dump(mode="json"),
                ).json()["path"]
            )
            assert b"ZZZZZZZZZZZZZZZZZZZZ" not in exp_path.read_bytes()

            rev = client.post(
                f"/v1/workers/{worker_id}/revoke",
                headers=headers,
                json=WorkerRevokeRequest(idempotency_key=_idk("revoke_az"), reason="owner_done_b802").model_dump(mode="json"),
            ).json()
            assert rev["status"] == "revoked"
            assert sibling_vm_workload.is_file()
            assert remote_state_dir.is_dir()

        # Live verifier CLI exits cleanly with code 2 when unconfigured and refuses tender/.env
        cli_unconfigured = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_b802_live_azure.py")],
            env={k: v for k, v in os.environ.items() if k != "FYP_LIVE_AZURE_ENV"},
            text=True,
            capture_output=True,
            check=False,
        )
        assert cli_unconfigured.returncode == 2
        assert "FYP_LIVE_AZURE_ENV" in cli_unconfigured.stderr

        cli_forbidden = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_b802_live_azure.py"), "--env-file", "/home/goraya/Desktop/tender/.env"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert cli_forbidden.returncode != 0
        assert "Refusing to read unrelated application .env" in cli_forbidden.stderr
    finally:
        store.close()
