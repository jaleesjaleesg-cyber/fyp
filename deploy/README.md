# Deployment boundary

Desktop/service packaging recipes use locked product dependencies. Existing M0 packaging and private SDK state remain build-time inputs only; no system service, public listener, cloud worker, or automatic updater is enabled automatically during installation or development bootstrap.

## Linux `x86_64` desktop & optional user service installer (`M9` / `B903`)

- **Reproducible rootless Linux `x86_64` installer (`B903`)**: [`deploy/linux/`](linux/README.md) — [`install.sh`](linux/install.sh) (installed as `personal-assistant-ctl`), [`personal-assistant.desktop.in`](linux/personal-assistant.desktop.in), [`personal-assistant.svg`](linux/personal-assistant.svg), and disabled-by-default [`personal-assistant-supervisor.service.in`](linux/personal-assistant-supervisor.service.in). Built reproducibly via [`scripts/build_installer.py`](../scripts/build_installer.py) (`SOURCE_DATE_EPOCH=1794700800`), bundling `NOTICES/`, `dependency-manifest.json` (`FLG-020` ELF ABI floors), and `model-manifest.json` (`R14`), with pre-upgrade `0600` SQLite backup and fail-closed schema-downgrade guard (`A23`).

## User-owned remote & cloud worker host artifacts (`M7` / `M8`)

All user-owned remote worker hosts run the stdlib-only [`services/supervisor/src/fyp_supervisor/worker_daemon.py`](../services/supervisor/src/fyp_supervisor/worker_daemon.py) (`fyp.worker.v1` protocol) inside a private `0700` state directory (`~/.local/share/fyp-worker`) with `NoNewPrivileges=yes`, `PrivateTmp=yes`, and `vm_lifecycle_policy=preserve_existing_vm` (revoking, cancelling, or deleting sessions never stops or deletes the VM or touches sibling workloads):

- **Google Cloud Compute Engine (`gcp_vm`, `B801`)**: [`deploy/gcp/`](gcp/README.md) — [`bootstrap_gcp_vm.sh`](gcp/bootstrap_gcp_vm.sh) and [`fyp-worker-gcp.service`](gcp/fyp-worker-gcp.service) (supports `ssh_direct`, `gcp_iap_tunnel`, and `pinned_https`; local DMI attestation for `Google Compute Engine`; decoupled from Gemini/Vertex AI).
- **Microsoft Azure Virtual Machine (`azure_vm`, `B802`)**: [`deploy/azure/`](azure/README.md) — [`bootstrap_azure_vm.sh`](azure/bootstrap_azure_vm.sh) and [`fyp-worker-azure.service`](azure/fyp-worker-azure.service) (supports `ssh_direct`, `azure_nsg_ssh`, `azure_bastion_tunnel`, and `pinned_https`; local DMI attestation for `Microsoft Corporation` / `Virtual Machine` or chassis tag `7783-7084-3265-9085-8269-3286-77`; decoupled from Azure OpenAI/Foundry).
- **Side-by-side comparison & diagnostics (`B803`)**: see [`docs/product/CLOUD_WORKER_PROFILES.md`](../docs/product/CLOUD_WORKER_PROFILES.md).
