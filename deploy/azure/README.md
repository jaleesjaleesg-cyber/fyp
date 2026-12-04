# Microsoft Azure Linux Virtual Machine Worker Profile (`B802`)

This directory contains the optional, non-destructive host setup assets for running the self-contained FYP remote worker (`fyp.worker.v1`) on a **user-owned Microsoft Azure Linux Virtual Machine** (including Azure Free Account / student / free-credit subscriptions per `IDEA-006`).

## Boundaries & Safety Invariants

1. **100% user-owned compute (`cost_owner=user_owned`)**: The VM runs inside your own Azure subscription and resource group. Configure an **Azure Cost Management budget alert** (for example at 50%, 80%, and 100% of your free-credit or monthly budget) before leaving a worker running.
2. **Non-destructive VM lifecycle (`preserve_existing_vm`)**: Enrolling, probing, diagnosing, stopping, or revoking a worker from the desktop app only manages the confined worker state directory (`~/.local/share/fyp-worker`) and local grants. It **never** calls Azure Resource Manager (`az vm delete` / `deallocate` / `reimage`) and never interferes with sibling services or Docker containers.
3. **Strictly separate from Azure OpenAI / Azure AI Foundry hosted inference (`M5 / B901` & `R12`)**: Enrolling an Azure VM worker never enables, authenticates, or bills Azure OpenAI or Azure AI Foundry hosted model APIs. Remote execution classes (`allow_remote_tools` and `allow_remote_inference`) remain independent, default-off toggles on the worker.
4. **Zero public worker ports & zero IMDS exposure**: Recommended transport is pinned OpenSSH (`ssh`) restricted via an Azure Network Security Group (NSG), Azure Bastion native tunnel (`az network bastion tunnel`), or Tailscale/WireGuard VPN. Platform attestation inspects local Linux DMI tables (`/sys/class/dmi/id/chassis_asset_tag == 7783-7084-3265-9085-8269-3286-77`) without querying `169.254.169.254` IMDS or Managed Identity endpoints.

## Step-by-Step Host Preparation

1. **Create or select a bounded Ubuntu 24.04 LTS VM** (for example `Standard_B1s` or `Standard_B2s` eligible under Azure free credits, dedicated non-root user, SSH public-key authentication) and set an **Azure Cost Management** budget alert on the subscription or resource group.
2. **Lock down the Network Security Group (NSG)**: Keep all worker ports closed to `0.0.0.0/0` (`Internet`). Allow inbound `tcp/22` only from your client IP `/32`, Azure Bastion (`azure_bastion_tunnel`), or private VPN/Tailscale interface.
3. **Run the host bootstrap script on the VM** (optional convenience; desktop SSH enrollment also uploads `worker_daemon.py` automatically into the `0700` state directory):
   ```bash
   ./bootstrap_azure_vm.sh --host-label <vm-ip-or-dns>
   ```
   To keep background responsibilities running across SSH disconnects via user systemd:
   ```bash
   sudo loginctl enable-linger "$USER"
   ```
4. **Pin the SSH host key out-of-band**: Copy the `ssh-ed25519` `known_hosts` line printed by `bootstrap_azure_vm.sh` (via Azure Serial Console / Run Command or trusted SSH session) into the desktop app's **Workers** onboarding form (`profile_kind = azure_vm`), enter `azure_region` (for example `eastus` or `westeurope`) and `azure_vm_name`, store your SSH private key in the local OS vault, and click **Enroll** then **Diagnose**.
