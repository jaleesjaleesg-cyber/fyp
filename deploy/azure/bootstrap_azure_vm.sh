#!/usr/bin/env bash
# B802 — User-owned Microsoft Azure Linux Virtual Machine host bootstrap for FYP remote worker.
#
# Safe, idempotent, non-destructive preparation script for Ubuntu 24.04 LTS / Debian 12 Azure VMs:
#   - Verifies Python 3.10+ stdlib modules (zero pip, Docker, or root package installation required).
#   - Reads local Linux DMI files (/sys/class/dmi/id) with zero network or 169.254.169.254 IMDS calls.
#   - Verifies Azure Hyper-V chassis tag (7783-7084-3265-9085-8269-3286-77) or Microsoft VM DMI identity.
#   - Creates an isolated 0700 worker state directory (~/.local/share/fyp-worker by default).
#   - Installs ~/.config/systemd/user/fyp-worker-azure.service (without starting until enrolled).
#   - Prints the host's OpenSSH ed25519 public key in pinned known_hosts format for out-of-band pinning.
#   - Never modifies NSG/firewall rules, sshd, containers, or existing VM workloads (preserve_existing_vm).

set -euo pipefail

STATE_DIR="${HOME}/.local/share/fyp-worker"
DMI_DIR="/sys/class/dmi/id"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
HOST_LABEL=""
SKIP_SYSTEMD=0
ALLOW_NON_AZURE=0
ALLOW_ROOT=0

usage() {
  cat <<'EOF'
Usage: bootstrap_azure_vm.sh [options]

Options:
  --state-dir <dir>       Private 0700 worker state directory (default: ~/.local/share/fyp-worker)
  --systemd-dir <dir>     User systemd unit directory (default: ~/.config/systemd/user)
  --dmi-dir <dir>         Linux DMI sysfs directory (default: /sys/class/dmi/id)
  --host-label <host>     Hostname or IP label to prefix in printed known_hosts line
  --skip-systemd          Skip installing user systemd unit (SSH on-demand daemon still works)
  --allow-non-azure       Allow running on a non-Azure host for local dry-run testing
  --allow-root            Allow running as UID 0 (dedicated non-root user is recommended)
  -h, --help              Show this help text
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --state-dir)
      STATE_DIR="$2"
      shift 2
      ;;
    --systemd-dir)
      SYSTEMD_USER_DIR="$2"
      shift 2
      ;;
    --dmi-dir)
      DMI_DIR="$2"
      shift 2
      ;;
    --host-label)
      HOST_LABEL="$2"
      shift 2
      ;;
    --skip-systemd)
      SKIP_SYSTEMD=1
      shift
      ;;
    --allow-non-azure)
      ALLOW_NON_AZURE=1
      shift
      ;;
    --allow-root)
      ALLOW_ROOT=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$(id -u)" -eq 0 && "${ALLOW_ROOT}" -ne 1 ]]; then
  echo "ERROR: Refusing to bootstrap as root by default. Run as a dedicated non-root user (or pass --allow-root if intentional)." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 (3.10+) is required on the Azure VM." >&2
  exit 1
fi

python3 - <<'PY'
import difflib, hashlib, hmac, json, sqlite3, ssl, subprocess, sys
if sys.version_info < (3, 10):
    raise SystemExit(f"ERROR: Python 3.10+ required, found {sys.version.split()[0]}")
PY

read_dmi() {
  local f="${DMI_DIR}/$1"
  if [[ -r "$f" ]]; then
    tr -d '\000\r' < "$f" | head -n 1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
  fi
}

SYS_VENDOR="$(read_dmi sys_vendor || true)"
PRODUCT_NAME="$(read_dmi product_name || true)"
CHASSIS_TAG="$(read_dmi chassis_asset_tag || true)"

IS_AZURE=0
if [[ "${CHASSIS_TAG}" == "7783-7084-3265-9085-8269-3286-77" ]]; then
  IS_AZURE=1
elif [[ "${SYS_VENDOR,,}" == *"microsoft corporation"* && "${PRODUCT_NAME,,}" == *"virtual machine"* ]]; then
  IS_AZURE=1
fi

if [[ "${IS_AZURE}" -ne 1 && "${ALLOW_NON_AZURE}" -ne 1 ]]; then
  echo "ERROR: Host DMI (${SYS_VENDOR:-unknown} / ${PRODUCT_NAME:-unknown}, chassis=${CHASSIS_TAG:-none}) does not match Microsoft Azure VM." >&2
  echo "       Use the matching worker profile ('vps' or 'gcp_vm') or pass --allow-non-azure for local testing." >&2
  exit 3
fi

umask 077
mkdir -p "${STATE_DIR}"
chmod 700 "${STATE_DIR}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_SRC="${SCRIPT_DIR}/fyp-worker-azure.service"

if [[ "${SKIP_SYSTEMD}" -eq 0 ]]; then
  mkdir -p "${SYSTEMD_USER_DIR}"
  chmod 700 "${SYSTEMD_USER_DIR}"
  if [[ -f "${UNIT_SRC}" ]]; then
    sed "s|%h/.local/share/fyp-worker|${STATE_DIR}|g" "${UNIT_SRC}" > "${SYSTEMD_USER_DIR}/fyp-worker-azure.service"
    chmod 600 "${SYSTEMD_USER_DIR}/fyp-worker-azure.service"
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
fi

if [[ -z "${HOST_LABEL}" ]]; then
  HOST_LABEL="$(hostname -f 2>/dev/null || hostname)"
fi

KNOWN_HOSTS_LINE=""
if [[ -r /etc/ssh/ssh_host_ed25519_key.pub ]]; then
  KEY_FIELDS="$(awk '{print $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub)"
  KNOWN_HOSTS_LINE="${HOST_LABEL} ${KEY_FIELDS}"
fi

cat <<EOF
=== FYP Microsoft Azure Linux VM Worker Bootstrap Ready ===
detected_dmi_vendor:  ${SYS_VENDOR:-unknown}
detected_dmi_product: ${PRODUCT_NAME:-unknown}
chassis_asset_tag:    ${CHASSIS_TAG:-none}
azure_attested:       ${IS_AZURE}
state_dir:            ${STATE_DIR} (mode 0700)
systemd_unit_dir:     ${SYSTEMD_USER_DIR}
vm_lifecycle_policy:  preserve_existing_vm (non-destructive)
cost_owner:           user_owned (configure Azure Cost Management budget alerts; free credits supported)
inference_boundary:   separate from Azure OpenAI / Azure AI Foundry hosted inference adapters
EOF

if [[ -n "${KNOWN_HOSTS_LINE}" ]]; then
  cat <<EOF

Pinned SSH known_hosts entry (paste into Workers -> Pinned SSH known_hosts):
${KNOWN_HOSTS_LINE}
EOF
fi
