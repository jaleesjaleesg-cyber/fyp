# Google Cloud Compute Engine VM Worker Profile (`B801`)

This directory contains the optional, non-destructive host setup assets for running the self-contained FYP remote worker (`fyp.worker.v1`) on a **user-owned Google Cloud Compute Engine (GCE) Linux VM**.

## Boundaries & Safety Invariants

1. **100% user-owned compute (`cost_owner=user_owned`)**: The VM runs inside your own Google Cloud project and billing account. Configure a **GCP Billing budget alert** before leaving a worker running.
2. **Non-destructive VM lifecycle (`preserve_existing_vm`)**: Enrolling, probing, diagnosing, stopping, or revoking a worker from the desktop app only manages the confined worker state directory (`~/.local/share/fyp-worker`) and grants. It **never** calls Compute Engine APIs to delete, reset, or reimage your VM or interfere with sibling services/containers.
3. **Strictly separate from hosted Gemini / Vertex AI inference (`M5 B501–B504` / `R12`)**: Enrolling a GCE VM worker never enables or bills Google Gemini or Vertex AI hosted inference APIs. Remote execution classes (`allow_remote_tools` and `allow_remote_inference`) remain independent, default-off toggles on the worker.
4. **Zero public worker ports required**: Recommended transport is pinned OpenSSH (`ssh`), optionally routed over IAP TCP forwarding (`gcloud compute start-iap-tunnel`) or Tailscale/WireGuard VPN. Keep VPC firewall rules closed to `0.0.0.0/0` for worker ports.

## Step-by-Step Host Preparation

1. **Create or select a bounded Linux VM** (Ubuntu 24.04 LTS or Debian 12, `e2-small` or `e2-medium`, dedicated non-root user) in your GCP project with a GCP Billing budget alert enabled.
2. **Lock down VPC firewall rules**: Do not expose any worker HTTP/HTTPS port to `0.0.0.0/0`. Restrict SSH (`tcp/22`) to your trusted client CIDR, Cloud IAP (`35.235.240.0/20` if using `gcp_iap_tunnel`), or private VPN/Tailscale interface.
3. **Run the host bootstrap script on the VM** (optional convenience; desktop SSH enrollment also uploads `worker_daemon.py` automatically into the `0700` state directory):
   ```bash
   ./bootstrap_gcp_vm.sh --host-label <vm-ip-or-dns>
   ```
   To keep background responsibilities ticking across SSH disconnects via user systemd:
   ```bash
   sudo loginctl enable-linger "$USER"
   ```
4. **Pin the SSH host key out-of-band**: Copy the `ssh-ed25519` `known_hosts` line printed by `bootstrap_gcp_vm.sh` (via GCE Serial Console or trusted session) into the desktop app's **Workers** onboarding form (`profile_kind = gcp_vm`), enter `gcp_zone` (for example `us-central1-a`) and `gcp_instance_name`, store your SSH private key in the local OS vault, and click **Enroll** then **Diagnose**.
