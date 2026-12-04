"""Remote worker enrollment, mutual authentication, capability discovery, grants, and guided cloud onboarding (M7 B701+).

Key invariants:
- Saving or enrolling a worker NEVER creates an automatic task or responsibility grant.
- Raw SSH passwords/private keys and per-worker HMAC keys live ONLY in `CredentialStore`
  behind opaque `cred_<uuid>` references and never enter SQLite, argv, ordinary logs,
  events, `.session` files, or portable exports.
- Strict-local mode (`source_access == 'strict_local'`) refuses worker enrollment,
  probing, remote grants, and remote RPC calls before opening any socket or SSH process.
- Separate `allow_remote_inference` and `allow_remote_tools` flags (`R12`) govern what
  classes of remote grants may be issued on each worker.
- Impostor workers (unpinned SSH host key, mismatched pinned TLS certificate SHA-256,
  invalid mutual HMAC-SHA256 response signature, or changed `worker_instance_id` /
  `worker_identity_fingerprint`) are marked `impostor_detected` and refused before task dispatch.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import shutil
import socket
import ssl
import stat
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from fyp_contracts.models import (
    CloudOnboardingGuideStep,
    CloudProfileGuide,
    CloudVmProfileConfig,
    RemoteAgentMoveRequest,
    RemoteArtifactRecord,
    RemoteChangesetRecord,
    RemoteChangesetResolveRequest,
    RemoteDispatchActionRequest,
    RemoteDispatchCreateRequest,
    RemoteDispatchRecord,
    RemoteGrantCreateRequest,
    RemoteGrantRecord,
    RemoteSnapshotExcludedEntry,
    RemoteSnapshotFileEntry,
    RemoteSnapshotMemoryEntry,
    RemoteSnapshotPreviewRequest,
    RemoteSnapshotRecord,
    RemoteSyncResult,
    RemoteWorkerRecord,
    WorkerActionRequest,
    WorkerCapabilities,
    WorkerCleanupSummary,
    WorkerCommandRequest,
    WorkerCommandResult,
    WorkerDiagnosticCheck,
    WorkerDiagnosticReport,
    WorkerProbeResult,
    WorkerRevokeRequest,
    WorkerSaveRequest,
    WorkersOverview,
    identifier,
    now,
)
from fyp_supervisor.credentials import (
    CredentialError,
    CredentialStore,
    new_credential_ref,
    redact_secrets,
    scan_for_secrets,
)
from fyp_supervisor.external import ensure_external_audit_session
from fyp_supervisor.fileworks import ScopeError, excluded_reason, folder_scope
from fyp_supervisor.history import relative_name as normalize_relative_name
from fyp_supervisor.policy import Caller, PolicyDenied, issue_grant, require_owner
from fyp_supervisor.worker_daemon import (
    PROTOCOL_VERSION,
    SUPPORTED_TOOLS,
    canonical_json,
    compute_request_hmac,
    compute_response_hmac,
    compute_snapshot_sha256,
)

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,255}$")
SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
GCP_ZONE_RE = re.compile(r"^[a-z]+-[a-z0-9]+-[a-z]$")
GCP_INSTANCE_RE = re.compile(r"^[a-z](?:[-a-z0-9]{0,61}[a-z0-9])?$")
GCP_PROJECT_REF_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
AZURE_REGION_RE = re.compile(r"^[a-z][a-z0-9]{2,31}$")
AZURE_VM_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9_])?$")
AZURE_RG_REF_RE = re.compile(r"^[A-Za-z0-9._()-]{1,90}$")
SERVICE_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,100}\.service$")

ENABLED_CLOUD_PROFILES: set[str] = {"vps", "gcp_vm", "azure_vm"}


def validate_cloud_profile(
    profile_kind: str,
    cloud_profile: CloudVmProfileConfig | None,
    *,
    transport_kind: str,
    known_secrets: list[str] | tuple[str, ...] = (),
) -> tuple[int, str, str]:
    """Validate provider-specific M8 VM worker profile metadata, cost ownership, and inference boundary."""
    if cloud_profile is not None:
        if cloud_profile.hosted_inference_coupled:
            raise PolicyDenied(
                "Cloud VM worker profiles cannot couple to hosted model inference APIs "
                "(Google Gemini/Vertex or Azure OpenAI/AI Foundry); configure external model providers separately."
            )
        if (cloud_profile.vm_lifecycle_policy or "").strip() != "preserve_existing_vm":
            raise PolicyDenied(
                "Cloud VM worker profiles enforce non-destructive VM lifecycle ('preserve_existing_vm'); "
                "automatic VM creation or deletion is prohibited."
            )

    if profile_kind == "vps":
        if cloud_profile is not None and any(
            getattr(cloud_profile, field)
            for field in (
                "gcp_project_ref",
                "gcp_zone",
                "gcp_instance_name",
                "azure_resource_group_ref",
                "azure_region",
                "azure_vm_name",
            )
        ):
            raise ValueError("Generic 'vps' worker profile cannot specify GCP or Azure VM metadata fields")
        return 1, "verified_live_vps", "{}"

    if profile_kind == "gcp_vm":
        if cloud_profile is None:
            return 0, "pending_live_vm", "{}"
        if any(
            getattr(cloud_profile, field)
            for field in ("azure_resource_group_ref", "azure_region", "azure_vm_name")
        ) or cloud_profile.ingress_mode in {"azure_nsg_ssh", "azure_bastion_tunnel"}:
            raise ValueError("GCP Compute Engine worker profile ('gcp_vm') cannot include Azure VM fields or Azure ingress modes")
        if not cloud_profile.budget_alert_acknowledged:
            raise ValueError("Acknowledge GCP Billing budget alert ownership before saving a user-owned GCE worker profile")
        zone = (cloud_profile.gcp_zone or "").strip()
        inst = (cloud_profile.gcp_instance_name or "").strip()
        proj = (cloud_profile.gcp_project_ref or "").strip() or None
        if not zone or not GCP_ZONE_RE.fullmatch(zone):
            raise ValueError(
                "GCP Compute Engine worker profile requires a valid GCE zone (for example 'us-central1-a' or 'europe-west1-b')"
            )
        if not inst or not GCP_INSTANCE_RE.fullmatch(inst):
            raise ValueError(
                "GCP Compute Engine worker profile requires a valid GCE instance name (lowercase letters, digits, hyphens, 1-63 chars)"
            )
        if proj is not None:
            if scan_for_secrets(proj, known_secrets=known_secrets) or not GCP_PROJECT_REF_RE.fullmatch(proj):
                raise ValueError(
                    "GCP project reference must be a non-secret project ID slug (6-30 lowercase letters, digits, or hyphens)"
                )
        ingress = cloud_profile.ingress_mode
        if transport_kind == "https_worker":
            if ingress == "ssh_direct":
                ingress = "pinned_https"
            elif ingress not in {"pinned_https", "vpn_or_tailscale"}:
                raise ValueError("HTTPS worker transport on GCP VM requires 'pinned_https' or 'vpn_or_tailscale' ingress mode")
        elif ingress == "pinned_https":
            raise ValueError("SSH worker transport on GCP VM cannot use 'pinned_https' ingress mode")

        svc_unit = (cloud_profile.service_unit_name or "").strip() or "fyp-worker-gcp.service"
        if svc_unit == "fyp-worker.service":
            svc_unit = "fyp-worker-gcp.service"
        if not SERVICE_UNIT_RE.fullmatch(svc_unit):
            raise ValueError("Worker systemd unit name must end with '.service' and use safe characters")

        normalized = CloudVmProfileConfig(
            gcp_project_ref=proj,
            gcp_zone=zone,
            gcp_instance_name=inst,
            ingress_mode=ingress,
            service_unit_name=svc_unit,
            vm_lifecycle_policy="preserve_existing_vm",
            hosted_inference_coupled=False,
            budget_alert_acknowledged=True,
        ).model_dump(mode="json")
        return 1, "pending_live_vm", canonical_json(normalized)

    if profile_kind == "azure_vm":
        if cloud_profile is None:
            return 0, "pending_live_vm", "{}"
        if any(
            getattr(cloud_profile, field)
            for field in ("gcp_project_ref", "gcp_zone", "gcp_instance_name")
        ) or cloud_profile.ingress_mode == "gcp_iap_tunnel":
            raise ValueError(
                "Microsoft Azure VM worker profile ('azure_vm') cannot include GCP Compute Engine fields or GCP IAP ingress mode"
            )
        if not cloud_profile.budget_alert_acknowledged:
            raise ValueError(
                "Acknowledge Azure Cost Management budget alert ownership before saving a user-owned Azure VM worker profile"
            )
        region = (cloud_profile.azure_region or "").strip().lower()
        vm_name = (cloud_profile.azure_vm_name or "").strip()
        rg_ref = (cloud_profile.azure_resource_group_ref or "").strip() or None
        if not region or not AZURE_REGION_RE.fullmatch(region):
            raise ValueError(
                "Azure VM worker profile requires a valid Azure region slug (for example 'eastus', 'westeurope', or 'centralindia')"
            )
        if not vm_name or not AZURE_VM_NAME_RE.fullmatch(vm_name):
            raise ValueError(
                "Azure VM worker profile requires a valid Azure Linux VM name (1-64 chars, letters, digits, '.', '_', or '-')"
            )
        if rg_ref is not None:
            if (
                scan_for_secrets(rg_ref, known_secrets=known_secrets)
                or rg_ref.endswith(".")
                or not AZURE_RG_REF_RE.fullmatch(rg_ref)
            ):
                raise ValueError(
                    "Azure resource group reference must be a non-secret resource group name (1-90 safe characters, not ending in '.')"
                )
        ingress = cloud_profile.ingress_mode
        if transport_kind == "https_worker":
            if ingress == "ssh_direct":
                ingress = "pinned_https"
            elif ingress not in {"pinned_https", "vpn_or_tailscale"}:
                raise ValueError(
                    "HTTPS worker transport on Azure VM requires 'pinned_https' or 'vpn_or_tailscale' ingress mode"
                )
        elif ingress == "pinned_https":
            raise ValueError("SSH worker transport on Azure VM cannot use 'pinned_https' ingress mode")

        svc_unit = (cloud_profile.service_unit_name or "").strip() or "fyp-worker-azure.service"
        if svc_unit == "fyp-worker.service":
            svc_unit = "fyp-worker-azure.service"
        if not SERVICE_UNIT_RE.fullmatch(svc_unit):
            raise ValueError("Worker systemd unit name must end with '.service' and use safe characters")

        normalized = CloudVmProfileConfig(
            azure_resource_group_ref=rg_ref,
            azure_region=region,
            azure_vm_name=vm_name,
            ingress_mode=ingress,
            service_unit_name=svc_unit,
            vm_lifecycle_policy="preserve_existing_vm",
            hosted_inference_coupled=False,
            budget_alert_acknowledged=True,
        ).model_dump(mode="json")
        return 1, "pending_live_vm", canonical_json(normalized)

    raise ValueError(f"Unsupported worker profile {profile_kind!r}")


def compute_ssh_known_hosts_fingerprint(known_hosts_text: str) -> str:
    """Validate an OpenSSH `known_hosts` entry and return its `SHA256:...` public-key fingerprint."""
    lines = [
        ln.strip()
        for ln in (known_hosts_text or "").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not lines:
        raise ValueError("Pinned SSH known_hosts entry cannot be empty")
    fingerprints: list[str] = []
    for line in lines:
        parts = line.split()
        # Handle optional `@cert-authority` / `@revoked` marker.
        idx = 1 if parts[0].startswith("@") else 0
        if len(parts) < idx + 3:
            raise ValueError("Pinned SSH known_hosts line must contain '<host> <keytype> <base64-key>'")
        key_type = parts[idx + 1]
        key_b64 = parts[idx + 2]
        if not key_type.startswith(("ssh-", "ecdsa-", "sk-")):
            raise ValueError(f"Unsupported SSH host key type {key_type!r}")
        try:
            raw = base64.b64decode(key_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("Pinned SSH host key contains invalid base64") from exc
        if len(raw) < 16:
            raise ValueError("Pinned SSH host key is truncated")
        digest_b64 = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")
        fp = f"SHA256:{digest_b64}"
        if fp not in fingerprints:
            fingerprints.append(fp)
    return fingerprints[0]


def normalize_tls_pin(pin: str | None) -> str:
    cleaned = (pin or "").strip().lower().replace(":", "")
    if cleaned.startswith("sha256="):
        cleaned = cleaned[len("sha256=") :]
    if not HEX64_RE.fullmatch(cleaned):
        raise ValueError("Pinned TLS certificate fingerprint must be a 64-character hex SHA-256 digest")
    return cleaned


def build_onboarding_guides() -> list[dict[str, Any]]:
    """Guided cloud onboarding profiles (`IDEA-006`) with honest M7 vs M8 live-VM verification state."""
    guides = [
        CloudProfileGuide(
            profile_kind="vps",
            label="User-Owned Linux VPS (Ubuntu / Debian / Fedora)",
            qualification="verified_m7",
            qualification_summary="Verified in Milestone 7 on real Ubuntu 24.04 LTS VPS over pinned OpenSSH and TLS.",
            cost_ownership_summary="100% user-owned host: billed directly by your VPS provider with zero assistant markup or hidden relay servers.",
            recommended_transport="ssh",
            profile_implemented=True,
            live_verification_status="verified_live_vps",
            separate_inference_boundary="Independent of external hosted LLM APIs; remote inference runs only if a local worker runtime is enabled (`R12`).",
            vm_lifecycle_rule="preserve_existing_vm",
            host_bootstrap_script="",
            systemd_unit_path="",
            required_profile_fields=[],
            prerequisites=[
                "Linux x86_64 or aarch64 host with Python 3.10+ (stdlib only; no remote pip or Docker install required).",
                "SSH access to a dedicated user or isolated directory, plus the server's exact SSH host key (`ssh-keyscan` or provider console).",
                "Zero public ports required when using `ssh` transport.",
            ],
            steps=[
                CloudOnboardingGuideStep(
                    step_number=1,
                    title="Verify host SSH fingerprint out-of-band",
                    detail="Copy the server's `known_hosts` public key line from your VPS console or existing trusted `known_hosts` file so MITM/impostor hosts are rejected.",
                ),
                CloudOnboardingGuideStep(
                    step_number=2,
                    title="Save connection & vault credential",
                    detail="Enter host, port, SSH user, private state directory, and SSH key/password. Raw secrets stay in your local OS keyring / `0600` vault (`cred_...`).",
                ),
                CloudOnboardingGuideStep(
                    step_number=3,
                    title="Enroll & inspect capabilities",
                    detail="Run Enroll to deploy the stdlib worker, verify mutual HMAC-SHA256 + persistent worker identity fingerprint, and inspect CPU, RAM, libc, and sandbox support.",
                ),
                CloudOnboardingGuideStep(
                    step_number=4,
                    title="Choose allowed execution classes (`R12`)",
                    detail="Keep `allow_remote_inference` and `allow_remote_tools` off until needed; enable each class independently and issue scoped task/responsibility grants.",
                ),
            ],
        ),
        CloudProfileGuide(
            profile_kind="gcp_vm",
            label="Google Cloud Compute Engine VM",
            qualification="pending_m8_verification",
            qualification_summary=(
                "M8 GCE VM worker profile (`B801`) implemented with DMI platform attestation, systemd unit, and host bootstrap; "
                "live Google Cloud VM verification awaits an owner-supplied GCE target."
            ),
            cost_ownership_summary=(
                "100% user-owned Google Cloud project (`cost_owner=user_owned`); configure a GCP Billing budget alert. "
                "Stopping or revoking a worker preserves the existing VM (`preserve_existing_vm`)."
            ),
            recommended_transport="ssh",
            profile_implemented=True,
            live_verification_status="pending_live_vm",
            separate_inference_boundary=(
                "Strictly separate from Google Gemini / Vertex AI hosted inference adapters (`M5 B501–B504`); "
                "enrolling a GCE VM never enables or bills hosted Gemini API calls."
            ),
            vm_lifecycle_rule="preserve_existing_vm",
            host_bootstrap_script="deploy/gcp/bootstrap_gcp_vm.sh",
            systemd_unit_path="deploy/gcp/fyp-worker-gcp.service",
            required_profile_fields=["gcp_zone", "gcp_instance_name"],
            prerequisites=[
                "User-owned GCP project with Compute Engine enabled and a Linux VM (Debian 12 or Ubuntu 24.04 LTS).",
                "VPC firewall keeping worker ports closed to `0.0.0.0/0` (use pinned SSH, IAP tunnel, or VPN/Tailscale).",
                "GCP Billing budget alert configured in your own cloud console.",
            ],
            steps=[
                CloudOnboardingGuideStep(
                    step_number=1,
                    title="Prepare a bounded Linux VM & run `deploy/gcp/bootstrap_gcp_vm.sh`",
                    detail="Use an `e2-small` or `e2-medium` Ubuntu 24.04 / Debian 12 VM with SSH key auth, closed public ports, and optional `fyp-worker-gcp.service` user unit.",
                ),
                CloudOnboardingGuideStep(
                    step_number=2,
                    title="Pin SSH host key & enter GCE zone + instance name",
                    detail="Read `/etc/ssh/ssh_host_ed25519_key.pub` from GCE guest attributes/serial console, paste `known_hosts`, and enter `gcp_zone` + `gcp_instance_name`.",
                ),
                CloudOnboardingGuideStep(
                    step_number=3,
                    title="Enroll, verify GCE DMI attestation & run connection diagnostics",
                    detail="Run Enroll and Diagnose to verify mutual HMAC-SHA256, GCE DMI platform attestation (`A17`), and separate `R12` execution classes.",
                ),
            ],
        ),
        CloudProfileGuide(
            profile_kind="azure_vm",
            label="Microsoft Azure Linux Virtual Machine",
            qualification="pending_m8_verification",
            qualification_summary=(
                "M8 Azure VM worker profile (`B802`, `IDEA-006`) implemented with Azure DMI chassis attestation, systemd unit, and host bootstrap; "
                "live Azure VM verification runs when owner free-credit Azure VM credentials are provided."
            ),
            cost_ownership_summary=(
                "100% user-owned Azure subscription (`cost_owner=user_owned`, free credits supported per `IDEA-006`); "
                "configure an Azure Cost Management budget alert. Revoking or stopping preserves the existing VM (`preserve_existing_vm`)."
            ),
            recommended_transport="ssh",
            profile_implemented=True,
            live_verification_status="pending_live_vm",
            separate_inference_boundary=(
                "Strictly separate from Azure OpenAI / Azure AI Foundry hosted inference adapters (`M5 / B901`); "
                "enrolling an Azure VM never enables or bills hosted Foundry API calls."
            ),
            vm_lifecycle_rule="preserve_existing_vm",
            host_bootstrap_script="deploy/azure/bootstrap_azure_vm.sh",
            systemd_unit_path="deploy/azure/fyp-worker-azure.service",
            required_profile_fields=["azure_region", "azure_vm_name"],
            prerequisites=[
                "User-owned Azure subscription (or free-credit tier) with an Ubuntu 24.04 LTS VM and NSG blocking public worker ports.",
                "SSH key authentication and pinned SSH host key from Azure Run Command / serial console (`deploy/azure/bootstrap_azure_vm.sh`).",
                "Azure Cost Management budget alert configured on the subscription or resource group.",
            ],
            steps=[
                CloudOnboardingGuideStep(
                    step_number=1,
                    title="Prepare Ubuntu 24.04 VM with locked-down NSG & run `deploy/azure/bootstrap_azure_vm.sh`",
                    detail="Allow inbound SSH only from your IP, Azure Bastion, or VPN/Tailscale; install optional `fyp-worker-azure.service` user unit.",
                ),
                CloudOnboardingGuideStep(
                    step_number=2,
                    title="Pin SSH host key & enter Azure region + VM name",
                    detail="Copy the printed `ssh-ed25519` `known_hosts` line, enter `azure_region` + `azure_vm_name`, and save credentials in your local vault.",
                ),
                CloudOnboardingGuideStep(
                    step_number=3,
                    title="Enroll, verify Azure DMI attestation & run connection diagnostics",
                    detail="Run Enroll and Diagnose to verify mutual HMAC-SHA256, Azure DMI chassis attestation (`A17`), and separate `R12` execution classes.",
                ),
            ],
        ),
    ]
    return [g.model_dump(mode="json") for g in guides]


def is_worker_slash_command(text: str | None) -> bool:
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    return (
        stripped == "/worker"
        or stripped.startswith("/worker ")
        or stripped == "/remote"
        or stripped.startswith("/remote ")
    )


@dataclass
class ParsedWorkerCommand:
    namespace: str  # "worker" | "remote"
    action: str  # "list" | "status" | "probe" | "diagnose" | "add" | "set" | "revoke" | "run" | "sync" | "cancel"
    target: str | None = None
    allow_inference: bool | None = None
    allow_tools: bool | None = None
    task: str | None = None
    project: str | None = None
    reason: str = "owner_command"
    add_spec: dict[str, Any] | None = None


def parse_worker_command(raw_text: str, *, known_secrets: list[str] | tuple[str, ...] = ()) -> ParsedWorkerCommand:
    """Deterministically parse `/worker ...` (and `/remote ...`) owner commands; reject inline secrets."""
    if not isinstance(raw_text, str):
        raise ValueError("Worker command must be text")
    text = raw_text.strip()
    if not text:
        raise ValueError("Worker command cannot be empty")
    if scan_for_secrets(text, known_secrets=known_secrets):
        raise ValueError(
            "Credentials are never accepted in slash commands; save SSH or worker secrets only in the Workers onboarding form."
        )
    try:
        tokens = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"Malformed command quoting: {exc}") from exc
    if not tokens:
        raise ValueError("Worker command cannot be empty")

    for tok in tokens:
        low = tok.lower()
        if low in {"--password", "--ssh-secret", "--private-key", "--secret", "--token", "--api-key", "--hmac"} or any(
            low.startswith(p)
            for p in ("--password=", "--ssh-secret=", "--private-key=", "--secret=", "--token=", "--api-key=", "--hmac=")
        ):
            raise ValueError(
                "Credentials are never accepted in slash commands; save SSH or worker secrets only in the Workers onboarding form."
            )

    head = tokens[0].lower()
    if head not in {"/worker", "/remote"}:
        raise ValueError("Worker commands must begin with '/worker' or '/remote'")
    if head == "/remote":
        if len(tokens) < 2:
            raise ValueError(
                "Usage: /remote status [worker] | /remote diagnose <worker> | /remote run --target <worker> --task \"...\" | /remote sync <worker> | /remote cancel <dispatch_id>"
            )
        sub = tokens[1].lower()
        rest = tokens[2:]
        if sub == "status":
            return ParsedWorkerCommand(namespace="remote", action="status", target=rest[0].strip() if rest else None)
        if sub in {"sync", "cancel", "diagnose"}:
            if not rest:
                raise ValueError(f"Usage: /remote {sub} <target>")
            return ParsedWorkerCommand(namespace="remote", action=sub, target=rest[0].strip())
        if sub == "run":
            target_val: str | None = None
            task_val: str | None = None
            proj_val: str | None = None
            use_tools = False
            idx = 0
            while idx < len(rest):
                opt = rest[idx]
                if opt in {"--target", "--worker"} and idx + 1 < len(rest):
                    target_val = rest[idx + 1].strip()
                    idx += 2
                elif opt == "--task" and idx + 1 < len(rest):
                    task_val = rest[idx + 1].strip()
                    idx += 2
                elif opt == "--project" and idx + 1 < len(rest):
                    proj_val = rest[idx + 1].strip()
                    idx += 2
                elif opt == "--allow-tools":
                    use_tools = True
                    idx += 1
                else:
                    raise ValueError(f"Unknown or incomplete option {opt!r} for '/remote run'")
            if not target_val or not task_val:
                raise ValueError("Usage: /remote run --target <worker> --task \"<objective>\" [--project <project>] [--allow-tools]")
            return ParsedWorkerCommand(
                namespace="remote",
                action="run",
                target=target_val,
                task=task_val,
                project=proj_val,
                allow_tools=use_tools,
            )
        raise ValueError(f"Unknown '/remote' subcommand {sub!r}")

    if len(tokens) < 2:
        raise ValueError(
            "Usage: /worker list | /worker status [worker] | /worker probe <worker> | /worker diagnose <worker> | "
            "/worker add --name <name> --kind vps|gcp-vm|azure-vm --host <host> ... | /worker set <worker> ... | /worker revoke <worker>"
        )
    sub = tokens[1].lower()
    rest = tokens[2:]
    if sub == "list":
        return ParsedWorkerCommand(namespace="worker", action="list")
    if sub == "status":
        return ParsedWorkerCommand(namespace="worker", action="status", target=rest[0].strip() if rest else None)
    if sub in {"probe", "diagnose"}:
        if not rest:
            raise ValueError(f"Usage: /worker {sub} <worker-id-or-name>")
        return ParsedWorkerCommand(namespace="worker", action=sub, target=rest[0].strip())
    if sub == "add":
        spec: dict[str, Any] = {
            "profile_kind": "vps",
            "transport_kind": "ssh",
            "ssh_auth_mode": "private_key",
            "port": None,
            "remote_state_dir": "~/.local/share/fyp-worker",
            "allow_remote_inference": False,
            "allow_remote_tools": False,
            "ack_budget": False,
        }
        cloud_fields: dict[str, Any] = {}
        idx = 0
        while idx < len(rest):
            opt = rest[idx]
            if opt == "--ack-budget":
                spec["ack_budget"] = True
                idx += 1
            elif opt == "--allow-tools":
                spec["allow_remote_tools"] = True
                idx += 1
            elif opt == "--allow-inference":
                spec["allow_remote_inference"] = True
                idx += 1
            elif idx + 1 < len(rest):
                val = rest[idx + 1].strip()
                if opt == "--name":
                    spec["name"] = val
                elif opt == "--kind":
                    k_low = val.lower().replace("_", "-")
                    if k_low in {"vps", "ssh"}:
                        spec["profile_kind"] = "vps"
                        spec["transport_kind"] = "ssh"
                    elif k_low in {"https", "https-worker"}:
                        spec["profile_kind"] = "vps"
                        spec["transport_kind"] = "https_worker"
                    elif k_low in {"gcp", "gcp-vm"}:
                        spec["profile_kind"] = "gcp_vm"
                    elif k_low in {"azure", "azure-vm"}:
                        spec["profile_kind"] = "azure_vm"
                    else:
                        raise ValueError(f"Unsupported --kind {val!r}; expected vps, ssh, https, gcp-vm, or azure-vm")
                elif opt == "--transport":
                    t_low = val.lower().replace("-", "_")
                    if t_low in {"ssh"}:
                        spec["transport_kind"] = "ssh"
                    elif t_low in {"https", "https_worker"}:
                        spec["transport_kind"] = "https_worker"
                    else:
                        raise ValueError(f"Unsupported --transport {val!r}; expected ssh or https_worker")
                elif opt == "--host":
                    spec["host"] = val
                elif opt == "--port":
                    try:
                        spec["port"] = int(val)
                    except ValueError as exc:
                        raise ValueError("--port must be an integer") from exc
                elif opt == "--user":
                    spec["ssh_user"] = val
                elif opt == "--auth":
                    a_low = val.lower()
                    if a_low == "password":
                        raise ValueError(
                            "Password authentication secrets cannot be passed in slash commands; use the Workers onboarding form."
                        )
                    if a_low not in {"private_key", "agent"}:
                        raise ValueError("--auth must be 'private_key' or 'agent' in '/worker add'")
                    spec["ssh_auth_mode"] = a_low
                elif opt == "--key-path":
                    spec["ssh_private_key_path"] = val
                elif opt == "--known-hosts":
                    spec["pinned_host_key"] = val
                elif opt == "--endpoint":
                    spec["endpoint_url"] = val
                    spec["transport_kind"] = "https_worker"
                elif opt == "--tls-pin":
                    spec["pinned_tls_cert_sha256"] = val
                elif opt == "--state-dir":
                    spec["remote_state_dir"] = val
                elif opt == "--cost-note":
                    spec["cost_note"] = val
                elif opt == "--zone":
                    cloud_fields["gcp_zone"] = val
                elif opt == "--instance":
                    cloud_fields["gcp_instance_name"] = val
                elif opt == "--project-ref":
                    cloud_fields["gcp_project_ref"] = val
                elif opt == "--region":
                    cloud_fields["azure_region"] = val
                elif opt == "--vm-name":
                    cloud_fields["azure_vm_name"] = val
                elif opt == "--resource-group":
                    cloud_fields["azure_resource_group_ref"] = val
                elif opt == "--ingress":
                    cloud_fields["ingress_mode"] = val
                else:
                    raise ValueError(f"Unknown option {opt!r} for '/worker add'")
                idx += 2
            else:
                raise ValueError(f"Incomplete or unknown option {opt!r} for '/worker add'")
        if not spec.get("name") or not spec.get("host"):
            raise ValueError("Usage: /worker add --name <name> --kind vps|gcp-vm|azure-vm --host <host> [--user <u> --known-hosts \"...\"]")
        spec["cloud_fields"] = cloud_fields
        return ParsedWorkerCommand(namespace="worker", action="add", add_spec=spec)
    if sub == "revoke":
        if not rest:
            raise ValueError("Usage: /worker revoke <worker-id-or-name> [--reason \"...\"]")
        target = rest[0].strip()
        reason = "owner_revoked"
        idx = 1
        while idx < len(rest):
            if rest[idx] == "--reason":
                if idx + 1 >= len(rest):
                    raise ValueError("--reason requires a value")
                reason = rest[idx + 1].strip()[:300] or "owner_revoked"
                idx += 2
            else:
                raise ValueError(f"Unknown option {rest[idx]!r} for '/worker revoke'")
        return ParsedWorkerCommand(namespace="worker", action="revoke", target=target, reason=reason)
    if sub == "set":
        if not rest:
            raise ValueError("Usage: /worker set <worker-id-or-name> [--allow-inference true|false] [--allow-tools true|false]")
        target = rest[0].strip()
        allow_inf: bool | None = None
        allow_tls: bool | None = None
        idx = 1
        while idx < len(rest):
            opt = rest[idx]
            if opt in {"--allow-inference", "--allow-tools"}:
                if idx + 1 >= len(rest):
                    raise ValueError(f"{opt} requires 'true' or 'false'")
                val = rest[idx + 1].strip().lower()
                if val not in {"true", "false", "1", "0", "yes", "no"}:
                    raise ValueError(f"{opt} must be 'true' or 'false'")
                parsed_bool = val in {"true", "1", "yes"}
                if opt == "--allow-inference":
                    allow_inf = parsed_bool
                else:
                    allow_tls = parsed_bool
                idx += 2
            else:
                raise ValueError(f"Unknown option {opt!r} for '/worker set'")
        if allow_inf is None and allow_tls is None:
            raise ValueError("Specify '--allow-inference true|false' and/or '--allow-tools true|false'")
        return ParsedWorkerCommand(
            namespace="worker",
            action="set",
            target=target,
            allow_inference=allow_inf,
            allow_tools=allow_tls,
        )
    raise ValueError(f"Unknown '/worker' subcommand {sub!r}")


class _PinnedTLSConnection(http.client.HTTPSConnection):
    """Connects to a DNS-pinned `(ip, port)` with TLS 1.2+ and verifies leaf cert SHA-256 BEFORE sending HTTP data."""

    def __init__(
        self,
        host_header: str,
        pinned_ip: str,
        port: int,
        *,
        pinned_cert_sha256: str,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(host_header, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip
        self._pinned_cert_sha256 = pinned_cert_sha256.lower()

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            # Cert authenticity is strictly enforced by exact leaf SHA-256 pinning below
            # so self-signed user-owned worker certs work without CA-store pollution while
            # any unpinned or MITM certificate is deterministically rejected pre-request.
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ssock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise
        try:
            der = ssock.getpeercert(binary_form=True)
            if not der:
                raise ssl.SSLError("TLS peer presented no certificate")
            actual_sha256 = hashlib.sha256(der).hexdigest().lower()
            if not hmac.compare_digest(actual_sha256, self._pinned_cert_sha256):
                raise PermissionError(
                    f"TLS certificate SHA-256 mismatch: expected {self._pinned_cert_sha256[:16]}…, got {actual_sha256[:16]}…"
                )
        except BaseException:
            ssock.close()
            raise
        self.sock = ssock


def _zero_and_unlink(path: Path) -> None:
    try:
        if path.exists() and not path.is_symlink() and path.is_file():
            sz = path.stat().st_size
            if sz > 0:
                fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    os.write(fd, b"\x00" * min(sz, 1024 * 1024))
                    os.fsync(fd)
                finally:
                    os.close(fd)
        path.unlink(missing_ok=True)
    except OSError:
        pass


class Workers:
    """Supervisor-owned registry, mutual-auth transport client, and grant gateway for remote workers."""

    def __init__(
        self,
        store,
        *,
        credentials: CredentialStore | Any | None = None,
        allow_private_https: bool = False,
        ssh_runner: Callable[..., tuple[int, bytes, bytes]] | None = None,
    ) -> None:
        self.store = store
        self.credentials = credentials if credentials is not None else CredentialStore(
            store.path.parent, isolated=getattr(store, "isolated_secrets", False)
        )
        self.allow_private_https = bool(
            allow_private_https or os.environ.get("FYP_ALLOW_LOOPBACK_WORKER_HTTPS") == "1"
        )
        self._ssh_runner = ssh_runner
        self._tmp_dir = store.path.parent / "workers_runtime"
        self._tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tmp_dir.chmod(0o700)
        self._daemon_source_path = Path(__file__).with_name("worker_daemon.py")
        self._net_lock = threading.Lock()
        self.agents: Any = None
        self._post_submit_fault_hook: Callable[[dict[str, Any]], None] | None = None

    # ----- Policy & Audit Helpers -----
    def _record_policy_denial(
        self,
        *,
        reason: str,
        caller_source: str | None = None,
        session_id: str | None = None,
        worker_id: str | None = None,
        grant_id: str | None = None,
    ) -> None:
        with self.store.transaction() as db:
            target_sid = session_id
            if not target_sid or db.execute("SELECT 1 FROM sessions WHERE id=?", (target_sid,)).fetchone() is None:
                target_sid = ensure_external_audit_session(db, self.store)
            data: dict[str, Any] = {
                "allowed": False,
                "capability": "worker.dispatch",
                "location": "remote_worker",
                "reason": reason[:300],
            }
            if caller_source:
                data["caller_source"] = str(caller_source)[:64]
            if worker_id:
                data["worker_id"] = worker_id
            if grant_id:
                data["grant_id"] = grant_id
            self.store.event(db, session_id=target_sid, job_id=None, kind="policy.decision", data=data)

    def _require_direct_owner(self, caller: Caller, *, session_id: str | None = None, worker_id: str | None = None) -> None:
        try:
            require_owner(caller, self.store.identity["user_id"])
        except PolicyDenied as exc:
            self._record_policy_denial(
                reason=str(exc),
                caller_source=getattr(caller, "source", None),
                session_id=session_id,
                worker_id=worker_id,
            )
            raise

    def _require_not_strict_local(self, *, action: str, session_id: str | None = None, worker_id: str | None = None) -> None:
        if self.store.setting("source_access") == "strict_local":
            msg = f"Strict local mode is active; remote worker {action} is blocked until you switch source access to on-request."
            self._record_policy_denial(reason=msg, caller_source="direct_ui", session_id=session_id, worker_id=worker_id)
            raise PolicyDenied(msg)

    def _emit_worker_event(self, db, *, session_id: str | None, kind: str, data: dict[str, Any]) -> None:
        target_sid = session_id
        if not target_sid or db.execute("SELECT 1 FROM sessions WHERE id=?", (target_sid,)).fetchone() is None:
            target_sid = ensure_external_audit_session(db, self.store)
        self.store.event(db, session_id=target_sid, job_id=None, kind=kind, data=data)

    def _command(self, db, caller: Caller, idempotency_key: str, command_type: str, payload: dict[str, Any]) -> tuple[str, bool]:
        digest = hashlib.sha256(canonical_json({"command_type": command_type, "payload": payload}).encode("utf-8")).hexdigest()
        existing = db.execute(
            "SELECT * FROM commands WHERE user_id=? AND idempotency_key=?",
            (caller.user_id, idempotency_key),
        ).fetchone()
        if existing is not None:
            if existing["request_sha256"] != digest:
                raise ValueError("Idempotency key reused with different worker command input")
            return existing["id"], True
        cmd_id = identifier()
        db.execute(
            "INSERT INTO commands VALUES (?,?,?,?,?,?)",
            (cmd_id, caller.user_id, idempotency_key, digest, caller.source, now()),
        )
        return cmd_id, False

    # ----- Record Views -----
    def _compute_worker_cleanup(self, db, worker_id: str, user_id: str) -> dict[str, Any]:
        active_owned = int(
            db.execute(
                """SELECT count(*) FROM remote_dispatches
                   WHERE worker_id=? AND user_id=? AND owner_location='remote_worker'
                     AND remote_status IN ('queued','leased','running','waiting_input','checkpointed')""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        pending_transfers = int(
            db.execute(
                """SELECT count(*) FROM remote_dispatches
                   WHERE worker_id=? AND user_id=?
                     AND (submission_state IN ('intent_committed','ack_uncertain')
                          OR remote_status='needs_reconciliation'
                          OR owner_location='local_pending_ack')""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        failed_dispatches = int(
            db.execute(
                """SELECT count(*) FROM remote_dispatches
                   WHERE worker_id=? AND user_id=?
                     AND (remote_status='failed' OR submission_state='rejected')""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        unmerged_cs = int(
            db.execute(
                """SELECT count(*) FROM remote_changesets rc
                   JOIN remote_dispatches rd ON rd.id=rc.dispatch_id
                   WHERE rc.worker_id=? AND rd.user_id=? AND rc.resolution_state='pending_review'""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        conflict_cs = int(
            db.execute(
                """SELECT count(*) FROM remote_changesets rc
                   JOIN remote_dispatches rd ON rd.id=rc.dispatch_id
                   WHERE rc.worker_id=? AND rd.user_id=? AND rc.resolution_state='pending_review'
                     AND rc.conflict_status='conflict_local_modified'""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        pending_cancels = int(
            db.execute(
                """SELECT count(*) FROM remote_dispatches
                   WHERE worker_id=? AND user_id=? AND cancel_state='cancel_requested_pending_ack'""",
                (worker_id, user_id),
            ).fetchone()[0]
        )
        pending_del = int(
            db.execute(
                "SELECT count(*) FROM remote_deletion_queue WHERE worker_id=? AND state='pending'",
                (worker_id,),
            ).fetchone()[0]
        )
        acked_del = int(
            db.execute(
                "SELECT count(*) FROM remote_deletion_queue WHERE worker_id=? AND state='acknowledged'",
                (worker_id,),
            ).fetchone()[0]
        )
        return WorkerCleanupSummary.model_validate(
            {
                "version": 1,
                "active_owned_tasks": active_owned,
                "pending_transfers": pending_transfers,
                "failed_dispatches": failed_dispatches,
                "unmerged_changesets": unmerged_cs,
                "conflict_changesets": conflict_cs,
                "pending_cancellations": pending_cancels,
                "pending_deletion_purges": pending_del,
                "acked_deletion_purges": acked_del,
            },
            strict=False,
        ).model_dump(mode="json")

    def _worker_view(self, row) -> dict[str, Any]:
        caps_raw = {}
        try:
            caps_raw = json.loads(row["capabilities_json"] or "{}")
        except json.JSONDecodeError:
            caps_raw = {}
        caps = WorkerCapabilities.model_validate({**caps_raw, "version": 1}, strict=False).model_dump(mode="json")
        row_keys = set(row.keys())
        cloud_obj: dict[str, Any] | None = None
        raw_cp = row["cloud_profile_json"] if "cloud_profile_json" in row_keys else "{}"
        if raw_cp and raw_cp != "{}":
            try:
                parsed_cp = json.loads(raw_cp)
                if isinstance(parsed_cp, dict) and parsed_cp:
                    cloud_obj = CloudVmProfileConfig.model_validate({**parsed_cp, "version": 1}, strict=False).model_dump(
                        mode="json"
                    )
            except json.JSONDecodeError:
                cloud_obj = None
        prof_cfg = (
            bool(row["profile_configured"])
            if "profile_configured" in row_keys
            else (row["profile_kind"] == "vps" or cloud_obj is not None)
        )
        live_ver = (
            row["live_verification_status"]
            if "live_verification_status" in row_keys and row["live_verification_status"]
            else ("verified_live_vps" if row["profile_kind"] == "vps" else "pending_live_vm")
        )
        with self.store.lock:
            cleanup_summary = self._compute_worker_cleanup(self.store.db, row["id"], row["user_id"])
        return RemoteWorkerRecord.model_validate(
            {
                "version": 1,
                "worker_id": row["id"],
                "name": row["name"],
                "profile_kind": row["profile_kind"],
                "qualification": row["qualification"],
                "profile_configured": prof_cfg,
                "live_verification_status": live_ver,
                "cloud_profile": cloud_obj,
                "transport_kind": row["transport_kind"],
                "host": row["host"],
                "port": int(row["port"]),
                "ssh_user": row["ssh_user"],
                "ssh_auth_mode": row["ssh_auth_mode"],
                "endpoint_url": row["endpoint_url"],
                "remote_state_dir": row["remote_state_dir"],
                "has_auth_credential": bool(row["auth_credential_ref"] or row["ssh_private_key_path"]),
                "auth_credential_backend": row["auth_credential_backend"] or ("key_file" if row["ssh_private_key_path"] else None),
                "pinned_host_key_fingerprint": row["pinned_host_key_fingerprint"],
                "pinned_tls_cert_sha256": row["pinned_tls_cert_sha256"],
                "enrollment_id": row["enrollment_id"],
                "worker_instance_id": row["worker_instance_id"],
                "worker_identity_fingerprint": row["worker_identity_fingerprint"],
                "protocol_version": row["protocol_version"],
                "capabilities": caps,
                "cleanup": cleanup_summary,
                "allow_remote_inference": bool(row["allow_remote_inference"]),
                "allow_remote_tools": bool(row["allow_remote_tools"]),
                "cost_owner": "user_owned",
                "cost_note": row["cost_note"] or "",
                "status": row["status"],
                "last_verified_at": row["last_verified_at"],
                "last_seen_at": row["last_seen_at"],
                "last_diagnosed_at": row["last_diagnosed_at"] if "last_diagnosed_at" in row_keys else None,
                "last_diagnostic_status": row["last_diagnostic_status"] if "last_diagnostic_status" in row_keys else None,
                "last_error_kind": row["last_error_kind"],
                "last_error": row["last_error"],
                "revoked_at": row["revoked_at"],
                "revoke_reason": row["revoke_reason"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _diagnostic_view(self, row, worker_view: dict[str, Any]) -> dict[str, Any]:
        checks = [
            WorkerDiagnosticCheck.model_validate({**c, "version": 1}, strict=False).model_dump(mode="json")
            for c in json.loads(row["checks_json"] or "[]")
        ]
        remediation = [str(s) for s in json.loads(row["remediation_json"] or "[]")]
        cleanup_raw = json.loads(row["cleanup_json"] or "{}")
        cleanup = (
            WorkerCleanupSummary.model_validate({**cleanup_raw, "version": 1}, strict=False).model_dump(mode="json")
            if cleanup_raw
            else worker_view["cleanup"]
        )
        return WorkerDiagnosticReport.model_validate(
            {
                "version": 1,
                "diagnostic_id": row["id"],
                "worker_id": row["worker_id"],
                "worker_name": worker_view["name"],
                "profile_kind": worker_view["profile_kind"],
                "transport_kind": worker_view["transport_kind"],
                "overall_status": row["overall_status"],
                "summary": row["summary"],
                "latency_ms": int(row["latency_ms"]) if row["latency_ms"] is not None else None,
                "checks": checks,
                "remediation_steps": remediation,
                "cleanup": cleanup,
                "worker": worker_view,
                "created_at": row["created_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _grant_view(self, row) -> dict[str, Any]:
        return RemoteGrantRecord.model_validate(
            {
                "version": 1,
                "grant_id": row["id"],
                "worker_id": row["worker_id"],
                "scope_type": row["scope_type"],
                "scope_id": row["scope_id"],
                "session_id": row["session_id"],
                "project_id": row["project_id"],
                "folder_id": row["folder_id"],
                "allow_remote_inference": bool(row["allow_remote_inference"]),
                "allow_remote_tools": bool(row["allow_remote_tools"]),
                "allowed_tools": json.loads(row["allowed_tools_json"] or "[]"),
                "allowed_sensitivities": json.loads(row["allowed_sensitivities_json"] or "[]"),
                "allow_local_only": bool(row["allow_local_only"]),
                "approved_manifest_sha256": row["approved_manifest_sha256"],
                "max_runs": int(row["max_runs"]),
                "runs_used": int(row["runs_used"]),
                "max_steps": int(row["max_steps"]),
                "max_seconds": int(row["max_seconds"]),
                "lease_seconds": int(row["lease_seconds"]),
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
                "revoked_at": row["revoked_at"],
                "revoke_reason": row["revoke_reason"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _snapshot_view(self, row) -> dict[str, Any]:
        files = [
            RemoteSnapshotFileEntry.model_validate({**f, "version": 1}, strict=False).model_dump(mode="json")
            for f in json.loads(row["files_json"] or "[]")
        ]
        mem = [
            RemoteSnapshotMemoryEntry.model_validate({**m, "version": 1}, strict=False).model_dump(mode="json")
            for m in json.loads(row["selected_memory_json"] or "[]")
        ]
        excl = [
            RemoteSnapshotExcludedEntry.model_validate({**e, "version": 1}, strict=False).model_dump(mode="json")
            for e in json.loads(row["excluded_items_json"] or "[]")
        ]
        return RemoteSnapshotRecord.model_validate(
            {
                "version": 1,
                "snapshot_id": row["id"],
                "worker_id": row["worker_id"],
                "session_id": row["session_id"],
                "project_id": row["project_id"],
                "folder_id": row["folder_id"],
                "manifest_id": row["manifest_id"],
                "manifest_sha256": row["manifest_sha256"],
                "snapshot_sha256": row["snapshot_sha256"],
                "files": files,
                "selected_memory": mem,
                "excluded_items": excl,
                "byte_size": int(row["byte_size"]),
                "created_at": row["created_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _dispatch_view(self, row) -> dict[str, Any]:
        return RemoteDispatchRecord.model_validate(
            {
                "version": 1,
                "dispatch_id": row["id"],
                "logical_task_id": row["logical_task_id"],
                "worker_id": row["worker_id"],
                "session_id": row["session_id"],
                "responsibility_id": row["responsibility_id"],
                "project_id": row["project_id"],
                "folder_id": row["folder_id"],
                "grant_id": row["grant_id"],
                "snapshot_id": row["snapshot_id"],
                "manifest_sha256": row["manifest_sha256"],
                "snapshot_sha256": row["snapshot_sha256"],
                "kind": row["kind"],
                "objective": row["objective"],
                "allowed_tools": json.loads(row["allowed_tools_json"] or "[]"),
                "fencing_token": int(row["fencing_token"]),
                "owner_location": row["owner_location"],
                "submission_state": row["submission_state"],
                "remote_status": row["remote_status"],
                "cancel_state": row["cancel_state"],
                "lease_seconds": int(row["lease_seconds"]),
                "lease_expires_at": row["lease_expires_at"],
                "ack_worker_instance_id": row["ack_worker_instance_id"],
                "ack_at": row["ack_at"],
                "remote_event_cursor": int(row["remote_event_cursor"]),
                "output_summary": row["output_summary"] or "",
                "missing_dependency": row["missing_dependency"],
                "error_kind": row["error_kind"],
                "error": row["error"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "ended_at": row["ended_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _changeset_view(self, row) -> dict[str, Any]:
        return RemoteChangesetRecord.model_validate(
            {
                "version": 1,
                "changeset_id": row["id"],
                "dispatch_id": row["dispatch_id"],
                "worker_id": row["worker_id"],
                "session_id": row["session_id"],
                "project_id": row["project_id"],
                "folder_id": row["folder_id"],
                "relative_path": row["relative_path"],
                "base_sha256": row["base_sha256"],
                "remote_after_sha256": row["remote_after_sha256"],
                "local_current_sha256": row["local_current_sha256"],
                "diff": (row["diff"] or "")[:32768],
                "conflict_status": row["conflict_status"],
                "resolution_state": row["resolution_state"],
                "created_at": row["created_at"],
                "resolved_at": row["resolved_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _artifact_view(self, row) -> dict[str, Any]:
        return RemoteArtifactRecord.model_validate(
            {
                "version": 1,
                "artifact_id": row["id"],
                "dispatch_id": row["dispatch_id"],
                "worker_id": row["worker_id"],
                "session_id": row["session_id"],
                "relative_name": row["relative_name"],
                "sha256": row["sha256"],
                "byte_size": int(row["byte_size"]),
                "media_type": row["media_type"],
                "created_at": row["created_at"],
            },
            strict=False,
        ).model_dump(mode="json")

    def _resolve_worker_row(self, db, user_id: str, selector: str):
        sel = (selector or "").strip()
        if not sel:
            raise KeyError("Worker not found")
        row = db.execute("SELECT * FROM remote_workers WHERE user_id=? AND id=?", (user_id, sel)).fetchone()
        if row is not None:
            return row
        matches = db.execute(
            "SELECT * FROM remote_workers WHERE user_id=? AND lower(name)=lower(?) ORDER BY updated_at DESC",
            (user_id, sel),
        ).fetchall()
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(f"Multiple workers share the name {sel!r}; specify the exact worker ID")
        raise KeyError(f"Worker {sel!r} not found")

    def overview(self, caller: Caller) -> dict[str, Any]:
        self._require_direct_owner(caller)
        self._refresh_expired_leases_if_needed(caller.user_id)
        with self.store.lock:
            db = self.store.db
            uid = caller.user_id
            workers = [
                self._worker_view(r)
                for r in db.execute("SELECT * FROM remote_workers WHERE user_id=? ORDER BY updated_at DESC", (uid,)).fetchall()
            ]
            worker_by_id = {w["worker_id"]: w for w in workers}
            now_iso = now()
            grants = [
                self._grant_view(r)
                for r in db.execute(
                    "SELECT * FROM remote_grants WHERE user_id=? AND revoked_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
                    (uid, now_iso),
                ).fetchall()
            ]
            snapshots = [
                self._snapshot_view(r)
                for r in db.execute(
                    "SELECT * FROM remote_snapshots WHERE user_id=? ORDER BY created_at DESC LIMIT 20",
                    (uid,),
                ).fetchall()
            ]
            dispatches = [
                self._dispatch_view(r)
                for r in db.execute(
                    "SELECT * FROM remote_dispatches WHERE user_id=? ORDER BY updated_at DESC LIMIT 30",
                    (uid,),
                ).fetchall()
            ]
            changesets = [
                self._changeset_view(r)
                for r in db.execute(
                    """SELECT rc.* FROM remote_changesets rc
                       JOIN remote_dispatches rd ON rd.id=rc.dispatch_id
                       WHERE rd.user_id=? ORDER BY rc.created_at DESC LIMIT 30""",
                    (uid,),
                ).fetchall()
            ]
            artifacts = [
                self._artifact_view(r)
                for r in db.execute(
                    """SELECT ra.* FROM remote_artifacts ra
                       JOIN remote_dispatches rd ON rd.id=ra.dispatch_id
                       WHERE rd.user_id=? ORDER BY ra.created_at DESC LIMIT 30""",
                    (uid,),
                ).fetchall()
            ]
            diagnostics = [
                self._diagnostic_view(r, worker_by_id[r["worker_id"]])
                for r in db.execute(
                    "SELECT * FROM worker_diagnostics WHERE user_id=? ORDER BY created_at DESC LIMIT 20",
                    (uid,),
                ).fetchall()
                if r["worker_id"] in worker_by_id
            ]
        return WorkersOverview.model_validate(
            {
                "version": 1,
                "strict_local": self.store.setting("source_access") == "strict_local",
                "workers": workers,
                "active_grants": grants,
                "recent_snapshots": snapshots,
                "dispatches": dispatches,
                "changesets": changesets,
                "artifacts": artifacts,
                "recent_diagnostics": diagnostics,
                "onboarding_guides": build_onboarding_guides(),
            },
            strict=False,
        ).model_dump(mode="json")

    # ----- Save / Update Worker Configuration (No network side effects, zero automatic grants) -----
    def save_worker(self, caller: Caller, request: WorkerSaveRequest) -> dict[str, Any]:
        self._require_direct_owner(caller)
        host = request.host.strip()
        if not SAFE_HOST_RE.fullmatch(host) or host.startswith("-"):
            raise ValueError("Invalid worker hostname or IP address")
        name = request.name.strip()
        state_dir = request.remote_state_dir.strip()
        if not state_dir or any(ch in state_dir for ch in ("\x00", "\n", "\r", ";", "`", "|", "&", "$")):
            raise ValueError("Remote state directory contains unsafe characters")

        qualification = "verified_m7" if request.profile_kind == "vps" else "pending_m8_verification"
        known_secrets = self.credentials.known_secrets()
        if request.cloud_profile is not None or request.worker_id is None:
            pre_prof_cfg, pre_live_ver, pre_cloud_json = validate_cloud_profile(
                request.profile_kind,
                request.cloud_profile,
                transport_kind=request.transport_kind,
                known_secrets=known_secrets,
            )
        else:
            pre_prof_cfg, pre_live_ver, pre_cloud_json = 0, "pending_live_vm", "{}"

        ssh_user: str | None = None
        pinned_host_key: str | None = None
        pinned_host_fp: str | None = None
        pinned_tls: str | None = None
        endpoint_url: str | None = None
        key_path_str: str | None = None

        if request.transport_kind == "ssh":
            ssh_user = (request.ssh_user or "").strip()
            if not ssh_user or not SAFE_USER_RE.fullmatch(ssh_user) or ssh_user.startswith("-"):
                raise ValueError("SSH worker requires a valid SSH username")
            if request.pinned_host_key is not None and request.pinned_host_key.strip():
                pinned_host_key = request.pinned_host_key.strip() + "\n"
                pinned_host_fp = compute_ssh_known_hosts_fingerprint(pinned_host_key)
            if request.ssh_private_key_path:
                kp = Path(request.ssh_private_key_path).expanduser()
                if kp.is_symlink() or not kp.is_file():
                    raise ValueError("SSH private key path must be an existing regular file")
                key_path_str = str(kp.resolve())
        else:
            raw_url = (request.endpoint_url or f"https://{host}:{request.port}/v1/worker/rpc").strip()
            parsed_url = urlparse(raw_url)
            if parsed_url.scheme != "https" or not parsed_url.hostname:
                raise ValueError("HTTPS worker endpoint must use https://")
            if parsed_url.username or parsed_url.password or parsed_url.query:
                raise ValueError("HTTPS worker endpoint URL cannot embed credentials or query parameters")
            endpoint_url = raw_url
            host = parsed_url.hostname
            if request.pinned_tls_cert_sha256:
                pinned_tls = normalize_tls_pin(request.pinned_tls_cert_sha256)

        # Store SSH secret in CredentialStore outside SQLite transaction.
        new_auth_ref: str | None = None
        new_auth_backend: str | None = None
        if request.ssh_secret and request.ssh_secret.strip():
            new_auth_ref = new_credential_ref()
            is_pem = request.ssh_auth_mode == "private_key" or "PRIVATE KEY-----" in request.ssh_secret
            new_auth_backend = self.credentials.put(
                new_auth_ref,
                request.ssh_secret,
                label=f"Worker SSH ({name})",
                allow_multiline=is_pem,
            )

        payload_summary = {
            "worker_id": str(request.worker_id) if request.worker_id else None,
            "name": name,
            "profile_kind": request.profile_kind,
            "cloud_profile": pre_cloud_json if request.cloud_profile is not None else None,
            "transport_kind": request.transport_kind,
            "host": host,
            "port": request.port,
            "ssh_user": ssh_user,
            "ssh_auth_mode": request.ssh_auth_mode,
            "remote_state_dir": state_dir,
            "allow_remote_inference": request.allow_remote_inference,
            "allow_remote_tools": request.allow_remote_tools,
            "has_new_secret": bool(new_auth_ref),
        }

        old_auth_to_delete: tuple[str, str | None] | None = None
        try:
            with self.store.transaction() as db:
                cmd_id, replay = self._command(db, caller, request.idempotency_key, "worker_save", payload_summary)
                if replay:
                    if new_auth_ref:
                        self.credentials.delete(new_auth_ref, backend=new_auth_backend)
                        new_auth_ref = None
                    target_id = str(request.worker_id) if request.worker_id else None
                    row = (
                        db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (target_id, caller.user_id)).fetchone()
                        if target_id
                        else db.execute("SELECT * FROM remote_workers WHERE created_command_id=?", (cmd_id,)).fetchone()
                    )
                    if row is None:
                        raise KeyError("Worker not found")
                    return self._worker_view(row)

                stamp = now()
                if request.worker_id is not None:
                    wid = str(request.worker_id)
                    existing = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (wid, caller.user_id)).fetchone()
                    if existing is None:
                        raise KeyError("Worker not found")
                    if existing["status"] == "revoked":
                        raise PolicyDenied("Revoked worker cannot be modified; create a new worker enrollment instead")
                    if request.cloud_profile is not None:
                        final_prof_cfg, final_live_ver, final_cloud_json = pre_prof_cfg, pre_live_ver, pre_cloud_json
                    elif existing["profile_kind"] == request.profile_kind and (existing["cloud_profile_json"] or "{}") != "{}":
                        parsed_existing_cp = CloudVmProfileConfig.model_validate(
                            {**json.loads(existing["cloud_profile_json"]), "version": 1}, strict=False
                        )
                        final_prof_cfg, _, final_cloud_json = validate_cloud_profile(
                            request.profile_kind,
                            parsed_existing_cp,
                            transport_kind=request.transport_kind,
                            known_secrets=known_secrets,
                        )
                        final_live_ver = existing["live_verification_status"]
                    else:
                        final_prof_cfg, final_live_ver, final_cloud_json = validate_cloud_profile(
                            request.profile_kind,
                            None,
                            transport_kind=request.transport_kind,
                            known_secrets=known_secrets,
                        )

                    final_pinned_ssh = pinned_host_key if pinned_host_key is not None else existing["pinned_host_key"]
                    final_pinned_ssh_fp = pinned_host_fp if pinned_host_fp is not None else existing["pinned_host_key_fingerprint"]
                    final_pinned_tls = pinned_tls if pinned_tls is not None else existing["pinned_tls_cert_sha256"]
                    final_key_path = key_path_str if key_path_str is not None else existing["ssh_private_key_path"]
                    if request.transport_kind == "ssh" and not final_pinned_ssh:
                        raise ValueError("SSH worker requires a pinned SSH known_hosts entry")
                    if request.transport_kind == "https_worker" and not final_pinned_tls:
                        raise ValueError("HTTPS worker requires a pinned TLS certificate SHA-256")
                    auth_ref = new_auth_ref or existing["auth_credential_ref"]
                    auth_backend = new_auth_backend or existing["auth_credential_backend"]
                    if new_auth_ref and existing["auth_credential_ref"]:
                        old_auth_to_delete = (existing["auth_credential_ref"], existing["auth_credential_backend"])
                    target_or_pin_changed = (
                        existing["profile_kind"] != request.profile_kind
                        or existing["qualification"] != qualification
                        or int(existing["profile_configured"]) != int(final_prof_cfg)
                        or (existing["cloud_profile_json"] or "{}") != final_cloud_json
                        or existing["transport_kind"] != request.transport_kind
                        or existing["host"] != host
                        or int(existing["port"]) != int(request.port)
                        or (existing["ssh_user"] or "") != (ssh_user or "")
                        or (existing["endpoint_url"] or "") != (endpoint_url or "")
                        or existing["remote_state_dir"] != state_dir
                        or (existing["pinned_host_key"] or "") != (final_pinned_ssh or "")
                        or (existing["pinned_host_key_fingerprint"] or "") != (final_pinned_ssh_fp or "")
                        or (existing["pinned_tls_cert_sha256"] or "") != (final_pinned_tls or "")
                    )
                    if target_or_pin_changed:
                        reset_live_ver = "verified_live_vps" if request.profile_kind == "vps" else "pending_live_vm"
                        db.execute(
                            """UPDATE remote_workers SET
                               name=?, profile_kind=?, qualification=?, profile_configured=?, live_verification_status=?, cloud_profile_json=?,
                               transport_kind=?, host=?, port=?,
                               ssh_user=?, ssh_auth_mode=?, ssh_private_key_path=?, endpoint_url=?, remote_state_dir=?,
                               auth_credential_ref=?, auth_credential_backend=?,
                               pinned_host_key=?, pinned_host_key_fingerprint=?, pinned_tls_cert_sha256=?,
                               worker_instance_id=NULL, worker_identity_fingerprint=NULL, protocol_version=NULL,
                               capabilities_json='{}', status='draft', last_verified_at=NULL, last_seen_at=NULL,
                               last_error_kind=NULL, last_error=NULL,
                               allow_remote_inference=?, allow_remote_tools=?, cost_note=?, updated_at=?
                               WHERE id=? AND user_id=?""",
                            (
                                name,
                                request.profile_kind,
                                qualification,
                                int(final_prof_cfg),
                                reset_live_ver,
                                final_cloud_json,
                                request.transport_kind,
                                host,
                                request.port,
                                ssh_user,
                                request.ssh_auth_mode,
                                final_key_path,
                                endpoint_url,
                                state_dir,
                                auth_ref,
                                auth_backend,
                                final_pinned_ssh,
                                final_pinned_ssh_fp,
                                final_pinned_tls,
                                int(request.allow_remote_inference),
                                int(request.allow_remote_tools),
                                request.cost_note.strip()[:400],
                                stamp,
                                wid,
                                caller.user_id,
                            ),
                        )
                        for r_g in db.execute(
                            "SELECT id FROM remote_grants WHERE worker_id=? AND revoked_at IS NULL",
                            (wid,),
                        ).fetchall():
                            db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, r_g["id"]))
                            db.execute(
                                "UPDATE remote_grants SET revoked_at=?, revoke_reason='worker_target_or_pin_changed' WHERE id=?",
                                (stamp, r_g["id"]),
                            )
                    else:
                        db.execute(
                            """UPDATE remote_workers SET
                               name=?, profile_kind=?, qualification=?, profile_configured=?, live_verification_status=?, cloud_profile_json=?,
                               transport_kind=?, host=?, port=?,
                               ssh_user=?, ssh_auth_mode=?, ssh_private_key_path=?, endpoint_url=?, remote_state_dir=?,
                               auth_credential_ref=?, auth_credential_backend=?,
                               pinned_host_key=?, pinned_host_key_fingerprint=?, pinned_tls_cert_sha256=?,
                               allow_remote_inference=?, allow_remote_tools=?, cost_note=?, updated_at=?
                               WHERE id=? AND user_id=?""",
                            (
                                name,
                                request.profile_kind,
                                qualification,
                                int(final_prof_cfg),
                                final_live_ver,
                                final_cloud_json,
                                request.transport_kind,
                                host,
                                request.port,
                                ssh_user,
                                request.ssh_auth_mode,
                                final_key_path,
                                endpoint_url,
                                state_dir,
                                auth_ref,
                                auth_backend,
                                final_pinned_ssh,
                                final_pinned_ssh_fp,
                                final_pinned_tls,
                                int(request.allow_remote_inference),
                                int(request.allow_remote_tools),
                                request.cost_note.strip()[:400],
                                stamp,
                                wid,
                                caller.user_id,
                            ),
                        )
                    if not request.allow_remote_inference:
                        for r_g in db.execute(
                            "SELECT id FROM remote_grants WHERE worker_id=? AND allow_remote_inference=1 AND revoked_at IS NULL",
                            (wid,),
                        ).fetchall():
                            db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, r_g["id"]))
                            db.execute(
                                "UPDATE remote_grants SET revoked_at=?, revoke_reason='remote_inference_disabled' WHERE id=?",
                                (stamp, r_g["id"]),
                            )
                    if not request.allow_remote_tools:
                        for r_g in db.execute(
                            "SELECT id FROM remote_grants WHERE worker_id=? AND allow_remote_tools=1 AND revoked_at IS NULL",
                            (wid,),
                        ).fetchall():
                            db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, r_g["id"]))
                            db.execute(
                                "UPDATE remote_grants SET revoked_at=?, revoke_reason='remote_tools_disabled' WHERE id=?",
                                (stamp, r_g["id"]),
                            )
                else:
                    if request.transport_kind == "ssh" and not pinned_host_key:
                        raise ValueError("SSH worker requires a pinned SSH known_hosts entry")
                    if request.transport_kind == "https_worker" and not pinned_tls:
                        raise ValueError("HTTPS worker requires a pinned TLS certificate SHA-256")
                    wid = identifier()
                    enrollment_id = f"enr_{identifier()}"
                    hmac_ref = new_credential_ref()
                    hmac_secret_hex = secrets.token_hex(32)
                    hmac_backend = self.credentials.put(hmac_ref, hmac_secret_hex, label=f"Worker HMAC ({name})")
                    db.execute(
                        """INSERT INTO remote_workers(
                           id,user_id,name,profile_kind,qualification,transport_kind,host,port,
                           ssh_user,ssh_auth_mode,ssh_private_key_path,endpoint_url,remote_state_dir,
                           auth_credential_ref,auth_credential_backend,hmac_credential_ref,hmac_credential_backend,
                           pinned_host_key,pinned_host_key_fingerprint,pinned_tls_cert_sha256,
                           enrollment_id,worker_instance_id,worker_identity_fingerprint,protocol_version,
                           capabilities_json,allow_remote_inference,allow_remote_tools,cost_owner,cost_note,
                           status,last_verified_at,last_seen_at,last_error_kind,last_error,revoked_at,revoke_reason,
                           created_command_id,created_at,updated_at,
                           profile_configured,live_verification_status,cloud_profile_json,last_diagnosed_at,last_diagnostic_status
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,'{}',?,?,'user_owned',?,'draft',NULL,NULL,NULL,NULL,NULL,NULL,?,?,?,?,?,?,NULL,NULL)""",
                        (
                            wid,
                            caller.user_id,
                            name,
                            request.profile_kind,
                            qualification,
                            request.transport_kind,
                            host,
                            request.port,
                            ssh_user,
                            request.ssh_auth_mode,
                            key_path_str,
                            endpoint_url,
                            state_dir,
                            new_auth_ref,
                            new_auth_backend,
                            hmac_ref,
                            hmac_backend,
                            pinned_host_key,
                            pinned_host_fp,
                            pinned_tls,
                            enrollment_id,
                            int(request.allow_remote_inference),
                            int(request.allow_remote_tools),
                            request.cost_note.strip()[:400],
                            cmd_id,
                            stamp,
                            stamp,
                            int(pre_prof_cfg),
                            pre_live_ver,
                            pre_cloud_json,
                        ),
                    )
                self._emit_worker_event(
                    db,
                    session_id=None,
                    kind="worker.saved",
                    data={
                        "worker_id": wid,
                        "profile_kind": request.profile_kind,
                        "qualification": qualification,
                        "profile_configured": bool(final_prof_cfg if request.worker_id is not None else pre_prof_cfg),
                        "transport_kind": request.transport_kind,
                        "allow_remote_inference": request.allow_remote_inference,
                        "allow_remote_tools": request.allow_remote_tools,
                    },
                )
                saved_row = db.execute("SELECT * FROM remote_workers WHERE id=?", (wid,)).fetchone()
        except BaseException:
            if new_auth_ref:
                self.credentials.delete(new_auth_ref, backend=new_auth_backend)
            raise

        if old_auth_to_delete:
            self.credentials.delete(old_auth_to_delete[0], backend=old_auth_to_delete[1])
        return self._worker_view(saved_row)

    def provision_https_enrollment_secret(self, caller: Caller, worker_id: str, hmac_secret_hex: str, *, enrollment_id: str | None = None) -> None:
        """Bind a pre-provisioned HTTPS worker's shared HMAC secret into `CredentialStore` (owner action only)."""
        self._require_direct_owner(caller, worker_id=worker_id)
        if len(hmac_secret_hex) < 32:
            raise ValueError("HMAC secret must be at least 32 hex chars")
        bytes.fromhex(hmac_secret_hex)
        with self.store.lock:
            row = self.store.db.execute(
                "SELECT * FROM remote_workers WHERE id=? AND user_id=?",
                (worker_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            hmac_ref = row["hmac_credential_ref"]
        backend = self.credentials.put(hmac_ref, hmac_secret_hex, label=f"Worker HMAC ({row['name']})")
        with self.store.transaction() as db:
            db.execute(
                "UPDATE remote_workers SET hmac_credential_backend=?, enrollment_id=COALESCE(?, enrollment_id), updated_at=? WHERE id=?",
                (backend, enrollment_id, now(), worker_id),
            )

    # ----- Transport Execution (Outside Store Lock per FLG-078!) -----
    def _resolve_https_ip(self, host: str, port: int) -> str:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not infos:
            raise RuntimeError(f"Could not resolve worker host {host!r}")
        for family, _, _, _, sockaddr in infos:
            ip_str = sockaddr[0]
            ip_obj = ipaddress.ip_address(ip_str)
            # Cloud instance metadata addresses are unconditionally blocked against SSRF.
            if ip_str in {"169.254.169.254", "fd00:ec2::254"} or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
                raise PolicyDenied("Worker endpoint resolved to a link-local or metadata address")
            if not self.allow_private_https and (ip_obj.is_loopback or ip_obj.is_private):
                raise PolicyDenied("Private or loopback HTTPS worker endpoints are disabled unless explicitly enabled")
            if family in (socket.AF_INET, socket.AF_INET6):
                return ip_str
        raise RuntimeError(f"No usable address family for {host!r}")

    def _run_ssh_command(
        self,
        worker_snap: dict[str, Any],
        remote_sh_command: str,
        *,
        stdin_bytes: bytes = b"",
        timeout: float = 20.0,
    ) -> tuple[int, bytes, bytes]:
        if self._ssh_runner is not None:
            return self._ssh_runner(worker_snap, remote_sh_command, stdin_bytes=stdin_bytes, timeout=timeout)

        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            raise RuntimeError("OpenSSH client (`ssh`) is not installed on this machine")

        known_hosts_text = worker_snap.get("pinned_host_key") or ""
        if not known_hosts_text.strip():
            raise PermissionError("Missing pinned SSH known_hosts entry")

        kh_file = self._tmp_dir / f"kh_{identifier()}"
        key_tmp_file: Path | None = None
        askpass_tmp_file: Path | None = None
        pass_r_fd: int | None = None
        try:
            fd_kh = os.open(kh_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd_kh, known_hosts_text.encode("utf-8"))
            finally:
                os.close(fd_kh)

            auth_mode = worker_snap["ssh_auth_mode"]
            auth_secret = worker_snap.get("_auth_secret")
            key_path = worker_snap.get("ssh_private_key_path")

            ssh_args: list[str] = [
                ssh_bin,
                "-p",
                str(worker_snap["port"]),
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={kh_file}",
                "-o",
                "GlobalKnownHostsFile=/dev/null",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "ServerAliveInterval=10",
                "-o",
                "ServerAliveCountMax=2",
            ]
            pass_fds: tuple[int, ...] = ()
            extra_env: dict[str, str] = {}

            if auth_mode == "password":
                if not auth_secret:
                    raise CredentialError("SSH password is missing from the local credential store")
                r_fd, w_fd = os.pipe()
                os.set_inheritable(r_fd, True)
                try:
                    os.write(w_fd, (auth_secret + "\n").encode("utf-8"))
                finally:
                    os.close(w_fd)
                pass_r_fd = r_fd
                pass_fds = (r_fd,)
                pwd_ssh_opts = [
                    "-o",
                    "BatchMode=no",
                    "-o",
                    "PubkeyAuthentication=no",
                    "-o",
                    "PreferredAuthentications=password,keyboard-interactive",
                    "-o",
                    "NumberOfPasswordPrompts=1",
                ]
                sshpass_bin = shutil.which("sshpass")
                if sshpass_bin:
                    ssh_args = [sshpass_bin, "-d", str(r_fd), *ssh_args, *pwd_ssh_opts]
                else:
                    askpass_tmp_file = self._tmp_dir / f"askpass_{identifier()}.sh"
                    fd_ap = os.open(
                        askpass_tmp_file,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                        0o700,
                    )
                    try:
                        os.write(fd_ap, f"#!/bin/sh\nexec cat <&{r_fd}\n".encode("ascii"))
                    finally:
                        os.close(fd_ap)
                    ssh_args = [*ssh_args, *pwd_ssh_opts]
                    extra_env["SSH_ASKPASS"] = str(askpass_tmp_file)
                    extra_env["SSH_ASKPASS_REQUIRE"] = "force"
                    extra_env["DISPLAY"] = "fyp:0"
            elif auth_mode == "private_key":
                ssh_args.extend(["-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes"])
                if key_path:
                    ssh_args.extend(["-i", str(key_path)])
                elif auth_secret:
                    key_tmp_file = self._tmp_dir / f"id_{identifier()}"
                    fd_k = os.open(key_tmp_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                    try:
                        os.write(fd_k, auth_secret.encode("utf-8"))
                    finally:
                        os.close(fd_k)
                    ssh_args.extend(["-i", str(key_tmp_file)])
                else:
                    raise CredentialError("SSH private key is missing from the local credential store")
            else:
                ssh_args.extend(["-o", "BatchMode=yes"])

            ssh_args.append(f"{worker_snap['ssh_user']}@{worker_snap['host']}")
            ssh_args.append(remote_sh_command)

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k in {"PATH", "HOME", "SSH_AUTH_SOCK", "LANG", "LC_ALL"}
            }
            clean_env.setdefault("PATH", "/usr/bin:/bin")
            clean_env.update(extra_env)

            proc = subprocess.run(
                ssh_args,
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=clean_env,
                pass_fds=pass_fds,
                timeout=timeout,
                check=False,
            )
            return proc.returncode, proc.stdout, proc.stderr
        finally:
            if pass_r_fd is not None:
                try:
                    os.close(pass_r_fd)
                except OSError:
                    pass
            _zero_and_unlink(kh_file)
            if key_tmp_file is not None:
                _zero_and_unlink(key_tmp_file)
            if askpass_tmp_file is not None:
                _zero_and_unlink(askpass_tmp_file)

    @staticmethod
    def _remote_dir_expr(remote_state_dir: str) -> str:
        if remote_state_dir == "~":
            return '"$HOME"'
        if remote_state_dir.startswith("~/"):
            suffix = remote_state_dir[2:].replace('"', '\\"')
            return f'"$HOME/{suffix}"'
        escaped = remote_state_dir.replace('"', '\\"')
        return f'"{escaped}"'

    def _bootstrap_ssh_worker(
        self,
        worker_snap: dict[str, Any],
        *,
        start_daemon: bool = False,
        systemd_transient: bool = False,
        memory_max_mb: int = 512,
        cpu_quota_pct: int = 50,
        runtime_max_sec: int = 900,
    ) -> None:
        """Upload stdlib `worker_daemon.py` and `0600` enrollment secret over pinned SSH (zero argv secrets)."""
        daemon_bytes = self._daemon_source_path.read_bytes()
        dir_expr = self._remote_dir_expr(worker_snap["remote_state_dir"])

        # Step 1: Create 0700 state dir and atomically write worker_daemon.py (0700).
        upload_cmd = (
            f"set -eu; D={dir_expr}; mkdir -p \"$D\"; chmod 700 \"$D\"; "
            f"umask 077; cat > \"$D/worker_daemon.py.tmp\" && chmod 700 \"$D/worker_daemon.py.tmp\" && "
            f"mv \"$D/worker_daemon.py.tmp\" \"$D/worker_daemon.py\""
        )
        rc, _, err = self._run_ssh_command(worker_snap, upload_cmd, stdin_bytes=daemon_bytes, timeout=25.0)
        if rc != 0:
            err_txt = err.decode("utf-8", errors="replace")
            if "REMOTE HOST IDENTIFICATION HAS CHANGED" in err_txt or "Host key verification failed" in err_txt:
                raise PermissionError("SSH host key verification failed against pinned known_hosts")
            raise RuntimeError(f"SSH bootstrap upload failed (exit {rc}): {err_txt.strip()[:240]}")

        # Step 2: Provision enrollment secret via stdin (never in argv or shell string!).
        init_payload = canonical_json(
            {
                "enrollment_id": worker_snap["enrollment_id"],
                "hmac_secret_hex": worker_snap["_hmac_secret"],
            }
        ).encode("utf-8")
        init_cmd = f"set -eu; D={dir_expr}; python3 \"$D/worker_daemon.py\" init-enrollment --state-dir \"$D\""
        rc2, _, err2 = self._run_ssh_command(worker_snap, init_cmd, stdin_bytes=init_payload, timeout=20.0)
        if rc2 != 0:
            err_txt2 = err2.decode("utf-8", errors="replace")
            raise RuntimeError(f"Remote worker init-enrollment failed (exit {rc2}): {err_txt2.strip()[:240]}")

        # Step 3: Optionally start bounded background worker daemon (transient systemd unit or detached session).
        if start_daemon:
            unit_name = f"fyp-worker-{worker_snap['id'][:12]}"
            max_rt = max(30, int(runtime_max_sec))
            if systemd_transient:
                daemon_cmd = (
                    f"set -eu; D={dir_expr}; PY=\"$(command -v python3)\"; "
                    f"if [ -f \"$D/daemon.pid\" ] && kill -0 \"$(cat \"$D/daemon.pid\")\" 2>/dev/null; then exit 0; fi; "
                    f"if command -v systemd-run >/dev/null 2>&1; then "
                    f"  SD_SCOPE=''; if [ \"$(id -u)\" -ne 0 ]; then SD_SCOPE='--user'; fi; "
                    f"  systemd-run $SD_SCOPE --unit={shlex.quote(unit_name)} --collect "
                    f"    -p MemoryMax={int(memory_max_mb)}M -p CPUQuota={int(cpu_quota_pct)}% "
                    f"    -p RuntimeMaxSec={max_rt} "
                    f"    \"$PY\" \"$D/worker_daemon.py\" daemon --state-dir \"$D\" --poll-interval 0.25 --max-runtime-sec {max_rt} >/dev/null 2>&1 || "
                    f"  {{ nohup \"$PY\" \"$D/worker_daemon.py\" daemon --state-dir \"$D\" --poll-interval 0.25 --max-runtime-sec {max_rt} >\"$D/daemon.log\" 2>&1 </dev/null & }}; "
                    f"else "
                    f"  nohup \"$PY\" \"$D/worker_daemon.py\" daemon --state-dir \"$D\" --poll-interval 0.25 --max-runtime-sec {max_rt} >\"$D/daemon.log\" 2>&1 </dev/null & "
                    f"fi"
                )
            else:
                daemon_cmd = (
                    f"set -eu; D={dir_expr}; "
                    f"if [ -f \"$D/daemon.pid\" ] && kill -0 \"$(cat \"$D/daemon.pid\")\" 2>/dev/null; then exit 0; fi; "
                    f"nohup python3 \"$D/worker_daemon.py\" daemon --state-dir \"$D\" --poll-interval 0.25 --max-runtime-sec {max_rt} >\"$D/daemon.log\" 2>&1 </dev/null &"
                )
            rc3, _, err3 = self._run_ssh_command(worker_snap, daemon_cmd, timeout=20.0)
            if rc3 != 0:
                raise RuntimeError(f"Failed starting remote worker daemon: {err3.decode('utf-8', errors='replace')[:200]}")

    @staticmethod
    def _is_worker_profile_ready(row_or_snap: Any) -> bool:
        pkind = row_or_snap["profile_kind"]
        if pkind == "vps":
            return True
        if pkind not in ENABLED_CLOUD_PROFILES:
            return False
        keys = set(row_or_snap.keys()) if hasattr(row_or_snap, "keys") else set()
        return bool(row_or_snap["profile_configured"]) if "profile_configured" in keys else False

    @staticmethod
    def _verify_platform_compatibility(profile_kind: str, caps: dict[str, Any]) -> None:
        detected = str(caps.get("detected_platform") or "unknown")
        vendor = str(caps.get("dmi_vendor") or "unknown")
        product = str(caps.get("dmi_product") or "unknown")
        if profile_kind == "gcp_vm" and detected == "azure_vm":
            raise ValueError(
                f"INCOMPATIBLE_PROVIDER: worker profile 'gcp_vm' refused host attested as Microsoft Azure VM ({vendor} / {product})"
            )
        if profile_kind == "azure_vm" and detected == "gcp_compute_engine":
            raise ValueError(
                f"INCOMPATIBLE_PROVIDER: worker profile 'azure_vm' refused host attested as Google Compute Engine ({vendor} / {product})"
            )

    def _can_mark_live_cloud_verified(self, host: str, profile_kind: str, caps: dict[str, Any]) -> bool:
        expected = {"gcp_vm": "gcp_compute_engine", "azure_vm": "azure_vm"}.get(profile_kind)
        if not expected or caps.get("detected_platform") != expected:
            return False
        if self._ssh_runner is not None or self.allow_private_https:
            return False
        h_low = (host or "").strip().lower()
        if not h_low or h_low in {"localhost", "::1"} or h_low.startswith("127."):
            return False
        if h_low.endswith((".test", ".example", ".invalid", ".localhost")):
            return False
        try:
            ip_obj = ipaddress.ip_address(h_low.strip("[]"))
            if ip_obj.is_loopback or ip_obj.is_unspecified:
                return False
        except ValueError:
            pass
        return True

    def _snapshot_worker_for_rpc(self, caller_user_id: str, worker_id: str) -> dict[str, Any]:
        with self.store.lock:
            row = self.store.db.execute(
                "SELECT * FROM remote_workers WHERE id=? AND user_id=?",
                (worker_id, caller_user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            snap = dict(row)
        if snap["status"] == "revoked":
            raise PolicyDenied("Worker has been revoked; enroll a new worker to run remote work")
        if not self._is_worker_profile_ready(snap):
            raise PolicyDenied(
                f"Worker profile {snap['profile_kind']!r} is pending Milestone 8 cloud profile configuration and verification (B801/B802); "
                "configure required provider fields or use the verified 'vps' profile."
            )
        snap["_hmac_secret"] = self.credentials.get(snap["hmac_credential_ref"], backend=snap["hmac_credential_backend"])
        if snap.get("auth_credential_ref"):
            snap["_auth_secret"] = self.credentials.get(snap["auth_credential_ref"], backend=snap["auth_credential_backend"])
        else:
            snap["_auth_secret"] = None
        return snap

    def _invoke_rpc(
        self,
        worker_snap: dict[str, Any],
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """Send one mutually signed RPC request and verify transport + worker identity + response HMAC."""
        req_id = identifier()
        ts = int(time.time())
        enrollment_id = str(worker_snap["enrollment_id"])
        hmac_secret = str(worker_snap["_hmac_secret"])
        client_hmac = compute_request_hmac(
            hmac_secret,
            protocol_version=PROTOCOL_VERSION,
            request_id=req_id,
            timestamp=ts,
            enrollment_id=enrollment_id,
            method=method,
            params=params,
        )
        envelope = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": req_id,
            "timestamp": ts,
            "enrollment_id": enrollment_id,
            "method": method,
            "params": params,
            "client_hmac": client_hmac,
        }
        encoded = canonical_json(envelope).encode("utf-8")

        if worker_snap["transport_kind"] == "ssh":
            dir_expr = self._remote_dir_expr(worker_snap["remote_state_dir"])
            cmd = f"D={dir_expr}; python3 \"$D/worker_daemon.py\" rpc --state-dir \"$D\""
            rc, out, err = self._run_ssh_command(worker_snap, cmd, stdin_bytes=encoded, timeout=timeout)
            if rc != 0:
                err_txt = err.decode("utf-8", errors="replace")
                if "REMOTE HOST IDENTIFICATION HAS CHANGED" in err_txt or "Host key verification failed" in err_txt:
                    raise PermissionError("SSH host key verification failed against pinned known_hosts")
                raise ConnectionError(f"SSH RPC transport failed (exit {rc}): {err_txt.strip()[:240]}")
            try:
                resp = json.loads(out.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("Worker returned malformed JSON over SSH") from exc
        else:
            parsed = urlparse(worker_snap["endpoint_url"])
            host_hdr = parsed.hostname or worker_snap["host"]
            port = parsed.port or int(worker_snap["port"])
            path = parsed.path or "/v1/worker/rpc"
            pinned_ip = self._resolve_https_ip(host_hdr, port)
            conn = _PinnedTLSConnection(
                host_hdr,
                pinned_ip,
                port,
                pinned_cert_sha256=str(worker_snap["pinned_tls_cert_sha256"]),
                timeout=timeout,
            )
            try:
                conn.request(
                    "POST",
                    path,
                    body=encoded,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
                http_resp = conn.getresponse()
                raw_resp = http_resp.read(16 * 1024 * 1024)
            except PermissionError:
                raise
            except ssl.SSLError as exc:
                raise ConnectionError(f"TLS transport error: {exc}") from exc
            except OSError as exc:
                raise ConnectionError(f"HTTPS worker unreachable: {exc}") from exc
            finally:
                conn.close()
            try:
                resp = json.loads(raw_resp.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Worker returned non-JSON HTTP {http_resp.status}") from exc

        if not isinstance(resp, dict):
            raise RuntimeError("Worker response envelope is not a JSON object")

        # 1. Check protocol compatibility BEFORE trusting result fields.
        resp_proto = str(resp.get("protocol_version") or "")
        if resp.get("error_kind") == "incompatible_protocol" or resp_proto != PROTOCOL_VERSION:
            raise ValueError(f"INCOMPATIBLE_PROTOCOL: worker protocol {resp_proto!r} != {PROTOCOL_VERSION!r}")

        # 2. Check request_id binding (anti-replay / anti-mixup).
        if str(resp.get("request_id") or "") != req_id:
            raise PermissionError("Worker response request_id mismatch (suspected replay or impostor)")

        # 3. Verify mutual HMAC-SHA256 signature from worker!
        if resp.get("error_kind") in {"auth_failed", "not_enrolled"}:
            raise PermissionError(f"Worker mutual authentication failed ({resp.get('error_kind')}): {resp.get('error')}")

        ok_flag = bool(resp.get("ok"))
        inst_id = str(resp.get("worker_instance_id") or "")
        ident_fp = str(resp.get("worker_identity_fingerprint") or "")
        signed_payload = (
            resp.get("result")
            if ok_flag and isinstance(resp.get("result"), dict)
            else {"error_kind": resp.get("error_kind"), "error": resp.get("error")}
        )
        expected_sig = compute_response_hmac(
            hmac_secret,
            protocol_version=resp_proto,
            request_id=req_id,
            worker_instance_id=inst_id,
            worker_identity_fingerprint=ident_fp,
            ok=ok_flag,
            payload=signed_payload,
        )
        supplied_sig = str(resp.get("worker_hmac") or "")
        if not inst_id or not ident_fp or not supplied_sig or not hmac.compare_digest(supplied_sig, expected_sig):
            raise PermissionError("Worker response failed mutual HMAC-SHA256 verification (impostor worker refused)")

        # 4. Verify pinned worker_instance_id & worker_identity_fingerprint if already enrolled.
        expected_inst = worker_snap.get("worker_instance_id")
        expected_fp = worker_snap.get("worker_identity_fingerprint")
        if expected_inst and expected_fp:
            if inst_id != expected_inst or ident_fp != expected_fp:
                raise PermissionError(
                    "Worker instance identity changed unexpectedly since enrollment (impostor or replaced host refused)"
                )

        if not ok_flag:
            raise RuntimeError(f"WORKER_RPC_ERROR:{resp.get('error_kind')}:{resp.get('error')}")
        return resp

    def _record_rpc_failure(self, worker_id: str, exc: BaseException) -> tuple[str, str, dict[str, Any]]:
        secrets_list = self.credentials.known_secrets()
        safe_msg = redact_secrets(str(exc), secrets_list)[:300]
        if isinstance(exc, PermissionError):
            new_status = "impostor_detected"
            err_kind = "impostor_detected"
            ev_kind = "worker.impostor_detected"
        elif isinstance(exc, ValueError) and str(exc).startswith("INCOMPATIBLE_PROTOCOL:"):
            new_status = "incompatible"
            err_kind = "incompatible_protocol"
            ev_kind = "worker.incompatible"
        elif isinstance(exc, ValueError) and str(exc).startswith("INCOMPATIBLE_PROVIDER:"):
            new_status = "incompatible"
            err_kind = "incompatible_provider"
            ev_kind = "worker.incompatible"
        else:
            new_status = "unreachable"
            err_kind = "transport_unreachable"
            ev_kind = "worker.unreachable"

        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            if row["status"] != "revoked":
                db.execute(
                    "UPDATE remote_workers SET status=?, last_error_kind=?, last_error=?, updated_at=? WHERE id=?",
                    (new_status, err_kind, safe_msg, now(), worker_id),
                )
            self._emit_worker_event(
                db,
                session_id=None,
                kind=ev_kind,
                data={"worker_id": worker_id, "error_kind": err_kind, "detail": safe_msg},
            )
            updated = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
        return new_status, err_kind, self._worker_view(updated)

    # ----- Enroll, Probe, Execution Classes & Revocation -----
    def enroll_worker(self, caller: Caller, worker_id: str, request: WorkerActionRequest) -> dict[str, Any]:
        self._require_direct_owner(caller, worker_id=worker_id)
        self._require_not_strict_local(action="enrollment", worker_id=worker_id)
        snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
        if snap["status"] == "impostor_detected":
            # Explicit owner enroll resets pinned instance identity ONLY if transport pin still matches.
            snap["worker_instance_id"] = None
            snap["worker_identity_fingerprint"] = None

        t0 = time.monotonic()
        try:
            with self._net_lock:
                if snap["transport_kind"] == "ssh":
                    self._bootstrap_ssh_worker(
                        snap,
                        start_daemon=request.start_daemon,
                        systemd_transient=request.systemd_transient,
                        memory_max_mb=request.memory_max_mb,
                        cpu_quota_pct=request.cpu_quota_pct,
                        runtime_max_sec=request.runtime_max_sec,
                    )
                resp = self._invoke_rpc(
                    snap,
                    "enroll",
                    {
                        "allow_remote_inference": bool(snap["allow_remote_inference"]),
                        "allow_remote_tools": bool(snap["allow_remote_tools"]),
                    },
                )
            res = resp["result"]
            caps = WorkerCapabilities.model_validate({**res.get("capabilities", {}), "version": 1}, strict=False).model_dump(
                mode="json"
            )
            self._verify_platform_compatibility(snap["profile_kind"], caps)
        except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
            latency_ms = max(0, int((time.monotonic() - t0) * 1000))
            st_name, err_kind, view = self._record_rpc_failure(worker_id, exc)
            return WorkerProbeResult.model_validate(
                {
                    "version": 1,
                    "ok": False,
                    "status": st_name,
                    "summary": redact_secrets(str(exc), self.credentials.known_secrets())[:500],
                    "latency_ms": latency_ms,
                    "error_kind": err_kind,
                    "worker": view,
                },
                strict=False,
            ).model_dump(mode="json")

        latency_ms = max(0, int((time.monotonic() - t0) * 1000))
        stamp = now()
        live_ver = snap.get("live_verification_status") or (
            "verified_live_vps" if snap["profile_kind"] == "vps" else "pending_live_vm"
        )
        if snap["profile_kind"] in {"gcp_vm", "azure_vm"} and self._can_mark_live_cloud_verified(
            snap["host"], snap["profile_kind"], caps
        ):
            live_ver = "verified_live_cloud_vm"
        with self.store.transaction() as db:
            db.execute(
                """UPDATE remote_workers SET
                   worker_instance_id=?, worker_identity_fingerprint=?, protocol_version=?,
                   capabilities_json=?, live_verification_status=?, status='enrolled', last_verified_at=?, last_seen_at=?,
                   last_error_kind=NULL, last_error=NULL, updated_at=?
                   WHERE id=? AND user_id=?""",
                (
                    resp["worker_instance_id"],
                    resp["worker_identity_fingerprint"],
                    res.get("protocol_version") or PROTOCOL_VERSION,
                    json.dumps(caps),
                    live_ver,
                    stamp,
                    stamp,
                    stamp,
                    worker_id,
                    caller.user_id,
                ),
            )
            self._emit_worker_event(
                db,
                session_id=None,
                kind="worker.enrolled",
                data={
                    "worker_id": worker_id,
                    "profile_kind": snap["profile_kind"],
                    "detected_platform": caps.get("detected_platform", "unknown"),
                    "live_verification_status": live_ver,
                    "worker_instance_id": resp["worker_instance_id"],
                    "worker_identity_fingerprint": resp["worker_identity_fingerprint"],
                    "protocol_version": PROTOCOL_VERSION,
                    "os_name": caps.get("os_name", ""),
                    "arch": caps.get("arch", ""),
                    "libc_version": caps.get("libc_version", ""),
                },
            )
            updated = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
        view = self._worker_view(updated)
        return WorkerProbeResult.model_validate(
            {
                "version": 1,
                "ok": True,
                "status": "enrolled",
                "summary": (
                    f"Enrolled '{view['name']}' ({caps.get('os_name') or 'Linux'} · {caps.get('arch')} · "
                    f"platform={caps.get('detected_platform')} · identity {resp['worker_identity_fingerprint'][:12]}…)."
                )[:500],
                "latency_ms": latency_ms,
                "error_kind": None,
                "worker": view,
            },
            strict=False,
        ).model_dump(mode="json")

    def probe_worker(self, caller: Caller, worker_id: str, request: WorkerActionRequest) -> dict[str, Any]:
        self._require_direct_owner(caller, worker_id=worker_id)
        self._require_not_strict_local(action="probe", worker_id=worker_id)
        snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
        if not snap.get("worker_instance_id"):
            return self.enroll_worker(caller, worker_id, request)

        t0 = time.monotonic()
        try:
            with self._net_lock:
                resp = self._invoke_rpc(
                    snap,
                    "probe",
                    {
                        "allow_remote_inference": bool(snap["allow_remote_inference"]),
                        "allow_remote_tools": bool(snap["allow_remote_tools"]),
                    },
                )
            res = resp["result"]
            caps = WorkerCapabilities.model_validate({**res.get("capabilities", {}), "version": 1}, strict=False).model_dump(
                mode="json"
            )
            self._verify_platform_compatibility(snap["profile_kind"], caps)
        except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
            latency_ms = max(0, int((time.monotonic() - t0) * 1000))
            st_name, err_kind, view = self._record_rpc_failure(worker_id, exc)
            return WorkerProbeResult.model_validate(
                {
                    "version": 1,
                    "ok": False,
                    "status": st_name,
                    "summary": redact_secrets(str(exc), self.credentials.known_secrets())[:500],
                    "latency_ms": latency_ms,
                    "error_kind": err_kind,
                    "worker": view,
                },
                strict=False,
            ).model_dump(mode="json")

        latency_ms = max(0, int((time.monotonic() - t0) * 1000))
        stamp = now()
        live_ver = snap.get("live_verification_status") or (
            "verified_live_vps" if snap["profile_kind"] == "vps" else "pending_live_vm"
        )
        if snap["profile_kind"] in {"gcp_vm", "azure_vm"} and self._can_mark_live_cloud_verified(
            snap["host"], snap["profile_kind"], caps
        ):
            live_ver = "verified_live_cloud_vm"
        with self.store.transaction() as db:
            db.execute(
                """UPDATE remote_workers SET
                   capabilities_json=?, live_verification_status=?, status='enrolled', last_verified_at=?, last_seen_at=?,
                   last_error_kind=NULL, last_error=NULL, updated_at=?
                   WHERE id=? AND user_id=?""",
                (json.dumps(caps), live_ver, stamp, stamp, stamp, worker_id, caller.user_id),
            )
            updated = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
        view = self._worker_view(updated)
        return WorkerProbeResult.model_validate(
            {
                "version": 1,
                "ok": True,
                "status": "enrolled",
                "summary": f"Verified '{view['name']}' in {latency_ms} ms ({caps.get('service_mode')}, platform={caps.get('detected_platform')})."[:500],
                "latency_ms": latency_ms,
                "error_kind": None,
                "worker": view,
            },
            strict=False,
        ).model_dump(mode="json")

    def diagnose_worker(self, caller: Caller, worker_id: str, request: WorkerActionRequest) -> dict[str, Any]:
        """Run 6-check M8 connection, pin/HMAC, cloud-boundary, platform, and cleanup diagnostics (`B803`)."""
        self._require_direct_owner(caller, worker_id=worker_id)
        self._refresh_expired_leases_if_needed(caller.user_id)
        known_secrets = self.credentials.known_secrets()

        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM remote_workers WHERE id=? AND user_id=?",
                (worker_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            cmd_id, replay = self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_diagnose",
                {"worker_id": worker_id},
            )
            if replay:
                existing_diag = db.execute(
                    "SELECT * FROM worker_diagnostics WHERE command_id=? AND user_id=?",
                    (cmd_id, caller.user_id),
                ).fetchone()
                if existing_diag is not None:
                    return self._diagnostic_view(existing_diag, self._worker_view(row))
            snap = dict(row)

        strict_local = self.store.setting("source_access") == "strict_local"
        pkind = snap["profile_kind"]
        tkind = snap["transport_kind"]
        checks: list[dict[str, Any]] = []
        remediation_steps: list[str] = []

        def _add_check(
            check_id: str,
            label: str,
            status: str,
            summary: str,
            remediation: str | None = None,
        ) -> None:
            safe_sum = redact_secrets(summary, known_secrets)[:500]
            safe_rem = redact_secrets(remediation, known_secrets)[:500] if remediation else None
            checks.append(
                {
                    "version": 1,
                    "check_id": check_id,
                    "label": label,
                    "status": status,
                    "summary": safe_sum,
                    "remediation": safe_rem,
                }
            )
            if safe_rem and safe_rem not in remediation_steps:
                remediation_steps.append(safe_rem)

        # Check 1: Local policy, revocation & R12 execution classes
        if strict_local:
            _add_check(
                "policy_and_mode",
                "Source access policy & R12 execution classes",
                "fail",
                "Strict Local mode is active; remote worker network calls are blocked.",
                "Switch source access from Strict Local to On Request (or run '/mode local --on-request') before enrolling, probing, or dispatching remote work.",
            )
        elif snap["status"] == "revoked":
            _add_check(
                "policy_and_mode",
                "Source access policy & R12 execution classes",
                "fail",
                f"Worker '{snap['name']}' was revoked ({snap.get('revoke_reason') or 'owner_revoked'}).",
                "Save and enroll a new worker profile; revoked worker credentials and active grants stay permanently invalidated.",
            )
        elif not bool(snap["allow_remote_tools"]) and not bool(snap["allow_remote_inference"]):
            _add_check(
                "policy_and_mode",
                "Source access policy & R12 execution classes",
                "warn",
                "Both R12 execution classes (remote tools and remote model inference) are currently off.",
                "Enable remote confined tools and/or remote model inference on this worker before issuing scoped execution grants.",
            )
        else:
            _add_check(
                "policy_and_mode",
                "Source access policy & R12 execution classes",
                "pass",
                f"Source access permits explicit owner remote requests (inference={'on' if snap['allow_remote_inference'] else 'off'}, tools={'on' if snap['allow_remote_tools'] else 'off'}).",
            )

        # Check 2: Credentials & transport pinning
        hmac_secret: str | None = None
        auth_secret: str | None = None
        cred_errors: list[str] = []
        cred_remediations: list[str] = []
        if snap["status"] == "revoked":
            _add_check(
                "credentials_and_pins",
                "Vault credentials & anti-impostor transport pins",
                "skipped",
                "Vault credentials were wiped when this worker was revoked.",
            )
        else:
            try:
                hmac_secret = self.credentials.get(snap["hmac_credential_ref"], backend=snap["hmac_credential_backend"])
            except Exception as exc:  # noqa: BLE001
                cred_errors.append(f"Enrollment HMAC secret unreadable ({exc})")
                cred_remediations.append("Re-save the worker profile so a fresh enrollment HMAC secret is provisioned in the OS keyring/vault.")

            if tkind == "ssh":
                if not snap.get("ssh_user"):
                    cred_errors.append("Missing SSH username")
                    cred_remediations.append("Specify a valid non-root SSH username for the remote host.")
                if not snap.get("pinned_host_key") or not snap.get("pinned_host_key_fingerprint"):
                    cred_errors.append("Missing pinned SSH known_hosts key")
                    cred_remediations.append("Paste the VM's exact SSH host public key line into Pinned SSH known_hosts.")
                auth_mode = snap.get("ssh_auth_mode") or "none"
                if auth_mode == "password":
                    if not snap.get("auth_credential_ref"):
                        cred_errors.append("Password SSH mode selected without a vaulted password")
                        cred_remediations.append("Enter the SSH password in the Workers onboarding form so it is stored in the OS keyring/vault.")
                    else:
                        try:
                            auth_secret = self.credentials.get(snap["auth_credential_ref"], backend=snap["auth_credential_backend"])
                        except Exception as exc:  # noqa: BLE001
                            cred_errors.append(f"Vaulted SSH password unreadable ({exc})")
                            cred_remediations.append("Re-enter the SSH password in the Workers onboarding form.")
                elif auth_mode == "private_key":
                    if snap.get("auth_credential_ref"):
                        try:
                            auth_secret = self.credentials.get(snap["auth_credential_ref"], backend=snap["auth_credential_backend"])
                        except Exception as exc:  # noqa: BLE001
                            cred_errors.append(f"Vaulted SSH private key unreadable ({exc})")
                            cred_remediations.append("Re-save the SSH private key in the Workers onboarding form.")
                    elif snap.get("ssh_private_key_path"):
                        kp = Path(snap["ssh_private_key_path"]).expanduser()
                        if kp.is_symlink() or not kp.is_file():
                            cred_errors.append("Configured SSH private key file does not exist or is a symlink")
                            cred_remediations.append("Point SSH private key path to an existing regular 0600 key file or vault the PEM key.")
                    else:
                        cred_errors.append("Private-key SSH mode has neither a vaulted PEM key nor a local key path")
                        cred_remediations.append("Provide a local SSH private key path (e.g. ~/.ssh/id_ed25519), vault a PEM key, or switch SSH auth to agent.")
            else:
                if not snap.get("endpoint_url") or not str(snap["endpoint_url"]).startswith("https://"):
                    cred_errors.append("Missing https:// worker endpoint URL")
                    cred_remediations.append("Configure a valid https://<host>:<port>/v1/worker/rpc endpoint URL.")
                if not snap.get("pinned_tls_cert_sha256") or len(str(snap["pinned_tls_cert_sha256"])) != 64:
                    cred_errors.append("Missing 64-hex SHA-256 TLS leaf certificate pin")
                    cred_remediations.append("Pin the exact 64-character SHA-256 hex digest of the worker's TLS leaf certificate.")

            if cred_errors:
                _add_check(
                    "credentials_and_pins",
                    "Vault credentials & anti-impostor transport pins",
                    "fail",
                    "; ".join(cred_errors),
                    " ".join(dict.fromkeys(cred_remediations)),
                )
            else:
                pin_desc = (
                    f"SSH host key {str(snap.get('pinned_host_key_fingerprint') or '')[:24]}"
                    if tkind == "ssh"
                    else f"TLS cert SHA-256 {str(snap.get('pinned_tls_cert_sha256') or '')[:16]}…"
                )
                _add_check(
                    "credentials_and_pins",
                    "Vault credentials & anti-impostor transport pins",
                    "pass",
                    f"Vault HMAC secret ready and {pin_desc} pinned.",
                )

        # Check 3: Cloud provider profile & cost/lifecycle boundaries
        if not self._is_worker_profile_ready(snap):
            req_fields = (
                "gcp_zone, gcp_instance_name, and budget_alert_acknowledged=true"
                if pkind == "gcp_vm"
                else "azure_region, azure_vm_name, and budget_alert_acknowledged=true"
            )
            _add_check(
                "cloud_profile_and_boundaries",
                "Cloud VM profile, cost ownership & VM lifecycle boundaries",
                "fail",
                f"Cloud worker profile '{pkind}' is missing required M8 provider configuration ({req_fields}).",
                f"Edit this '{pkind}' worker profile to supply {req_fields} before enrollment or task dispatch.",
            )
        elif pkind in {"gcp_vm", "azure_vm"}:
            try:
                raw_cp = json.loads(snap.get("cloud_profile_json") or "{}")
                cp = CloudVmProfileConfig.model_validate({**raw_cp, "version": 1}, strict=False)
                validate_cloud_profile(pkind, cp, transport_kind=tkind, known_secrets=known_secrets)
                target_desc = (
                    f"GCE {cp.gcp_zone}/{cp.gcp_instance_name} ({cp.ingress_mode})"
                    if pkind == "gcp_vm"
                    else f"Azure {cp.azure_region}/{cp.azure_vm_name} ({cp.ingress_mode})"
                )
                _add_check(
                    "cloud_profile_and_boundaries",
                    "Cloud VM profile, cost ownership & VM lifecycle boundaries",
                    "pass",
                    f"{target_desc} · cost_owner=user_owned · lifecycle={cp.vm_lifecycle_policy} · hosted_inference_coupled=false · live_status={snap.get('live_verification_status') or 'pending_live_vm'}.",
                )
            except ValueError as exc:
                _add_check(
                    "cloud_profile_and_boundaries",
                    "Cloud VM profile, cost ownership & VM lifecycle boundaries",
                    "fail",
                    f"Invalid stored cloud profile metadata: {exc}",
                    f"Re-save the '{pkind}' worker profile with valid provider metadata and budget acknowledgement.",
                )
        else:
            _add_check(
                "cloud_profile_and_boundaries",
                "Cloud VM profile, cost ownership & VM lifecycle boundaries",
                "pass",
                f"Linux VPS profile · cost_owner=user_owned · lifecycle=preserve_existing_vm · live_status={snap.get('live_verification_status') or 'verified_live_vps'}.",
            )

        # Check 4: Live transport reachability & mutual HMAC / pin verification
        has_local_blocker = any(c["status"] == "fail" for c in checks) or snap["status"] == "revoked"
        latency_ms: int | None = None
        transport_failure_overall: str | None = None
        provider_mismatch_exc: ValueError | None = None
        live_caps: dict[str, Any] | None = None

        def _ingress_remediation() -> str:
            if pkind == "gcp_vm":
                return (
                    "Verify the GCE VM is RUNNING, VPC firewall / OS Login / IAP tunnel allows your SSH or pinned HTTPS port, "
                    "and deploy/gcp/bootstrap_gcp_vm.sh + fyp-worker-gcp.service are active."
                )
            if pkind == "azure_vm":
                return (
                    "Verify the Azure VM is running (not deallocated), NSG inbound allowlist or Azure Bastion tunnel permits your SSH or pinned HTTPS port, "
                    "and deploy/azure/bootstrap_azure_vm.sh + fyp-worker-azure.service are active."
                )
            return (
                "Verify host/port reachability, local firewall/VPN rules, SSH user/key permissions, and that worker_daemon.py is deployed."
            )

        if has_local_blocker:
            _add_check(
                "transport_and_mutual_auth",
                "Pinned transport & mutual HMAC-SHA256 verification",
                "skipped",
                "Skipped live network probe until policy, credential/pin, and cloud profile blockers are resolved.",
            )
        else:
            snap["_hmac_secret"] = hmac_secret
            snap["_auth_secret"] = auth_secret
            t0 = time.monotonic()
            if snap.get("worker_instance_id"):
                try:
                    with self._net_lock:
                        resp = self._invoke_rpc(
                            snap,
                            "probe",
                            {
                                "allow_remote_inference": bool(snap["allow_remote_inference"]),
                                "allow_remote_tools": bool(snap["allow_remote_tools"]),
                            },
                            timeout=12.0,
                        )
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    res = resp["result"]
                    live_caps = WorkerCapabilities.model_validate(
                        {**res.get("capabilities", {}), "version": 1}, strict=False
                    ).model_dump(mode="json")
                    try:
                        self._verify_platform_compatibility(pkind, live_caps)
                    except ValueError as p_exc:
                        provider_mismatch_exc = p_exc
                        self._record_rpc_failure(worker_id, p_exc)
                        transport_failure_overall = "incompatible"
                        _add_check(
                            "transport_and_mutual_auth",
                            "Pinned transport & mutual HMAC-SHA256 verification",
                            "pass",
                            f"Pinned {tkind} transport and mutual HMAC-SHA256 verified in {latency_ms} ms (instance {str(resp.get('worker_instance_id'))[:12]}…).",
                        )
                    else:
                        stamp_ok = now()
                        live_ver = snap.get("live_verification_status") or (
                            "verified_live_vps" if pkind == "vps" else "pending_live_vm"
                        )
                        if pkind in {"gcp_vm", "azure_vm"} and self._can_mark_live_cloud_verified(
                            snap["host"], pkind, live_caps
                        ):
                            live_ver = "verified_live_cloud_vm"
                        with self.store.transaction() as db:
                            db.execute(
                                """UPDATE remote_workers SET
                                   capabilities_json=?, live_verification_status=?, status='enrolled',
                                   last_verified_at=?, last_seen_at=?, last_error_kind=NULL, last_error=NULL, updated_at=?
                                   WHERE id=? AND user_id=?""",
                                (json.dumps(live_caps), live_ver, stamp_ok, stamp_ok, stamp_ok, worker_id, caller.user_id),
                            )
                        _add_check(
                            "transport_and_mutual_auth",
                            "Pinned transport & mutual HMAC-SHA256 verification",
                            "pass",
                            f"Pinned {tkind} transport and mutual HMAC-SHA256 probe succeeded in {latency_ms} ms (protocol {PROTOCOL_VERSION}).",
                        )
                except PermissionError as exc:
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    self._record_rpc_failure(worker_id, exc)
                    transport_failure_overall = "impostor_detected"
                    _add_check(
                        "transport_and_mutual_auth",
                        "Pinned transport & mutual HMAC-SHA256 verification",
                        "fail",
                        f"Identity or pin mismatch refused: {exc}",
                        "Verify the VM was not replaced or MITM-intercepted. Only update the pinned SSH host key / TLS SHA-256 and re-enroll after confirming host identity out-of-band.",
                    )
                except ValueError as exc:
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    self._record_rpc_failure(worker_id, exc)
                    transport_failure_overall = "incompatible" if str(exc).startswith("INCOMPATIBLE_") else "unreachable"
                    _add_check(
                        "transport_and_mutual_auth",
                        "Pinned transport & mutual HMAC-SHA256 verification",
                        "fail",
                        f"Protocol or endpoint validation failed: {exc}",
                        "Re-run 'Enroll worker' (or redeploy worker_daemon.py) so the remote worker matches protocol fyp.worker.v1.",
                    )
                except (ConnectionError, RuntimeError, CredentialError) as exc:
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    self._record_rpc_failure(worker_id, exc)
                    transport_failure_overall = "unreachable"
                    _add_check(
                        "transport_and_mutual_auth",
                        "Pinned transport & mutual HMAC-SHA256 verification",
                        "fail",
                        f"Worker unreachable: {exc}",
                        _ingress_remediation(),
                    )
            else:
                # Draft worker (not yet enrolled): verify non-mutating SSH or TLS pin reachability!
                try:
                    with self._net_lock:
                        if tkind == "ssh":
                            preflight_cmd = (
                                "python3 -c 'import json,platform,shutil; "
                                "print(json.dumps({\"py\": platform.python_version(), \"arch\": platform.machine(), "
                                "\"bwrap\": bool(shutil.which(\"bwrap\"))}))'"
                            )
                            rc, out, err = self._run_ssh_command(snap, preflight_cmd, timeout=10.0)
                            latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                            if rc != 0:
                                err_txt = err.decode("utf-8", errors="replace")
                                if "REMOTE HOST IDENTIFICATION HAS CHANGED" in err_txt or "Host key verification failed" in err_txt:
                                    raise PermissionError("SSH host key verification failed against pinned known_hosts")
                                raise ConnectionError(f"SSH preflight failed (exit {rc}): {err_txt.strip()[:220]}")
                            try:
                                pf = json.loads(out.decode("utf-8", errors="replace").strip() or "{}")
                            except json.JSONDecodeError:
                                pf = {}
                            _add_check(
                                "transport_and_mutual_auth",
                                "Pinned transport & mutual HMAC-SHA256 verification",
                                "warn",
                                f"Pinned SSH host key & Python {pf.get('py') or '3'} preflight succeeded in {latency_ms} ms; worker is still in draft state (not yet enrolled).",
                                "Click 'Enroll worker' to provision worker_daemon.py and pin mutual HMAC-SHA256 identity.",
                            )
                        else:
                            parsed = urlparse(snap["endpoint_url"])
                            host_hdr = parsed.hostname or snap["host"]
                            port_num = parsed.port or int(snap["port"])
                            pinned_ip = self._resolve_https_ip(host_hdr, port_num)
                            conn = _PinnedTLSConnection(
                                host_hdr,
                                pinned_ip,
                                port_num,
                                pinned_cert_sha256=str(snap["pinned_tls_cert_sha256"]),
                                timeout=10.0,
                            )
                            try:
                                conn.connect()
                            finally:
                                conn.close()
                            latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                            _add_check(
                                "transport_and_mutual_auth",
                                "Pinned transport & mutual HMAC-SHA256 verification",
                                "warn",
                                f"Pinned TLS 1.2+ leaf certificate SHA-256 verified in {latency_ms} ms; worker is still in draft state (not yet enrolled).",
                                "Click 'Enroll worker' to complete mutual HMAC-SHA256 enrollment.",
                            )
                except PermissionError as exc:
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    self._record_rpc_failure(worker_id, exc)
                    transport_failure_overall = "impostor_detected"
                    _add_check(
                        "transport_and_mutual_auth",
                        "Pinned transport & mutual HMAC-SHA256 verification",
                        "fail",
                        f"Transport pin verification failed before enrollment: {exc}",
                        "Confirm the VM's SSH host key or TLS leaf certificate SHA-256 out-of-band before updating the pin.",
                    )
                except (OSError, ssl.SSLError, ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
                    latency_ms = max(0, int((time.monotonic() - t0) * 1000))
                    self._record_rpc_failure(worker_id, exc)
                    transport_failure_overall = "unreachable"
                    _add_check(
                        "transport_and_mutual_auth",
                        "Pinned transport & mutual HMAC-SHA256 verification",
                        "fail",
                        f"Draft transport preflight unreachable: {exc}",
                        _ingress_remediation(),
                    )

        # Check 5: Host platform DMI attestation & runtime confinement capabilities
        stored_caps: dict[str, Any] = {}
        try:
            stored_caps = json.loads(snap.get("capabilities_json") or "{}")
        except json.JSONDecodeError:
            stored_caps = {}
        eff_caps = live_caps if live_caps is not None else stored_caps
        if provider_mismatch_exc is not None:
            _add_check(
                "platform_and_runtime_capabilities",
                "Host DMI platform attestation & runtime confinement",
                "fail",
                str(provider_mismatch_exc),
                "Switch the worker profile kind so Google Compute Engine VMs use 'gcp_vm' and Microsoft Azure VMs use 'azure_vm' (or 'vps' for generic Linux hosts).",
            )
        elif eff_caps.get("python_version"):
            try:
                self._verify_platform_compatibility(pkind, eff_caps)
            except ValueError as p_exc:
                transport_failure_overall = transport_failure_overall or "incompatible"
                _add_check(
                    "platform_and_runtime_capabilities",
                    "Host DMI platform attestation & runtime confinement",
                    "fail",
                    str(p_exc),
                    "Switch the worker profile kind to match the attested cloud VM hypervisor.",
                )
            else:
                mode_oct = str(eff_caps.get("state_dir_mode_octal") or "0700")
                if bool(snap["allow_remote_tools"]) and not bool(eff_caps.get("bwrap_available")):
                    _add_check(
                        "platform_and_runtime_capabilities",
                        "Host DMI platform attestation & runtime confinement",
                        "warn",
                        f"Host ({eff_caps.get('detected_platform')}, Python {eff_caps.get('python_version')}) lacks bubblewrap (bwrap); confined command.run is unavailable.",
                        "Install bubblewrap on the remote VM ('sudo apt-get install -y bubblewrap') or run the deploy/<provider>/bootstrap_<provider>_vm.sh script.",
                    )
                elif mode_oct != "0700":
                    _add_check(
                        "platform_and_runtime_capabilities",
                        "Host DMI platform attestation & runtime confinement",
                        "warn",
                        f"Remote state directory mode is {mode_oct} instead of 0700.",
                        "Set 'chmod 700' on the remote worker state directory to keep snapshots and enrollment secrets private.",
                    )
                else:
                    _add_check(
                        "platform_and_runtime_capabilities",
                        "Host DMI platform attestation & runtime confinement",
                        "pass",
                        f"Platform={eff_caps.get('detected_platform')} ({eff_caps.get('os_name') or 'Linux'} {eff_caps.get('arch')}, Python {eff_caps.get('python_version')}, bwrap={'yes' if eff_caps.get('bwrap_available') else 'no'}, dir={mode_oct}).",
                    )
        else:
            _add_check(
                "platform_and_runtime_capabilities",
                "Host DMI platform attestation & runtime confinement",
                "skipped",
                "Host DMI & capability attestation will populate once the worker is enrolled and reachable.",
            )

        # Check 6: Ownership, pending transfers, conflicts & cleanup status
        with self.store.lock:
            cleanup = self._compute_worker_cleanup(self.store.db, worker_id, caller.user_id)
        cleanup_issues: list[str] = []
        cleanup_rems: list[str] = []
        if cleanup["pending_transfers"] > 0:
            cleanup_issues.append(f"{cleanup['pending_transfers']} uncertain transfer(s) awaiting reconciliation")
            cleanup_rems.append("Click 'Reconcile handoff' on uncertain dispatches before starting duplicate local runs.")
        if cleanup["conflict_changesets"] > 0:
            cleanup_issues.append(f"{cleanup['conflict_changesets']} local-edit conflict changeset(s)")
            cleanup_rems.append("Review conflict changesets on the Workers screen and choose Apply remote change or Keep local file.")
        if cleanup["pending_cancellations"] > 0:
            cleanup_issues.append(f"{cleanup['pending_cancellations']} cancellation(s) awaiting worker ack")
            cleanup_rems.append("Run 'Sync results' once the worker is reachable to confirm pending remote cancellations.")
        if cleanup["pending_deletion_purges"] > 0:
            cleanup_issues.append(f"{cleanup['pending_deletion_purges']} remote deletion purge(s) queued")
            cleanup_rems.append("Run 'Sync results' once the worker reconnects so queued snapshot/SQLite deletion purges complete.")
        if cleanup["failed_dispatches"] > 0:
            cleanup_issues.append(f"{cleanup['failed_dispatches']} failed/rejected dispatch(es)")
            cleanup_rems.append("Inspect failed dispatches in Activity / Workers traces before retrying.")

        if cleanup_issues:
            _add_check(
                "ownership_transfers_and_cleanup",
                "Execution ownership, pending transfers & cleanup queue",
                "warn",
                f"Active owned={cleanup['active_owned_tasks']}; attention needed: {', '.join(cleanup_issues)}.",
                " ".join(cleanup_rems),
            )
        else:
            _add_check(
                "ownership_transfers_and_cleanup",
                "Execution ownership, pending transfers & cleanup queue",
                "pass",
                f"Active owned={cleanup['active_owned_tasks']}, pending clean changesets={cleanup['unmerged_changesets']}, 0 conflicts, 0 pending transfers/cancellations/purges.",
            )

        # Compute overall_status deterministically
        if transport_failure_overall is not None:
            overall_status = transport_failure_overall
        elif any(c["status"] == "fail" for c in checks):
            overall_status = "blocked"
        elif any(c["status"] == "warn" for c in checks):
            overall_status = "degraded"
        else:
            overall_status = "healthy"

        fail_count = sum(1 for c in checks if c["status"] == "fail")
        warn_count = sum(1 for c in checks if c["status"] == "warn")
        pass_count = sum(1 for c in checks if c["status"] == "pass")
        raw_summary = (
            f"Diagnostics for '{snap['name']}' ({pkind}/{tkind}): {overall_status} "
            f"({pass_count} passed, {warn_count} warning(s), {fail_count} failed"
            f"{f', {latency_ms} ms' if latency_ms is not None else ''})."
        )
        safe_summary = redact_secrets(raw_summary, known_secrets)[:500]
        safe_remediations = [redact_secrets(r, known_secrets)[:500] for r in remediation_steps]

        diag_id = identifier()
        stamp_diag = now()
        with self.store.transaction() as db:
            db.execute(
                """INSERT INTO worker_diagnostics(
                   id, user_id, worker_id, command_id, overall_status, summary,
                   checks_json, remediation_json, cleanup_json, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    diag_id,
                    caller.user_id,
                    worker_id,
                    cmd_id,
                    overall_status,
                    safe_summary,
                    json.dumps(checks),
                    json.dumps(safe_remediations),
                    json.dumps(cleanup),
                    latency_ms,
                    stamp_diag,
                ),
            )
            db.execute(
                "UPDATE remote_workers SET last_diagnosed_at=?, last_diagnostic_status=?, updated_at=? WHERE id=? AND user_id=?",
                (stamp_diag, overall_status, stamp_diag, worker_id, caller.user_id),
            )
            self._emit_worker_event(
                db,
                session_id=None,
                kind="worker.diagnosed",
                data={
                    "diagnostic_id": diag_id,
                    "worker_id": worker_id,
                    "profile_kind": pkind,
                    "overall_status": overall_status,
                    "pass_count": pass_count,
                    "warn_count": warn_count,
                    "fail_count": fail_count,
                    "latency_ms": latency_ms,
                },
            )
            updated_worker_row = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
            diag_row = db.execute("SELECT * FROM worker_diagnostics WHERE id=?", (diag_id,)).fetchone()
        return self._diagnostic_view(diag_row, self._worker_view(updated_worker_row))

    def set_execution_classes(
        self,
        caller: Caller,
        worker_id: str,
        *,
        idempotency_key: str,
        allow_remote_inference: bool | None = None,
        allow_remote_tools: bool | None = None,
    ) -> dict[str, Any]:
        self._require_direct_owner(caller, worker_id=worker_id)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (worker_id, caller.user_id)).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            if row["status"] == "revoked":
                raise PolicyDenied("Cannot update execution classes on a revoked worker")
            new_inf = bool(row["allow_remote_inference"]) if allow_remote_inference is None else bool(allow_remote_inference)
            new_tls = bool(row["allow_remote_tools"]) if allow_remote_tools is None else bool(allow_remote_tools)
            self._command(
                db,
                caller,
                idempotency_key,
                "worker_set_classes",
                {"worker_id": worker_id, "allow_remote_inference": new_inf, "allow_remote_tools": new_tls},
            )
            stamp = now()
            db.execute(
                "UPDATE remote_workers SET allow_remote_inference=?, allow_remote_tools=?, updated_at=? WHERE id=?",
                (int(new_inf), int(new_tls), stamp, worker_id),
            )
            # If an execution class was turned OFF, revoke active remote grants that relied on it (`R12`).
            if not new_inf:
                grant_ids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM remote_grants WHERE worker_id=? AND allow_remote_inference=1 AND revoked_at IS NULL",
                        (worker_id,),
                    ).fetchall()
                ]
                for gid in grant_ids:
                    db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, gid))
                    db.execute(
                        "UPDATE remote_grants SET revoked_at=?, revoke_reason='remote_inference_disabled' WHERE id=?",
                        (stamp, gid),
                    )
            if not new_tls:
                grant_ids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM remote_grants WHERE worker_id=? AND allow_remote_tools=1 AND revoked_at IS NULL",
                        (worker_id,),
                    ).fetchall()
                ]
                for gid in grant_ids:
                    db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, gid))
                    db.execute(
                        "UPDATE remote_grants SET revoked_at=?, revoke_reason='remote_tools_disabled' WHERE id=?",
                        (stamp, gid),
                    )
            updated = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()
            should_push = bool(updated["worker_instance_id"]) and updated["status"] not in ("revoked", "impostor_detected")
        if should_push and self.store.setting("source_access") != "strict_local":
            try:
                snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
                with self._net_lock:
                    self._invoke_rpc(
                        snap,
                        "set_execution_classes",
                        {"allow_remote_inference": new_inf, "allow_remote_tools": new_tls},
                        timeout=10.0,
                    )
            except Exception:  # noqa: BLE001
                pass
        return self._worker_view(updated)

    def revoke_worker(self, caller: Caller, worker_id: str, request: WorkerRevokeRequest) -> dict[str, Any]:
        self._require_direct_owner(caller, worker_id=worker_id)
        reason = request.reason.strip()[:300] or "owner_revoked"
        snap: dict[str, Any] | None = None
        try:
            if self.store.setting("source_access") != "strict_local":
                snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
        except Exception:  # noqa: BLE001
            snap = None

        if snap and snap.get("worker_instance_id"):
            try:
                with self._net_lock:
                    self._invoke_rpc(snap, "revoke", {"reason": reason}, timeout=5.0)
            except Exception:  # noqa: BLE001
                pass

        creds_to_delete: list[tuple[str, str | None]] = []
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (worker_id, caller.user_id)).fetchone()
            if row is None:
                raise KeyError("Worker not found")
            _, replay = self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_revoke",
                {"worker_id": worker_id, "reason": reason},
            )
            if not replay and row["status"] != "revoked":
                stamp = now()
                if row["auth_credential_ref"]:
                    creds_to_delete.append((row["auth_credential_ref"], row["auth_credential_backend"]))
                if row["hmac_credential_ref"]:
                    creds_to_delete.append((row["hmac_credential_ref"], row["hmac_credential_backend"]))
                db.execute(
                    """UPDATE remote_workers SET
                       status='revoked', revoked_at=?, revoke_reason=?,
                       auth_credential_ref=NULL, auth_credential_backend=NULL, updated_at=?
                       WHERE id=?""",
                    (stamp, reason, stamp, worker_id),
                )
                active_gids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM remote_grants WHERE worker_id=? AND revoked_at IS NULL",
                        (worker_id,),
                    ).fetchall()
                ]
                for gid in active_gids:
                    db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, gid))
                    db.execute(
                        "UPDATE remote_grants SET revoked_at=?, revoke_reason=? WHERE id=?",
                        (stamp, f"worker_revoked:{reason}"[:200], gid),
                    )
                self._emit_worker_event(
                    db,
                    session_id=None,
                    kind="worker.revoked",
                    data={
                        "worker_id": worker_id,
                        "reason": reason,
                        "revoked_grants": len(active_gids),
                        "vm_lifecycle_policy": "preserve_existing_vm",
                    },
                )
            updated = db.execute("SELECT * FROM remote_workers WHERE id=?", (worker_id,)).fetchone()

        for ref, backend in creds_to_delete:
            self.credentials.delete(ref, backend=backend)
        return self._worker_view(updated)

    # ----- Scoped Remote Grants (`B701` / `R12`) -----
    def create_grant(self, caller: Caller, request: RemoteGrantCreateRequest) -> dict[str, Any]:
        wid = str(request.worker_id)
        sid = str(request.session_id) if request.session_id else None
        self._require_direct_owner(caller, session_id=sid, worker_id=wid)
        self._require_not_strict_local(action="grant", session_id=sid, worker_id=wid)

        for t in request.allowed_tools:
            if t not in SUPPORTED_TOOLS:
                raise ValueError(f"Unsupported remote worker tool {t!r}")
        if request.allowed_tools and not request.allow_remote_tools:
            raise PolicyDenied("Cannot grant remote tools when allow_remote_tools is False")

        with self.store.transaction() as db:
            worker = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (wid, caller.user_id)).fetchone()
            if worker is None:
                raise KeyError("Worker not found")
            if not self._is_worker_profile_ready(worker):
                reason = (
                    f"Worker profile {worker['profile_kind']!r} is pending Milestone 8 cloud profile configuration and verification (B801/B802)."
                )
                self._emit_worker_event(
                    db,
                    session_id=sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if worker["status"] != "enrolled":
                reason = f"Worker '{worker['name']}' is in status {worker['status']!r}; only enrolled verified workers can receive grants."
                self._emit_worker_event(
                    db,
                    session_id=sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_inference and not bool(worker["allow_remote_inference"]):
                reason = f"Remote model inference is disabled on worker '{worker['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_tools and not bool(worker["allow_remote_tools"]):
                reason = f"Remote tool execution is disabled on worker '{worker['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)

            cmd_payload = {
                "worker_id": wid,
                "scope_type": request.scope_type,
                "scope_id": request.scope_id,
                "allow_remote_inference": request.allow_remote_inference,
                "allow_remote_tools": request.allow_remote_tools,
                "allowed_tools": sorted(request.allowed_tools),
                "approved_manifest_sha256": request.approved_manifest_sha256,
            }
            cmd_id, replay = self._command(db, caller, request.idempotency_key, "remote_grant_create", cmd_payload)
            if replay:
                existing = db.execute("SELECT * FROM remote_grants WHERE command_id=?", (cmd_id,)).fetchone()
                if existing is None:
                    raise KeyError("Remote grant not found")
                return self._grant_view(existing)

            gid = issue_grant(
                db,
                store=self.store,
                caller=caller,
                command_id=cmd_id,
                job_id=request.scope_id,
                capability="worker.dispatch",
                location="remote_worker",
                minutes=request.minutes,
            )
            base_grant = db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()
            db.execute(
                """INSERT INTO remote_grants(
                   id,user_id,command_id,worker_id,scope_type,scope_id,session_id,project_id,folder_id,
                   allow_remote_inference,allow_remote_tools,allowed_tools_json,allowed_sensitivities_json,
                   allow_local_only,approved_manifest_sha256,max_runs,runs_used,max_steps,max_seconds,
                   lease_seconds,created_at,expires_at,revoked_at,revoke_reason,policy_version
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,NULL,NULL,1)""",
                (
                    gid,
                    caller.user_id,
                    cmd_id,
                    wid,
                    request.scope_type,
                    request.scope_id,
                    sid,
                    str(request.project_id) if request.project_id else None,
                    str(request.folder_id) if request.folder_id else None,
                    int(request.allow_remote_inference),
                    int(request.allow_remote_tools),
                    json.dumps(list(dict.fromkeys(request.allowed_tools))),
                    json.dumps(list(dict.fromkeys(request.allowed_sensitivities))),
                    int(request.allow_local_only),
                    request.approved_manifest_sha256,
                    request.max_runs,
                    request.max_steps,
                    request.max_seconds,
                    request.lease_seconds,
                    base_grant["created_at"],
                    base_grant["expires_at"],
                ),
            )
            self._emit_worker_event(
                db,
                session_id=sid,
                kind="policy.decision",
                data={
                    "allowed": True,
                    "capability": "worker.dispatch",
                    "location": "remote_worker",
                    "grant_id": gid,
                    "worker_id": wid,
                    "scope_type": request.scope_type,
                    "scope_id": request.scope_id,
                    "reason": "Owner issued scoped remote worker grant",
                },
            )
            row = db.execute("SELECT * FROM remote_grants WHERE id=?", (gid,)).fetchone()
        return self._grant_view(row)

    # ----- B702: Reproducible Input Snapshots, Transfer Manifests, Fencing & Split-Brain Prevention -----
    def _ensure_worker_session(
        self,
        db,
        caller: Caller,
        *,
        session_id: str | None,
        conversation_id: str | None,
        responsibility_id: str | None,
        project_id: str | None,
        folder_id: str | None,
        title: str,
    ) -> tuple[str, str | None, str | None]:
        eff_proj = project_id
        eff_fold = folder_id
        if responsibility_id:
            r_row = db.execute(
                "SELECT session_id, project_id, folder_id FROM responsibilities WHERE id=? AND user_id=?",
                (responsibility_id, caller.user_id),
            ).fetchone()
            if r_row is None:
                raise KeyError("Responsibility not found")
            eff_proj = eff_proj or r_row["project_id"]
            eff_fold = eff_fold or r_row["folder_id"]
            if not session_id:
                session_id = r_row["session_id"]

        if not session_id and conversation_id:
            c_row = db.execute(
                "SELECT c.session_id, s.project_id, sd.folder_id FROM conversations c "
                "JOIN sessions s ON s.id=c.session_id "
                "LEFT JOIN session_details sd ON sd.session_id=s.id "
                "WHERE c.id=? AND c.user_id=?",
                (conversation_id, caller.user_id),
            ).fetchone()
            if c_row is None:
                raise KeyError("Conversation not found")
            session_id = c_row["session_id"]
            eff_proj = eff_proj or c_row["project_id"]
            eff_fold = eff_fold or c_row["folder_id"]

        if session_id:
            s_row = db.execute(
                "SELECT s.id, s.project_id, sd.folder_id FROM sessions s "
                "LEFT JOIN session_details sd ON sd.session_id=s.id "
                "WHERE s.id=? AND s.user_id=?",
                (session_id, caller.user_id),
            ).fetchone()
            if s_row is None:
                raise KeyError("Session not found")
            eff_proj = eff_proj or s_row["project_id"]
            eff_fold = eff_fold or s_row["folder_id"]
            return session_id, eff_proj, eff_fold

        sid = identifier()
        stamp = now()
        db.execute("INSERT INTO sessions(id, user_id, project_id, created_at) VALUES (?, ?, ?, ?)", (sid, caller.user_id, eff_proj, stamp))
        db.execute(
            """INSERT INTO session_details(
               session_id, title, outcome, summary, participants_json, execution_locations_json,
               temporary, extract_facts, folder_id, started_at, updated_at, ended_at
            ) VALUES (?, ?, 'in_progress', '', '["user","assistant"]', '["local_runtime","remote_worker"]', 0, 0, ?, ?, ?, NULL)""",
            (sid, title[:160], eff_fold, stamp, stamp),
        )
        return sid, eff_proj, eff_fold

    def _collect_snapshot_bundle(
        self,
        db,
        *,
        user_id: str,
        worker_id: str,
        objective: str,
        project_id: str | None,
        folder_id: str | None,
        allow_local_only: bool,
        excluded_source_ids: list[str],
        known_secrets: list[str] | tuple[str, ...],
    ) -> dict[str, Any]:
        excluded_set = {str(s).strip() for s in (excluded_source_ids or []) if str(s).strip()}
        eff_proj = project_id
        eff_fold = folder_id
        scope: dict[str, Any] | None = None

        if eff_proj and not eff_fold:
            root_f = db.execute(
                "SELECT id FROM folders WHERE project_id=? AND relative_path IN ('', '.') AND retired_at IS NULL ORDER BY rowid DESC LIMIT 1",
                (eff_proj,),
            ).fetchone()
            if root_f is not None:
                eff_fold = root_f["id"]

        if eff_fold:
            try:
                scope = folder_scope(db, self.store, eff_fold)
                eff_proj = scope["project_id"]
                eff_fold = scope["folder_id"]
            except ScopeError as exc:
                raise ValueError(str(exc)) from exc

        files_meta: list[dict[str, Any]] = []
        files_upload: list[dict[str, Any]] = []
        excluded_items: list[dict[str, Any]] = []
        total_bytes = 0

        if scope is not None:
            folder_root = Path(scope["folder_path"])
            project_row = db.execute("SELECT * FROM workspace_projects WHERE project_id=?", (eff_proj,)).fetchone()
            base_rel = scope["relative_path"]
            if folder_root.exists() and folder_root.is_dir() and not folder_root.is_symlink():
                for dirpath, dirnames, filenames in os.walk(folder_root, topdown=True, followlinks=False):
                    cur_dir = Path(dirpath)
                    kept_dirs: list[str] = []
                    for dname in sorted(dirnames):
                        dpath = cur_dir / dname
                        rel_dir = dpath.relative_to(folder_root).as_posix()
                        proj_rel_dir = rel_dir if base_rel == "." else f"{base_rel}/{rel_dir}"
                        if dname == ".git":
                            excluded_items.append(
                                {"source_id": f"dir:{rel_dir}", "label": f"{rel_dir}/", "reason": "vcs_metadata_excluded"}
                            )
                            continue
                        if dpath.is_symlink():
                            excluded_items.append(
                                {"source_id": f"dir:{rel_dir}", "label": f"{rel_dir}/", "reason": "symlink_excluded"}
                            )
                            continue
                        rsn = excluded_reason(self.store, db, project_row, proj_rel_dir) if project_row else None
                        if rsn:
                            excluded_items.append(
                                {"source_id": f"dir:{rel_dir}", "label": f"{rel_dir}/", "reason": f"workspace_excluded:{rsn}"[:200]}
                            )
                            continue
                        kept_dirs.append(dname)
                    dirnames[:] = kept_dirs

                    for fname in sorted(filenames):
                        if fname.startswith(".fyp-session-") or (fname.startswith(".fyp-write-") and fname.endswith(".tmp")):
                            continue
                        fpath = cur_dir / fname
                        rel_file = fpath.relative_to(folder_root).as_posix()
                        src_id = f"file:{rel_file}"
                        if fname == ".session":
                            excluded_items.append(
                                {"source_id": src_id, "label": rel_file, "reason": "session_projection_excluded"}
                            )
                            continue
                        if fpath.is_symlink():
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "symlink_excluded"})
                            continue
                        proj_rel_file = rel_file if base_rel == "." else f"{base_rel}/{rel_file}"
                        rsn = excluded_reason(self.store, db, project_row, proj_rel_file) if project_row else None
                        if rsn:
                            excluded_items.append(
                                {"source_id": src_id, "label": rel_file, "reason": f"workspace_excluded:{rsn}"[:200]}
                            )
                            continue
                        if src_id in excluded_set:
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "owner_excluded"})
                            continue
                        try:
                            st = fpath.stat(follow_symlinks=False)
                            if not stat.S_ISREG(st.st_mode):
                                excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "non_regular_file"})
                                continue
                            if st.st_size > 256 * 1024:
                                excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "oversized_file"})
                                continue
                            raw = fpath.read_bytes()
                        except OSError:
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "unreadable_file"})
                            continue
                        if b"\x00" in raw:
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "binary_file_excluded"})
                            continue
                        text_content = raw.decode("utf-8", errors="replace")
                        if scan_for_secrets(text_content, known_secrets=known_secrets):
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "secret_detected"})
                            continue
                        if total_bytes + len(raw) > 8 * 1024 * 1024 or len(files_meta) >= 200:
                            excluded_items.append({"source_id": src_id, "label": rel_file, "reason": "snapshot_budget_limit"})
                            continue
                        fsha = hashlib.sha256(raw).hexdigest()
                        total_bytes += len(raw)
                        files_meta.append(
                            {
                                "source_id": src_id,
                                "relative_path": rel_file,
                                "byte_size": len(raw),
                                "sha256": fsha,
                            }
                        )
                        files_upload.append(
                            {
                                "relative_path": rel_file,
                                "byte_size": len(raw),
                                "sha256": fsha,
                                "content_b64": base64.b64encode(raw).decode("ascii"),
                            }
                        )

        # Select scoped personal/project/folder memory items (excluding unconfirmed, unrelated, local_only, and secret-bearing).
        mem_rows = db.execute(
            "SELECT * FROM memory_items WHERE user_id=? AND status IN ('active','proposed') ORDER BY id ASC",
            (user_id,),
        ).fetchall()
        selected_memory: list[dict[str, Any]] = []
        memory_upload: list[dict[str, Any]] = []
        for m in mem_rows:
            in_scope = False
            if m["scope_type"] == "user":
                in_scope = True
            elif eff_proj and m["project_id"] == eff_proj:
                if m["scope_type"] == "project":
                    in_scope = True
                elif m["scope_type"] == "folder" and eff_fold and m["scope_id"] == eff_fold:
                    in_scope = True
            if not in_scope:
                continue

            src_id = f"mem:{m['id']}"
            label = f"Memory ({m['category']}): {m['fact_key']}"[:300]
            if m["status"] != "active" or m["trust_state"] not in ("user_confirmed", "observed"):
                excluded_items.append({"source_id": src_id, "label": label, "reason": "unconfirmed_memory_excluded"})
                continue
            if m["sensitivity"] == "local_only" and not allow_local_only:
                excluded_items.append({"source_id": src_id, "label": label, "reason": "local_only_sensitivity"})
                continue
            if src_id in excluded_set:
                excluded_items.append({"source_id": src_id, "label": label, "reason": "owner_excluded"})
                continue
            if scan_for_secrets(m["text"], known_secrets=known_secrets) or scan_for_secrets(m["fact_key"], known_secrets=known_secrets):
                excluded_items.append({"source_id": src_id, "label": label, "reason": "secret_detected"})
                continue

            mem_sha = hashlib.sha256(
                canonical_json({"fact_id": m["id"], "sensitivity": m["sensitivity"], "text": m["text"]}).encode("utf-8")
            ).hexdigest()
            raw_m = m["text"].encode("utf-8")
            total_bytes += len(raw_m)
            selected_memory.append(
                {
                    "source_id": src_id,
                    "fact_id": m["id"],
                    "sensitivity": m["sensitivity"],
                    "summary": f"{m['fact_key']}: {m['text']}"[:500],
                    "sha256": mem_sha,
                }
            )
            memory_upload.append(
                {
                    "fact_id": m["id"],
                    "sensitivity": m["sensitivity"],
                    "text": m["text"],
                    "sha256": mem_sha,
                }
            )

        snapshot_sha256 = compute_snapshot_sha256(files_meta, selected_memory)
        manifest_payload = {
            "version": 1,
            "destination": f"remote_worker:{worker_id}",
            "objective": objective.strip(),
            "project_id": eff_proj,
            "folder_id": eff_fold,
            "allow_local_only": bool(allow_local_only),
            "snapshot_sha256": snapshot_sha256,
            "files": [
                {"relative_path": f["relative_path"], "byte_size": f["byte_size"], "sha256": f["sha256"]}
                for f in files_meta
            ],
            "selected_memory": [
                {"fact_id": m["fact_id"], "sensitivity": m["sensitivity"], "sha256": m["sha256"]}
                for m in selected_memory
            ],
        }
        manifest_sha256 = hashlib.sha256(canonical_json(manifest_payload).encode("utf-8")).hexdigest()
        return {
            "project_id": eff_proj,
            "folder_id": eff_fold,
            "files_meta": files_meta,
            "files_upload": files_upload,
            "selected_memory": selected_memory,
            "memory_upload": memory_upload,
            "excluded_items": excluded_items,
            "byte_size": total_bytes,
            "snapshot_sha256": snapshot_sha256,
            "manifest_sha256": manifest_sha256,
            "excluded_source_ids": sorted(excluded_set),
            "allow_local_only": bool(allow_local_only),
        }

    def preview_snapshot(self, caller: Caller, request: RemoteSnapshotPreviewRequest) -> dict[str, Any]:
        wid = str(request.worker_id)
        req_sid = str(request.session_id) if request.session_id else None
        self._require_direct_owner(caller, session_id=req_sid, worker_id=wid)
        self._require_not_strict_local(action="snapshot preview", session_id=req_sid, worker_id=wid)

        known_secrets = self.credentials.known_secrets()
        if scan_for_secrets(request.objective, known_secrets=known_secrets):
            raise ValueError("Task objective contains a detected credential/secret; remove inline secrets before previewing")

        with self.store.transaction() as db:
            worker = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (wid, caller.user_id)).fetchone()
            if worker is None:
                raise KeyError("Worker not found")
            if worker["status"] != "enrolled":
                raise PolicyDenied(f"Worker '{worker['name']}' is in status {worker['status']!r}; enroll and verify it first")

            cmd_payload = {
                "worker_id": wid,
                "objective": request.objective.strip(),
                "project_id": str(request.project_id) if request.project_id else None,
                "folder_id": str(request.folder_id) if request.folder_id else None,
                "allow_local_only": request.allow_local_only,
                "excluded_source_ids": sorted(set(request.excluded_source_ids)),
            }
            cmd_id, replay = self._command(db, caller, request.idempotency_key, "worker_snapshot_preview", cmd_payload)
            if replay:
                old_snap = db.execute(
                    "SELECT * FROM remote_snapshots WHERE user_id=? AND id=("
                    "SELECT json_extract(accounting_json, '$.snapshot_id') FROM context_manifests "
                    "WHERE json_extract(accounting_json, '$.command_id')=? LIMIT 1)",
                    (caller.user_id, cmd_id),
                ).fetchone()
                if old_snap is not None:
                    return self._snapshot_view(old_snap)

            sid, eff_proj, eff_fold = self._ensure_worker_session(
                db,
                caller,
                session_id=req_sid,
                conversation_id=str(request.conversation_id) if request.conversation_id else None,
                responsibility_id=str(request.responsibility_id) if request.responsibility_id else None,
                project_id=str(request.project_id) if request.project_id else None,
                folder_id=str(request.folder_id) if request.folder_id else None,
                title=f"Remote worker snapshot: {request.objective.strip()[:80]}",
            )
            bundle = self._collect_snapshot_bundle(
                db,
                user_id=caller.user_id,
                worker_id=wid,
                objective=request.objective,
                project_id=eff_proj,
                folder_id=eff_fold,
                allow_local_only=request.allow_local_only,
                excluded_source_ids=request.excluded_source_ids,
                known_secrets=known_secrets,
            )

            snap_id = identifier()
            manifest_id = identifier()
            stamp = now()
            bundle_file = self._tmp_dir / f"snap_{snap_id}.json"
            staged_doc = {
                "version": 1,
                "snapshot_id": snap_id,
                "worker_id": wid,
                "objective": request.objective.strip(),
                "project_id": bundle["project_id"],
                "folder_id": bundle["folder_id"],
                "allow_local_only": bundle["allow_local_only"],
                "excluded_source_ids": bundle["excluded_source_ids"],
                "manifest_sha256": bundle["manifest_sha256"],
                "snapshot_sha256": bundle["snapshot_sha256"],
                "files": bundle["files_upload"],
                "selected_memory": bundle["memory_upload"],
            }
            fd = os.open(bundle_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, canonical_json(staged_doc).encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)

            approx_mem_toks = max(0, sum(len(m["summary"]) for m in bundle["selected_memory"]) // 4)
            approx_file_toks = max(0, bundle["byte_size"] // 4)
            manifest_entries = [
                {
                    "kind": "file",
                    "source_type": "workspace_file",
                    "source_id": f["source_id"],
                    "sha256": f["sha256"],
                    "bytes": f["byte_size"],
                }
                for f in bundle["files_meta"]
            ] + [
                {
                    "kind": "memory",
                    "source_type": "personal_fact",
                    "source_id": m["fact_id"],
                    "label": m["source_id"],
                    "sha256": m["sha256"],
                    "sensitivity": m["sensitivity"],
                }
                for m in bundle["selected_memory"]
            ]
            accounting = {
                "command_id": cmd_id,
                "snapshot_id": snap_id,
                "worker_id": wid,
                "manifest_sha256": bundle["manifest_sha256"],
                "snapshot_sha256": bundle["snapshot_sha256"],
                "allow_local_only": bundle["allow_local_only"],
                "excluded_source_ids": bundle["excluded_source_ids"],
            }
            db.execute(
                """INSERT INTO context_manifests(
                   id, session_id, message_id, project_id, folder_id, destination,
                   total_budget_tokens, reserved_output_tokens, used_input_tokens,
                   system_tokens, memory_tokens, retrieval_tokens, history_tokens,
                   history_turns_included, history_turns_trimmed, embeddings_used,
                   entries_json, omitted_count, created_at, accounting_json
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?, ?, ?)""",
                (
                    manifest_id,
                    sid,
                    bundle["project_id"],
                    bundle["folder_id"],
                    f"remote_worker:{wid}",
                    max(4096, approx_mem_toks + approx_file_toks + 1024),
                    1024,
                    approx_mem_toks + approx_file_toks,
                    max(1, len(request.objective) // 4),
                    approx_mem_toks,
                    approx_file_toks,
                    canonical_json(manifest_entries),
                    len(bundle["excluded_items"]),
                    stamp,
                    canonical_json(accounting),
                ),
            )
            db.execute(
                """INSERT INTO remote_snapshots(
                   id, user_id, worker_id, session_id, project_id, folder_id,
                   manifest_id, manifest_sha256, snapshot_sha256,
                   files_json, selected_memory_json, excluded_items_json,
                   bundle_path, byte_size, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snap_id,
                    caller.user_id,
                    wid,
                    sid,
                    bundle["project_id"],
                    bundle["folder_id"],
                    manifest_id,
                    bundle["manifest_sha256"],
                    bundle["snapshot_sha256"],
                    canonical_json(bundle["files_meta"]),
                    canonical_json(bundle["selected_memory"]),
                    canonical_json(bundle["excluded_items"]),
                    str(bundle_file),
                    bundle["byte_size"],
                    stamp,
                ),
            )
            self._emit_worker_event(
                db,
                session_id=sid,
                kind="worker.snapshot_prepared",
                data={
                    "snapshot_id": snap_id,
                    "worker_id": wid,
                    "manifest_id": manifest_id,
                    "manifest_sha256": bundle["manifest_sha256"],
                    "snapshot_sha256": bundle["snapshot_sha256"],
                    "file_count": len(bundle["files_meta"]),
                    "memory_count": len(bundle["selected_memory"]),
                    "excluded_count": len(bundle["excluded_items"]),
                },
            )
            snap_row = db.execute("SELECT * FROM remote_snapshots WHERE id=?", (snap_id,)).fetchone()
        return self._snapshot_view(snap_row)

    def _deliver_dispatch_to_worker(self, caller_user_id: str, dispatch_id: str, *, query_first: bool = False) -> dict[str, Any]:
        """Transfer staged snapshot + job submission outside `store.lock` and transition acknowledgement/fencing state."""
        with self.store.lock:
            disp = self.store.db.execute(
                "SELECT * FROM remote_dispatches WHERE id=? AND user_id=?",
                (dispatch_id, caller_user_id),
            ).fetchone()
            if disp is None:
                raise KeyError("Remote dispatch not found")
            if disp["submission_state"] == "acknowledged":
                return self._dispatch_view(disp)
            snap = self.store.db.execute(
                "SELECT * FROM remote_snapshots WHERE id=? AND user_id=?",
                (disp["snapshot_id"], caller_user_id),
            ).fetchone()
            if snap is None or not snap["bundle_path"] or not Path(snap["bundle_path"]).is_file():
                raise RuntimeError("Staged snapshot bundle is missing; preview a new snapshot")
            disp_dict = dict(disp)
            bundle_doc = json.loads(Path(snap["bundle_path"]).read_text(encoding="utf-8"))

        worker_snap = self._snapshot_worker_for_rpc(caller_user_id, disp_dict["worker_id"])
        limits = json.loads(disp_dict["limits_json"] or "{}")

        try:
            with self._net_lock:
                ack_res: dict[str, Any] | None = None
                if query_first:
                    q_resp = self._invoke_rpc(
                        worker_snap,
                        "query_job",
                        {"dispatch_id": dispatch_id},
                        timeout=20.0,
                    )
                    if q_resp["result"].get("found"):
                        ack_res = q_resp["result"]

                if ack_res is None:
                    self._invoke_rpc(
                        worker_snap,
                        "set_execution_classes",
                        {
                            "allow_remote_inference": bool(worker_snap["allow_remote_inference"]),
                            "allow_remote_tools": bool(worker_snap["allow_remote_tools"]),
                        },
                        timeout=15.0,
                    )
                    self._invoke_rpc(
                        worker_snap,
                        "upload_snapshot",
                        {
                            "snapshot_id": disp_dict["snapshot_id"],
                            "manifest_sha256": disp_dict["manifest_sha256"],
                            "snapshot_sha256": disp_dict["snapshot_sha256"],
                            "files": bundle_doc["files"],
                            "selected_memory": bundle_doc["selected_memory"],
                        },
                        timeout=35.0,
                    )
                    sub_resp = self._invoke_rpc(
                        worker_snap,
                        "submit_job",
                        {
                            "dispatch_id": dispatch_id,
                            "logical_task_id": disp_dict["logical_task_id"],
                            "idempotency_key": disp_dict["idempotency_key"],
                            "snapshot_id": disp_dict["snapshot_id"],
                            "manifest_sha256": disp_dict["manifest_sha256"],
                            "snapshot_sha256": disp_dict["snapshot_sha256"],
                            "kind": disp_dict["kind"],
                            "objective": disp_dict["objective"],
                            "allowed_tools": json.loads(disp_dict["allowed_tools_json"] or "[]"),
                            "allow_remote_inference": bool(disp_dict["allow_remote_inference"]),
                            "allow_remote_tools": bool(disp_dict["allow_remote_tools"]),
                            "max_steps": int(limits.get("max_steps", 6)),
                            "max_seconds": int(limits.get("max_seconds", 300)),
                            "lease_seconds": int(disp_dict["lease_seconds"]),
                            "wakeup_interval_seconds": disp_dict["wakeup_interval_seconds"],
                            "required_laptop_paths": json.loads(disp_dict["required_laptop_paths_json"] or "[]"),
                            "remote_actions": json.loads(disp_dict["remote_actions_json"] or "[]"),
                            "checkpoint": json.loads(disp_dict["checkpoint_json"] or "{}"),
                            "fencing_token": int(disp_dict["fencing_token"]),
                        },
                        timeout=30.0,
                    )
                    if self._post_submit_fault_hook is not None:
                        self._post_submit_fault_hook(disp_dict)
                    ack_res = sub_resp["result"]
        except ConnectionError as exc:
            safe_err = redact_secrets(str(exc), self.credentials.known_secrets())[:300]
            stamp = now()
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE remote_dispatches SET
                       submission_state='ack_uncertain', owner_location='local_pending_ack',
                       remote_status='needs_reconciliation', error_kind='ack_timeout', error=?, updated_at=?
                       WHERE id=?""",
                    (safe_err, stamp, dispatch_id),
                )
                self._emit_worker_event(
                    db,
                    session_id=disp_dict["session_id"],
                    kind="worker.ack_uncertain",
                    data={
                        "dispatch_id": dispatch_id,
                        "logical_task_id": disp_dict["logical_task_id"],
                        "worker_id": disp_dict["worker_id"],
                        "fencing_token": int(disp_dict["fencing_token"]),
                        "detail": safe_err,
                    },
                )
                updated = db.execute("SELECT * FROM remote_dispatches WHERE id=?", (dispatch_id,)).fetchone()
            return self._dispatch_view(updated)
        except PermissionError as exc:
            self._record_rpc_failure(disp_dict["worker_id"], exc)
            safe_err = redact_secrets(str(exc), self.credentials.known_secrets())[:300]
            stamp = now()
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE remote_dispatches SET
                       submission_state='rejected', owner_location='settled',
                       remote_status='failed', error_kind='impostor_detected', error=?, updated_at=?, ended_at=?
                       WHERE id=?""",
                    (safe_err, stamp, stamp, dispatch_id),
                )
            raise PolicyDenied(safe_err) from exc
        except RuntimeError as exc:
            safe_err = redact_secrets(str(exc), self.credentials.known_secrets())[:300]
            err_kind = "fenced_out" if "WORKER_RPC_ERROR:fenced_out:" in str(exc) else "worker_rejected"
            stamp = now()
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE remote_dispatches SET
                       submission_state='rejected', owner_location='settled',
                       remote_status='failed', error_kind=?, error=?, updated_at=?, ended_at=?
                       WHERE id=?""",
                    (err_kind, safe_err, stamp, stamp, dispatch_id),
                )
                self._emit_worker_event(
                    db,
                    session_id=disp_dict["session_id"],
                    kind="worker.dispatch_rejected",
                    data={
                        "dispatch_id": dispatch_id,
                        "logical_task_id": disp_dict["logical_task_id"],
                        "error_kind": err_kind,
                        "detail": safe_err,
                    },
                )
            raise ValueError(f"{err_kind}: {safe_err}") from exc

        # Verify durable SubmissionAck hashes and fencing token before transferring ownership!
        if (
            str(ack_res.get("dispatch_id") or "") != dispatch_id
            or str(ack_res.get("manifest_sha256") or "") != disp_dict["manifest_sha256"]
            or str(ack_res.get("snapshot_sha256") or "") != disp_dict["snapshot_sha256"]
            or int(ack_res.get("fencing_token") or 0) != int(disp_dict["fencing_token"])
        ):
            raise RuntimeError("Worker acknowledgement digest or fencing token did not match committed dispatch")

        stamp = now()
        reconciled = bool(ack_res.get("reconciled"))
        with self.store.transaction() as db:
            db.execute(
                """UPDATE remote_dispatches SET
                   submission_state='acknowledged', owner_location='remote_worker',
                   remote_status=?, ack_worker_instance_id=?, ack_at=COALESCE(ack_at, ?),
                   lease_expires_at=?, error_kind=NULL, error=NULL, updated_at=?
                   WHERE id=?""",
                (
                    str(ack_res.get("remote_status") or "leased"),
                    str(ack_res.get("worker_instance_id") or ""),
                    stamp,
                    ack_res.get("lease_expires_at"),
                    stamp,
                    dispatch_id,
                ),
            )
            db.execute(
                """UPDATE remote_task_fences
                   SET owner_location='remote_worker', updated_at=?
                   WHERE logical_task_id=? AND current_fencing_token <= ?""",
                (stamp, disp_dict["logical_task_id"], int(disp_dict["fencing_token"])),
            )
            db.execute(
                "UPDATE remote_workers SET last_seen_at=?, status='enrolled', updated_at=? WHERE id=? AND status != 'revoked'",
                (stamp, stamp, disp_dict["worker_id"]),
            )
            self._emit_worker_event(
                db,
                session_id=disp_dict["session_id"],
                kind="worker.dispatch_reconciled" if reconciled else "worker.dispatched",
                data={
                    "dispatch_id": dispatch_id,
                    "logical_task_id": disp_dict["logical_task_id"],
                    "worker_id": disp_dict["worker_id"],
                    "fencing_token": int(disp_dict["fencing_token"]),
                    "reconciled": reconciled,
                    "manifest_sha256": disp_dict["manifest_sha256"],
                    "snapshot_sha256": disp_dict["snapshot_sha256"],
                    "lease_expires_at": ack_res.get("lease_expires_at"),
                },
            )
            resp_id_linked = disp_dict.get("responsibility_id")
            if reconciled and resp_id_linked and disp_dict.get("kind") == "agent_handoff":
                fence_chk = db.execute(
                    "SELECT owner_location, current_fencing_token FROM remote_task_fences WHERE logical_task_id=?",
                    (disp_dict["logical_task_id"],),
                ).fetchone()
                resp_chk = db.execute(
                    "SELECT * FROM responsibilities WHERE id=? AND remote_dispatch_id=?",
                    (str(resp_id_linked), dispatch_id),
                ).fetchone()
                if (
                    resp_chk is not None
                    and resp_chk["state"] not in ("completed", "stopped")
                    and (
                        fence_chk is None
                        or (
                            fence_chk["owner_location"] != "reclaimed_local"
                            and int(fence_chk["current_fencing_token"]) <= int(disp_dict["fencing_token"])
                        )
                    )
                ):
                    was_remote = resp_chk["execution_target"] == "remote_worker"
                    db.execute(
                        """UPDATE responsibilities SET
                           execution_target='remote_worker', remote_worker_id=?, remote_grant_id=?, remote_dispatch_id=?,
                           state='active', started_at=COALESCE(started_at, ?),
                           next_action='Executing on remote worker',
                           next_action_reason=?, last_error=NULL, updated_at=?
                           WHERE id=?""",
                        (
                            disp_dict["worker_id"],
                            disp_dict["grant_id"],
                            dispatch_id,
                            stamp,
                            f"Reconciled remote handoff (fence #{disp_dict['fencing_token']}); executing on remote worker"[:400],
                            stamp,
                            str(resp_id_linked),
                        ),
                    )
                    if not was_remote:
                        self.store.event(
                            db,
                            session_id=disp_dict["session_id"],
                            job_id=None,
                            kind="agent.moved_remote",
                            data={
                                "responsibility_id": str(resp_id_linked),
                                "worker_id": disp_dict["worker_id"],
                                "dispatch_id": dispatch_id,
                                "fencing_token": int(disp_dict["fencing_token"]),
                                "reconciled": True,
                            },
                        )
            updated = db.execute("SELECT * FROM remote_dispatches WHERE id=?", (dispatch_id,)).fetchone()
        return self._dispatch_view(updated)

    def dispatch_job(
        self,
        caller: Caller,
        request: RemoteDispatchCreateRequest,
        *,
        initial_checkpoint: dict[str, Any] | None = None,
        forced_fencing_token: int | None = None,
    ) -> dict[str, Any]:
        wid = str(request.worker_id)
        req_sid = str(request.session_id) if request.session_id else None
        self._require_direct_owner(caller, session_id=req_sid, worker_id=wid)
        self._require_not_strict_local(action="dispatch", session_id=req_sid, worker_id=wid)

        for t in request.allowed_tools:
            if t not in SUPPORTED_TOOLS:
                raise ValueError(f"Unsupported remote worker tool {t!r}")
        if request.allowed_tools and not request.allow_remote_tools:
            raise PolicyDenied("Cannot dispatch remote tools when allow_remote_tools is False")

        # 1. Check idempotent retry / reconciliation (`A20`) BEFORE creating a new dispatch!
        with self.store.lock:
            existing_disp = self.store.db.execute(
                "SELECT * FROM remote_dispatches WHERE user_id=? AND idempotency_key=?",
                (caller.user_id, request.idempotency_key),
            ).fetchone()
            if existing_disp is not None:
                if (
                    existing_disp["worker_id"] != wid
                    or existing_disp["snapshot_id"] != str(request.snapshot_id)
                    or existing_disp["manifest_sha256"] != request.expected_manifest_sha256
                    or existing_disp["snapshot_sha256"] != request.expected_snapshot_sha256
                    or existing_disp["objective"] != request.objective.strip()
                ):
                    raise ValueError("Idempotency key reused with different remote dispatch parameters")
                if existing_disp["submission_state"] == "acknowledged":
                    return self._dispatch_view(existing_disp)
                existing_id = existing_disp["id"]
                existing_sub = existing_disp["submission_state"]
            else:
                existing_id = None
                existing_sub = None

        if existing_id is not None and existing_sub in ("intent_committed", "ack_uncertain"):
            return self._deliver_dispatch_to_worker(caller.user_id, existing_id, query_first=True)

        known_secrets = self.credentials.known_secrets()
        if scan_for_secrets(request.objective, known_secrets=known_secrets):
            raise ValueError("Task objective contains a detected credential/secret")

        # 2. Validate worker status, R12 classes, live snapshot freshness, grant, and monotonic fence, then commit intent.
        with self.store.transaction() as db:
            worker = db.execute("SELECT * FROM remote_workers WHERE id=? AND user_id=?", (wid, caller.user_id)).fetchone()
            if worker is None:
                raise KeyError("Worker not found")
            if worker["status"] != "enrolled":
                reason = f"Worker '{worker['name']}' is in status {worker['status']!r}; only enrolled verified workers can accept dispatches."
                self._emit_worker_event(
                    db,
                    session_id=req_sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_inference and not bool(worker["allow_remote_inference"]):
                reason = f"Remote model inference is disabled on worker '{worker['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=req_sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_tools and not bool(worker["allow_remote_tools"]):
                reason = f"Remote tool execution is disabled on worker '{worker['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=req_sid,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)

            snap = db.execute(
                "SELECT * FROM remote_snapshots WHERE id=? AND user_id=? AND worker_id=?",
                (str(request.snapshot_id), caller.user_id, wid),
            ).fetchone()
            if snap is None:
                raise KeyError("Approved outbound snapshot not found for this worker")
            if snap["manifest_sha256"] != request.expected_manifest_sha256 or snap["snapshot_sha256"] != request.expected_snapshot_sha256:
                raise ValueError("stale_manifest: Expected manifest/snapshot SHA-256 does not match previewed snapshot")
            if not snap["bundle_path"] or not Path(snap["bundle_path"]).is_file():
                raise ValueError("Staged snapshot bundle file is missing; preview a fresh snapshot")

            staged_doc = json.loads(Path(snap["bundle_path"]).read_text(encoding="utf-8"))
            live_bundle = self._collect_snapshot_bundle(
                db,
                user_id=caller.user_id,
                worker_id=wid,
                objective=request.objective,
                project_id=snap["project_id"],
                folder_id=snap["folder_id"],
                allow_local_only=bool(staged_doc.get("allow_local_only", False)),
                excluded_source_ids=list(staged_doc.get("excluded_source_ids") or []),
                known_secrets=known_secrets,
            )
            if (
                live_bundle["snapshot_sha256"] != request.expected_snapshot_sha256
                or live_bundle["manifest_sha256"] != request.expected_manifest_sha256
            ):
                raise ValueError(
                    "stale_manifest: Workspace files, selected memory, or task objective changed since snapshot preview; "
                    "preview and approve the updated snapshot before dispatching."
                )

            if req_sid is not None and req_sid != snap["session_id"]:
                raise ValueError("Dispatch session_id must match the previewed snapshot session_id")
            sid = snap["session_id"]
            stamp = now()
            dispatch_id = identifier()
            logical_task_id = (
                request.logical_task_id.strip()
                if request.logical_task_id and request.logical_task_id.strip()
                else (f"resp:{request.responsibility_id}" if request.responsibility_id else f"job:{dispatch_id}")
            )

            cmd_id, _ = self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_dispatch",
                {
                    "worker_id": wid,
                    "snapshot_id": str(request.snapshot_id),
                    "manifest_sha256": request.expected_manifest_sha256,
                    "snapshot_sha256": request.expected_snapshot_sha256,
                    "objective": request.objective.strip(),
                },
            )

            if request.grant_id is not None:
                gid = str(request.grant_id)
                g_row = db.execute(
                    "SELECT * FROM remote_grants WHERE id=? AND user_id=? AND worker_id=?",
                    (gid, caller.user_id, wid),
                ).fetchone()
                if g_row is None:
                    raise KeyError("Remote worker grant not found")
                if g_row["revoked_at"] is not None:
                    raise PolicyDenied("Remote worker grant has been revoked")
                if g_row["expires_at"] <= stamp:
                    raise PolicyDenied("Remote worker grant has expired")
                if int(g_row["runs_used"]) >= int(g_row["max_runs"]):
                    raise PolicyDenied("Remote worker grant max_runs budget is exhausted")
                if g_row["approved_manifest_sha256"] and g_row["approved_manifest_sha256"] != request.expected_manifest_sha256:
                    raise PolicyDenied("Remote worker grant is pinned to a different approved manifest SHA-256")
                if request.allow_remote_inference and not bool(g_row["allow_remote_inference"]):
                    raise PolicyDenied("Remote worker grant does not authorize remote inference")
                if request.allow_remote_tools and not bool(g_row["allow_remote_tools"]):
                    raise PolicyDenied("Remote worker grant does not authorize remote tools")
                grant_tools = set(json.loads(g_row["allowed_tools_json"] or "[]"))
                if grant_tools and not set(request.allowed_tools).issubset(grant_tools):
                    raise PolicyDenied("Requested tools exceed remote grant allowed_tools")
                if request.max_steps > int(g_row["max_steps"]) or request.max_seconds > int(g_row["max_seconds"]):
                    raise PolicyDenied("Requested step/time limits exceed remote grant budget")
                db.execute("UPDATE remote_grants SET runs_used=runs_used+1 WHERE id=?", (gid,))
            else:
                gid = issue_grant(
                    db,
                    store=self.store,
                    caller=caller,
                    command_id=cmd_id,
                    job_id=dispatch_id,
                    capability="worker.dispatch",
                    location="remote_worker",
                    minutes=max(15, (request.lease_seconds // 60) + 15),
                )
                base_g = db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()
                db.execute(
                    """INSERT INTO remote_grants(
                       id,user_id,command_id,worker_id,scope_type,scope_id,session_id,project_id,folder_id,
                       allow_remote_inference,allow_remote_tools,allowed_tools_json,allowed_sensitivities_json,
                       allow_local_only,approved_manifest_sha256,max_runs,runs_used,max_steps,max_seconds,
                       lease_seconds,created_at,expires_at,revoked_at,revoke_reason,policy_version
                    ) VALUES (?,?,?,?,'job',?,?,?,?,?,?,?,?,?,?,1,1,?,?,?,?,?,NULL,NULL,1)""",
                    (
                        gid,
                        caller.user_id,
                        cmd_id,
                        wid,
                        dispatch_id,
                        sid,
                        snap["project_id"],
                        snap["folder_id"],
                        int(request.allow_remote_inference),
                        int(request.allow_remote_tools),
                        canonical_json(list(dict.fromkeys(request.allowed_tools))),
                        canonical_json(["shareable", "project_private", "user_private"]),
                        int(bool(staged_doc.get("allow_local_only", False))),
                        request.expected_manifest_sha256,
                        request.max_steps,
                        request.max_seconds,
                        request.lease_seconds,
                        base_g["created_at"],
                        base_g["expires_at"],
                    ),
                )

            fence_row = db.execute(
                "SELECT current_fencing_token FROM remote_task_fences WHERE logical_task_id=?",
                (logical_task_id,),
            ).fetchone()
            if forced_fencing_token is not None:
                fencing_token = int(forced_fencing_token)
            else:
                fencing_token = (int(fence_row["current_fencing_token"]) + 1) if fence_row else 1
                db.execute(
                    """INSERT INTO remote_task_fences(logical_task_id, user_id, current_fencing_token, owner_location, updated_at)
                       VALUES (?, ?, ?, 'local_pending_ack', ?)
                       ON CONFLICT(logical_task_id) DO UPDATE SET
                         current_fencing_token=excluded.current_fencing_token,
                         owner_location='local_pending_ack',
                         updated_at=excluded.updated_at""",
                    (logical_task_id, caller.user_id, fencing_token, stamp),
                )

            db.execute(
                """INSERT INTO remote_dispatches(
                   id, logical_task_id, idempotency_key, user_id, worker_id, session_id,
                   responsibility_id, project_id, folder_id, command_id, grant_id, snapshot_id,
                   manifest_sha256, snapshot_sha256, kind, objective, allowed_tools_json,
                   allow_remote_inference, allow_remote_tools, limits_json, wakeup_interval_seconds,
                   required_laptop_paths_json, remote_actions_json, checkpoint_json, fencing_token,
                   owner_location, submission_state, remote_status, cancel_state, lease_seconds,
                   lease_expires_at, ack_worker_instance_id, ack_at, remote_event_cursor,
                   output_summary, missing_dependency, error_kind, error, created_at, updated_at, ended_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'local_pending_ack','intent_committed','queued','none',?,NULL,NULL,NULL,0,'',NULL,NULL,NULL,?,?,NULL)""",
                (
                    dispatch_id,
                    logical_task_id,
                    request.idempotency_key,
                    caller.user_id,
                    wid,
                    sid,
                    str(request.responsibility_id) if request.responsibility_id else None,
                    snap["project_id"],
                    snap["folder_id"],
                    cmd_id,
                    gid,
                    str(request.snapshot_id),
                    request.expected_manifest_sha256,
                    request.expected_snapshot_sha256,
                    request.kind,
                    request.objective.strip(),
                    canonical_json(list(dict.fromkeys(request.allowed_tools))),
                    int(request.allow_remote_inference),
                    int(request.allow_remote_tools),
                    canonical_json({"max_steps": request.max_steps, "max_seconds": request.max_seconds}),
                    request.wakeup_interval_seconds,
                    canonical_json(list(request.required_laptop_paths)),
                    canonical_json(list(request.remote_actions)),
                    canonical_json(initial_checkpoint or {}),
                    fencing_token,
                    request.lease_seconds,
                    stamp,
                    stamp,
                ),
            )
            self._emit_worker_event(
                db,
                session_id=sid,
                kind="worker.dispatch_intent",
                data={
                    "dispatch_id": dispatch_id,
                    "logical_task_id": logical_task_id,
                    "worker_id": wid,
                    "fencing_token": fencing_token,
                    "manifest_sha256": request.expected_manifest_sha256,
                    "snapshot_sha256": request.expected_snapshot_sha256,
                },
            )

        return self._deliver_dispatch_to_worker(caller.user_id, dispatch_id, query_first=False)

    def reconcile_dispatch(self, caller: Caller, dispatch_id: str) -> dict[str, Any]:
        """Explicitly reconcile an `intent_committed` or `ack_uncertain` dispatch against the remote worker (`A20`)."""
        self._require_direct_owner(caller)
        self._require_not_strict_local(action="reconciliation")
        return self._deliver_dispatch_to_worker(caller.user_id, dispatch_id, query_first=True)

    def move_responsibility(self, caller: Caller, request: RemoteAgentMoveRequest) -> dict[str, Any]:
        """Checkpoint a local responsibility, cancel local wakeups, transfer snapshot + fence, and await durable worker ack."""
        wid = str(request.worker_id)
        resp_id = str(request.responsibility_id)
        self._require_direct_owner(caller, worker_id=wid)
        self._require_not_strict_local(action="responsibility handoff", worker_id=wid)

        # Pre-validate target worker readiness and R12 classes BEFORE mutating local responsibility state (`FLG-088`).
        need_fence_prior_remote = False
        with self.store.transaction() as db:
            resp_chk = db.execute(
                "SELECT * FROM responsibilities WHERE id=? AND user_id=?",
                (resp_id, caller.user_id),
            ).fetchone()
            if resp_chk is None:
                raise KeyError("Responsibility not found")
            if resp_chk["state"] in ("completed", "stopped", "failed"):
                raise ValueError(
                    f"Responsibility '{resp_chk['name']}' is {resp_chk['state']!r} and cannot be moved to a remote worker"
                )
            sid_chk = resp_chk["session_id"]
            worker_chk = db.execute(
                "SELECT * FROM remote_workers WHERE id=? AND user_id=?",
                (wid, caller.user_id),
            ).fetchone()
            if worker_chk is None:
                raise KeyError("Worker not found")
            if not self._is_worker_profile_ready(worker_chk):
                reason = (
                    f"Worker profile {worker_chk['profile_kind']!r} is pending Milestone 8 cloud profile configuration and verification (B801/B802)."
                )
                self._emit_worker_event(
                    db,
                    session_id=sid_chk,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if worker_chk["status"] != "enrolled":
                reason = (
                    f"Worker '{worker_chk['name']}' is in status {worker_chk['status']!r}; only enrolled verified workers can receive responsibilities."
                )
                self._emit_worker_event(
                    db,
                    session_id=sid_chk,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_inference and not bool(worker_chk["allow_remote_inference"]):
                reason = f"Remote model inference is disabled on worker '{worker_chk['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=sid_chk,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if request.allow_remote_tools and not bool(worker_chk["allow_remote_tools"]):
                reason = f"Remote tool execution is disabled on worker '{worker_chk['name']}' (`R12`)."
                self._emit_worker_event(
                    db,
                    session_id=sid_chk,
                    kind="policy.decision",
                    data={"allowed": False, "capability": "worker.dispatch", "location": "remote_worker", "worker_id": wid, "reason": reason},
                )
                raise PolicyDenied(reason)
            if resp_chk["execution_target"] == "remote_worker":
                if resp_chk["remote_worker_id"] == wid:
                    raise ValueError(
                        f"Responsibility '{resp_chk['name']}' is already owned by remote worker '{worker_chk['name']}'"
                    )
                need_fence_prior_remote = True

        if need_fence_prior_remote:
            self.reclaim_responsibility_local(caller, resp_id, reason=f"retarget_to_{wid[:8]}")

        run_ids_to_cancel: list[str] = []
        with self.store.transaction() as db:
            resp = db.execute(
                "SELECT * FROM responsibilities WHERE id=? AND user_id=?",
                (resp_id, caller.user_id),
            ).fetchone()
            if resp is None:
                raise KeyError("Responsibility not found")
            if resp["state"] in ("completed", "stopped", "failed"):
                raise ValueError(f"Responsibility '{resp['name']}' is {resp['state']!r} and cannot be moved to a remote worker")

            stamp = now()
            # Cancel all local scheduled/processing wakeups and active local runs BEFORE dispatching remotely!
            db.execute(
                "UPDATE agent_wakeups SET state='cancelled', updated_at=? WHERE responsibility_id=? AND state IN ('scheduled','processing')",
                (stamp, resp_id),
            )
            db.execute(
                "UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE job_id=? AND capability='agent.run'",
                (stamp, resp_id),
            )
            open_local_runs = db.execute(
                "SELECT id, grant_id, tool_grant_id FROM agent_runs WHERE responsibility_id=? AND status IN ('queued','leased','running','waiting_input')",
                (resp_id,),
            ).fetchall()
            for ar in open_local_runs:
                run_ids_to_cancel.append(ar["id"])
                for lgid in (ar["grant_id"], ar["tool_grant_id"]):
                    if lgid:
                        db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, lgid))
                db.execute(
                    """UPDATE agent_runs SET status='cancelled', error_kind='handed_off_remote',
                       error='Checkpointed for manual transfer to remote worker', updated_at=?, ended_at=?
                       WHERE id=?""",
                    (stamp, stamp, ar["id"]),
                )

            db.execute(
                """UPDATE responsibilities
                   SET state='waiting', next_action='Pending remote handoff acknowledgement',
                       next_action_reason='Uploading approved snapshot and awaiting remote worker acknowledgement',
                       updated_at=?
                   WHERE id=?""",
                (stamp, resp_id),
            )
            resp_snap = dict(resp)

        if self.agents is not None:
            for rid in run_ids_to_cancel:
                try:
                    self.agents._signal_cancel_run(rid)
                except Exception:  # noqa: BLE001
                    pass

        try:
            if request.snapshot_id is not None and request.expected_manifest_sha256 is not None:
                with self.store.lock:
                    s_row = self.store.db.execute(
                        "SELECT * FROM remote_snapshots WHERE id=? AND user_id=?",
                        (str(request.snapshot_id), caller.user_id),
                    ).fetchone()
                    if s_row is None:
                        raise KeyError("Snapshot not found")
                    snap_view = self._snapshot_view(s_row)
            else:
                snap_view = self.preview_snapshot(
                    caller,
                    RemoteSnapshotPreviewRequest(
                        idempotency_key=f"{request.idempotency_key[:100]}_snap",
                        worker_id=request.worker_id,
                        objective=resp_snap["objective"],
                        session_id=resp_snap["session_id"],
                        responsibility_id=request.responsibility_id,
                        project_id=resp_snap["project_id"],
                        folder_id=resp_snap["folder_id"],
                    ),
                )

            local_to_remote_tools: dict[str, list[str]] = {
                "files.read": ["workspace.read"],
                "files.search": ["workspace.list", "workspace.search"],
                "files.write": ["workspace.write"],
                "shell.inspect": ["command.run"],
                "shell.run": ["command.run"],
            }
            mapped_tools: list[str] = []
            for t in json.loads(resp_snap["allowed_tools_json"] or "[]"):
                if t in SUPPORTED_TOOLS:
                    mapped_tools.append(t)
                elif t in local_to_remote_tools:
                    mapped_tools.extend(local_to_remote_tools[t])
            dedup_tools = list(dict.fromkeys(mapped_tools))
            allowed_tools = dedup_tools if request.allow_remote_tools else []
            limits = json.loads(resp_snap["limits_json"] or "{}")
            max_sec_budget = int(limits.get("max_seconds_per_run") or limits.get("max_wall_time_sec") or 300)
            trig = json.loads(resp_snap["trigger_config_json"] or "{}")
            wakeup_sec = int(trig["interval_seconds"]) if trig.get("interval_seconds") else None
            checkpoint_data = json.loads(resp_snap["checkpoint_json"] or "{}")

            grant_view = self.create_grant(
                caller,
                RemoteGrantCreateRequest(
                    idempotency_key=f"{request.idempotency_key[:100]}_grnt",
                    worker_id=request.worker_id,
                    scope_type="responsibility",
                    scope_id=resp_id,
                    session_id=resp_snap["session_id"],
                    project_id=resp_snap["project_id"],
                    folder_id=resp_snap["folder_id"],
                    allow_remote_inference=request.allow_remote_inference,
                    allow_remote_tools=request.allow_remote_tools,
                    allowed_tools=allowed_tools,
                    approved_manifest_sha256=snap_view["manifest_sha256"],
                    max_runs=max(1, min(200, int(limits.get("max_runs", 8)))),
                    max_steps=max(1, min(64, int(limits.get("max_steps_per_run", 8)))),
                    max_seconds=max(5, min(86400, max_sec_budget)),
                    lease_seconds=request.lease_seconds,
                ),
            )

            disp_view = self.dispatch_job(
                caller,
                RemoteDispatchCreateRequest(
                    idempotency_key=f"{request.idempotency_key[:100]}_disp",
                    worker_id=request.worker_id,
                    snapshot_id=snap_view["snapshot_id"],
                    expected_manifest_sha256=snap_view["manifest_sha256"],
                    expected_snapshot_sha256=snap_view["snapshot_sha256"],
                    grant_id=grant_view["grant_id"],
                    logical_task_id=f"resp:{resp_id}",
                    session_id=resp_snap["session_id"],
                    responsibility_id=request.responsibility_id,
                    kind="agent_handoff",
                    objective=resp_snap["objective"],
                    allowed_tools=allowed_tools,
                    allow_remote_inference=request.allow_remote_inference,
                    allow_remote_tools=request.allow_remote_tools,
                    max_steps=max(1, min(64, int(limits.get("max_steps_per_run", 8)))),
                    max_seconds=max(5, min(86400, max_sec_budget)),
                    lease_seconds=request.lease_seconds,
                    wakeup_interval_seconds=wakeup_sec,
                ),
                initial_checkpoint=checkpoint_data,
            )
        except Exception as exc:
            err_stamp = now()
            safe_handoff_err = redact_secrets(str(exc))[:360] or "Remote handoff failed before acknowledgement"
            with self.store.transaction() as db_err:
                db_err.execute(
                    """UPDATE remote_task_fences
                       SET owner_location='reclaimed_local', updated_at=?
                       WHERE logical_task_id=? AND owner_location='local_pending_ack'""",
                    (err_stamp, f"resp:{resp_id}"),
                )
                db_err.execute(
                    """UPDATE responsibilities SET
                       execution_target='local', remote_worker_id=NULL, remote_grant_id=NULL, remote_dispatch_id=NULL,
                       state=CASE WHEN state IN ('completed','stopped') THEN state ELSE 'needs_input' END,
                       next_action='Inspect failed remote handoff or start locally',
                       next_action_reason=?,
                       last_error=?,
                       updated_at=?
                       WHERE id=?""",
                    (safe_handoff_err, safe_handoff_err[:500], err_stamp, resp_id),
                )
            raise

        stamp = now()
        with self.store.transaction() as db:
            if disp_view["submission_state"] == "acknowledged":
                db.execute(
                    """UPDATE responsibilities SET
                       execution_target='remote_worker', remote_worker_id=?, remote_grant_id=?, remote_dispatch_id=?,
                       state='active', started_at=COALESCE(started_at, ?),
                       next_action='Executing on remote worker',
                       next_action_reason=?, last_error=NULL, updated_at=?
                       WHERE id=?""",
                    (
                        wid,
                        grant_view["grant_id"],
                        disp_view["dispatch_id"],
                        stamp,
                        f"Ownership transferred to remote worker (fence #{disp_view['fencing_token']}); continues while laptop is off"[:400],
                        stamp,
                        resp_id,
                    ),
                )
                self.store.event(
                    db,
                    session_id=resp_snap["session_id"],
                    job_id=None,
                    kind="agent.moved_remote",
                    data={
                        "responsibility_id": resp_id,
                        "worker_id": wid,
                        "dispatch_id": disp_view["dispatch_id"],
                        "fencing_token": disp_view["fencing_token"],
                    },
                )
            else:
                db.execute(
                    """UPDATE responsibilities SET
                       remote_worker_id=?, remote_grant_id=?, remote_dispatch_id=?,
                       state='needs_input',
                       next_action='Reconcile remote handoff',
                       next_action_reason='Remote acknowledgement timed out; reconcile handoff before resuming so local and remote never split-brain',
                       last_error='Remote worker acknowledgement uncertain',
                       updated_at=?
                       WHERE id=?""",
                    (wid, grant_view["grant_id"], disp_view["dispatch_id"], stamp, resp_id),
                )
        return disp_view

    def reclaim_responsibility_local(self, caller: Caller, responsibility_id: str, *, reason: str = "reclaimed_local") -> int:
        """Advance monotonic `fencing_token` to reclaim execution ownership locally and fence out any remote worker job."""
        self._require_direct_owner(caller)
        logical_task_id = f"resp:{responsibility_id}"
        worker_id_to_fence: str | None = None
        with self.store.transaction() as db:
            resp = db.execute(
                "SELECT * FROM responsibilities WHERE id=? AND user_id=?",
                (responsibility_id, caller.user_id),
            ).fetchone()
            if resp is None:
                raise KeyError("Responsibility not found")
            stamp = now()
            fence_row = db.execute(
                "SELECT current_fencing_token FROM remote_task_fences WHERE logical_task_id=?",
                (logical_task_id,),
            ).fetchone()
            new_token = (int(fence_row["current_fencing_token"]) + 1) if fence_row else 1
            db.execute(
                """INSERT INTO remote_task_fences(logical_task_id, user_id, current_fencing_token, owner_location, updated_at)
                   VALUES (?, ?, ?, 'reclaimed_local', ?)
                   ON CONFLICT(logical_task_id) DO UPDATE SET
                     current_fencing_token=excluded.current_fencing_token,
                     owner_location='reclaimed_local',
                     updated_at=excluded.updated_at""",
                (logical_task_id, caller.user_id, new_token, stamp),
            )
            if resp["remote_grant_id"]:
                db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, resp["remote_grant_id"]))
                db.execute(
                    "UPDATE remote_grants SET revoked_at=?, revoke_reason=? WHERE id=?",
                    (stamp, reason[:200], resp["remote_grant_id"]),
                )
            fenced_disp_id = str(resp["remote_dispatch_id"]) if resp["remote_dispatch_id"] else None
            if fenced_disp_id:
                db.execute(
                    """UPDATE remote_dispatches SET
                       owner_location='reclaimed_local',
                       cancel_state=CASE
                         WHEN remote_status IN ('succeeded','failed','cancelled','lease_expired') THEN cancel_state
                         ELSE 'cancel_requested_pending_ack'
                       END,
                       updated_at=?
                       WHERE id=?""",
                    (stamp, fenced_disp_id),
                )
            worker_id_to_fence = resp["remote_worker_id"]
            db.execute(
                """UPDATE responsibilities SET
                   execution_target='local', remote_worker_id=NULL, remote_grant_id=NULL, remote_dispatch_id=NULL,
                   state=CASE WHEN state IN ('completed','stopped') THEN state ELSE 'paused' END,
                   next_action='Reclaimed to local laptop',
                   next_action_reason=?, updated_at=?
                   WHERE id=?""",
                (f"Reclaimed locally with fencing token #{new_token}"[:400], stamp, responsibility_id),
            )
            self.store.event(
                db,
                session_id=resp["session_id"],
                job_id=None,
                kind="agent.reclaimed_local",
                data={"responsibility_id": responsibility_id, "fencing_token": new_token},
            )

        if worker_id_to_fence and self.store.setting("source_access") != "strict_local":
            try:
                snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id_to_fence)
                if snap.get("worker_instance_id"):
                    with self._net_lock:
                        fence_ack = self._invoke_rpc(
                            snap,
                            "advance_fence",
                            {"logical_task_id": logical_task_id, "fencing_token": new_token, "reason": reason},
                            timeout=10.0,
                        )
                    if fenced_disp_id and isinstance(fence_ack, dict):
                        ack_stamp = now()
                        with self.store.transaction() as db_ack:
                            db_ack.execute(
                                """UPDATE remote_dispatches SET
                                   submission_state=CASE
                                     WHEN submission_state IN ('intent_committed','ack_uncertain') THEN 'rejected'
                                     ELSE submission_state
                                   END,
                                   remote_status=CASE
                                     WHEN remote_status IN ('succeeded','failed','cancelled','lease_expired') THEN remote_status
                                     ELSE 'cancelled'
                                   END,
                                   cancel_state=CASE
                                     WHEN remote_status IN ('succeeded','failed','lease_expired') THEN cancel_state
                                     ELSE 'confirmed_cancelled'
                                   END,
                                   error_kind=COALESCE(error_kind, 'fenced_out'),
                                   error=COALESCE(error, 'Reclaimed locally under higher fencing token'),
                                   ended_at=COALESCE(ended_at, ?),
                                   updated_at=?
                                   WHERE id=?""",
                                (ack_stamp, ack_stamp, fenced_disp_id),
                            )
            except Exception:  # noqa: BLE001
                pass
        return new_token

    def revoke_all_remote_grants(self, db, user_id: str, *, reason: str = "mode_local") -> tuple[list[str], int]:
        """Revoke all active remote worker grants and return `(revoked_grant_ids, outstanding_remote_dispatches)`."""
        stamp = now()
        rows = db.execute(
            "SELECT id FROM remote_grants WHERE user_id=? AND revoked_at IS NULL",
            (user_id,),
        ).fetchall()
        revoked: list[str] = []
        for r in rows:
            gid = r["id"]
            db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, gid))
            db.execute("UPDATE remote_grants SET revoked_at=?, revoke_reason=? WHERE id=?", (stamp, reason[:200], gid))
            revoked.append(gid)
        outstanding = db.execute(
            """SELECT count(*) FROM remote_dispatches
               WHERE user_id=? AND remote_status IN ('queued','leased','running','waiting_input','checkpointed','needs_reconciliation')""",
            (user_id,),
        ).fetchone()[0]
        return revoked, int(outstanding)

    # ----- B704: Lease Expiry, Deletion Propagation, Resumable Sync, Conflicts & Cancellation -----
    @staticmethod
    def _is_iso_expired(lease_expires_at: str | None, now_dt: datetime) -> bool:
        if not lease_expires_at:
            return False
        try:
            exp_dt = datetime.fromisoformat(str(lease_expires_at).replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            return False
        return exp_dt <= now_dt

    def _refresh_expired_leases(self, db, user_id: str) -> int:
        now_dt = datetime.now(timezone.utc)
        stamp = now_dt.isoformat()
        rows = db.execute(
            """SELECT * FROM remote_dispatches
               WHERE user_id=?
                 AND remote_status IN ('queued','leased','running','waiting_input','checkpointed')
                 AND lease_expires_at IS NOT NULL""",
            (user_id,),
        ).fetchall()
        expired_count = 0
        for row in rows:
            if not self._is_iso_expired(row["lease_expires_at"], now_dt):
                continue
            disp_id = row["id"]
            new_cancel = "lease_expired" if row["cancel_state"] == "cancel_requested_pending_ack" else row["cancel_state"]
            new_owner = "reclaimed_local" if row["owner_location"] == "reclaimed_local" else "settled"
            db.execute(
                """UPDATE remote_dispatches SET
                   remote_status='lease_expired', cancel_state=?, owner_location=?,
                   error_kind=COALESCE(error_kind, 'lease_expired'),
                   error=COALESCE(error, ?),
                   updated_at=?, ended_at=COALESCE(ended_at, ?)
                   WHERE id=?""",
                (
                    new_cancel,
                    new_owner,
                    f"Execution lease expired at {row['lease_expires_at']}",
                    stamp,
                    stamp,
                    disp_id,
                ),
            )
            if row["grant_id"]:
                db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, row["grant_id"]))
                db.execute(
                    "UPDATE remote_grants SET revoked_at=COALESCE(revoked_at,?), revoke_reason=COALESCE(revoke_reason,'lease_expired') WHERE id=?",
                    (stamp, row["grant_id"]),
                )
            if row["responsibility_id"]:
                db.execute(
                    """UPDATE responsibilities SET
                       state=CASE WHEN state IN ('completed','stopped') THEN state ELSE 'needs_input' END,
                       next_action='Renew remote lease or reclaim locally',
                       next_action_reason='Remote worker execution lease expired',
                       last_error='Remote worker execution lease expired',
                       updated_at=?
                       WHERE id=? AND execution_target='remote_worker' AND remote_dispatch_id=?""",
                    (stamp, row["responsibility_id"], disp_id),
                )
            self._emit_worker_event(
                db,
                session_id=row["session_id"],
                kind="worker.lease_expired",
                data={
                    "dispatch_id": disp_id,
                    "worker_id": row["worker_id"],
                    "lease_expires_at": row["lease_expires_at"],
                    "cancel_state": new_cancel,
                },
            )
            expired_count += 1
        return expired_count

    def _refresh_expired_leases_if_needed(self, user_id: str) -> int:
        now_dt = datetime.now(timezone.utc)
        needs_write = False
        with self.store.lock:
            rows = self.store.db.execute(
                """SELECT lease_expires_at FROM remote_dispatches
                   WHERE user_id=?
                     AND remote_status IN ('queued','leased','running','waiting_input','checkpointed')
                     AND lease_expires_at IS NOT NULL""",
                (user_id,),
            ).fetchall()
            for r in rows:
                if self._is_iso_expired(r["lease_expires_at"], now_dt):
                    needs_write = True
                    break
        if not needs_write:
            return 0
        with self.store.transaction() as db:
            return self._refresh_expired_leases(db, user_id)

    def remote_copies_state(self, db, user_id: str) -> str:
        """Truthful `DataOverview.remote_copies` state (`none` | `active` | `pending_deletion_ack`)."""
        pending_del = db.execute(
            """SELECT 1 FROM remote_deletion_queue dq
               JOIN deletion_records dr ON dr.id=dq.deletion_id
               WHERE dr.user_id=? AND dq.state='pending' LIMIT 1""",
            (user_id,),
        ).fetchone()
        if pending_del is not None:
            return "pending_deletion_ack"
        active_copy = db.execute(
            """SELECT 1 FROM remote_dispatches
               WHERE user_id=? AND submission_state IN ('acknowledged','ack_uncertain') LIMIT 1""",
            (user_id,),
        ).fetchone()
        if active_copy is not None:
            return "active"
        return "none"

    def _resolve_local_folder_root(self, db, *, project_id: str | None, folder_id: str | None) -> Path | None:
        eff_proj = project_id
        eff_fold = folder_id
        if eff_proj and not eff_fold:
            root_f = db.execute(
                "SELECT id FROM folders WHERE project_id=? AND relative_path IN ('', '.') AND retired_at IS NULL ORDER BY rowid DESC LIMIT 1",
                (eff_proj,),
            ).fetchone()
            if root_f is not None:
                eff_fold = root_f["id"]
        if not eff_fold:
            return None
        try:
            scope = folder_scope(db, self.store, eff_fold)
            return Path(scope["folder_path"])
        except ScopeError:
            return None

    @staticmethod
    def _validate_workspace_rel_path(rel_path: str) -> PurePosixPath:
        norm = (rel_path or "").strip().replace("\\", "/")
        if not norm or norm.startswith("/"):
            raise ValueError(f"Unsafe workspace relative path {rel_path!r}")
        pure = PurePosixPath(norm)
        parts = pure.parts
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise ValueError(f"Unsafe workspace relative path {rel_path!r}")
        if parts[-1] == ".session" or ".git" in parts:
            raise ValueError(f"Protected workspace metadata path {rel_path!r} cannot be modified by remote changesets")
        return pure

    @classmethod
    def _read_local_file_sha256(cls, folder_root: Path | None, rel_path: str) -> str | None:
        if folder_root is None or not folder_root.is_dir() or folder_root.is_symlink():
            return None
        try:
            pure = cls._validate_workspace_rel_path(rel_path)
        except ValueError:
            return None
        cur = folder_root
        for part in pure.parts[:-1]:
            cur = cur / part
            if cur.is_symlink() or not cur.is_dir():
                return None
        target = cur / pure.parts[-1]
        if target.is_symlink() or not target.is_file():
            return None
        try:
            return hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError:
            return None

    @classmethod
    def _atomic_write_local_workspace_file(cls, folder_root: Path, rel_path: str, raw: bytes) -> None:
        if not folder_root.exists() or not folder_root.is_dir() or folder_root.is_symlink():
            raise ValueError("Registered workspace folder is unavailable or is a symlink")
        pure = cls._validate_workspace_rel_path(rel_path)
        cur = folder_root
        for part in pure.parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                raise PolicyDenied(f"Refusing to traverse symlink directory {cur.name!r}")
            if not cur.exists():
                cur.mkdir(mode=0o755)
            elif not cur.is_dir():
                raise ValueError(f"Parent path {cur.name!r} is not a directory")
        target = cur / pure.parts[-1]
        if target.is_symlink():
            raise PolicyDenied(f"Refusing to overwrite symlink {rel_path!r}")
        file_mode = 0o644
        if target.exists():
            st = target.stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Target {rel_path!r} is not a regular file")
            file_mode = stat.S_IMODE(st.st_mode) or 0o644
        tmp_path = cur / f".fyp-write-{identifier()}.tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, file_mode)
        try:
            view = memoryview(raw)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            tmp_path.unlink(missing_ok=True)
            raise
        os.close(fd)
        os.replace(tmp_path, target)

    def flush_pending_deletions(
        self,
        *,
        user_id: str,
        worker_id: str | None = None,
        deletion_id: str | None = None,
    ) -> int:
        """Deliver queued content-free deletion tombstones (`A22`) to reachable workers and record worker purge acks."""
        if self.store.setting("source_access") == "strict_local":
            return 0
        sql = """SELECT dq.*, dr.user_id AS owner_user_id
                 FROM remote_deletion_queue dq
                 JOIN deletion_records dr ON dr.id=dq.deletion_id
                 WHERE dr.user_id=? AND dq.state='pending'"""
        params: list[Any] = [user_id]
        if worker_id is not None:
            sql += " AND dq.worker_id=?"
            params.append(worker_id)
        if deletion_id is not None:
            sql += " AND dq.deletion_id=?"
            params.append(deletion_id)
        sql += " ORDER BY dq.created_at ASC"
        with self.store.lock:
            pending_rows = [dict(r) for r in self.store.db.execute(sql, tuple(params)).fetchall()]

        acked_count = 0
        for q_row in pending_rows:
            q_id = q_row["id"]
            q_wid = q_row["worker_id"]
            q_del_id = q_row["deletion_id"]
            try:
                parsed_payload = json.loads(q_row["dispatch_ids_json"] or "[]")
            except json.JSONDecodeError:
                parsed_payload = []
            if isinstance(parsed_payload, dict):
                disp_ids = [str(x) for x in (parsed_payload.get("dispatch_ids") or []) if str(x)]
                snap_ids = [str(x) for x in (parsed_payload.get("snapshot_ids") or []) if str(x)]
            elif isinstance(parsed_payload, list):
                disp_ids = [str(x) for x in parsed_payload if str(x)]
                snap_ids = []
            else:
                disp_ids, snap_ids = [], []

            try:
                w_snap = self._snapshot_worker_for_rpc(user_id, q_wid)
            except Exception:  # noqa: BLE001
                continue
            if not w_snap.get("worker_instance_id") or w_snap.get("status") in ("revoked", "impostor_detected"):
                continue

            try:
                with self._net_lock:
                    resp = self._invoke_rpc(
                        w_snap,
                        "purge_deleted",
                        {
                            "deletion_id": q_del_id,
                            "dispatch_ids": disp_ids,
                            "snapshot_ids": snap_ids,
                        },
                        timeout=20.0,
                    )
            except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
                try:
                    self._record_rpc_failure(q_wid, exc)
                except Exception:  # noqa: BLE001
                    pass
                continue

            res = resp.get("result") or {}
            if not bool(res.get("purged")) or str(res.get("deletion_id") or "") != q_del_id:
                continue

            stamp = now()
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE remote_deletion_queue SET state='acknowledged', acked_at=? WHERE id=?",
                    (stamp, q_id),
                )
                remaining = db.execute(
                    "SELECT count(*) FROM remote_deletion_queue WHERE deletion_id=? AND state='pending'",
                    (q_del_id,),
                ).fetchone()[0]
                if int(remaining) == 0:
                    db.execute(
                        "UPDATE deletion_records SET remote_sync_state='acknowledged' WHERE id=?",
                        (q_del_id,),
                    )
                db.execute(
                    "UPDATE remote_workers SET status='enrolled', last_seen_at=?, last_error_kind=NULL, last_error=NULL, updated_at=? WHERE id=? AND status != 'revoked'",
                    (stamp, stamp, q_wid),
                )
                self._emit_worker_event(
                    db,
                    session_id=None,
                    kind="worker.deletion_acknowledged",
                    data={
                        "deletion_id": q_del_id,
                        "worker_id": q_wid,
                        "wiped_dispatches": len(res.get("wiped_dispatch_ids") or disp_ids),
                        "wiped_snapshots": len(res.get("wiped_snapshot_ids") or snap_ids),
                    },
                )
            acked_count += 1
        return acked_count

    def _settle_pending_cancellations_for_worker(self, *, user_id: str, worker_id: str, w_snap: dict[str, Any]) -> int:
        with self.store.lock:
            pending_cancels = [
                dict(r)
                for r in self.store.db.execute(
                    """SELECT * FROM remote_dispatches
                       WHERE user_id=? AND worker_id=?
                         AND cancel_state='cancel_requested_pending_ack'
                         AND remote_status NOT IN ('succeeded','failed','cancelled','lease_expired')""",
                    (user_id, worker_id),
                ).fetchall()
            ]
        confirmed = 0
        for row in pending_cancels:
            disp_id = row["id"]
            try:
                with self._net_lock:
                    resp = self._invoke_rpc(
                        w_snap,
                        "cancel_job",
                        {"dispatch_id": disp_id, "reason": "pending_cancel_reconciliation"},
                        timeout=15.0,
                    )
            except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError):
                continue
            res = resp.get("result") or {}
            rem_status = str(res.get("remote_status") or ("cancelled" if not res.get("found") else "cancelled"))
            stamp = now()
            with self.store.transaction() as db:
                if rem_status == "cancelled" or not bool(res.get("found", True)):
                    db.execute(
                        """UPDATE remote_dispatches SET
                           remote_status='cancelled', cancel_state='confirmed_cancelled',
                           owner_location=CASE WHEN owner_location='reclaimed_local' THEN 'reclaimed_local' ELSE 'settled' END,
                           error_kind=COALESCE(error_kind,'cancelled'),
                           error=COALESCE(error,'Confirmed cancelled by remote worker'),
                           updated_at=?, ended_at=COALESCE(ended_at, ?)
                           WHERE id=?""",
                        (stamp, res.get("ended_at") or stamp, disp_id),
                    )
                    self._emit_worker_event(
                        db,
                        session_id=row["session_id"],
                        kind="worker.cancel_confirmed",
                        data={"dispatch_id": disp_id, "worker_id": worker_id},
                    )
                    confirmed += 1
                elif rem_status in ("succeeded", "failed", "lease_expired"):
                    new_cstate = "lease_expired" if rem_status == "lease_expired" else "none"
                    db.execute(
                        """UPDATE remote_dispatches SET
                           remote_status=?, cancel_state=?,
                           owner_location=CASE WHEN owner_location='reclaimed_local' THEN 'reclaimed_local' ELSE 'settled' END,
                           updated_at=?, ended_at=COALESCE(ended_at, ?)
                           WHERE id=?""",
                        (rem_status, new_cstate, stamp, res.get("ended_at") or stamp, disp_id),
                    )
        return confirmed

    def _settle_reclaimed_fences_for_worker(self, *, user_id: str, worker_id: str, w_snap: dict[str, Any]) -> int:
        with self.store.lock:
            reclaimed_rows = [
                dict(r)
                for r in self.store.db.execute(
                    """SELECT rd.id, rd.logical_task_id, rtf.current_fencing_token
                       FROM remote_dispatches rd
                       JOIN remote_task_fences rtf ON rtf.logical_task_id=rd.logical_task_id
                       WHERE rd.user_id=? AND rd.worker_id=?
                         AND rd.owner_location='reclaimed_local'
                         AND rd.remote_status NOT IN ('succeeded','failed','cancelled','lease_expired')""",
                    (user_id, worker_id),
                ).fetchall()
            ]
        settled = 0
        seen_logical: set[str] = set()
        for row in reclaimed_rows:
            ltid = str(row["logical_task_id"] or "").strip()
            ftok = int(row["current_fencing_token"] or 0)
            if not ltid or ftok < 1 or ltid in seen_logical:
                continue
            seen_logical.add(ltid)
            try:
                with self._net_lock:
                    self._invoke_rpc(
                        w_snap,
                        "advance_fence",
                        {"logical_task_id": ltid, "fencing_token": ftok, "reason": "reclaimed_local_sync"},
                        timeout=15.0,
                    )
                settled += 1
            except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError):
                continue
        return settled

    def sync_worker(
        self,
        caller: Caller,
        worker_id: str,
        request: WorkerActionRequest,
        *,
        force_from_cursor: int | None = None,
    ) -> dict[str, Any]:
        """Resumable event/artifact/changeset sync with replay deduplication, conflict detection (`A19`), and deletion flush (`A22`)."""
        from fyp_supervisor.projections import queue_session

        self._require_direct_owner(caller, worker_id=worker_id)
        self._require_not_strict_local(action="sync", worker_id=worker_id)
        self._refresh_expired_leases_if_needed(caller.user_id)

        with self.store.transaction() as db:
            w_row = db.execute(
                "SELECT * FROM remote_workers WHERE id=? AND user_id=?",
                (worker_id, caller.user_id),
            ).fetchone()
            if w_row is None:
                raise KeyError("Worker not found")
            if w_row["status"] == "revoked":
                raise PolicyDenied("Cannot sync a revoked worker")
            if not w_row["worker_instance_id"]:
                raise ValueError("Worker has not completed enrollment yet; enroll the worker before syncing")
            self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_sync",
                {"worker_id": worker_id},
            )

        deletions_acknowledged = self.flush_pending_deletions(user_id=caller.user_id, worker_id=worker_id)
        w_snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
        self._settle_reclaimed_fences_for_worker(
            user_id=caller.user_id,
            worker_id=worker_id,
            w_snap=w_snap,
        )
        cancellations_confirmed = self._settle_pending_cancellations_for_worker(
            user_id=caller.user_id,
            worker_id=worker_id,
            w_snap=w_snap,
        )

        meta_key = f"worker.sync_cursor.{worker_id}"
        with self.store.lock:
            meta_row = self.store.db.execute("SELECT value FROM metadata WHERE key=?", (meta_key,)).fetchone()
            meta_cursor = int(meta_row[0]) if meta_row and str(meta_row[0]).isdigit() else 0
            max_seq_row = self.store.db.execute(
                "SELECT COALESCE(MAX(remote_event_seq), 0) FROM remote_sync_events WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            saved_cursor = max(meta_cursor, int(max_seq_row[0] or 0))

        cursor = max(0, int(force_from_cursor)) if force_from_cursor is not None else saved_cursor
        events_imported = 0
        events_deduplicated = 0
        artifacts_imported = 0
        changesets_imported = 0
        conflicts_detected = 0

        last_sync_payload: dict[str, Any] = {"jobs": [], "artifacts": [], "changesets": []}
        touched_sessions: set[str] = set()

        for _ in range(200):
            try:
                with self._net_lock:
                    resp = self._invoke_rpc(
                        w_snap,
                        "sync_state",
                        {"after_event_seq": cursor, "limit": 50},
                        timeout=30.0,
                    )
            except PermissionError as exc:
                self._record_rpc_failure(worker_id, exc)
                raise PolicyDenied(redact_secrets(str(exc), self.credentials.known_secrets())[:300]) from exc
            except (ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
                self._record_rpc_failure(worker_id, exc)
                raise RuntimeError(redact_secrets(str(exc), self.credentials.known_secrets())[:300]) from exc

            batch = resp.get("result") or {}
            last_sync_payload = batch
            batch_events = list(batch.get("events") or [])
            next_cursor = int(batch.get("next_cursor") if batch.get("next_cursor") is not None else cursor)
            has_more = bool(batch.get("has_more"))

            stamp = now()
            with self.store.transaction() as db:
                tombstoned_targets = {
                    str(r[0])
                    for r in db.execute(
                        "SELECT target_id FROM deletion_records WHERE user_id=?",
                        (caller.user_id,),
                    ).fetchall()
                }
                for ev in batch_events:
                    rem_ev_id = str(ev.get("event_id") or "").strip()
                    rem_seq = int(ev.get("seq") or 0)
                    disp_id = str(ev.get("dispatch_id") or "").strip()
                    if not rem_ev_id:
                        continue
                    already = db.execute(
                        "SELECT 1 FROM remote_sync_events WHERE worker_id=? AND remote_event_id=?",
                        (worker_id, rem_ev_id),
                    ).fetchone()
                    if already is not None:
                        events_deduplicated += 1
                        continue
                    disp_row = db.execute(
                        "SELECT * FROM remote_dispatches WHERE id=? AND user_id=?",
                        (disp_id, caller.user_id),
                    ).fetchone()
                    local_ev_id: str | None = None
                    if disp_row is not None and disp_row["session_id"] not in tombstoned_targets:
                        sess_exists = db.execute(
                            "SELECT 1 FROM sessions WHERE id=? AND user_id=?",
                            (disp_row["session_id"], caller.user_id),
                        ).fetchone()
                        if sess_exists is not None:
                            ev_data = dict(ev.get("data") or {}) if isinstance(ev.get("data"), dict) else {}
                            ev_data.setdefault("dispatch_id", disp_id)
                            ev_data.setdefault("worker_id", worker_id)
                            ev_data["remote_event_id"] = rem_ev_id
                            ev_data["remote_created_at"] = str(ev.get("created_at") or stamp)
                            local_ev_id = self.store.event(
                                db,
                                session_id=disp_row["session_id"],
                                job_id=None,
                                kind=str(ev.get("kind") or "worker.event")[:120],
                                data=ev_data,
                            )
                            db.execute(
                                "UPDATE remote_dispatches SET remote_event_cursor=MAX(remote_event_cursor, ?), updated_at=? WHERE id=?",
                                (rem_seq, stamp, disp_id),
                            )
                            touched_sessions.add(disp_row["session_id"])
                            events_imported += 1
                    db.execute(
                        """INSERT INTO remote_sync_events(worker_id, remote_event_seq, remote_event_id, dispatch_id, local_event_id, imported_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (worker_id, rem_seq, rem_ev_id, disp_id or None, local_ev_id, stamp),
                    )

                new_saved_cursor = max(saved_cursor, next_cursor)
                saved_cursor = new_saved_cursor
                db.execute(
                    """INSERT INTO metadata(key, value) VALUES (?, ?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                    (meta_key, str(new_saved_cursor)),
                )
                db.execute(
                    "UPDATE remote_workers SET status='enrolled', last_seen_at=?, last_error_kind=NULL, last_error=NULL, updated_at=? WHERE id=? AND status != 'revoked'",
                    (stamp, stamp, worker_id),
                )

            if not has_more or next_cursor <= cursor:
                break
            cursor = next_cursor

        # Reconcile job statuses & checkpoints from worker snapshot
        jobs_list = list(last_sync_payload.get("jobs") or [])
        if jobs_list:
            stamp = now()
            with self.store.transaction() as db:
                tombstoned_targets = {
                    str(r[0])
                    for r in db.execute(
                        "SELECT target_id FROM deletion_records WHERE user_id=?",
                        (caller.user_id,),
                    ).fetchall()
                }
                for j in jobs_list:
                    disp_id = str(j.get("dispatch_id") or "").strip()
                    if not disp_id:
                        continue
                    disp_row = db.execute(
                        "SELECT * FROM remote_dispatches WHERE id=? AND user_id=? AND worker_id=?",
                        (disp_id, caller.user_id, worker_id),
                    ).fetchone()
                    if disp_row is None or disp_row["session_id"] in tombstoned_targets:
                        continue
                    w_status = str(j.get("status") or disp_row["remote_status"])
                    if w_status == "fenced_out":
                        w_status = "cancelled"
                    if w_status not in (
                        "queued",
                        "leased",
                        "running",
                        "waiting_input",
                        "checkpointed",
                        "succeeded",
                        "failed",
                        "cancelled",
                        "lease_expired",
                        "needs_reconciliation",
                    ):
                        w_status = disp_row["remote_status"]

                    local_cancel = disp_row["cancel_state"]
                    if w_status == "cancelled" and local_cancel == "cancel_requested_pending_ack":
                        local_cancel = "confirmed_cancelled"
                        cancellations_confirmed += 1
                    elif w_status == "cancelled" and str(j.get("cancel_state")) == "confirmed_cancelled":
                        local_cancel = "confirmed_cancelled"
                    elif w_status == "lease_expired" and local_cancel == "cancel_requested_pending_ack":
                        local_cancel = "lease_expired"

                    is_terminal = w_status in ("succeeded", "failed", "cancelled", "lease_expired")
                    if disp_row["owner_location"] == "reclaimed_local":
                        new_owner = "reclaimed_local"
                    elif is_terminal:
                        new_owner = "settled"
                    else:
                        new_owner = "remote_worker"

                    db.execute(
                        """UPDATE remote_dispatches SET
                           submission_state=CASE WHEN submission_state IN ('intent_committed','ack_uncertain') THEN 'acknowledged' ELSE submission_state END,
                           owner_location=?, remote_status=?, cancel_state=?,
                           lease_expires_at=COALESCE(?, lease_expires_at),
                           checkpoint_json=?, output_summary=?, missing_dependency=?,
                           error_kind=?, error=?, updated_at=?, ended_at=COALESCE(?, ended_at)
                           WHERE id=?""",
                        (
                            new_owner,
                            w_status,
                            local_cancel,
                            j.get("lease_expires_at"),
                            str(j.get("checkpoint_json") or disp_row["checkpoint_json"] or "{}"),
                            str(j.get("output_summary") or "")[:4000],
                            j.get("missing_dependency"),
                            j.get("error_kind"),
                            j.get("error"),
                            stamp,
                            j.get("ended_at") if is_terminal else None,
                            disp_id,
                        ),
                    )
                    if disp_row["responsibility_id"] and disp_row["owner_location"] != "reclaimed_local":
                        resp_row = db.execute(
                            "SELECT * FROM responsibilities WHERE id=? AND user_id=?",
                            (disp_row["responsibility_id"], caller.user_id),
                        ).fetchone()
                        if (
                            resp_row is not None
                            and resp_row["execution_target"] == "remote_worker"
                            and resp_row["remote_dispatch_id"] == disp_id
                        ):
                            try:
                                raw_ckpt = json.loads(str(j.get("checkpoint_json") or resp_row["checkpoint_json"] or "{}"))
                                if not isinstance(raw_ckpt, dict):
                                    raw_ckpt = {}
                            except json.JSONDecodeError:
                                raw_ckpt = {}
                            completed_indices = raw_ckpt.get("completed_step_indices")
                            step_val = int(
                                raw_ckpt.get("step")
                                if isinstance(raw_ckpt.get("step"), int)
                                else (len(completed_indices) if isinstance(completed_indices, list) else int(raw_ckpt.get("cycle_count") or 0))
                            )
                            tool_keys = [
                                str(x)[:120]
                                for x in (raw_ckpt.get("completed_tool_keys") or [f"remote_step:{idx}" for idx in (completed_indices if isinstance(completed_indices, list) else [])])
                            ][:64]
                            unresolved_deps = [
                                str(x)[:240]
                                for x in (raw_ckpt.get("unresolved_dependencies") or ([j["missing_dependency"]] if j.get("missing_dependency") else []))
                                if x
                            ][:32]
                            norm_ckpt_json = canonical_json(
                                {
                                    "version": 1,
                                    "step": max(0, step_val),
                                    "last_summary": str(j.get("output_summary") or raw_ckpt.get("last_summary") or "")[:4000],
                                    "unresolved_dependencies": unresolved_deps,
                                    "completed_tool_keys": tool_keys,
                                    "cursor_sha256": str(raw_ckpt["cursor_sha256"])[:64] if raw_ckpt.get("cursor_sha256") else None,
                                    "updated_at": stamp,
                                }
                            )
                            if w_status == "waiting_input":
                                dep_msg = str(j.get("missing_dependency") or j.get("error") or "Remote worker requires laptop-only resource or owner input")[:400]
                                db.execute(
                                    """UPDATE responsibilities SET
                                       state='needs_input', checkpoint_json=?,
                                       unresolved_dependencies_json=?,
                                       next_action='Provide missing dependency or reclaim locally',
                                       next_action_reason=?, last_error=?, updated_at=?
                                       WHERE id=?""",
                                    (
                                        norm_ckpt_json,
                                        canonical_json(unresolved_deps),
                                        dep_msg,
                                        dep_msg,
                                        stamp,
                                        resp_row["id"],
                                    ),
                                )
                            elif w_status == "checkpointed":
                                db.execute(
                                    """UPDATE responsibilities SET
                                       state='waiting', checkpoint_json=?,
                                       last_observation=?, last_obs_sha256=COALESCE(?, last_obs_sha256),
                                       runs_completed=MAX(runs_completed, ?),
                                       next_action='Scheduled on remote worker',
                                       next_action_reason='Remote wakeup cycle checkpointed cleanly',
                                       updated_at=?
                                       WHERE id=?""",
                                    (
                                        norm_ckpt_json,
                                        str(j.get("output_summary") or resp_row["last_observation"])[:2000],
                                        str(raw_ckpt["cursor_sha256"])[:64] if raw_ckpt.get("cursor_sha256") else None,
                                        int(raw_ckpt.get("cycle_count") or 0),
                                        stamp,
                                        resp_row["id"],
                                    ),
                                )
                            elif w_status == "succeeded":
                                db.execute(
                                    """UPDATE responsibilities SET
                                       state='completed', checkpoint_json=?,
                                       last_observation=?, last_obs_sha256=COALESCE(?, last_obs_sha256),
                                       runs_completed=MAX(runs_completed, ?),
                                       next_action='Completed on remote worker',
                                       next_action_reason=?, updated_at=?
                                       WHERE id=?""",
                                    (
                                        norm_ckpt_json,
                                        str(j.get("output_summary") or "")[:2000],
                                        str(raw_ckpt["cursor_sha256"])[:64] if raw_ckpt.get("cursor_sha256") else None,
                                        max(1, int(raw_ckpt.get("cycle_count") or 1)),
                                        str(j.get("output_summary") or "Completed on remote worker")[:400],
                                        stamp,
                                        resp_row["id"],
                                    ),
                                )
                            elif w_status in ("failed", "lease_expired"):
                                err_txt = str(j.get("error") or f"Remote execution ended with {w_status}")[:400]
                                db.execute(
                                    """UPDATE responsibilities SET
                                       state='needs_input', checkpoint_json=?,
                                       next_action='Inspect remote worker failure or reclaim locally',
                                       next_action_reason=?, last_error=?, updated_at=?
                                       WHERE id=?""",
                                    (
                                        norm_ckpt_json,
                                        err_txt,
                                        err_txt,
                                        stamp,
                                        resp_row["id"],
                                    ),
                                )

        # Fetch and verify new remote artifacts (`fetch_artifact` outside DB lock, SHA-256 verified)
        artifacts_meta = list(last_sync_payload.get("artifacts") or [])
        for art in artifacts_meta:
            rem_art_id = str(art.get("artifact_id") or "").strip()
            disp_id = str(art.get("dispatch_id") or "").strip()
            if not rem_art_id or not disp_id:
                continue
            with self.store.lock:
                already_art = self.store.db.execute(
                    "SELECT 1 FROM remote_artifacts WHERE worker_id=? AND remote_artifact_id=?",
                    (worker_id, rem_art_id),
                ).fetchone()
                if already_art is not None:
                    continue
                disp_row = self.store.db.execute(
                    "SELECT * FROM remote_dispatches WHERE id=? AND user_id=? AND worker_id=?",
                    (disp_id, caller.user_id, worker_id),
                ).fetchone()
                if disp_row is None:
                    continue
                tomb = self.store.db.execute(
                    "SELECT 1 FROM deletion_records WHERE user_id=? AND target_id=?",
                    (caller.user_id, disp_row["session_id"]),
                ).fetchone()
                sess_ok = self.store.db.execute(
                    "SELECT 1 FROM sessions WHERE id=? AND user_id=?",
                    (disp_row["session_id"], caller.user_id),
                ).fetchone()
                if tomb is not None or sess_ok is None:
                    continue
                disp_snap = dict(disp_row)

            try:
                with self._net_lock:
                    art_resp = self._invoke_rpc(
                        w_snap,
                        "fetch_artifact",
                        {"artifact_id": rem_art_id},
                        timeout=30.0,
                    )
            except PermissionError as exc:
                self._record_rpc_failure(worker_id, exc)
                raise PolicyDenied(redact_secrets(str(exc), self.credentials.known_secrets())[:300]) from exc
            except (ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
                self._record_rpc_failure(worker_id, exc)
                raise RuntimeError(redact_secrets(str(exc), self.credentials.known_secrets())[:300]) from exc
            art_res = art_resp.get("result") or {}
            raw_bytes = base64.b64decode(str(art_res.get("content_b64") or "").encode("ascii"), validate=True)
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            expected_sha = str(art.get("sha256") or art_res.get("sha256") or "").lower()
            if not expected_sha or actual_sha != expected_sha:
                raise ValueError(f"Synced remote artifact {rem_art_id!r} failed SHA-256 verification")

            try:
                clean_rel_name = normalize_relative_name(str(art_res.get("relative_name") or art.get("relative_name") or "artifact.txt"))
            except ValueError:
                clean_rel_name = f"remote-artifact-{rem_art_id[:12]}.txt"

            local_art_id = identifier()
            art_dir = self._tmp_dir / "artifacts" / re.sub(r"[^a-zA-Z0-9_-]", "_", disp_id)[:80]
            art_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            local_storage_path = art_dir / f"{local_art_id}_{Path(clean_rel_name).name}"
            fd_a = os.open(local_storage_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd_a, raw_bytes)
                os.fsync(fd_a)
            finally:
                os.close(fd_a)

            media_type = str(art_res.get("media_type") or art.get("media_type") or "text/plain")[:120]
            utf8_text: str | None = None
            if len(raw_bytes) <= 256 * 1024 and b"\x00" not in raw_bytes:
                try:
                    decoded = raw_bytes.decode("utf-8")
                    if decoded.encode("utf-8") == raw_bytes:
                        utf8_text = decoded
                except UnicodeDecodeError:
                    utf8_text = None

            stamp = now()
            with self.store.transaction() as db:
                # Re-check deduplication & session existence inside transaction
                if (
                    db.execute(
                        "SELECT 1 FROM remote_artifacts WHERE worker_id=? AND remote_artifact_id=?",
                        (worker_id, rem_art_id),
                    ).fetchone()
                    is not None
                    or db.execute(
                        "SELECT 1 FROM sessions WHERE id=? AND user_id=?",
                        (disp_snap["session_id"], caller.user_id),
                    ).fetchone()
                    is None
                ):
                    _zero_and_unlink(local_storage_path)
                    continue

                ev_payload: dict[str, Any] = {
                    "artifact_id": local_art_id,
                    "remote_artifact_id": rem_art_id,
                    "dispatch_id": disp_id,
                    "worker_id": worker_id,
                    "relative_name": clean_rel_name,
                    "sha256": actual_sha,
                    "byte_size": len(raw_bytes),
                    "record_source": "remote_worker",
                }
                if utf8_text is not None:
                    ev_payload["content"] = utf8_text
                ev_id = self.store.event(
                    db,
                    session_id=disp_snap["session_id"],
                    job_id=None,
                    kind="worker.artifact_synced",
                    data=ev_payload,
                )
                db.execute(
                    """INSERT INTO remote_artifacts(
                       id, dispatch_id, worker_id, session_id, remote_artifact_id,
                       relative_name, sha256, byte_size, media_type, storage_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        local_art_id,
                        disp_id,
                        worker_id,
                        disp_snap["session_id"],
                        rem_art_id,
                        clean_rel_name,
                        actual_sha,
                        len(raw_bytes),
                        media_type,
                        str(local_storage_path),
                        stamp,
                    ),
                )
                if utf8_text is not None:
                    db.execute(
                        """INSERT INTO session_artifacts(
                           id, session_id, event_id, folder_id, relative_name,
                           sha256, byte_size, media_type, storage_location, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            local_art_id,
                            disp_snap["session_id"],
                            ev_id,
                            disp_snap["folder_id"],
                            clean_rel_name,
                            actual_sha,
                            len(raw_bytes),
                            media_type,
                            f"event:{ev_id}",
                            stamp,
                        ),
                    )
                touched_sessions.add(disp_snap["session_id"])
                artifacts_imported += 1

        # Import & conflict-check remote workspace changesets (`A19`: NEVER silently overwrite local edits)
        changesets_meta = list(last_sync_payload.get("changesets") or [])
        if changesets_meta:
            stamp = now()
            with self.store.transaction() as db:
                tombstoned_targets = {
                    str(r[0])
                    for r in db.execute(
                        "SELECT target_id FROM deletion_records WHERE user_id=?",
                        (caller.user_id,),
                    ).fetchall()
                }
                for cs in changesets_meta:
                    rem_cs_id = str(cs.get("changeset_id") or "").strip()
                    disp_id = str(cs.get("dispatch_id") or "").strip()
                    rel_path = str(cs.get("relative_path") or "").strip()
                    if not rem_cs_id or not disp_id or not rel_path:
                        continue
                    disp_row = db.execute(
                        "SELECT * FROM remote_dispatches WHERE id=? AND user_id=? AND worker_id=?",
                        (disp_id, caller.user_id, worker_id),
                    ).fetchone()
                    if disp_row is None or disp_row["session_id"] in tombstoned_targets:
                        continue
                    if (
                        db.execute(
                            "SELECT 1 FROM sessions WHERE id=? AND user_id=?",
                            (disp_row["session_id"], caller.user_id),
                        ).fetchone()
                        is None
                    ):
                        continue

                    folder_root = self._resolve_local_folder_root(
                        db,
                        project_id=disp_row["project_id"],
                        folder_id=disp_row["folder_id"],
                    )
                    local_cur_sha = self._read_local_file_sha256(folder_root, rel_path)
                    base_sha = cs.get("base_sha256")
                    rem_after_sha = str(cs.get("remote_after_sha256") or "").lower()
                    after_content = str(cs.get("after_content") or "")
                    if hashlib.sha256(after_content.encode("utf-8")).hexdigest() != rem_after_sha:
                        raise ValueError(f"Synced remote changeset {rem_cs_id!r} failed SHA-256 verification")

                    is_conflict = (local_cur_sha != base_sha) and (local_cur_sha != rem_after_sha)
                    conflict_status = "conflict_local_modified" if is_conflict else "clean"

                    existing_cs = db.execute(
                        "SELECT * FROM remote_changesets WHERE worker_id=? AND remote_changeset_id=?",
                        (worker_id, rem_cs_id),
                    ).fetchone()
                    if existing_cs is not None:
                        if existing_cs["resolution_state"] == "pending_review":
                            prev_conflict = existing_cs["conflict_status"]
                            db.execute(
                                "UPDATE remote_changesets SET local_current_sha256=?, conflict_status=? WHERE id=?",
                                (local_cur_sha, conflict_status, existing_cs["id"]),
                            )
                            if conflict_status == "conflict_local_modified" and prev_conflict != "conflict_local_modified":
                                conflicts_detected += 1
                        continue

                    local_cs_id = identifier()
                    db.execute(
                        """INSERT INTO remote_changesets(
                           id, dispatch_id, worker_id, session_id, project_id, folder_id,
                           remote_changeset_id, relative_path, base_sha256, remote_after_sha256,
                           local_current_sha256, after_content, diff, conflict_status,
                           resolution_state, created_at, resolved_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review', ?, NULL)""",
                        (
                            local_cs_id,
                            disp_id,
                            worker_id,
                            disp_row["session_id"],
                            disp_row["project_id"],
                            disp_row["folder_id"],
                            rem_cs_id,
                            rel_path,
                            base_sha,
                            rem_after_sha,
                            local_cur_sha,
                            after_content,
                            str(cs.get("diff") or "")[:32768],
                            conflict_status,
                            stamp,
                        ),
                    )
                    changesets_imported += 1
                    if is_conflict:
                        conflicts_detected += 1
                        self.store.event(
                            db,
                            session_id=disp_row["session_id"],
                            job_id=None,
                            kind="worker.conflict_detected",
                            data={
                                "changeset_id": local_cs_id,
                                "dispatch_id": disp_id,
                                "worker_id": worker_id,
                                "relative_path": rel_path,
                                "base_sha256": base_sha,
                                "local_current_sha256": local_cur_sha,
                                "remote_after_sha256": rem_after_sha,
                            },
                        )
                    else:
                        self.store.event(
                            db,
                            session_id=disp_row["session_id"],
                            job_id=None,
                            kind="worker.changeset_synced",
                            data={
                                "changeset_id": local_cs_id,
                                "dispatch_id": disp_id,
                                "worker_id": worker_id,
                                "relative_path": rel_path,
                                "remote_after_sha256": rem_after_sha,
                            },
                        )
                    touched_sessions.add(disp_row["session_id"])

        if touched_sessions:
            with self.store.transaction() as db:
                for sid in sorted(touched_sessions):
                    if db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone() is not None:
                        queue_session(db, sid)

        summary_parts = [
            f"Synced {events_imported} event(s)",
            f"{artifacts_imported} artifact(s)",
            f"{changesets_imported} changeset(s)",
        ]
        if events_deduplicated:
            summary_parts.append(f"{events_deduplicated} deduplicated")
        if conflicts_detected:
            summary_parts.append(f"{conflicts_detected} local-edit conflict(s) flagged for review")
        if deletions_acknowledged:
            summary_parts.append(f"{deletions_acknowledged} remote deletion(s) acknowledged")
        if cancellations_confirmed:
            summary_parts.append(f"{cancellations_confirmed} remote cancellation(s) confirmed")

        return RemoteSyncResult.model_validate(
            {
                "version": 1,
                "worker_id": worker_id,
                "events_imported": events_imported,
                "events_deduplicated": events_deduplicated,
                "artifacts_imported": artifacts_imported,
                "changesets_imported": changesets_imported,
                "conflicts_detected": conflicts_detected,
                "deletions_acknowledged": deletions_acknowledged,
                "cancellations_confirmed": cancellations_confirmed,
                "summary": (", ".join(summary_parts) + ".")[:500],
            },
            strict=False,
        ).model_dump(mode="json")

    def resolve_changeset(
        self,
        caller: Caller,
        changeset_id: str,
        request: RemoteChangesetResolveRequest,
    ) -> dict[str, Any]:
        """Explicitly resolve a synced remote changeset (`apply_remote` | `keep_local` | `dismiss`) without silent overwrite."""
        from fyp_supervisor.projections import queue_session

        self._require_direct_owner(caller)
        with self.store.transaction() as db:
            row = db.execute(
                """SELECT rc.*, rd.user_id AS owner_user_id
                   FROM remote_changesets rc
                   JOIN remote_dispatches rd ON rd.id=rc.dispatch_id
                   WHERE rc.id=? AND rd.user_id=?""",
                (changeset_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Remote changeset not found")
            _, replay = self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_changeset_resolve",
                {"changeset_id": changeset_id, "resolution": request.resolution},
            )
            if replay and row["resolution_state"] != "pending_review":
                return self._changeset_view(row)

            folder_root = self._resolve_local_folder_root(
                db,
                project_id=row["project_id"],
                folder_id=row["folder_id"],
            )
            stamp = now()
            if request.resolution == "apply_remote":
                if folder_root is None:
                    raise ValueError("Cannot apply remote changeset: no registered local workspace folder is linked")
                raw = str(row["after_content"]).encode("utf-8")
                if hashlib.sha256(raw).hexdigest() != row["remote_after_sha256"]:
                    raise ValueError("Stored remote changeset content digest mismatch")
                self._atomic_write_local_workspace_file(folder_root, row["relative_path"], raw)
                new_local_sha = row["remote_after_sha256"]
                new_state = "applied"
            elif request.resolution == "keep_local":
                new_local_sha = self._read_local_file_sha256(folder_root, row["relative_path"])
                new_state = "kept_local"
            else:
                new_local_sha = self._read_local_file_sha256(folder_root, row["relative_path"])
                new_state = "dismissed"

            db.execute(
                """UPDATE remote_changesets SET
                   local_current_sha256=?, resolution_state=?, resolved_at=?
                   WHERE id=?""",
                (new_local_sha, new_state, stamp, changeset_id),
            )
            if db.execute("SELECT 1 FROM sessions WHERE id=?", (row["session_id"],)).fetchone() is not None:
                self.store.event(
                    db,
                    session_id=row["session_id"],
                    job_id=None,
                    kind="worker.changeset_resolved",
                    data={
                        "changeset_id": changeset_id,
                        "dispatch_id": row["dispatch_id"],
                        "relative_path": row["relative_path"],
                        "resolution": new_state,
                    },
                )
                queue_session(db, row["session_id"])
            updated = db.execute("SELECT * FROM remote_changesets WHERE id=?", (changeset_id,)).fetchone()
        return self._changeset_view(updated)

    def cancel_dispatch(
        self,
        caller: Caller,
        dispatch_id: str,
        request: RemoteDispatchActionRequest,
    ) -> dict[str, Any]:
        """Request remote job cancellation (`A24`): commit `cancel_requested_pending_ack` first; confirm only on worker ack."""
        self._require_direct_owner(caller)
        self._refresh_expired_leases_if_needed(caller.user_id)
        reason = request.reason.strip()[:300] or "owner_cancelled"

        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM remote_dispatches WHERE id=? AND user_id=?",
                (dispatch_id, caller.user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Remote dispatch not found")
            self._command(
                db,
                caller,
                request.idempotency_key,
                "worker_dispatch_cancel",
                {"dispatch_id": dispatch_id, "reason": reason},
            )
            stamp = now()
            if row["grant_id"]:
                db.execute("UPDATE grants SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (stamp, row["grant_id"]))
                db.execute(
                    "UPDATE remote_grants SET revoked_at=COALESCE(revoked_at,?), revoke_reason=COALESCE(revoke_reason,?) WHERE id=?",
                    (stamp, f"cancel:{reason}"[:200], row["grant_id"]),
                )
            if row["remote_status"] in ("succeeded", "failed", "cancelled", "lease_expired"):
                return self._dispatch_view(row)

            db.execute(
                """UPDATE remote_dispatches SET
                   cancel_state='cancel_requested_pending_ack', updated_at=?
                   WHERE id=?""",
                (stamp, dispatch_id),
            )
            if row["responsibility_id"]:
                db.execute(
                    """UPDATE responsibilities SET
                       state=CASE WHEN state IN ('completed','stopped') THEN state ELSE 'stopped' END,
                       next_action='Remote cancellation requested',
                       next_action_reason=?, stopped_at=COALESCE(stopped_at, ?), updated_at=?
                       WHERE id=? AND execution_target='remote_worker' AND remote_dispatch_id=?""",
                    (reason, stamp, stamp, row["responsibility_id"], dispatch_id),
                )
            self._emit_worker_event(
                db,
                session_id=row["session_id"],
                kind="worker.cancel_requested",
                data={
                    "dispatch_id": dispatch_id,
                    "worker_id": row["worker_id"],
                    "reason": reason,
                },
            )
            worker_id = row["worker_id"]
            session_id = row["session_id"]

        if self.store.setting("source_access") != "strict_local":
            try:
                w_snap = self._snapshot_worker_for_rpc(caller.user_id, worker_id)
                if w_snap.get("worker_instance_id") and w_snap.get("status") not in ("revoked", "impostor_detected"):
                    with self._net_lock:
                        resp = self._invoke_rpc(
                            w_snap,
                            "cancel_job",
                            {"dispatch_id": dispatch_id, "reason": reason},
                            timeout=10.0,
                        )
                    res = resp.get("result") or {}
                    rem_status = str(res.get("remote_status") or "cancelled")
                    stamp2 = now()
                    with self.store.transaction() as db:
                        if rem_status == "cancelled" or not bool(res.get("found", True)):
                            db.execute(
                                """UPDATE remote_dispatches SET
                                   remote_status='cancelled', cancel_state='confirmed_cancelled',
                                   owner_location=CASE WHEN owner_location='reclaimed_local' THEN 'reclaimed_local' ELSE 'settled' END,
                                   error_kind='cancelled', error=?, updated_at=?, ended_at=COALESCE(ended_at, ?)
                                   WHERE id=?""",
                                (reason, stamp2, res.get("ended_at") or stamp2, dispatch_id),
                            )
                            self._emit_worker_event(
                                db,
                                session_id=session_id,
                                kind="worker.cancel_confirmed",
                                data={"dispatch_id": dispatch_id, "worker_id": worker_id},
                            )
                        elif rem_status in ("succeeded", "failed", "lease_expired"):
                            new_cstate = "lease_expired" if rem_status == "lease_expired" else "none"
                            db.execute(
                                """UPDATE remote_dispatches SET
                                   remote_status=?, cancel_state=?,
                                   owner_location=CASE WHEN owner_location='reclaimed_local' THEN 'reclaimed_local' ELSE 'settled' END,
                                   updated_at=?, ended_at=COALESCE(ended_at, ?)
                                   WHERE id=?""",
                                (rem_status, new_cstate, stamp2, res.get("ended_at") or stamp2, dispatch_id),
                            )
            except (PermissionError, ValueError, ConnectionError, RuntimeError, CredentialError) as exc:
                try:
                    self._record_rpc_failure(worker_id, exc)
                except Exception:  # noqa: BLE001
                    pass

        with self.store.lock:
            final_row = self.store.db.execute("SELECT * FROM remote_dispatches WHERE id=?", (dispatch_id,)).fetchone()
            return self._dispatch_view(final_row)

    def cancel_all_for_stop_all(self, caller: Caller, *, reason: str = "stop_all") -> tuple[int, int]:
        """Cancel all active remote worker dispatches during `/stop all`, returning `(confirmed_cancelled, pending_ack)` (`A24`)."""
        self._require_direct_owner(caller)
        self._refresh_expired_leases_if_needed(caller.user_id)
        with self.store.transaction() as db:
            self.revoke_all_remote_grants(db, caller.user_id, reason=reason)
            open_rows = [
                dict(r)
                for r in db.execute(
                    """SELECT id FROM remote_dispatches
                       WHERE user_id=?
                         AND remote_status IN ('queued','leased','running','waiting_input','checkpointed','needs_reconciliation')""",
                    (caller.user_id,),
                ).fetchall()
            ]
        confirmed = 0
        pending = 0
        for item in open_rows:
            disp_id = item["id"]
            view = self.cancel_dispatch(
                caller,
                disp_id,
                RemoteDispatchActionRequest(
                    idempotency_key=f"stopall_{disp_id.replace('-', '')[:24]}_{identifier()[-8:]}",
                    reason=reason[:300],
                ),
            )
            if view["cancel_state"] == "confirmed_cancelled":
                confirmed += 1
            elif view["cancel_state"] == "cancel_requested_pending_ack":
                pending += 1
        return confirmed, pending

    # ----- Deterministic Slash Command Execution (`/worker ...`, `/remote ...`) -----
    def execute_command(self, caller: Caller, request: WorkerCommandRequest) -> dict[str, Any]:
        sid = str(request.session_id) if request.session_id else None
        self._require_direct_owner(caller, session_id=sid)
        parsed = parse_worker_command(request.command_text, known_secrets=self.credentials.known_secrets())

        if parsed.action in {"list", "status"} and not parsed.target:
            self._refresh_expired_leases_if_needed(caller.user_id)
            with self.store.lock:
                rows = self.store.db.execute(
                    "SELECT * FROM remote_workers WHERE user_id=? ORDER BY updated_at DESC",
                    (caller.user_id,),
                ).fetchall()
                views = [self._worker_view(r) for r in rows]
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": parsed.action,
                    "summary": f"{len(views)} remote worker(s) configured.",
                    "workers": views,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "add":
            spec = parsed.add_spec or {}
            pkind = spec["profile_kind"]
            tkind = spec["transport_kind"]
            eff_port = int(spec["port"]) if spec.get("port") is not None else (22 if tkind == "ssh" else 8443)
            cloud_fields = dict(spec.get("cloud_fields") or {})
            cloud_cfg: CloudVmProfileConfig | None = None
            if pkind in {"gcp_vm", "azure_vm"} and (cloud_fields or spec.get("ack_budget")):
                default_ingress = (
                    "pinned_https"
                    if tkind == "https_worker"
                    else ("azure_nsg_ssh" if pkind == "azure_vm" else "ssh_direct")
                )
                default_unit = "fyp-worker-gcp.service" if pkind == "gcp_vm" else "fyp-worker-azure.service"
                cloud_cfg = CloudVmProfileConfig(
                    gcp_project_ref=cloud_fields.get("gcp_project_ref"),
                    gcp_zone=cloud_fields.get("gcp_zone"),
                    gcp_instance_name=cloud_fields.get("gcp_instance_name"),
                    azure_resource_group_ref=cloud_fields.get("azure_resource_group_ref"),
                    azure_region=cloud_fields.get("azure_region"),
                    azure_vm_name=cloud_fields.get("azure_vm_name"),
                    ingress_mode=cloud_fields.get("ingress_mode") or default_ingress,
                    service_unit_name=default_unit,
                    vm_lifecycle_policy="preserve_existing_vm",
                    hosted_inference_coupled=False,
                    budget_alert_acknowledged=bool(spec.get("ack_budget")),
                )
            saved = self.save_worker(
                caller,
                WorkerSaveRequest(
                    idempotency_key=request.idempotency_key,
                    name=spec["name"],
                    profile_kind=pkind,
                    cloud_profile=cloud_cfg,
                    transport_kind=tkind,
                    host=spec["host"],
                    port=eff_port,
                    ssh_user=spec.get("ssh_user") if tkind == "ssh" else None,
                    ssh_auth_mode=spec.get("ssh_auth_mode", "private_key") if tkind == "ssh" else "none",
                    ssh_private_key_path=spec.get("ssh_private_key_path"),
                    endpoint_url=spec.get("endpoint_url"),
                    remote_state_dir=spec.get("remote_state_dir", "~/.local/share/fyp-worker"),
                    pinned_host_key=spec.get("pinned_host_key"),
                    pinned_tls_cert_sha256=spec.get("pinned_tls_cert_sha256"),
                    allow_remote_inference=bool(spec.get("allow_remote_inference")),
                    allow_remote_tools=bool(spec.get("allow_remote_tools")),
                    cost_note=spec.get("cost_note") or "User-owned host; billed directly by your VPS/cloud provider.",
                ),
            )
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "added",
                    "summary": (
                        f"Saved draft worker '{saved['name']}' ({saved['profile_kind']}, "
                        f"profile_configured={saved['profile_configured']}, live_status={saved['live_verification_status']}). "
                        "No execution grant was created."
                    )[:500],
                    "worker": saved,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "cancel":
            cancelled_disp = self.cancel_dispatch(
                caller,
                parsed.target or "",
                RemoteDispatchActionRequest(idempotency_key=request.idempotency_key, reason=parsed.reason),
            )
            summary = (
                f"Confirmed remote cancellation for dispatch {cancelled_disp['dispatch_id'][:8]}…."
                if cancelled_disp["cancel_state"] == "confirmed_cancelled"
                else f"Requested remote cancellation for dispatch {cancelled_disp['dispatch_id'][:8]}… (state={cancelled_disp['cancel_state']})."
            )
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "cancelled",
                    "summary": summary[:500],
                    "dispatch": cancelled_disp,
                },
                strict=False,
            ).model_dump(mode="json")

        with self.store.lock:
            row = self._resolve_worker_row(self.store.db, caller.user_id, parsed.target or "")
            wid = row["id"]

        if parsed.action == "status":
            view = self._worker_view(row)
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "status",
                    "summary": (
                        f"Worker '{view['name']}': status={view['status']}, "
                        f"inference={'on' if view['allow_remote_inference'] else 'off'}, "
                        f"tools={'on' if view['allow_remote_tools'] else 'off'}."
                    )[:500],
                    "worker": view,
                    "workers": [view],
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "probe":
            probed = self.probe_worker(caller, wid, WorkerActionRequest(idempotency_key=request.idempotency_key))
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "probed",
                    "summary": probed["summary"],
                    "worker": probed["worker"],
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "diagnose":
            diagnosed = self.diagnose_worker(caller, wid, WorkerActionRequest(idempotency_key=request.idempotency_key))
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "diagnosed",
                    "summary": diagnosed["summary"],
                    "worker": diagnosed["worker"],
                    "diagnostic": diagnosed,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "sync":
            synced = self.sync_worker(caller, wid, WorkerActionRequest(idempotency_key=request.idempotency_key))
            with self.store.lock:
                refreshed = self.store.db.execute("SELECT * FROM remote_workers WHERE id=?", (wid,)).fetchone()
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "synced",
                    "summary": synced["summary"],
                    "worker": self._worker_view(refreshed) if refreshed is not None else self._worker_view(row),
                    "sync": synced,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "set":
            updated = self.set_execution_classes(
                caller,
                wid,
                idempotency_key=request.idempotency_key,
                allow_remote_inference=parsed.allow_inference,
                allow_remote_tools=parsed.allow_tools,
            )
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "updated",
                    "summary": (
                        f"Updated '{updated['name']}': allow_remote_inference={updated['allow_remote_inference']}, "
                        f"allow_remote_tools={updated['allow_remote_tools']}."
                    )[:500],
                    "worker": updated,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "revoke":
            revoked = self.revoke_worker(
                caller,
                wid,
                WorkerRevokeRequest(idempotency_key=request.idempotency_key, reason=parsed.reason),
            )
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "revoked",
                    "summary": f"Revoked worker '{revoked['name']}' ({parsed.reason})."[:500],
                    "worker": revoked,
                },
                strict=False,
            ).model_dump(mode="json")

        if parsed.action == "run":
            proj_id: str | None = None
            if parsed.project:
                with self.store.lock:
                    p_row = self.store.db.execute(
                        "SELECT id FROM projects WHERE user_id=? AND (id=? OR lower(name)=lower(?)) LIMIT 1",
                        (caller.user_id, parsed.project, parsed.project),
                    ).fetchone()
                    if p_row is None:
                        raise KeyError(f"Project {parsed.project!r} not found")
                    proj_id = p_row["id"]
            snap = self.preview_snapshot(
                caller,
                RemoteSnapshotPreviewRequest(
                    idempotency_key=f"{request.idempotency_key[:100]}_snap",
                    worker_id=wid,
                    objective=parsed.task or "",
                    session_id=request.session_id,
                    conversation_id=request.conversation_id,
                    project_id=proj_id,
                ),
            )
            use_tools = bool(parsed.allow_tools)
            disp = self.dispatch_job(
                caller,
                RemoteDispatchCreateRequest(
                    idempotency_key=f"{request.idempotency_key[:100]}_disp",
                    worker_id=wid,
                    snapshot_id=snap["snapshot_id"],
                    expected_manifest_sha256=snap["manifest_sha256"],
                    expected_snapshot_sha256=snap["snapshot_sha256"],
                    session_id=snap["session_id"],
                    objective=parsed.task or "",
                    allow_remote_tools=use_tools,
                    allowed_tools=["workspace.list", "workspace.read", "workspace.search", "workspace.write"] if use_tools else [],
                ),
            )
            return WorkerCommandResult.model_validate(
                {
                    "version": 1,
                    "action": "dispatched",
                    "summary": (
                        f"Dispatched remote job {disp['dispatch_id'][:8]}… to '{row['name']}' "
                        f"(fence #{disp['fencing_token']}, state={disp['submission_state']})."
                    )[:500],
                    "worker": self._worker_view(row),
                    "dispatch": disp,
                },
                strict=False,
            ).model_dump(mode="json")

        raise ValueError(f"Unsupported worker command action {parsed.action!r}")
