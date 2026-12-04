# User-Owned Remote & Cloud Worker Profiles (`vps`, `gcp_vm`, `azure_vm`)

This document defines the supported user-owned remote worker profiles implemented across **Milestone 7** (`B701`–`B705`) and **Milestone 8** (`B801`–`B803`). All three profiles share the identical `fyp.worker.v1` protocol (`services/supervisor/src/fyp_supervisor/worker_daemon.py` and `workers.py`) and enforce the same local-first privacy, cost-transparency, and single-writer fencing guarantees (`R12`, `A17`–`A24`).

---

## 1. Core Architectural Invariants Across Every Profile

1. **Identical Protocol (`fyp.worker.v1`)**:
   - Transport uses either **pinned OpenSSH** (`StrictHostKeyChecking=yes` against an explicit `known_hosts` public key line, fd-only secret delivery via `sshpass -d` or `SSH_ASKPASS_REQUIRE=force`, `NumberOfPasswordPrompts=1`) or **pinned HTTPS** (DNS-pinned TLS 1.2+ with exact 64-hex SHA-256 leaf certificate verification).
   - Every RPC request and response is authenticated with **mutual HMAC-SHA256** (`enrollment_id`, `worker_instance_id`, `worker_identity_fingerprint`). Any SSH host-key, TLS leaf-pin, or worker-identity mismatch fails closed with `impostor_detected` before any workspace bytes leave the laptop.
2. **Cloud Compute Is Strictly Decoupled from Hosted Model Inference (`R12`)**:
   - Enrolling a Google Cloud Compute Engine VM (`gcp_vm`) does **not** enable or call Gemini API or Vertex AI.
   - Enrolling a Microsoft Azure Virtual Machine (`azure_vm`) does **not** enable or call Azure OpenAI or Azure AI Foundry.
   - Remote confined tools (`allow_remote_tools`) and remote worker-local model inference (`allow_remote_inference`) remain **two independent owner toggles**, both **off by default**.
   - Hosted model APIs remain governed separately by explicit `ExternalProviderGrant` permissions (`M5`).
3. **Zero Cloud Control-Plane Credentials & Zero IMDS Calls**:
   - Neither the laptop supervisor nor `worker_daemon.py` ever requests or stores Google Cloud IAM/service-account keys or Azure ARM/Entra credentials, and `worker_daemon.py` never contacts cloud Instance Metadata Services (`169.254.169.254`).
   - Hypervisor/platform attestation uses **read-only Linux DMI/SMBIOS files** (`/sys/class/dmi/id/sys_vendor`, `product_name`, `chassis_asset_tag`) inside the 100% Python-stdlib worker daemon.
4. **Explicit Cost Ownership & Non-Destructive Lifecycle (`preserve_existing_vm`)**:
   - Every profile records `cost_owner = "user_owned"`. Compute, disk, snapshot, and egress charges are billed directly by the owner's VPS, Google Cloud, or Microsoft Azure account.
   - Both `gcp_vm` and `azure_vm` require explicit `budget_alert_acknowledged = true` before enrollment or dispatch.
   - All profiles enforce `vm_lifecycle_policy = "preserve_existing_vm"`: cancelling a dispatch, reclaiming an agent, running `/stop all`, deleting a session, or revoking a worker **never stops, deallocates, or deletes the VM** or disturbs unrelated workloads/containers on the host.
5. **Selected-Data Manifests, Non-Destructive Sync, Deletion & Fencing**:
   - Outbound snapshots include only owner-approved project/session files and non-`local_only` memory facts, verified by SHA-256 manifest before upload (`stale_manifest` re-check).
   - Remote edits return as relative changesets and **never overwrite concurrent local laptop edits** (`conflict_local_modified` -> explicit `keep_local` / `apply_remote` / `dismiss`, `A19`).
   - Monotonic `(logical_task_id, fencing_token)` leases guarantee single-writer ownership across `local <-> vps <-> gcp_vm <-> azure_vm` transfers (`fenced_out`, `A20`).

---

## 2. Side-by-Side Profile Matrix

| Attribute | `vps` (Linux VPS / SSH Host) | `gcp_vm` (Google Cloud Compute Engine VM) | `azure_vm` (Microsoft Azure Virtual Machine) |
| --- | --- | --- | --- |
| **Backlog task** | `B701`–`B705` (`Done`) | `B801` (code & deterministic gates complete; `Blocked` on live GCP VM target) | `B802` (code & deterministic gates complete; `Blocked` on live Azure VM target) |
| **Required provider metadata** | None beyond host/transport/pin | `gcp_zone` (`^[a-z]+-[a-z0-9]+-[a-z]$`), `gcp_instance_name`, `budget_alert_acknowledged=true` (optional `gcp_project_ref`) | `azure_region` (`^[a-z0-9]{3,32}$`), `azure_vm_name`, `budget_alert_acknowledged=true` (optional `azure_resource_group_ref`) |
| **Supported ingress modes** | `ssh_direct`, `pinned_https` | `ssh_direct`, `gcp_iap_tunnel` (`gcloud compute start-iap-tunnel`), `pinned_https` | `ssh_direct`, `azure_nsg_ssh`, `azure_bastion_tunnel` (`az network bastion tunnel`), `pinned_https` |
| **DMI platform attestation** | `generic_linux` / `gcp_compute_engine` / `azure_vm` accepted | Attests `detected_platform == "gcp_compute_engine"` (`Google` / `Google Compute Engine`); fails closed (`status='incompatible'`) on Azure DMI mismatch and warns (`degraded`, `pending_live_vm`) on `generic_linux` | Attests `detected_platform == "azure_vm"` (`Microsoft Corporation` / `Virtual Machine` or chassis tag `7783-7084-3265-9085-8269-3286-77`); fails closed (`status='incompatible'`) on GCE DMI mismatch and warns (`degraded`, `pending_live_vm`) on `generic_linux` |
| **Host bootstrap & service unit** | On-demand SSH provisioning or systemd user unit | [`deploy/gcp/bootstrap_gcp_vm.sh`](../../deploy/gcp/bootstrap_gcp_vm.sh) + [`deploy/gcp/fyp-worker-gcp.service`](../../deploy/gcp/fyp-worker-gcp.service) | [`deploy/azure/bootstrap_azure_vm.sh`](../../deploy/azure/bootstrap_azure_vm.sh) + [`deploy/azure/fyp-worker-azure.service`](../../deploy/azure/fyp-worker-azure.service) |
| **Remote state confinement** | `~/.local/share/fyp-worker` (`0700`) | `~/.local/share/fyp-worker` (`0700`, `NoNewPrivileges=yes`, `PrivateTmp=yes`) | `~/.local/share/fyp-worker` (`0700`, `NoNewPrivileges=yes`, `PrivateTmp=yes`) |
| **Live host verification status** | `verified_live_vps` ([`b705-live-vps.json`](../development/evidence/b705-live-vps.json)) | `pending_live_vm` until [`scripts/verify_b801_live_gcp.py`](../../scripts/verify_b801_live_gcp.py) runs against owner `FYP_LIVE_GCP_ENV` | `pending_live_vm` until [`scripts/verify_b802_live_azure.py`](../../scripts/verify_b802_live_azure.py) runs against owner `FYP_LIVE_AZURE_ENV` |

---

## 3. Guided Onboarding & CLI Commands (`B803`)

Owners can onboard, inspect, diagnose, and select any of the three profiles from either the **Workers** desktop screen (`apps/desktop/src/Workers.tsx`) or deterministic slash commands:

```text
# Save a Google Cloud Compute Engine worker (private-key SSH via IAP tunnel on localhost:2222)
/worker add --name "My GCE Worker" --kind gcp-vm --host 127.0.0.1 --port 2222 \
  --user ubuntu --auth private_key --key-path ~/.ssh/google_compute_engine \
  --known-hosts "[127.0.0.1]:2222 ssh-ed25519 AAAAC3Nza..." \
  --project-ref my-gcp-project --zone us-central1-a --instance fyp-worker-01 \
  --ingress gcp_iap_tunnel --ack-budget

# Save a Microsoft Azure Virtual Machine worker (private-key SSH via NSG allowlist)
/worker add --name "My Azure Worker" --kind azure-vm --host 203.0.113.25 --port 22 \
  --user azureuser --auth private_key --key-path ~/.ssh/id_ed25519_azure \
  --known-hosts "203.0.113.25 ssh-ed25519 AAAAC3Nza..." \
  --resource-group rg-fyp-workers --region eastus2 --vm-name fyp-azure-vm-01 \
  --ingress azure_nsg_ssh --ack-budget

# Run the 6-check connection, capability, policy, and cleanup diagnostic
/worker diagnose "My Azure Worker"

# Enable confined remote workspace tools (without enabling remote model inference)
/worker set "My Azure Worker" --allow-tools true --allow-inference false
```

> **Secret Hygiene Rule**: `/worker add` intentionally rejects `--auth password` and rejects inline API keys or PEM private keys in command text so raw secrets never enter slash-command arguments or audit text. Password or vaulted-PEM onboarding uses the **Workers** UI form (`POST /v1/workers`), which stores secrets exclusively in the OS keyring / `0600` vault under opaque `cred_<uuid>` references.

---

## 4. Six-Check Connection Diagnostics (`POST /v1/workers/{worker_id}/diagnose`)

Every diagnostic run persists an auditable, secret-redacted `WorkerDiagnosticReport` (`worker_diagnostics` table in schema v18) evaluating six deterministic checks:

1. **`policy_and_mode`**: Checks `strict_local` source-access blocks, worker revocation status, and whether at least one `R12` execution class (`allow_remote_tools` / `allow_remote_inference`) is enabled.
2. **`credentials_and_pins`**: Verifies vault readability for enrollment HMAC and SSH credentials, local key-file permissions, and presence of anti-impostor SSH `known_hosts` or 64-hex TLS leaf SHA-256 pins.
3. **`cloud_profile_and_boundaries`**: Validates `gcp_vm` (`gcp_zone`, `gcp_instance_name`) or `azure_vm` (`azure_region`, `azure_vm_name`) metadata, `budget_alert_acknowledged`, `cost_owner=user_owned`, `vm_lifecycle_policy=preserve_existing_vm`, and `hosted_inference_coupled=false`.
4. **`transport_and_mutual_auth`**: Executes a live pinned probe (or non-mutating SSH/TLS preflight for `draft` workers), measuring round-trip latency and classifying failures into `impostor_detected` (key/cert/identity mismatch), `incompatible` (protocol mismatch), or `unreachable` with provider-specific VPC/IAP vs NSG/Bastion remediation.
5. **`platform_and_runtime_capabilities`**: Checks DMI hypervisor attestation (`gcp_compute_engine` vs `azure_vm` vs `generic_linux`), `bwrap` confinement availability, `0700` state directory permissions, daemon/systemd liveness, free disk space, and optional worker-local model runtime availability.
6. **`ownership_transfers_and_cleanup`**: Reports active remote dispatches, `ack_uncertain` pending transfers (`A20`), unreviewed/conflicted workspace changesets (`A19`), `cancel_requested_pending_ack` cancellations (`A24`), and queued `pending` deletion tombstones (`A22`) while confirming that existing VMs are preserved.

---

## 5. Manual Agent Movement & Cross-Worker Fencing

Responsibilities never auto-migrate silently. Owners explicitly move or retarget a responsibility from the **Responsibilities** screen (`apps/desktop/src/Responsibilities.tsx`) or via slash commands:

```text
# Move a local responsibility to an enrolled GCE worker
/agent move <responsibility-id> --target "My GCE Worker" --allow-tools

# Retarget directly from GCE to an enrolled Azure VM (fences out GCE automatically)
/agent move <responsibility-id> to "My Azure Worker" --allow-tools

# Reclaim execution ownership back to the local laptop (fences out the remote worker)
/agent reclaim <responsibility-id>
```

- **Pre-validation Atomicity (`FLG-088`)**: Before cancelling any local scheduled wakeups or revoking local `agent.run` grants, `Workers.move_responsibility` validates `strict_local`, worker enrollment status, M8 profile completeness, and `R12` execution-class toggles so a rejected move leaves local responsibilities completely intact.
- **Cross-Worker Single-Writer Fencing**: Retargeting an already-remote responsibility (`remote_worker A -> remote_worker B`) revokes Worker A's remote grant, marks Worker A's dispatch `reclaimed_local`, invokes `advance_fence` on Worker A (`error_kind='fenced_out'`), and issues a strictly higher monotonic `fencing_token` to Worker B.

---

## 6. Live Cloud-VM Verification Gates

Per [`DEVELOPMENT_PLAN.md`](DEVELOPMENT_PLAN.md) and [`DEVELOPMENT_BACKLOG.md`](DEVELOPMENT_BACKLOG.md):
- **Linux VPS (`vps`)**: Verified end-to-end on a live Ubuntu 24.04.5 LTS host (`B705`, `verified_live_vps`).
- **Google Cloud VM (`gcp_vm`)**: Deterministic protocol, DMI attestation, diagnostics, movement, and packaged UI smokes are verified; live cloud-VM verification (`B801`) runs via `python3 scripts/verify_b801_live_gcp.py` once `FYP_LIVE_GCP_ENV` points to an owner-supplied external env file for a GCE Linux VM.
- **Microsoft Azure VM (`azure_vm`)**: Deterministic protocol, DMI attestation, diagnostics, movement, and packaged UI smokes are verified; live cloud-VM verification (`B802`) runs via `python3 scripts/verify_b802_live_azure.py` once `FYP_LIVE_AZURE_ENV` points to an owner-supplied external env file for an Azure Linux VM (using the owner's free Azure credits per `IDEA-006`).
