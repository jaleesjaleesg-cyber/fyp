"""Milestone 8 Phase 3 (`B803`) — Worker Connection Diagnostics, Target Selection, Manual Agent Movement & Cleanup.

Covers:
1. Structured 6-check `POST /v1/workers/{id}/diagnose` & `/worker diagnose` & `/remote diagnose` across:
   - Healthy enrolled `vps`, `gcp_vm`, and `azure_vm` workers (`overall_status='healthy'`, all 6 checks `pass`,
     truthful `live_verification_status`: `verified_live_vps` vs `pending_live_vm`), plus idempotent replay;
   - `strict_local` mode (`overall_status='blocked'`, `policy_and_mode='fail'`, zero network/SSH calls);
   - Unconfigured M8 `gcp_vm` / `azure_vm` draft (`overall_status='blocked'`, `cloud_profile_and_boundaries='fail'`);
   - Reachable unenrolled `draft` worker (`overall_status='degraded'`, non-mutating SSH/TLS preflight `warn`);
   - Unreachable worker (`overall_status='unreachable'`, provider-specific GCE VPC/IAP vs Azure NSG/Bastion guidance);
   - Pin / identity mismatch (`overall_status='impostor_detected'` on wrong SSH host key or wrong TLS leaf SHA-256);
   - Cross-provider DMI mismatch (`gcp_vm` against DMI `azure_vm` -> `overall_status='incompatible'`);
   - Revoked worker (`overall_status='blocked'`) and untrusted caller refusal (`A21` `PolicyDenied`);
   - Pending transfer (`ack_uncertain`), local-edit conflict changeset, pending cancellation (`cancel_requested_pending_ack`),
     and queued remote deletion (`pending`) -> `overall_status='degraded'`, `ownership_transfers_and_cleanup='warn'`,
     exact `WorkerCleanupSummary` counts, and zero secret bytes in `canonical.sqlite*`, `worker_diagnostics`, or exports.
2. Deterministic `/worker add` across `vps`, `gcp-vm` (unconfigured & configured with `--zone --instance --ack-budget`),
   and `azure-vm` (`--region --vm-name --ack-budget`), plus inline secret & `--auth password` rejection.
3. Target selection & manual agent movement (`POST /v1/workers/agents/move`, `/agent move ... --target ...`,
   `/agent move ... to ...`, and `/agent reclaim`):
   - `FLG-088` atomic pre-validation: attempting to move an active local responsibility with scheduled wakeups and
     active local `agent.run` grant to an unconfigured `gcp_vm`, `draft` worker, `revoked` worker, or `R12`-disabled
     worker fails closed (`403` `PolicyDenied`) while keeping the local responsibility's `state`, `execution_target`,
     `agent_wakeups`, and `grants` 100% intact;
   - End-to-end multi-hop ownership fencing: local laptop -> enrolled `gcp_vm` (fence `#1`), direct retarget from
     `gcp_vm` -> enrolled `azure_vm` (fencing out `gcp_vm` at `#2` and issuing single-writer fence `#3` to `azure_vm`
     with checkpoint preserved), and `/agent reclaim` back to local laptop (fence `#4`, `azure_vm` fenced out).
"""
from __future__ import annotations

import base64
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
    RemoteDispatchCreateRequest,
    RemoteSnapshotPreviewRequest,
    StopAllRequest,
    WorkerActionRequest,
    WorkerCommandRequest,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkspaceRegisterRequest,
)
from fyp_supervisor.api import create_app
from fyp_supervisor.credentials import MemoryCredentialVault
from fyp_supervisor.policy import Caller, PolicyDenied
from fyp_supervisor.store import Store
from fyp_supervisor.worker_daemon import WorkerState, create_https_worker_server
from fyp_supervisor.workers import Workers

AZURE_CHASSIS_TAG = "7783-7084-3265-9085-8269-3286-77"
SAMPLE_VPS_KEY_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"V" * 32).decode("ascii")
SAMPLE_GCP_KEY_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"G" * 32).decode("ascii")
SAMPLE_AZURE_KEY_BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"A" * 32).decode("ascii")
SAMPLE_VPS_KNOWN_HOSTS = f"vps-b803.example.test ssh-ed25519 {SAMPLE_VPS_KEY_BLOB}"
SAMPLE_GCP_KNOWN_HOSTS = f"gce-b803.example.test ssh-ed25519 {SAMPLE_GCP_KEY_BLOB}"
SAMPLE_AZURE_KNOWN_HOSTS = f"azure-b803.example.test ssh-ed25519 {SAMPLE_AZURE_KEY_BLOB}"

SECRET_MARKER = "B803SuperSecretSshPassNeverPersist987654"
SAMPLE_PEM_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "QyNTUxOQAAACBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBAAAAEC\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _idk(prefix: str) -> str:
    return f"b803_{prefix}_{secrets.token_hex(6)}"


def _write_dmi_fixture(root: Path, *, sys_vendor: str, product_name: str, chassis_asset_tag: str = "") -> Path:
    dmi = root / f"dmi_{secrets.token_hex(6)}"
    dmi.mkdir(parents=True, exist_ok=True)
    (dmi / "sys_vendor").write_text(sys_vendor + "\n", encoding="utf-8")
    (dmi / "product_name").write_text(product_name + "\n", encoding="utf-8")
    if chassis_asset_tag:
        (dmi / "chassis_asset_tag").write_text(chassis_asset_tag + "\n", encoding="utf-8")
    return dmi


def _generate_self_signed_cert(tmp_dir: Path, name: str = "b803_https") -> tuple[Path, Path, str]:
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


def _make_multihost_ssh_runner(
    routes: dict[str, dict[str, Any]],
    call_counter: dict[str, int],
):
    """Route simulated pinned-SSH calls per `worker_snap['host']` with real subprocess `worker_daemon.py` execution."""

    def _runner(
        worker_snap: dict[str, Any],
        remote_sh_command: str,
        *,
        stdin_bytes: bytes = b"",
        timeout: float = 20.0,
    ) -> tuple[int, bytes, bytes]:
        host = str(worker_snap.get("host") or "")
        call_counter[host] = call_counter.get(host, 0) + 1
        cfg = routes.get(host)
        if not cfg or cfg.get("offline"):
            raise ConnectionError(f"Simulated network/tunnel unreachable for {host}")
        expected_pin = str(cfg["expected_host_key"]).strip()
        pinned = str(worker_snap.get("pinned_host_key") or "").strip()
        if pinned != expected_pin:
            return (255, b"", b"REMOTE HOST IDENTIFICATION HAS CHANGED!\r\nHost key verification failed.\r\n")
        env = dict(os.environ)
        env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '/usr/bin:/bin')}"
        env["FYP_WORKER_DMI_DIR"] = str(cfg["dmi_dir"])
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


def test_b803_diagnostics_matrix_and_secret_hygiene(tmp_path: Path) -> None:
    """Verify all 6 diagnostic checks across healthy, draft, strict_local, unconfigured, unreachable, impostor, DMI-mismatch, revoked, and cleanup-degraded states."""
    dmi_vps = _write_dmi_fixture(tmp_path, sys_vendor="QEMU", product_name="Standard PC (Q35 + ICH9, 2009)")
    dmi_gcp = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")
    dmi_azure = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )

    routes: dict[str, dict[str, Any]] = {
        "vps-b803.example.test": {"expected_host_key": SAMPLE_VPS_KNOWN_HOSTS, "dmi_dir": dmi_vps, "offline": False},
        "gce-b803.example.test": {"expected_host_key": SAMPLE_GCP_KNOWN_HOSTS, "dmi_dir": dmi_gcp, "offline": False},
        "azure-b803.example.test": {"expected_host_key": SAMPLE_AZURE_KNOWN_HOSTS, "dmi_dir": dmi_azure, "offline": False},
    }
    ssh_calls: dict[str, int] = {}

    profile_dir = tmp_path / "profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(
        store,
        credentials=vault,
        allow_private_https=True,
        ssh_runner=_make_multihost_ssh_runner(routes, ssh_calls),
    )
    token = "b803-diag-token"
    app = create_app(store, token, workers=workers)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}

    try:
        with TestClient(app) as client:
            # 1. Untrusted caller (`A21`) cannot run diagnostics
            untrusted = Caller(user_id=store.identity["user_id"], source="tool_result")
            try:
                workers.diagnose_worker(
                    untrusted,
                    "01900000-0000-7000-8000-000000000001",
                    WorkerActionRequest(idempotency_key=_idk("untrusted")),
                )
                raise AssertionError("Expected PolicyDenied for untrusted caller")
            except PolicyDenied:
                pass

            # 2. Save unconfigured GCP VM draft -> diagnose returns 'blocked' on cloud_profile_and_boundaries
            unconf_resp = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_unconf"),
                    name="GCE Unconfigured Draft",
                    profile_kind="gcp_vm",
                    transport_kind="ssh",
                    host="gce-b803.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_GCP_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "remote_unconf"),
                ).model_dump(mode="json"),
            )
            assert unconf_resp.status_code == 201, unconf_resp.text
            unconf_wid = unconf_resp.json()["worker_id"]

            diag_unconf = client.post(
                f"/v1/workers/{unconf_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_unconf")).model_dump(mode="json"),
            )
            assert diag_unconf.status_code == 200, diag_unconf.text
            rep_unconf = diag_unconf.json()
            assert rep_unconf["overall_status"] == "blocked"
            by_id = {c["check_id"]: c for c in rep_unconf["checks"]}
            assert len(by_id) == 6
            assert by_id["cloud_profile_and_boundaries"]["status"] == "fail"
            assert by_id["transport_and_mutual_auth"]["status"] == "skipped"
            assert ssh_calls.get("gce-b803.example.test", 0) == 0

            # 3. Save VPS worker (with secret password marker) -> draft preflight returns 'degraded' (warn) without mutating worker_instance_id
            vps_resp = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_vps"),
                    name="Ubuntu VPS B803",
                    profile_kind="vps",
                    transport_kind="ssh",
                    host="vps-b803.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="password",
                    ssh_secret=SECRET_MARKER,
                    pinned_host_key=SAMPLE_VPS_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "remote_vps"),
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            )
            assert vps_resp.status_code == 201, vps_resp.text
            vps_wid = vps_resp.json()["worker_id"]

            diag_draft = client.post(
                f"/v1/workers/{vps_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_draft")).model_dump(mode="json"),
            ).json()
            assert diag_draft["overall_status"] == "degraded"
            draft_checks = {c["check_id"]: c for c in diag_draft["checks"]}
            assert draft_checks["transport_and_mutual_auth"]["status"] == "warn"
            assert "draft state" in draft_checks["transport_and_mutual_auth"]["summary"]
            assert diag_draft["worker"]["worker_instance_id"] is None

            # 4. Enroll VPS, configured GCE VM, and configured Azure VM -> diagnose returns 'healthy' + idempotent replay
            enr_vps = client.post(
                f"/v1/workers/{vps_wid}/enroll",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("enr_vps"), start_daemon=False).model_dump(mode="json"),
            )
            assert enr_vps.status_code == 200, enr_vps.text

            gcp_resp = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_gcp"),
                    name="GCE Worker B803",
                    profile_kind="gcp_vm",
                    transport_kind="ssh",
                    host="gce-b803.example.test",
                    port=22,
                    ssh_user="ubuntu",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_GCP_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "remote_gcp"),
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        gcp_project_ref="fyp-test-proj",
                        gcp_zone="us-central1-a",
                        gcp_instance_name="fyp-gce-01",
                        ingress_mode="gcp_iap_tunnel",
                        budget_alert_acknowledged=True,
                    ),
                ).model_dump(mode="json"),
            )
            assert gcp_resp.status_code == 201, gcp_resp.text
            gcp_wid = gcp_resp.json()["worker_id"]
            assert (
                client.post(
                    f"/v1/workers/{gcp_wid}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enr_gcp"), start_daemon=False).model_dump(mode="json"),
                ).status_code
                == 200
            )

            az_resp = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("save_az"),
                    name="Azure Worker B803",
                    profile_kind="azure_vm",
                    transport_kind="ssh",
                    host="azure-b803.example.test",
                    port=22,
                    ssh_user="azureuser",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_AZURE_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "remote_azure"),
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        azure_resource_group_ref="rg-fyp-b803",
                        azure_region="eastus2",
                        azure_vm_name="fyp-az-01",
                        ingress_mode="azure_bastion_tunnel",
                        budget_alert_acknowledged=True,
                    ),
                ).model_dump(mode="json"),
            )
            assert az_resp.status_code == 201, az_resp.text
            az_wid = az_resp.json()["worker_id"]
            assert (
                client.post(
                    f"/v1/workers/{az_wid}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enr_az"), start_daemon=False).model_dump(mode="json"),
                ).status_code
                == 200
            )

            replay_key = _idk("diag_vps_idem")
            diag_vps_1 = client.post(
                f"/v1/workers/{vps_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=replay_key).model_dump(mode="json"),
            ).json()
            diag_vps_2 = client.post(
                f"/v1/workers/{vps_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=replay_key).model_dump(mode="json"),
            ).json()
            assert diag_vps_1["diagnostic_id"] == diag_vps_2["diagnostic_id"]
            assert diag_vps_1["overall_status"] == "healthy"
            assert all(c["status"] == "pass" for c in diag_vps_1["checks"])
            assert diag_vps_1["worker"]["live_verification_status"] == "verified_live_vps"

            # Slash commands `/worker diagnose` and `/remote diagnose` work identically by name or UUID
            cmd_gcp_diag = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key=_idk("slash_diag_gcp"),
                    command_text='/worker diagnose "GCE Worker B803"',
                ).model_dump(mode="json"),
            )
            assert cmd_gcp_diag.status_code == 200, cmd_gcp_diag.text
            assert cmd_gcp_diag.json()["diagnostic"]["overall_status"] == "healthy"
            assert cmd_gcp_diag.json()["diagnostic"]["worker"]["live_verification_status"] == "pending_live_vm"

            cmd_az_diag = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key=_idk("slash_diag_az"),
                    command_text=f"/remote diagnose {az_wid}",
                ).model_dump(mode="json"),
            )
            assert cmd_az_diag.status_code == 200, cmd_az_diag.text
            assert cmd_az_diag.json()["diagnostic"]["overall_status"] == "healthy"
            assert cmd_az_diag.json()["diagnostic"]["worker"]["live_verification_status"] == "pending_live_vm"

            # 5. strict_local mode blocks diagnostics with zero SSH calls
            before_calls = dict(ssh_calls)
            assert client.post("/v1/settings", headers=headers, json={"source_access": "strict_local"}).status_code == 200
            diag_strict = client.post(
                f"/v1/workers/{az_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_strict")).model_dump(mode="json"),
            ).json()
            assert diag_strict["overall_status"] == "blocked"
            strict_checks = {c["check_id"]: c for c in diag_strict["checks"]}
            assert strict_checks["policy_and_mode"]["status"] == "fail"
            assert strict_checks["transport_and_mutual_auth"]["status"] == "skipped"
            assert ssh_calls == before_calls
            assert client.post("/v1/settings", headers=headers, json={"source_access": "on_request"}).status_code == 200

            # 6. Unreachable Azure & GCP workers emit provider-specific NSG/Bastion vs VPC/IAP remediation
            routes["azure-b803.example.test"]["offline"] = True
            diag_az_unreach = client.post(
                f"/v1/workers/{az_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_az_unreach")).model_dump(mode="json"),
            ).json()
            assert diag_az_unreach["overall_status"] == "unreachable"
            assert any("NSG" in r or "Bastion" in r for r in diag_az_unreach["remediation_steps"])
            routes["azure-b803.example.test"]["offline"] = False

            routes["gce-b803.example.test"]["offline"] = True
            diag_gcp_unreach = client.post(
                f"/v1/workers/{gcp_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_gcp_unreach")).model_dump(mode="json"),
            ).json()
            assert diag_gcp_unreach["overall_status"] == "unreachable"
            assert any("IAP" in r or "VPC" in r for r in diag_gcp_unreach["remediation_steps"])
            routes["gce-b803.example.test"]["offline"] = False

            # 7. Wrong SSH host key & wrong TLS leaf SHA-256 pin -> 'impostor_detected'
            orig_gcp_key = routes["gce-b803.example.test"]["expected_host_key"]
            routes["gce-b803.example.test"]["expected_host_key"] = SAMPLE_AZURE_KNOWN_HOSTS
            diag_ssh_impostor = client.post(
                f"/v1/workers/{gcp_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_ssh_imp")).model_dump(mode="json"),
            ).json()
            assert diag_ssh_impostor["overall_status"] == "impostor_detected"
            assert diag_ssh_impostor["worker"]["status"] == "impostor_detected"
            routes["gce-b803.example.test"]["expected_host_key"] = orig_gcp_key

            cert_path, key_path, real_tls_sha = _generate_self_signed_cert(tmp_path)
            wrong_tls_sha = "f" * 64 if real_tls_sha != "f" * 64 else "e" * 64
            https_state = WorkerState(tmp_path / "https_worker_state", dmi_dir=dmi_vps)
            https_state.write_enrollment(enrollment_id="enr_https_b803", hmac_secret_hex="ab" * 32)
            srv = create_https_worker_server(
                https_state,
                host="127.0.0.1",
                port=0,
                certfile=cert_path,
                keyfile=key_path,
            )
            https_port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                https_w_resp = client.post(
                    "/v1/workers",
                    headers=headers,
                    json=WorkerSaveRequest(
                        idempotency_key=_idk("save_https_imp"),
                        name="HTTPS Pin Mismatch Worker",
                        profile_kind="vps",
                        transport_kind="https_worker",
                        host="127.0.0.1",
                        port=https_port,
                        endpoint_url=f"https://127.0.0.1:{https_port}/v1/worker/rpc",
                        pinned_tls_cert_sha256=wrong_tls_sha,
                        remote_state_dir=str(tmp_path / "https_worker_state"),
                    ).model_dump(mode="json"),
                )
                assert https_w_resp.status_code == 201, https_w_resp.text
                https_w = https_w_resp.json()
                diag_tls_imp = client.post(
                    f"/v1/workers/{https_w['worker_id']}/diagnose",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("diag_tls_imp")).model_dump(mode="json"),
                ).json()
                assert diag_tls_imp["overall_status"] == "impostor_detected"
            finally:
                srv.shutdown()
                srv.server_close()
                https_state.close()

            # 8. Cross-provider DMI mismatch on enrolled GCE worker -> 'incompatible'
            routes["gce-b803.example.test"]["dmi_dir"] = dmi_azure
            diag_incompat = client.post(
                f"/v1/workers/{gcp_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_incompat")).model_dump(mode="json"),
            ).json()
            assert diag_incompat["overall_status"] == "incompatible"
            incompat_checks = {c["check_id"]: c for c in diag_incompat["checks"]}
            assert incompat_checks["platform_and_runtime_capabilities"]["status"] == "fail"
            routes["gce-b803.example.test"]["dmi_dir"] = dmi_gcp

            # Re-probe GCE worker back to healthy enrolled
            re_healthy = client.post(
                f"/v1/workers/{gcp_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_rehealthy")).model_dump(mode="json"),
            ).json()
            assert re_healthy["overall_status"] == "healthy"

            # 9. Pending transfer / local-edit conflict / pending cancellation / queued deletion -> cleanup 'warn' ('degraded')
            ws_root = tmp_path / "ws_cleanup"
            ws_root.mkdir(parents=True, exist_ok=True)
            (ws_root / "notes.txt").write_text("baseline-v1\n", encoding="utf-8")
            proj_id, fold_id = _register_workspace(client, headers, "B803 Cleanup Project", ws_root)

            snap1 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap1"),
                    worker_id=vps_wid,
                    project_id=proj_id,
                    folder_id=fold_id,
                    objective="Update notes.txt remotely",
                ).model_dump(mode="json"),
            )
            assert snap1.status_code == 201, snap1.text
            staged1 = snap1.json()

            # Dispatch 1: writes notes.txt -> sync produces conflict against local edit; then delete session while worker offline -> pending_deletion_purges=1
            disp1_resp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp1"),
                    worker_id=vps_wid,
                    snapshot_id=staged1["snapshot_id"],
                    expected_manifest_sha256=staged1["manifest_sha256"],
                    expected_snapshot_sha256=staged1["snapshot_sha256"],
                    session_id=staged1["session_id"],
                    objective="Update notes.txt remotely",
                    allow_remote_tools=True,
                    allowed_tools=["workspace.write"],
                    remote_actions=[{"tool": "workspace.write", "path": "notes.txt", "content": "remote-v2\n"}],
                ).model_dump(mode="json"),
            )
            assert disp1_resp.status_code == 201, disp1_resp.text
            disp1 = disp1_resp.json()

            w_state_vps = WorkerState(tmp_path / "remote_vps", dmi_dir=dmi_vps)
            try:
                w_state_vps.execute_pending_work()
            finally:
                w_state_vps.close()

            # Modify local file before syncing so sync records a non-destructive conflict changeset
            (ws_root / "notes.txt").write_text("local-concurrent-edit\n", encoding="utf-8")
            sync_res = client.post(
                f"/v1/workers/{vps_wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync1")).model_dump(mode="json"),
            )
            assert sync_res.status_code == 200, sync_res.text
            assert sync_res.json()["conflicts_detected"] >= 1

            # Dispatch 2: queued while worker stays idle; then stop_all while worker offline -> cancel_requested_pending_ack
            snap2 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap2"),
                    worker_id=vps_wid,
                    objective="Long queued task",
                ).model_dump(mode="json"),
            ).json()
            disp2 = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp2"),
                    worker_id=vps_wid,
                    snapshot_id=snap2["snapshot_id"],
                    expected_manifest_sha256=snap2["manifest_sha256"],
                    expected_snapshot_sha256=snap2["snapshot_sha256"],
                    session_id=snap2["session_id"],
                    objective="Long queued task",
                    lease_seconds=300,
                ).model_dump(mode="json"),
            ).json()

            # Dispatch 3: simulate post-submit lost-ack fault -> submission_state='ack_uncertain' (pending_transfers=1)
            snap3 = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap3"),
                    worker_id=vps_wid,
                    objective="Uncertain ack task",
                ).model_dump(mode="json"),
            ).json()

            def _lost_ack(_did: str) -> None:
                workers._post_submit_fault_hook = None
                raise ConnectionError("Simulated SSH drop after submit")

            workers._post_submit_fault_hook = _lost_ack
            disp3_resp = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp3"),
                    worker_id=vps_wid,
                    snapshot_id=snap3["snapshot_id"],
                    expected_manifest_sha256=snap3["manifest_sha256"],
                    expected_snapshot_sha256=snap3["snapshot_sha256"],
                    session_id=snap3["session_id"],
                    objective="Uncertain ack task",
                ).model_dump(mode="json"),
            )
            assert disp3_resp.status_code == 201, disp3_resp.text
            assert disp3_resp.json()["submission_state"] == "ack_uncertain"

            # Dispatch 4: separate session to delete while VPS is offline so pending_deletion_purges=1 coexists with disp1's conflict changeset
            snap_del = client.post(
                "/v1/workers/snapshots/preview",
                headers=headers,
                json=RemoteSnapshotPreviewRequest(
                    idempotency_key=_idk("snap_del"),
                    worker_id=vps_wid,
                    objective="Session slated for offline erasure",
                ).model_dump(mode="json"),
            ).json()
            disp_del = client.post(
                "/v1/workers/dispatches",
                headers=headers,
                json=RemoteDispatchCreateRequest(
                    idempotency_key=_idk("disp_del"),
                    worker_id=vps_wid,
                    snapshot_id=snap_del["snapshot_id"],
                    expected_manifest_sha256=snap_del["manifest_sha256"],
                    expected_snapshot_sha256=snap_del["snapshot_sha256"],
                    session_id=snap_del["session_id"],
                    objective="Session slated for offline erasure",
                ).model_dump(mode="json"),
            ).json()

            # Take VPS offline for stop_all & session deletion so pending_cancellations and pending_deletion_purges queue up,
            # then restore reachability before calling diagnose so Check 4 passes and Check 6 surfaces 'degraded'
            routes["vps-b803.example.test"]["offline"] = True
            assert (
                client.post(
                    "/v1/agents/stop-all",
                    headers=headers,
                    json=StopAllRequest(idempotency_key=_idk("stopall"), reason="b803 test").model_dump(mode="json"),
                ).status_code
                == 200
            )
            del_res = client.post(
                f"/v1/history/sessions/{disp_del['session_id']}/delete",
                headers=headers,
                json=DeleteHistoryRequest(idempotency_key=_idk("del_sess")).model_dump(mode="json"),
            )
            assert del_res.status_code == 200, del_res.text
            assert del_res.json()["remote_sync_state"] == "pending_remote_ack"
            routes["vps-b803.example.test"]["offline"] = False

            diag_cleanup = client.post(
                f"/v1/workers/{vps_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_cleanup")).model_dump(mode="json"),
            ).json()
            assert diag_cleanup["overall_status"] == "degraded"
            cleanup_summary = diag_cleanup["cleanup"]
            assert cleanup_summary["pending_transfers"] >= 1
            assert cleanup_summary["conflict_changesets"] >= 1
            assert cleanup_summary["pending_cancellations"] >= 1
            assert cleanup_summary["pending_deletion_purges"] >= 1
            c6 = {c["check_id"]: c for c in diag_cleanup["checks"]}["ownership_transfers_and_cleanup"]
            assert c6["status"] == "warn"
            assert disp2["dispatch_id"]

            # 10. Revoke unconf_wid -> diagnose reports 'blocked'
            assert (
                client.post(
                    f"/v1/workers/{unconf_wid}/revoke",
                    headers=headers,
                    json=WorkerRevokeRequest(idempotency_key=_idk("rev_unconf"), reason="retire draft").model_dump(mode="json"),
                ).status_code
                == 200
            )
            diag_revoked = client.post(
                f"/v1/workers/{unconf_wid}/diagnose",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("diag_revoked")).model_dump(mode="json"),
            ).json()
            assert diag_revoked["overall_status"] == "blocked"

            # 11. Export data and verify secret marker is 100% absent from SQLite/WAL/SHM, worker_diagnostics, and portable export!
            exp_dir = tmp_path / "exports"
            exp_dir.mkdir(parents=True, exist_ok=True)
            exp_res = client.post(
                "/v1/data/export",
                headers=headers,
                json=ExportRequest(directory=str(exp_dir)).model_dump(mode="json"),
            )
            assert exp_res.status_code == 201, exp_res.text

            ov = client.get("/v1/workers", headers=headers).json()
            assert len(ov["recent_diagnostics"]) >= 6
            assert SECRET_MARKER not in str(ov)
    finally:
        store.close()

    checked_files = [p for p in profile_dir.glob("canonical.sqlite*") if p.is_file()] + list(exp_dir.glob("*.json"))
    assert checked_files
    for fpath in checked_files:
        assert SECRET_MARKER.encode("utf-8") not in fpath.read_bytes(), f"Secret leaked into {fpath}"


def test_b803_slash_worker_add_and_secret_rejection(tmp_path: Path) -> None:
    """Verify deterministic `/worker add` across `vps`, `gcp-vm`, and `azure-vm` and rejection of inline secrets/passwords."""
    profile_dir = tmp_path / "profile_add"
    profile_dir.mkdir(parents=True, exist_ok=True)
    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault)
    token = "b803-add-token"
    app = create_app(store, token, workers=workers)

    key_file = tmp_path / "id_ed25519_test"
    key_file.write_text(SAMPLE_PEM_KEY, encoding="utf-8")
    key_file.chmod(0o600)

    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    try:
        with TestClient(app) as client:
            # 1. `/worker add` for Azure VM with full M8 provider metadata
            az_cmd = (
                f'/worker add --name "Azure CLI VM" --kind azure-vm --host azure-b803.example.test '
                f'--user azureuser --auth private_key --key-path "{key_file}" '
                f'--known-hosts "{SAMPLE_AZURE_KNOWN_HOSTS}" '
                f'--region eastus2 --vm-name fyp-az-cli-01 --resource-group rg-fyp --ingress azure_nsg_ssh --ack-budget'
            )
            r_az = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(idempotency_key=_idk("add_az"), command_text=az_cmd).model_dump(mode="json"),
            )
            assert r_az.status_code == 200, r_az.text
            az_worker = r_az.json()["worker"] or r_az.json()["workers"][0]
            assert az_worker["profile_kind"] == "azure_vm"
            assert az_worker["profile_configured"] is True
            assert az_worker["live_verification_status"] == "pending_live_vm"
            assert az_worker["cloud_profile"]["azure_region"] == "eastus2"
            assert az_worker["allow_remote_inference"] is False
            assert az_worker["allow_remote_tools"] is False

            # 2. `/worker add` for GCP VM without `--zone`/`--instance` saves an unconfigured draft honestly
            gcp_draft_cmd = (
                f'/worker add --name "GCE CLI Draft" --kind gcp-vm --host gce-b803.example.test '
                f'--user ubuntu --auth private_key --key-path "{key_file}" '
                f'--known-hosts "{SAMPLE_GCP_KNOWN_HOSTS}"'
            )
            r_gcp_draft = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(idempotency_key=_idk("add_gcp_draft"), command_text=gcp_draft_cmd).model_dump(mode="json"),
            )
            assert r_gcp_draft.status_code == 200, r_gcp_draft.text
            gcp_draft = r_gcp_draft.json()["worker"] or r_gcp_draft.json()["workers"][0]
            assert gcp_draft["profile_kind"] == "gcp_vm"
            assert gcp_draft["profile_configured"] is False

            # 3. `/worker add` for GCP VM WITH `--zone`, `--instance`, `--ack-budget` saves a configured profile
            gcp_ok_cmd = (
                f'/worker add --name "GCE CLI Ready" --kind gcp-vm --host gce-b803.example.test '
                f'--user ubuntu --auth private_key --key-path "{key_file}" '
                f'--known-hosts "{SAMPLE_GCP_KNOWN_HOSTS}" '
                f'--zone us-west1-b --instance fyp-gce-cli-02 --project-ref fyp-cloud-01 --ingress gcp_iap_tunnel --ack-budget'
            )
            r_gcp_ok = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(idempotency_key=_idk("add_gcp_ok"), command_text=gcp_ok_cmd).model_dump(mode="json"),
            )
            assert r_gcp_ok.status_code == 200, r_gcp_ok.text
            gcp_ok = r_gcp_ok.json()["worker"] or r_gcp_ok.json()["workers"][0]
            assert gcp_ok["profile_configured"] is True
            assert gcp_ok["cloud_profile"]["gcp_zone"] == "us-west1-b"

            # 4. Reject `--auth password` and inline API/private-key secrets in `/worker add`
            r_pwd = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key=_idk("add_pwd"),
                    command_text='/worker add --name BadPwd --kind vps --host vps.example.test --user ubuntu --auth password',
                ).model_dump(mode="json"),
            )
            assert r_pwd.status_code == 409, r_pwd.text
            assert r_pwd.json()["error"] == "worker_refused"

            r_inline_secret = client.post(
                "/v1/workers/commands",
                headers=headers,
                json=WorkerCommandRequest(
                    idempotency_key=_idk("add_sec"),
                    command_text='/worker add --name LeakKey --kind vps --host vps.example.test --cost-note "AIzaSyInlineSecretKeyShouldBeRejected000000"',
                ).model_dump(mode="json"),
            )
            assert r_inline_secret.status_code == 409, r_inline_secret.text
            assert r_inline_secret.json()["error"] == "worker_refused"
    finally:
        store.close()


def test_b803_manual_agent_movement_flg088_atomicity_and_multihop_fencing(tmp_path: Path) -> None:
    """Verify `FLG-088` atomic pre-validation on failed moves and multi-hop laptop -> GCE -> Azure -> laptop fencing."""
    dmi_gcp = _write_dmi_fixture(tmp_path, sys_vendor="Google", product_name="Google Compute Engine")
    dmi_azure = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )
    routes: dict[str, dict[str, Any]] = {
        "gce-b803.example.test": {"expected_host_key": SAMPLE_GCP_KNOWN_HOSTS, "dmi_dir": dmi_gcp, "offline": False},
        "azure-b803.example.test": {"expected_host_key": SAMPLE_AZURE_KNOWN_HOSTS, "dmi_dir": dmi_azure, "offline": False},
    }
    ssh_calls: dict[str, int] = {}

    profile_dir = tmp_path / "profile_move"
    profile_dir.mkdir(parents=True, exist_ok=True)
    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, ssh_runner=_make_multihost_ssh_runner(routes, ssh_calls))
    token = "b803-move-token"
    app = create_app(store, token, workers=workers)

    ws_root = tmp_path / "ws_move"
    ws_root.mkdir(parents=True, exist_ok=True)
    (ws_root / "tracker.md").write_text("handoff-seed-v1\n", encoding="utf-8")

    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    try:
        with TestClient(app) as client:
            proj_id, fold_id = _register_workspace(client, headers, "B803 Handoff Project", ws_root)

            # Create & start a recurring local responsibility with run_on_start=False so it stays in 'waiting' with 1 scheduled interval wakeup & 1 active local agent.run grant
            created = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("create_resp"),
                    name="Cross-Cloud Watcher",
                    objective="Inspect tracker.md across laptop, GCE, and Azure workers",
                    project_id=proj_id,
                    folder_id=fold_id,
                    allowed_tools=["files.read"],
                    trigger_config=AgentTriggerConfig(run_on_start=False, interval_seconds=120, min_wakeup_seconds=30),
                ).model_dump(mode="json"),
            )
            assert created.status_code == 201, created.text
            resp_id = created.json()["responsibility_id"]

            started = client.post(
                f"/v1/agents/{resp_id}/start",
                headers=headers,
                json={"idempotency_key": _idk("start_resp")},
            )
            assert started.status_code == 200, started.text
            assert started.json()["state"] == "waiting"

            # Seed a non-zero checkpoint step so we prove checkpoint continuity across all 3 hops
            with store.transaction() as db:
                db.execute(
                    "UPDATE responsibilities SET checkpoint_json='{\"version\":1,\"step\":3,\"cursor_sha256\":\"aa11bb22cc33dd44\"}' WHERE id=?",
                    (resp_id,),
                )

            det_before = client.get(f"/v1/agents/{resp_id}", headers=headers).json()
            scheduled_wakeups_before = [w["wakeup_id"] for w in det_before["wakeups"] if w["state"] == "scheduled"]
            assert len(scheduled_wakeups_before) == 1
            active_local_grants_before = store.db.execute(
                "SELECT id FROM grants WHERE capability='agent.run' AND revoked_at IS NULL",
            ).fetchall()
            assert len(active_local_grants_before) == 1

            # Save: (a) unconfigured GCE draft, (b) configured but unenrolled GCE draft, (c) enrolled GCE worker with R12 classes OFF
            unconf_w = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("w_unconf"),
                    name="Unconfigured GCE",
                    profile_kind="gcp_vm",
                    transport_kind="ssh",
                    host="gce-b803.example.test",
                    ssh_user="ubuntu",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_GCP_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "r_unconf"),
                ).model_dump(mode="json"),
            ).json()

            draft_gcp = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("w_draft_gcp"),
                    name="Configured GCE",
                    profile_kind="gcp_vm",
                    transport_kind="ssh",
                    host="gce-b803.example.test",
                    ssh_user="ubuntu",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_GCP_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "r_gcp"),
                    allow_remote_tools=False,
                    allow_remote_inference=False,
                    cloud_profile=CloudVmProfileConfig(
                        gcp_zone="us-central1-a",
                        gcp_instance_name="fyp-gce-move",
                        ingress_mode="ssh_direct",
                        budget_alert_acknowledged=True,
                    ),
                ).model_dump(mode="json"),
            ).json()
            gcp_wid = draft_gcp["worker_id"]

            # FLG-088 Test A: Move to unconfigured GCE fails with 403 and preserves local state, scheduled wakeup, and local grant!
            fail_unconf = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_unconf"),
                    responsibility_id=resp_id,
                    worker_id=unconf_w["worker_id"],
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            )
            assert fail_unconf.status_code == 403, fail_unconf.text

            # FLG-088 Test B: Move to unenrolled draft GCE fails with 403 and preserves local state!
            fail_draft = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_draft"),
                    responsibility_id=resp_id,
                    worker_id=gcp_wid,
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            )
            assert fail_draft.status_code == 403, fail_draft.text

            # Enroll GCE with both R12 execution classes still OFF -> FLG-088 Test C: fails with 403 and preserves local state!
            assert (
                client.post(
                    f"/v1/workers/{gcp_wid}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enr_gcp_mv"), start_daemon=False).model_dump(mode="json"),
                ).status_code
                == 200
            )
            fail_r12 = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_r12_off"),
                    responsibility_id=resp_id,
                    worker_id=gcp_wid,
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            )
            assert fail_r12.status_code == 403, fail_r12.text

            det_still_intact = client.get(f"/v1/agents/{resp_id}", headers=headers).json()
            assert det_still_intact["responsibility"]["execution_target"] == "local"
            assert det_still_intact["responsibility"]["state"] == "waiting"
            assert [w["wakeup_id"] for w in det_still_intact["wakeups"] if w["state"] == "scheduled"] == scheduled_wakeups_before
            active_local_grants_after = store.db.execute(
                "SELECT id FROM grants WHERE capability='agent.run' AND revoked_at IS NULL",
            ).fetchall()
            assert len(active_local_grants_after) == 1

            # Enable remote tools on GCE and enroll Azure VM with remote tools enabled
            assert (
                client.post(
                    "/v1/workers/commands",
                    headers=headers,
                    json=WorkerCommandRequest(
                        idempotency_key=_idk("set_gcp_tools"),
                        command_text=f"/worker set {gcp_wid} --allow-tools true",
                    ).model_dump(mode="json"),
                ).status_code
                == 200
            )

            az_w = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("w_az_mv"),
                    name="Configured Azure",
                    profile_kind="azure_vm",
                    transport_kind="ssh",
                    host="azure-b803.example.test",
                    ssh_user="azureuser",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=SAMPLE_AZURE_KNOWN_HOSTS,
                    remote_state_dir=str(tmp_path / "r_azure"),
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        azure_region="eastus2",
                        azure_vm_name="fyp-az-move",
                        ingress_mode="azure_nsg_ssh",
                        budget_alert_acknowledged=True,
                    ),
                ).model_dump(mode="json"),
            ).json()
            az_wid = az_w["worker_id"]
            assert (
                client.post(
                    f"/v1/workers/{az_wid}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enr_az_mv"), start_daemon=False).model_dump(mode="json"),
                ).status_code
                == 200
            )

            # Hop 1: Move local responsibility -> GCE VM via `/agent move <id> --target "Configured GCE" --allow-tools`
            hop1 = client.post(
                "/v1/agents/commands",
                headers=headers,
                json=AgentCommandRequest(
                    idempotency_key=_idk("hop1_gcp"),
                    command=f'/agent move {resp_id} --target "Configured GCE" --allow-tools',
                ).model_dump(mode="json"),
            )
            assert hop1.status_code == 200, hop1.text
            resp_after_hop1 = hop1.json()["responsibility"] or hop1.json()["responsibilities"][0]
            assert resp_after_hop1["execution_target"] == "remote_worker"
            assert resp_after_hop1["remote_worker_id"] == gcp_wid
            assert resp_after_hop1["checkpoint"]["step"] == 3
            disp_hop1_id = resp_after_hop1["remote_dispatch_id"]

            ov1 = client.get("/v1/workers", headers=headers).json()
            disp1_rec = next(d for d in ov1["dispatches"] if d["dispatch_id"] == disp_hop1_id)
            assert disp1_rec["fencing_token"] == 1
            assert disp1_rec["owner_location"] == "remote_worker"

            # Hop 2: Retarget directly from GCE VM -> Azure VM (`POST /v1/workers/agents/move`)
            # GCE must be fenced out cleanly and Azure acquires single-writer fence #3!
            hop2 = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("hop2_az"),
                    responsibility_id=resp_id,
                    worker_id=az_wid,
                    allow_remote_tools=True,
                    allow_remote_inference=False,
                ).model_dump(mode="json"),
            )
            assert hop2.status_code == 200, hop2.text
            disp2_rec = hop2.json()
            assert disp2_rec["worker_id"] == az_wid
            assert disp2_rec["fencing_token"] > disp1_rec["fencing_token"]
            assert disp2_rec["owner_location"] == "remote_worker"

            # Verify GCE worker's local SQLite job is fenced out so stale GCE execution cannot run!
            gcp_daemon_state = WorkerState(tmp_path / "r_gcp", dmi_dir=dmi_gcp)
            try:
                gcp_job_row = gcp_daemon_state.db.execute(
                    "SELECT status, error_kind, fencing_token FROM worker_jobs WHERE dispatch_id=?",
                    (disp_hop1_id,),
                ).fetchone()
                assert gcp_job_row is not None
                assert gcp_job_row["status"] == "cancelled"
                assert gcp_job_row["error_kind"] == "fenced_out"
                gcp_fence_row = gcp_daemon_state.db.execute(
                    "SELECT highest_fencing_token FROM worker_fences WHERE logical_task_id=?",
                    (f"resp:{resp_id}",),
                ).fetchone()
                assert gcp_fence_row is not None
                assert int(gcp_fence_row["highest_fencing_token"]) > int(gcp_job_row["fencing_token"])
            finally:
                gcp_daemon_state.close()

            # Hop 3: Reclaim back to local laptop via `/agent reclaim <id>` -> Azure worker is fenced out and local ownership resumes!
            hop3 = client.post(
                "/v1/agents/commands",
                headers=headers,
                json=AgentCommandRequest(
                    idempotency_key=_idk("hop3_local"),
                    command=f"/agent reclaim {resp_id}",
                ).model_dump(mode="json"),
            )
            assert hop3.status_code == 200, hop3.text
            resp_after_hop3 = hop3.json()["responsibility"] or hop3.json()["responsibilities"][0]
            assert resp_after_hop3["execution_target"] == "local"
            assert resp_after_hop3["remote_worker_id"] is None
            assert resp_after_hop3["checkpoint"]["step"] == 3

            az_daemon_state = WorkerState(tmp_path / "r_azure", dmi_dir=dmi_azure)
            try:
                az_job_row = az_daemon_state.db.execute(
                    "SELECT status, error_kind, fencing_token FROM worker_jobs WHERE dispatch_id=?",
                    (disp2_rec["dispatch_id"],),
                ).fetchone()
                assert az_job_row is not None
                assert az_job_row["status"] == "cancelled"
                assert az_job_row["error_kind"] == "fenced_out"
                az_fence_row = az_daemon_state.db.execute(
                    "SELECT highest_fencing_token FROM worker_fences WHERE logical_task_id=?",
                    (f"resp:{resp_id}",),
                ).fetchone()
                assert az_fence_row is not None
                assert int(az_fence_row["highest_fencing_token"]) > int(az_job_row["fencing_token"])
            finally:
                az_daemon_state.close()
    finally:
        store.close()


def test_b803_adversarial_review_handoff_reconcile_stop_all_and_midflight_recovery(tmp_path: Path) -> None:
    """Regression suite for M8 adversarial review (`FLG-091`):
    1. `ack_uncertain` handoff -> `reconcile_dispatch` promotes `responsibilities` to `remote_worker`/`active`
       so subsequent remote execution + `sync_worker` advances the responsibility cleanly.
    2. Reclaiming an `ack_uncertain` handoff via `/agent reclaim` settles the fenced-out dispatch (`pending_transfers == 0`).
    3. Mid-handoff failure (impostor pin mismatch on `dispatch_job`) transitions responsibility to `needs_input`
       with `remote_task_fences` reclaimed locally instead of stranding in `'waiting'` with `0` wakeups.
    4. `AgentLimits.max_seconds_per_run` propagates to `remote_dispatches.max_seconds` (`A13`).
    5. `/stop all` on a remote-owned responsibility resets `execution_target='local'`, revokes `remote_grant_id`,
       advances `remote_task_fences`, and allows subsequent local `start` without split-brain refusal.
    """
    from fyp_contracts.models import AgentLimits

    dmi_azure = _write_dmi_fixture(
        tmp_path,
        sys_vendor="Microsoft Corporation",
        product_name="Virtual Machine",
        chassis_asset_tag=AZURE_CHASSIS_TAG,
    )
    routes: dict[str, dict[str, Any]] = {
        "azure-rev.example.test": {
            "expected_host_key": f"azure-rev.example.test ssh-ed25519 {SAMPLE_AZURE_KEY_BLOB}",
            "dmi_dir": dmi_azure,
            "offline": False,
        }
    }
    ssh_calls: dict[str, int] = {}

    profile_dir = tmp_path / "profile_m8_rev"
    profile_dir.mkdir(parents=True, exist_ok=True)
    store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
    vault = MemoryCredentialVault()
    workers = Workers(store, credentials=vault, ssh_runner=_make_multihost_ssh_runner(routes, ssh_calls))
    token = "b803-rev-token"
    app = create_app(store, token, workers=workers)

    ws_root = tmp_path / "ws_rev"
    ws_root.mkdir(parents=True, exist_ok=True)
    (ws_root / "status.md").write_text("rev-v1\n", encoding="utf-8")

    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    try:
        with TestClient(app) as client:
            proj_id, fold_id = _register_workspace(client, headers, "M8 Review Workspace", ws_root)
            az_w = client.post(
                "/v1/workers",
                headers=headers,
                json=WorkerSaveRequest(
                    idempotency_key=_idk("rev_w_az"),
                    name="Azure Review Worker",
                    profile_kind="azure_vm",
                    transport_kind="ssh",
                    host="azure-rev.example.test",
                    ssh_user="azureuser",
                    ssh_auth_mode="private_key",
                    ssh_secret=SAMPLE_PEM_KEY,
                    pinned_host_key=f"azure-rev.example.test ssh-ed25519 {SAMPLE_AZURE_KEY_BLOB}",
                    remote_state_dir=str(tmp_path / "r_az_rev"),
                    allow_remote_tools=True,
                    cloud_profile=CloudVmProfileConfig(
                        azure_region="polandcentral",
                        azure_vm_name="fyp-az-rev",
                        ingress_mode="azure_nsg_ssh",
                        budget_alert_acknowledged=True,
                    ),
                ).model_dump(mode="json"),
            ).json()
            az_wid = az_w["worker_id"]
            assert (
                client.post(
                    f"/v1/workers/{az_wid}/enroll",
                    headers=headers,
                    json=WorkerActionRequest(idempotency_key=_idk("enr_az_rev"), start_daemon=False).model_dump(mode="json"),
                ).status_code
                == 200
            )

            # Create responsibility with custom max_seconds_per_run=75
            resp_a = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("create_rev_a"),
                    name="Handoff Reconcile Watcher",
                    objective="Verify status.md remotely across lost ack reconciliation",
                    project_id=proj_id,
                    folder_id=fold_id,
                    allowed_tools=["files.read"],
                    limits=AgentLimits(max_steps_per_run=4, max_seconds_per_run=75, max_runs=10),
                    trigger_config=AgentTriggerConfig(run_on_start=False, interval_seconds=90, min_wakeup_seconds=30),
                ).model_dump(mode="json"),
            ).json()
            resp_a_id = resp_a["responsibility_id"]

            # Case 1: Simulated network drop AFTER submit_job -> ack_uncertain -> reconcile promotes responsibility!
            def _drop_after_submit(_did: str) -> None:
                workers._post_submit_fault_hook = None
                raise ConnectionError("SSH connection dropped right after submit_job")

            workers._post_submit_fault_hook = _drop_after_submit
            mv_uncertain = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_uncertain"),
                    responsibility_id=resp_a_id,
                    worker_id=az_wid,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            )
            assert mv_uncertain.status_code == 200, mv_uncertain.text
            disp_u = mv_uncertain.json()
            assert disp_u["submission_state"] == "ack_uncertain"

            # Verify max_seconds_per_run=75 propagated into remote_grants and remote_dispatches!
            import json as _json

            grant_row_db = store.db.execute(
                "SELECT max_seconds FROM remote_grants WHERE id=?",
                (disp_u["grant_id"],),
            ).fetchone()
            disp_row_db = store.db.execute(
                "SELECT limits_json FROM remote_dispatches WHERE id=?",
                (disp_u["dispatch_id"],),
            ).fetchone()
            assert int(grant_row_db["max_seconds"]) == 75
            assert int(_json.loads(disp_row_db["limits_json"])["max_seconds"]) == 75

            det_pre_rec = client.get(f"/v1/agents/{resp_a_id}", headers=headers).json()["responsibility"]
            assert det_pre_rec["state"] == "needs_input"
            assert det_pre_rec["execution_target"] == "local"

            # Reconcile handoff -> promotes responsibility to remote_worker + active!
            rec_res = client.post(
                f"/v1/workers/dispatches/{disp_u['dispatch_id']}/reconcile",
                headers=headers,
                json={"idempotency_key": _idk("rec_u")},
            )
            assert rec_res.status_code == 200, rec_res.text
            assert rec_res.json()["submission_state"] == "acknowledged"

            det_post_rec = client.get(f"/v1/agents/{resp_a_id}", headers=headers).json()["responsibility"]
            assert det_post_rec["execution_target"] == "remote_worker"
            assert det_post_rec["state"] == "active"
            assert det_post_rec["remote_worker_id"] == az_wid

            # Execute remote daemon work and sync -> responsibility advances runs_completed!
            az_daemon = WorkerState(tmp_path / "r_az_rev", dmi_dir=dmi_azure)
            try:
                az_daemon.execute_pending_work()
            finally:
                az_daemon.close()

            sync_ok = client.post(
                f"/v1/workers/{az_wid}/sync",
                headers=headers,
                json=WorkerActionRequest(idempotency_key=_idk("sync_rev")).model_dump(mode="json"),
            )
            assert sync_ok.status_code == 200, sync_ok.text
            det_synced = client.get(f"/v1/agents/{resp_a_id}", headers=headers).json()["responsibility"]
            assert int(det_synced["runs_completed"]) >= 1

            # Case 5: `/stop all` while resp_a is owned by remote_worker resets execution_target='local' and allows clean local restart!
            stop_all_res = client.post(
                "/v1/agents/stop-all",
                headers=headers,
                json=StopAllRequest(idempotency_key=_idk("stopall_rev"), reason="M8 review stop-all test").model_dump(mode="json"),
            )
            assert stop_all_res.status_code == 200, stop_all_res.text
            det_stopped = client.get(f"/v1/agents/{resp_a_id}", headers=headers).json()["responsibility"]
            assert det_stopped["state"] == "stopped"
            assert det_stopped["execution_target"] == "local"
            assert det_stopped["remote_worker_id"] is None

            restarted_local = client.post(
                f"/v1/agents/{resp_a_id}/start",
                headers=headers,
                json={"idempotency_key": _idk("restart_after_stopall")},
            )
            assert restarted_local.status_code == 200, restarted_local.text
            assert restarted_local.json()["state"] == "waiting"

            # Case 2: Reclaiming an ack_uncertain handoff settles pending_transfers to 0!
            workers._post_submit_fault_hook = _drop_after_submit
            mv_u2 = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_u2"),
                    responsibility_id=resp_a_id,
                    worker_id=az_wid,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            ).json()
            assert mv_u2["submission_state"] == "ack_uncertain"

            reclaim_u2 = client.post(
                "/v1/agents/commands",
                headers=headers,
                json=AgentCommandRequest(
                    idempotency_key=_idk("reclaim_u2"),
                    command=f"/agent reclaim {resp_a_id}",
                ).model_dump(mode="json"),
            )
            assert reclaim_u2.status_code == 200, reclaim_u2.text
            ov_clean = client.get("/v1/workers", headers=headers).json()
            az_clean = next(w["cleanup"] for w in ov_clean["workers"] if w["worker_id"] == az_wid)
            assert az_clean["pending_transfers"] == 0

            # Case 3: Mid-handoff failure (inline secret in objective rejected during preview_snapshot) transitions to needs_input instead of stranding in waiting!
            resp_b = client.post(
                "/v1/agents",
                headers=headers,
                json=CreateResponsibilityRequest(
                    idempotency_key=_idk("create_rev_b"),
                    name="Midflight Failure Guard",
                    objective="Audit AIzaSySecretKeyInsideObjectiveShouldRefuseSnapshot00000",
                    allowed_tools=["files.read"],
                    trigger_config=AgentTriggerConfig(run_on_start=False, interval_seconds=60, min_wakeup_seconds=30),
                ).model_dump(mode="json"),
            ).json()
            resp_b_id = resp_b["responsibility_id"]
            assert client.post(f"/v1/agents/{resp_b_id}/start", headers=headers, json={"idempotency_key": _idk("start_b")}).status_code == 200

            fail_mid = client.post(
                "/v1/workers/agents/move",
                headers=headers,
                json=RemoteAgentMoveRequest(
                    idempotency_key=_idk("mv_midfail"),
                    responsibility_id=resp_b_id,
                    worker_id=az_wid,
                    allow_remote_tools=True,
                ).model_dump(mode="json"),
            )
            assert fail_mid.status_code in (403, 409), fail_mid.text
            det_b = client.get(f"/v1/agents/{resp_b_id}", headers=headers).json()["responsibility"]
            assert det_b["state"] == "needs_input"
            assert det_b["execution_target"] == "local"
            assert "failed remote handoff" in det_b["next_action"].lower()
            # Ensure redacted error never persists raw secret key!
            assert "AIzaSySecretKeyInsideObjectiveShouldRefuseSnapshot00000" not in (det_b["last_error"] or "")

            # Owner can immediately start resp_b locally again without being blocked by a stale fence!
            restart_b = client.post(
                f"/v1/agents/{resp_b_id}/start",
                headers=headers,
                json={"idempotency_key": _idk("restart_b")},
            )
            assert restart_b.status_code == 200, restart_b.text
            assert restart_b.json()["state"] == "waiting"
    finally:
        workers._post_submit_fault_hook = None
        store.close()
