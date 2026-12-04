#!/bin/sh
# Rootless Linux x86_64 installer, verifier, updater, rollback & uninstaller (B903).
# Requires only POSIX /bin/sh and standard GNU/Linux userland utilities
# (uname, sha256sum, awk, sed, grep, ln, mv, cp, rm, mkdir, chmod, readlink).
# No developer toolchain (python3, git, cargo, npm, node, cmake, uv) is required.

set -eu

SCRIPT_PATH=$0
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$SCRIPT_PATH")" && pwd)

usage() {
  cat <<'EOF'
Usage:
  install.sh <command> [options]

Commands:
  install          Verify host ABI & payload hashes, stage release, and activate atomically
  preflight        Inspect Linux x86_64 glibc ABI (FLG-020), bubblewrap (FLG-048), and Firefox BiDi
  verify           Verify SHA-256 integrity of payload or installed active release
  status           Print JSON status of installed releases, service state, and profile DB compatibility
  rollback         Atomically switch active release back to previous verified release (A23)
  enable-service   Explicitly enable & start optional systemd --user background supervisor
  disable-service  Disable & stop optional systemd --user background supervisor
  uninstall        Remove installed binaries, launchers, desktop entry, and unit (keeps user data by default)

Options:
  --prefix <dir>            Installation root (default: $HOME/.local)
  --state-dir <dir>         User profile/data directory (default: $XDG_DATA_HOME/dev.fyp.assistant)
  --xdg-data-home <dir>     XDG data directory for .desktop & icon (default: <prefix>/share)
  --xdg-config-home <dir>   XDG config directory for systemd user unit (default: $HOME/.config or <prefix>/etc/xdg)
  --release-id <id>         Explicit release slot identifier for install/upgrade
  --restore-backup <file>   Explicit 0600 SQLite backup to restore during schema-downgrade rollback (A23)
  --purge-data              Also delete --state-dir user data during uninstall (destructive; off by default)
  --require-confinement     Fail preflight/install if bubblewrap userns confinement is unavailable
  --glibc-override <ver>    Override detected host glibc version (for ABI preflight testing)
EOF
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit "${EXIT_CODE:-1}"
}

json_string() {
  file=$1
  key=$2
  sed -n "s/^[[:space:]]*\"$key\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" "$file" | head -n 1
}

json_number() {
  file=$1
  key=$2
  sed -n "s/^[[:space:]]*\"$key\"[[:space:]]*:[[:space:]]*\\([0-9][0-9]*\\).*/\\1/p" "$file" | head -n 1
}

# Compare dotted numeric versions (e.g. 2.43 >= 2.39 -> returns 0 if $1 >= $2, 1 otherwise).
version_ge() {
  awk -v a="$1" -v b="$2" 'BEGIN {
    na = split(a, pa, ".");
    nb = split(b, pb, ".");
    n = (na > nb ? na : nb);
    for (i = 1; i <= n; i++) {
      va = (i <= na ? pa[i] + 0 : 0);
      vb = (i <= nb ? pb[i] + 0 : 0);
      if (va > vb) exit 0;
      if (va < vb) exit 1;
    }
    exit 0;
  }'
}

detect_host_glibc() {
  if [ -n "${GLIBC_OVERRIDE:-}" ]; then
    printf '%s\n' "$GLIBC_OVERRIDE"
    return 0
  fi
  if [ -n "${FYP_INSTALLER_HOST_GLIBC_OVERRIDE:-}" ]; then
    printf '%s\n' "$FYP_INSTALLER_HOST_GLIBC_OVERRIDE"
    return 0
  fi
  if command -v getconf >/dev/null 2>&1; then
    gc=$(getconf GNU_LIBC_VERSION 2>/dev/null || true)
    case "$gc" in
      glibc\ *)
        printf '%s\n' "${gc#glibc }"
        return 0
        ;;
    esac
  fi
  if command -v ldd >/dev/null 2>&1; then
    ver=$(ldd --version 2>/dev/null | head -n 1 | sed -n 's/.* \([0-9][0-9]*\.[0-9][0-9.]*\)$/\1/p')
    if [ -n "$ver" ]; then
      printf '%s\n' "$ver"
      return 0
    fi
  fi
  printf '%s\n' "0.0"
}

verify_bundle_tree() {
  bundle_root=$1
  manifest_file="$bundle_root/build-manifest.json"
  [ -f "$manifest_file" ] || EXIT_CODE=11 die "Missing build-manifest.json in $bundle_root"
  [ ! -L "$manifest_file" ] || EXIT_CODE=11 die "Refusing symlinked build-manifest.json in $bundle_root"

  native_dir="$bundle_root/lib/Personal Assistant/service/native"
  [ -d "$native_dir" ] || EXIT_CODE=11 die "Missing native backend directory in $bundle_root"
  [ ! -L "$native_dir" ] || EXIT_CODE=11 die "Native backend directory must not be a symlink ($native_dir)"
  for f in "$native_dir"/*; do
    [ -e "$f" ] || continue
    [ ! -L "$f" ] || EXIT_CODE=11 die "Refusing symlink inside native backend directory: $f"
  done

  checksum_lines=$(awk -v base="$bundle_root" '
    /^[[:space:]]*"[^"]+"[[:space:]]*:[[:space:]]*"[0-9a-f]{64}"[[:space:]]*,?[[:space:]]*$/ {
      line = $0
      sub(/^[[:space:]]*"/, "", line)
      sha = line
      sub(/^.*":[[:space:]]*"/, "", sha)
      sub(/"[[:space:]]*,?[[:space:]]*$/, "", sha)
      rel = line
      sub(/":[[:space:]]*"[0-9a-f]{64}"[[:space:]]*,?[[:space:]]*$/, "", rel)
      print sha "  " base "/" rel
    }
  ' "$manifest_file")

  [ -n "$checksum_lines" ] || EXIT_CODE=11 die "build-manifest.json contained no valid SHA-256 entries"
  if ! printf '%s\n' "$checksum_lines" | sha256sum -c --status -; then
    EXIT_CODE=11 die "SHA-256 integrity verification failed for bundle at $bundle_root"
  fi
}

atomic_symlink() {
  target_val=$1
  link_path=$2
  tmp_link="${link_path}.tmp.$$"
  rm -f "$tmp_link"
  ln -s "$target_val" "$tmp_link"
  mv -Tf "$tmp_link" "$link_path"
}

COMMAND=${1:-}
if [ -z "$COMMAND" ] || [ "$COMMAND" = "-h" ] || [ "$COMMAND" = "--help" ]; then
  usage
  exit 0
fi
shift

PREFIX=""
STATE_DIR=""
XDG_DATA_DIR=""
XDG_CONFIG_DIR=""
RELEASE_ID=""
RESTORE_BACKUP=""
PURGE_DATA=0
REQUIRE_CONFINEMENT=0
GLIBC_OVERRIDE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)
      PREFIX=$2
      shift 2
      ;;
    --state-dir)
      STATE_DIR=$2
      shift 2
      ;;
    --xdg-data-home)
      XDG_DATA_DIR=$2
      shift 2
      ;;
    --xdg-config-home)
      XDG_CONFIG_DIR=$2
      shift 2
      ;;
    --release-id)
      RELEASE_ID=$2
      shift 2
      ;;
    --restore-backup)
      RESTORE_BACKUP=$2
      shift 2
      ;;
    --purge-data)
      PURGE_DATA=1
      shift 1
      ;;
    --require-confinement)
      REQUIRE_CONFINEMENT=1
      shift 1
      ;;
    --glibc-override)
      GLIBC_OVERRIDE=$2
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown option: $1"
      ;;
  esac
done

# When invoked as installed <prefix>/bin/personal-assistant-ctl, infer default PREFIX from binary location.
if [ -z "$PREFIX" ]; then
  if [ "$(basename -- "$SCRIPT_PATH")" = "personal-assistant-ctl" ]; then
    PREFIX=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
  else
    PREFIX="${HOME:-/tmp}/.local"
  fi
fi
mkdir -p "$PREFIX"
PREFIX=$(CDPATH= cd -- "$PREFIX" && pwd)
APP_HOME="$PREFIX/lib/personal-assistant"

# Load saved installation paths when running management commands on an existing prefix.
CONFIG_FILE="$APP_HOME/install-config.env"
if [ -f "$CONFIG_FILE" ]; then
  # shellcheck disable=SC1090
  . "$CONFIG_FILE"
fi

if [ -z "$STATE_DIR" ]; then
  if [ -n "${SAVED_STATE_DIR:-}" ]; then
    STATE_DIR=$SAVED_STATE_DIR
  elif [ -n "${XDG_DATA_HOME:-}" ]; then
    STATE_DIR="$XDG_DATA_HOME/dev.fyp.assistant"
  else
    STATE_DIR="${HOME:-$PREFIX}/$( [ -n "${HOME:-}" ] && printf '.local/share/dev.fyp.assistant' || printf 'state/dev.fyp.assistant' )"
  fi
fi

if [ -z "$XDG_DATA_DIR" ]; then
  XDG_DATA_DIR="${SAVED_XDG_DATA_DIR:-$PREFIX/share}"
fi

if [ -z "$XDG_CONFIG_DIR" ]; then
  if [ -n "${SAVED_XDG_CONFIG_DIR:-}" ]; then
    XDG_CONFIG_DIR=$SAVED_XDG_CONFIG_DIR
  elif [ "$PREFIX" = "${HOME:-}/.local" ] && [ -n "${HOME:-}" ]; then
    XDG_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
  else
    XDG_CONFIG_DIR="$PREFIX/etc/xdg"
  fi
fi

# Locate installer-manifest.json (from installer directory or installed APP_HOME).
if [ -f "$SCRIPT_DIR/installer-manifest.json" ]; then
  INSTALLER_MANIFEST="$SCRIPT_DIR/installer-manifest.json"
elif [ -f "$APP_HOME/installer-manifest.json" ]; then
  INSTALLER_MANIFEST="$APP_HOME/installer-manifest.json"
else
  INSTALLER_MANIFEST=""
fi

run_preflight() {
  arch=$(uname -m)
  if [ "$arch" != "x86_64" ]; then
    EXIT_CODE=10 die "Unsupported CPU architecture '$arch'; this package targets Linux x86_64."
  fi

  req_glibc="2.39"
  min_ff="128"
  if [ -n "$INSTALLER_MANIFEST" ] && [ -f "$INSTALLER_MANIFEST" ]; then
    parsed_glibc=$(json_string "$INSTALLER_MANIFEST" "artifact_glibc_floor")
    [ -n "$parsed_glibc" ] && req_glibc=$parsed_glibc
    parsed_ff=$(json_number "$INSTALLER_MANIFEST" "min_firefox_major")
    [ -n "$parsed_ff" ] && min_ff=$parsed_ff
  fi

  host_glibc=$(detect_host_glibc)
  if ! version_ge "$host_glibc" "$req_glibc"; then
    EXIT_CODE=10 die "Incompatible GNU libc ABI (FLG-020): host provides glibc $host_glibc, but this native artifact requires GLIBC_$req_glibc+. Build fyp-inference on the target older-glibc baseline (e.g. Ubuntu 24.04) or install on a GLIBC $req_glibc+ host (e.g. Fedora 44)."
  fi

  bwrap_state="available"
  bwrap_note="ok"
  if [ ! -x /usr/bin/bwrap ]; then
    bwrap_state="missing_fail_closed"
    bwrap_note="Install host package 'bubblewrap' (/usr/bin/bwrap) to enable confined command, web, and browser tools (FLG-048)."
  else
    if /usr/bin/bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL --clearenv \
         --setenv PATH /usr/bin:/bin --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
         --ro-bind-try /lib64 /lib64 --dev /dev --proc /proc --tmpfs /tmp -- /usr/bin/sh -c 'echo confined' >/dev/null 2>&1; then
      bwrap_state="available"
      bwrap_note="unprivileged user namespaces verified"
    else
      bwrap_state="blocked_userns_fail_closed"
      if [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = "1" ]; then
        bwrap_note="Ubuntu/AppArmor restricts unprivileged user namespaces (kernel.apparmor_restrict_unprivileged_userns=1); configure an AppArmor profile for /usr/bin/bwrap (FLG-048)."
      else
        bwrap_note="Unprivileged user namespaces could not start; confined command/browser tools will fail closed (FLG-048)."
      fi
    fi
  fi

  if [ "$REQUIRE_CONFINEMENT" -eq 1 ] && [ "$bwrap_state" != "available" ]; then
    EXIT_CODE=12 die "Bubblewrap confinement required (--require-confinement) but unavailable: $bwrap_note"
  fi

  ff_state="missing_fail_closed"
  ff_ver=""
  if [ -x /usr/bin/firefox ]; then
    ff_raw=$(HOME=/tmp TMPDIR=/tmp MOZ_CRASHREPORTER_DISABLE=1 /usr/bin/firefox --version 2>/dev/null | head -n 1 || true)
    ff_ver=$(printf '%s\n' "$ff_raw" | sed -n 's/.*Firefox[[:space:]]*\([0-9][0-9.]*\).*/\1/p')
    ff_major=${ff_ver%%.*}
    if [ -n "$ff_major" ] && [ "$ff_major" -ge "$min_ff" ] 2>/dev/null; then
      ff_state="qualified"
    else
      ff_state="outdated_fail_closed"
    fi
  fi

  curl_ok=false
  [ -x /usr/bin/curl ] && curl_ok=true
  ssh_ok=false
  [ -x /usr/bin/ssh ] && ssh_ok=true
  node_state="absent_optional"
  if [ -x /usr/bin/node ]; then
    nver=$(/usr/bin/node --version 2>/dev/null | sed 's/^v//' || true)
    nmaj=${nver%%.*}
    if [ -n "$nmaj" ] && [ "$nmaj" -ge 22 ] 2>/dev/null; then
      node_state="qualified_$nver"
    else
      node_state="older_than_22_${nver:-unknown}"
    fi
  fi

  cat <<EOF
{
  "passed": true,
  "architecture": "$arch",
  "host_glibc": "$host_glibc",
  "required_glibc_floor": "$req_glibc",
  "bubblewrap_status": "$bwrap_state",
  "bubblewrap_detail": "$bwrap_note",
  "firefox_bidi_status": "$ff_state",
  "firefox_version": "${ff_ver:-none}",
  "min_firefox_major": $min_ff,
  "curl_available": $curl_ok,
  "ssh_available": $ssh_ok,
  "nodejs_acp_status": "$node_state"
}
EOF
}

case "$COMMAND" in
  preflight)
    run_preflight
    ;;

  verify)
    if [ -d "$SCRIPT_DIR/payload/personal-assistant" ] && [ ! -d "$APP_HOME/current" ]; then
      target="$SCRIPT_DIR/payload/personal-assistant"
    else
      [ -L "$APP_HOME/current" ] || die "No active installation found under $APP_HOME"
      target=$(readlink -f "$APP_HOME/current")
    fi
    verify_bundle_tree "$target"
    printf '{"verified": true, "target": "%s"}\n' "$target"
    ;;

  install)
    PAYLOAD_DIR="$SCRIPT_DIR/payload/personal-assistant"
    [ -d "$PAYLOAD_DIR" ] || die "Installer payload missing at $PAYLOAD_DIR"
    [ -f "$SCRIPT_DIR/installer-manifest.json" ] || die "Missing installer-manifest.json"

    PREFLIGHT_JSON=$(run_preflight)
    verify_bundle_tree "$PAYLOAD_DIR"

    if [ -z "$RELEASE_ID" ]; then
      RELEASE_ID=$(json_string "$SCRIPT_DIR/installer-manifest.json" "release_id")
      [ -n "$RELEASE_ID" ] || RELEASE_ID="0.1.0"
    fi
    SCHEMA_VER=$(json_number "$SCRIPT_DIR/installer-manifest.json" "schema_version")
    [ -n "$SCHEMA_VER" ] || SCHEMA_VER=19

    INCOMING_SUP="$PAYLOAD_DIR/lib/Personal Assistant/service/fyp-supervisor"
    [ -x "$INCOMING_SUP" ] || die "Incoming supervisor binary is not executable"

    # Check profile database compatibility BEFORE mutating installation slots.
    if [ -f "$STATE_DIR/canonical.sqlite" ]; then
      set +e
      DB_CHECK=$("$INCOMING_SUP" --state "$STATE_DIR" --check-db-state 2>&1)
      DB_RC=$?
      set -e
      if [ "$DB_RC" -eq 2 ]; then
        EXIT_CODE=20 die "Profile database in $STATE_DIR uses a newer schema than incoming release $RELEASE_ID: $DB_CHECK"
      elif [ "$DB_RC" -ne 0 ]; then
        EXIT_CODE=21 die "Unable to verify profile database in $STATE_DIR: $DB_CHECK"
      fi
    fi

    OLD_REL=""
    if [ -L "$APP_HOME/current" ]; then
      OLD_TARGET=$(readlink "$APP_HOME/current")
      OLD_REL=$(basename -- "$OLD_TARGET")
      if [ -f "$STATE_DIR/canonical.sqlite" ] && [ "$OLD_REL" != "$RELEASE_ID" ]; then
        STAMP=$(date -u +%Y%m%dT%H%M%SZ)
        BACKUP_PATH="$STATE_DIR/canonical.sqlite.pre-upgrade-${OLD_REL}-to-${RELEASE_ID}-${STAMP}"
        "$INCOMING_SUP" --state "$STATE_DIR" --create-db-backup "$BACKUP_PATH" >/dev/null
      fi
    fi

    mkdir -p "$APP_HOME/releases" "$PREFIX/bin"
    STAGE_REL="$APP_HOME/releases/.stage-${RELEASE_ID}-$$"
    rm -rf "$STAGE_REL"
    mkdir -p "$STAGE_REL"
    cp -a "$PAYLOAD_DIR/." "$STAGE_REL/"
    cp -f "$SCRIPT_DIR/installer-manifest.json" "$STAGE_REL/installer-manifest.json"
    cat >"$STAGE_REL/release-info.json" <<EOF
{
  "release_id": "$RELEASE_ID",
  "schema_version": $SCHEMA_VER
}
EOF
    chmod 0644 "$STAGE_REL/installer-manifest.json" "$STAGE_REL/release-info.json"
    verify_bundle_tree "$STAGE_REL"

    DEST_REL="$APP_HOME/releases/$RELEASE_ID"
    if [ -d "$DEST_REL" ]; then
      RETIRED_REL="$APP_HOME/releases/.retired-${RELEASE_ID}-$$"
      mv "$DEST_REL" "$RETIRED_REL"
      mv "$STAGE_REL" "$DEST_REL"
      rm -rf "$RETIRED_REL"
    else
      mv "$STAGE_REL" "$DEST_REL"
    fi

    if [ -n "$OLD_REL" ] && [ "$OLD_REL" != "$RELEASE_ID" ] && [ -d "$APP_HOME/releases/$OLD_REL" ]; then
      atomic_symlink "releases/$OLD_REL" "$APP_HOME/previous"
    fi
    atomic_symlink "releases/$RELEASE_ID" "$APP_HOME/current"

    cp -f "$SCRIPT_DIR/installer-manifest.json" "$APP_HOME/installer-manifest.json"
    mkdir -p "$APP_HOME/templates"
    cp -f "$SCRIPT_DIR/personal-assistant.desktop.in" "$APP_HOME/templates/personal-assistant.desktop.in"
    cp -f "$SCRIPT_DIR/personal-assistant.svg" "$APP_HOME/templates/personal-assistant.svg"
    cp -f "$SCRIPT_DIR/personal-assistant-supervisor.service.in" "$APP_HOME/templates/personal-assistant-supervisor.service.in"

    cat >"$CONFIG_FILE" <<EOF
SAVED_STATE_DIR='$STATE_DIR'
SAVED_XDG_DATA_DIR='$XDG_DATA_DIR'
SAVED_XDG_CONFIG_DIR='$XDG_CONFIG_DIR'
EOF
    chmod 0600 "$CONFIG_FILE"

    # Write rootless launchers that resolve current/ to a real path so Tauri finds current/lib/Personal Assistant/service
    # and NativeRuntime sees a real non-symlink native/ directory.
    cat >"$PREFIX/bin/personal-assistant" <<EOF
#!/bin/sh
set -eu
ACTIVE=\$(readlink -f "$APP_HOME/current")
exec "\$ACTIVE/bin/fyp-desktop" "\$@"
EOF
    chmod 0755 "$PREFIX/bin/personal-assistant"

    cat >"$PREFIX/bin/personal-assistant-supervisor" <<EOF
#!/bin/sh
set -eu
ACTIVE=\$(readlink -f "$APP_HOME/current")
exec "\$ACTIVE/lib/Personal Assistant/service/fyp-supervisor" "\$@"
EOF
    chmod 0755 "$PREFIX/bin/personal-assistant-supervisor"

    cp -f "$SCRIPT_PATH" "$PREFIX/bin/personal-assistant-ctl"
    chmod 0755 "$PREFIX/bin/personal-assistant-ctl"

    ICON_DEST="$XDG_DATA_DIR/icons/hicolor/scalable/apps/personal-assistant.svg"
    DESKTOP_DEST="$XDG_DATA_DIR/applications/personal-assistant.desktop"
    UNIT_DEST="$XDG_CONFIG_DIR/systemd/user/personal-assistant-supervisor.service"
    mkdir -p "$(dirname -- "$ICON_DEST")" "$(dirname -- "$DESKTOP_DEST")" "$(dirname -- "$UNIT_DEST")"

    cp -f "$SCRIPT_DIR/personal-assistant.svg" "$ICON_DEST"
    chmod 0644 "$ICON_DEST"

    sed \
      -e "s|@EXEC_PATH@|$PREFIX/bin/personal-assistant|g" \
      -e "s|@ICON_PATH@|$ICON_DEST|g" \
      "$SCRIPT_DIR/personal-assistant.desktop.in" >"$DESKTOP_DEST"
    chmod 0644 "$DESKTOP_DEST"

    # Installed DISABLED by default (R11 / B603): never auto-enabled or auto-started by install.sh.
    sed \
      -e "s|@APP_HOME@|$APP_HOME|g" \
      -e "s|@SUPERVISOR_EXEC@|$PREFIX/bin/personal-assistant-supervisor|g" \
      -e "s|@STATE_DIR@|$STATE_DIR|g" \
      "$SCRIPT_DIR/personal-assistant-supervisor.service.in" >"$UNIT_DEST"
    chmod 0644 "$UNIT_DEST"

    cat <<EOF
{
  "installed": true,
  "prefix": "$PREFIX",
  "release_id": "$RELEASE_ID",
  "previous_release_id": "${OLD_REL:-none}",
  "state_dir": "$STATE_DIR",
  "desktop_launcher": "$PREFIX/bin/personal-assistant",
  "control_cli": "$PREFIX/bin/personal-assistant-ctl",
  "desktop_entry": "$DESKTOP_DEST",
  "systemd_user_unit": "$UNIT_DEST",
  "background_service_auto_enabled": false,
  "preflight": $PREFLIGHT_JSON
}
EOF
    ;;

  status)
    if [ ! -L "$APP_HOME/current" ]; then
      printf '{"installed": false, "prefix": "%s"}\n' "$PREFIX"
      exit 0
    fi
    CUR_REL=$(basename -- "$(readlink "$APP_HOME/current")")
    PREV_REL="none"
    if [ -L "$APP_HOME/previous" ]; then
      PREV_REL=$(basename -- "$(readlink "$APP_HOME/previous")")
    fi
    ACTIVE_DIR=$(readlink -f "$APP_HOME/current")
    SUP_BIN="$ACTIVE_DIR/lib/Personal Assistant/service/fyp-supervisor"
    set +e
    DB_JSON=$("$SUP_BIN" --state "$STATE_DIR" --check-db-state 2>/dev/null)
    set -e
    [ -n "$DB_JSON" ] || DB_JSON='{"exists": false}'
    cat <<EOF
{
  "installed": true,
  "prefix": "$PREFIX",
  "state_dir": "$STATE_DIR",
  "current_release": "$CUR_REL",
  "previous_release": "$PREV_REL",
  "desktop_launcher": "$PREFIX/bin/personal-assistant",
  "desktop_entry": "$XDG_DATA_DIR/applications/personal-assistant.desktop",
  "systemd_user_unit": "$XDG_CONFIG_DIR/systemd/user/personal-assistant-supervisor.service",
  "database": $DB_JSON
}
EOF
    ;;

  rollback)
    [ -L "$APP_HOME/current" ] || die "No active installation found under $APP_HOME"
    [ -L "$APP_HOME/previous" ] || EXIT_CODE=22 die "No previous release slot is recorded for rollback under $APP_HOME"
    CUR_REL=$(basename -- "$(readlink "$APP_HOME/current")")
    PREV_REL=$(basename -- "$(readlink "$APP_HOME/previous")")
    PREV_DIR="$APP_HOME/releases/$PREV_REL"
    [ -d "$PREV_DIR" ] || EXIT_CODE=22 die "Previous release directory $PREV_DIR is missing"

    verify_bundle_tree "$PREV_DIR"

    PREV_SUP="$PREV_DIR/lib/Personal Assistant/service/fyp-supervisor"
    if [ -f "$STATE_DIR/canonical.sqlite" ]; then
      set +e
      DB_CHECK=$("$PREV_SUP" --state "$STATE_DIR" --check-db-state 2>&1)
      DB_RC=$?
      set -e
      if [ "$DB_RC" -eq 2 ]; then
        if [ -z "$RESTORE_BACKUP" ]; then
          EXIT_CODE=20 die "Rollback refused (A23 schema-downgrade guard): profile database in $STATE_DIR was migrated to a newer schema incompatible with release $PREV_REL ($DB_CHECK). Re-run with --restore-backup <pre-upgrade-backup-file> to restore a compatible 0600 database snapshot."
        fi
        [ -f "$RESTORE_BACKUP" ] || EXIT_CODE=21 die "Specified --restore-backup file does not exist: $RESTORE_BACKUP"
        [ ! -L "$RESTORE_BACKUP" ] || EXIT_CODE=21 die "Refusing symlinked --restore-backup file: $RESTORE_BACKUP"

        TMP_CHECK_DIR="$STATE_DIR/.rollback-verify-$$"
        rm -rf "$TMP_CHECK_DIR"
        mkdir -p "$TMP_CHECK_DIR"
        chmod 0700 "$TMP_CHECK_DIR"
        cp -f "$RESTORE_BACKUP" "$TMP_CHECK_DIR/canonical.sqlite"
        chmod 0600 "$TMP_CHECK_DIR/canonical.sqlite"
        set +e
        BK_CHECK=$("$PREV_SUP" --state "$TMP_CHECK_DIR" --check-db-state 2>&1)
        BK_RC=$?
        set -e
        rm -rf "$TMP_CHECK_DIR"
        if [ "$BK_RC" -ne 0 ]; then
          EXIT_CODE=20 die "Selected backup $RESTORE_BACKUP is not compatible with release $PREV_REL: $BK_CHECK"
        fi

        STAMP=$(date -u +%Y%m%dT%H%M%SZ)
        PARKED="$STATE_DIR/canonical.sqlite.parked-before-rollback-${STAMP}"
        mv "$STATE_DIR/canonical.sqlite" "$PARKED"
        chmod 0600 "$PARKED"
        rm -f "$STATE_DIR/canonical.sqlite-wal" "$STATE_DIR/canonical.sqlite-shm"
        TMP_RESTORE="$STATE_DIR/.canonical.sqlite.restore.$$"
        cp -f "$RESTORE_BACKUP" "$TMP_RESTORE"
        chmod 0600 "$TMP_RESTORE"
        mv -f "$TMP_RESTORE" "$STATE_DIR/canonical.sqlite"
      elif [ "$DB_RC" -ne 0 ]; then
        EXIT_CODE=21 die "Unable to validate profile database before rollback: $DB_CHECK"
      fi
    fi

    atomic_symlink "releases/$PREV_REL" "$APP_HOME/current"
    atomic_symlink "releases/$CUR_REL" "$APP_HOME/previous"
    verify_bundle_tree "$(readlink -f "$APP_HOME/current")"

    cat <<EOF
{
  "rolled_back": true,
  "active_release": "$PREV_REL",
  "previous_release": "$CUR_REL",
  "restored_backup": "${RESTORE_BACKUP:-none}"
}
EOF
    ;;

  enable-service)
    UNIT_DEST="$XDG_CONFIG_DIR/systemd/user/personal-assistant-supervisor.service"
    [ -f "$UNIT_DEST" ] || die "Unit file not found at $UNIT_DEST; run install first"
    command -v systemctl >/dev/null 2>&1 || die "systemctl is not available on this host"
    systemctl --user daemon-reload
    systemctl --user enable --now personal-assistant-supervisor.service
    printf '{"background_service": "enabled", "unit": "%s"}\n' "$UNIT_DEST"
    ;;

  disable-service)
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user disable --now personal-assistant-supervisor.service >/dev/null 2>&1 || true
      systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    printf '{"background_service": "disabled"}\n'
    ;;

  uninstall)
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user disable --now personal-assistant-supervisor.service >/dev/null 2>&1 || true
      systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi

    rm -f "$PREFIX/bin/personal-assistant" \
          "$PREFIX/bin/personal-assistant-supervisor" \
          "$PREFIX/bin/personal-assistant-ctl" \
          "$XDG_DATA_DIR/applications/personal-assistant.desktop" \
          "$XDG_DATA_DIR/icons/hicolor/scalable/apps/personal-assistant.svg" \
          "$XDG_CONFIG_DIR/systemd/user/personal-assistant-supervisor.service"
    rm -rf "$APP_HOME"

    DATA_PURGED=false
    if [ "$PURGE_DATA" -eq 1 ]; then
      if [ -n "$STATE_DIR" ] && [ "$STATE_DIR" != "/" ] && [ "$STATE_DIR" != "${HOME:-}" ]; then
        rm -rf "$STATE_DIR"
        DATA_PURGED=true
      fi
    fi

    cat <<EOF
{
  "uninstalled": true,
  "prefix": "$PREFIX",
  "state_dir": "$STATE_DIR",
  "user_data_purged": $DATA_PURGED
}
EOF
    ;;

  *)
    die "Unknown command '$COMMAND'. Run with --help for usage."
    ;;
esac
