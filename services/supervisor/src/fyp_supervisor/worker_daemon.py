#!/usr/bin/env python3
"""Self-contained stdlib-only remote worker protocol & daemon (M7 B701+).

Runs on any Linux x86_64/aarch64 host with Python 3.10+ using ONLY the Python
standard library so host GLIBC differences (e.g. Ubuntu 24.04 GLIBC 2.39 vs
Fedora 44 GLIBC 2.43, FLG-020) never require copying incompatible ELF binaries
or installing global packages on a shared VPS.

Transports sharing the exact same versioned protocol (`fyp.worker.v1`) and
mutual HMAC-SHA256 request/response signing:
1. `rpc --state-dir <dir>`: single request/response over stdin/stdout (invoked
   over OpenSSH with pinned `known_hosts` and `StrictHostKeyChecking=yes`, zero
   public TCP ports).
2. `serve-https --state-dir <dir> --host <ip> --port <port> --cert <pem> --key <pem>`:
   TLS 1.2+ HTTPS worker endpoint for `https_worker` transport.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import difflib
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shutil
import signal
import sqlite3
import ssl
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import uuid

PROTOCOL_VERSION = "fyp.worker.v1"
MAX_CLOCK_SKEW_SEC = 300
SUPPORTED_TOOLS = [
    "workspace.list",
    "workspace.read",
    "workspace.search",
    "workspace.write",
    "command.run",
]


class FencedOutError(RuntimeError):
    def __init__(self, message: str, *, error_kind: str = "fenced_out") -> None:
        super().__init__(message)
        self.error_kind = error_kind


class _MissingDependencyError(RuntimeError):
    """Raised when a remote job depends on an unsynced laptop-only resource or unavailable remote runtime (`A18`)."""


class _PolicyViolationError(RuntimeError):
    """Raised when a remote step attempts an ungranted tool or out-of-workspace path escape."""


WORKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_requests (
    request_id TEXT PRIMARY KEY,
    created_epoch INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS seen_requests_epoch ON seen_requests(created_epoch);
CREATE TABLE IF NOT EXISTS worker_fences (
    logical_task_id TEXT PRIMARY KEY,
    highest_fencing_token INTEGER NOT NULL CHECK(highest_fencing_token >= 1),
    dispatch_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    manifest_sha256 TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    files_json TEXT NOT NULL,
    selected_memory_json TEXT NOT NULL,
    bundle_dir TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size >= 0),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_jobs (
    dispatch_id TEXT PRIMARY KEY,
    logical_task_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    kind TEXT NOT NULL,
    objective TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL,
    allow_remote_inference INTEGER NOT NULL,
    allow_remote_tools INTEGER NOT NULL,
    max_steps INTEGER NOT NULL,
    steps_completed INTEGER NOT NULL DEFAULT 0,
    max_seconds INTEGER NOT NULL,
    wakeup_interval_seconds INTEGER,
    required_laptop_paths_json TEXT NOT NULL DEFAULT '[]',
    remote_actions_json TEXT NOT NULL DEFAULT '[]',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    fencing_token INTEGER NOT NULL CHECK(fencing_token >= 1),
    lease_seconds INTEGER NOT NULL CHECK(lease_seconds >= 1),
    lease_expires_at TEXT NOT NULL,
    status TEXT NOT NULL,
    cancel_state TEXT NOT NULL DEFAULT 'none',
    output_summary TEXT NOT NULL DEFAULT '',
    missing_dependency TEXT,
    error_kind TEXT,
    error TEXT,
    workspace_dir TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT,
    UNIQUE(logical_task_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS worker_jobs_logical ON worker_jobs(logical_task_id, fencing_token DESC);
CREATE TABLE IF NOT EXISTS worker_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    dispatch_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS worker_events_dispatch ON worker_events(dispatch_id, seq ASC);
CREATE TABLE IF NOT EXISTS worker_wakeups (
    wakeup_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    eligible_at_epoch REAL NOT NULL,
    interval_seconds INTEGER,
    cursor_sha256 TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS worker_wakeups_due ON worker_wakeups(state, eligible_at_epoch ASC);
CREATE TABLE IF NOT EXISTS worker_artifacts (
    artifact_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL,
    relative_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_changesets (
    changeset_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    base_sha256 TEXT,
    remote_after_sha256 TEXT NOT NULL,
    after_content TEXT NOT NULL,
    diff TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(dispatch_id, relative_path)
);
CREATE TABLE IF NOT EXISTS worker_deleted_tombstones (
    dispatch_id TEXT PRIMARY KEY,
    deletion_id TEXT NOT NULL,
    wiped_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def clean_relative_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 1000 or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ValueError(f"Unsafe relative path {raw!r}")
    parts = PurePosixPath(raw).parts
    if not parts or any(p in ("..", ".") for p in parts):
        raise ValueError(f"Path traversal rejected in {raw!r}")
    normalized = str(PurePosixPath(*parts))
    if normalized != raw.rstrip("/"):
        raise ValueError(f"Non-canonical relative path {raw!r}")
    return normalized


def compute_snapshot_sha256(
    files_meta: list[dict[str, Any]],
    memory_meta: list[dict[str, Any]],
) -> str:
    norm_files = sorted(
        (
            {
                "relative_path": clean_relative_path(str(f["relative_path"])),
                "byte_size": int(f["byte_size"]),
                "sha256": str(f["sha256"]).lower(),
            }
            for f in files_meta
        ),
        key=lambda x: x["relative_path"],
    )
    norm_mem = sorted(
        (
            {
                "fact_id": str(m["fact_id"]),
                "sensitivity": str(m["sensitivity"]),
                "sha256": str(m["sha256"]).lower(),
            }
            for m in memory_meta
        ),
        key=lambda x: x["fact_id"],
    )
    return hashlib.sha256(
        canonical_json({"version": 1, "files": norm_files, "selected_memory": norm_mem}).encode("utf-8")
    ).hexdigest()



def compute_request_hmac(
    secret_hex: str,
    *,
    protocol_version: str,
    request_id: str,
    timestamp: int,
    enrollment_id: str,
    method: str,
    params: dict[str, Any],
) -> str:
    key = bytes.fromhex(secret_hex)
    msg = f"req|{protocol_version}|{request_id}|{timestamp}|{enrollment_id}|{method}|{canonical_json(params)}"
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def compute_response_hmac(
    secret_hex: str,
    *,
    protocol_version: str,
    request_id: str,
    worker_instance_id: str,
    worker_identity_fingerprint: str,
    ok: bool,
    payload: dict[str, Any],
) -> str:
    key = bytes.fromhex(secret_hex)
    msg = (
        f"resp|{protocol_version}|{request_id}|{worker_instance_id}|"
        f"{worker_identity_fingerprint}|{1 if ok else 0}|{canonical_json(payload)}"
    )
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    if path.is_symlink():
        raise RuntimeError(f"Refusing symlink {path}")
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    tmp.replace(path)


def _read_os_pretty_name() -> str:
    os_rel = Path("/etc/os-release")
    if os_rel.is_file():
        try:
            for line in os_rel.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')[:120]
        except OSError:
            pass
    return platform.platform()[:120]


def _read_ram_total_mb() -> int:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1]) // 1024
        except OSError:
            pass
    return 0


def _pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_trimmed_file(path: Path) -> str:
    try:
        if path.is_file() and not path.is_symlink():
            return path.read_text(encoding="utf-8", errors="replace").strip()[:120]
    except OSError:
        pass
    return ""


def _detect_host_platform(dmi_dir: Path | None = None) -> tuple[str, str, str]:
    """Classify Linux VM hypervisor/cloud platform from world-readable DMI tables (zero network / zero IMDS)."""
    env_dmi = os.environ.get("FYP_WORKER_DMI_DIR", "").strip()
    root = dmi_dir if dmi_dir is not None else (Path(env_dmi) if env_dmi else Path("/sys/class/dmi/id"))
    vendor = _read_trimmed_file(root / "sys_vendor") or _read_trimmed_file(root / "board_vendor")
    product = _read_trimmed_file(root / "product_name")
    chassis_tag = _read_trimmed_file(root / "chassis_asset_tag")
    vendor_low = vendor.lower()
    product_low = product.lower()
    if "google compute engine" in product_low or ("google" in vendor_low and "compute engine" in product_low):
        return "gcp_compute_engine", vendor, product
    if chassis_tag == "7783-7084-3265-9085-8269-3286-77" or (
        "microsoft corporation" in vendor_low and "virtual machine" in product_low
    ):
        return "azure_vm", vendor, product
    if vendor or product or sys.platform.startswith("linux"):
        return "generic_linux", vendor, product
    return "unknown", vendor, product


class WorkerState:
    """Private 0700 worker state directory, persistent identity, and SQLite ledger."""

    def __init__(
        self,
        state_dir: Path,
        *,
        advertised_protocol_version: str = PROTOCOL_VERSION,
        dmi_dir: Path | None = None,
    ) -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        if self.state_dir.is_symlink():
            raise RuntimeError("Worker state directory cannot be a symlink")
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.chmod(0o700)
        self.protocol_version = advertised_protocol_version
        self.dmi_dir = Path(dmi_dir).expanduser().resolve() if dmi_dir is not None else None
        self.identity_path = self.state_dir / "identity.json"
        self.enrollment_path = self.state_dir / "enrollment.json"
        self.daemon_pid_path = self.state_dir / "daemon.pid"
        self.daemon_meta_path = self.state_dir / "daemon_meta.json"
        self.db_path = self.state_dir / "worker.sqlite"
        if self.db_path.is_symlink():
            raise RuntimeError("Worker database cannot be a symlink")
        self.db_path.touch(mode=0o600, exist_ok=True)
        self.db_path.chmod(0o600)
        self._lock = threading.RLock()
        self._exec_lock = threading.Lock()
        self.on_step_committed: Callable[[str, int], None] | None = None
        self.db = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None, timeout=10.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA secure_delete=ON")
        with self.transaction() as db:
            db.executescript(WORKER_SCHEMA)
        self.worker_instance_id, self.worker_identity_fingerprint = self._load_or_create_identity()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            nested = self.db.in_transaction
            sp = f"sp_{uuid.uuid4().hex}"
            if nested:
                self.db.execute(f"SAVEPOINT {sp}")
            else:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                if nested:
                    self.db.execute(f"RELEASE {sp}")
                else:
                    self.db.commit()
            except BaseException:
                if nested:
                    self.db.execute(f"ROLLBACK TO {sp}")
                    self.db.execute(f"RELEASE {sp}")
                elif self.db.in_transaction:
                    self.db.rollback()
                raise

    def _load_or_create_identity(self) -> tuple[str, str]:
        if self.identity_path.exists():
            st = self.identity_path.stat()
            if not stat.S_ISREG(st.st_mode):
                raise RuntimeError("Worker identity file must be regular")
            if st.st_mode & 0o077:
                self.identity_path.chmod(0o600)
            data = json.loads(self.identity_path.read_text(encoding="utf-8"))
            inst_id = str(data["worker_instance_id"])
            ident_sec = str(data["identity_secret_hex"])
        else:
            inst_id = str(uuid.uuid4())
            ident_sec = secrets.token_hex(32)
            _write_private_json(
                self.identity_path,
                {
                    "version": 1,
                    "worker_instance_id": inst_id,
                    "identity_secret_hex": ident_sec,
                    "created_at": utc_now(),
                },
            )
        fp = hashlib.sha256(f"fyp.worker.identity.v1:{inst_id}:{ident_sec}".encode("utf-8")).hexdigest()[:32]
        return inst_id, fp

    def write_enrollment(self, *, enrollment_id: str, hmac_secret_hex: str) -> None:
        if len(hmac_secret_hex) < 32:
            raise ValueError("HMAC secret must be at least 16 bytes hex")
        bytes.fromhex(hmac_secret_hex)
        _write_private_json(
            self.enrollment_path,
            {
                "version": 1,
                "enrollment_id": enrollment_id,
                "hmac_secret_hex": hmac_secret_hex,
                "revoked": False,
                "allow_remote_inference": False,
                "allow_remote_tools": False,
                "updated_at": utc_now(),
            },
        )

    def read_enrollment(self) -> dict[str, Any] | None:
        if not self.enrollment_path.exists():
            return None
        st = self.enrollment_path.stat()
        if st.st_mode & 0o077:
            self.enrollment_path.chmod(0o600)
        return json.loads(self.enrollment_path.read_text(encoding="utf-8"))

    def discover_capabilities(self) -> dict[str, Any]:
        libc_pair = [p for p in platform.libc_ver() if p]
        try:
            disk_free_mb = shutil.disk_usage(self.state_dir).free // (1024 * 1024)
        except OSError:
            disk_free_mb = 0
        daemon_running = False
        systemd_service_active = bool(os.environ.get("INVOCATION_ID"))
        if self.daemon_pid_path.is_file():
            try:
                pid = int(self.daemon_pid_path.read_text(encoding="utf-8").strip())
                daemon_running = _pid_alive(pid)
            except (OSError, ValueError):
                daemon_running = False
        if daemon_running and self.daemon_meta_path.is_file():
            try:
                meta = json.loads(self.daemon_meta_path.read_text(encoding="utf-8"))
                systemd_service_active = systemd_service_active or bool(meta.get("systemd_invocation"))
            except (OSError, json.JSONDecodeError):
                pass
        try:
            mode_octal = f"0{stat.S_IMODE(self.state_dir.stat().st_mode):03o}"
        except OSError:
            mode_octal = ""
        detected_platform, dmi_vendor, dmi_product = _detect_host_platform(self.dmi_dir)
        with self._lock:
            active_jobs = int(
                self.db.execute(
                    "SELECT count(*) FROM worker_jobs WHERE status IN ('queued','leased','running','waiting_input','checkpointed')"
                ).fetchone()[0]
            )
            scheduled_wakeups = int(
                self.db.execute("SELECT count(*) FROM worker_wakeups WHERE state='scheduled'").fetchone()[0]
            )
            stored_snapshots = int(self.db.execute("SELECT count(*) FROM worker_snapshots").fetchone()[0])
            deleted_tombstones = int(self.db.execute("SELECT count(*) FROM worker_deleted_tombstones").fetchone()[0])
        return {
            "version": 1,
            "os_name": _read_os_pretty_name(),
            "arch": platform.machine()[:64],
            "libc_version": " ".join(libc_pair)[:64],
            "python_version": platform.python_version()[:64],
            "cpu_count": int(os.cpu_count() or 1),
            "ram_total_mb": _read_ram_total_mb(),
            "disk_free_mb": int(disk_free_mb),
            "bwrap_available": bool(shutil.which("bwrap")),
            "systemd_user_or_transient": bool(shutil.which("systemd-run") or shutil.which("systemctl")),
            "local_runtime_available": bool(
                os.environ.get("FYP_WORKER_RUNTIME_URL") or (self.state_dir / "runtime_ready.json").is_file()
            ),
            "supported_tools": list(SUPPORTED_TOOLS),
            "service_mode": "daemon_running" if daemon_running else "on_demand",
            "detected_platform": detected_platform,
            "dmi_vendor": dmi_vendor,
            "dmi_product": dmi_product,
            "systemd_service_active": systemd_service_active,
            "state_dir_mode_octal": mode_octal,
            "active_jobs_count": active_jobs,
            "scheduled_wakeups_count": scheduled_wakeups,
            "stored_snapshots_count": stored_snapshots,
            "deleted_tombstones_count": deleted_tombstones,
        }

    def _error_envelope(
        self,
        *,
        request_id: str,
        error_kind: str,
        error: str,
        secret_hex: str | None = None,
    ) -> dict[str, Any]:
        payload = {"error_kind": error_kind, "error": error[:400]}
        sig = (
            compute_response_hmac(
                secret_hex,
                protocol_version=self.protocol_version,
                request_id=request_id,
                worker_instance_id=self.worker_instance_id,
                worker_identity_fingerprint=self.worker_identity_fingerprint,
                ok=False,
                payload=payload,
            )
            if secret_hex
            else ""
        )
        return {
            "protocol_version": self.protocol_version,
            "request_id": request_id,
            "worker_instance_id": self.worker_instance_id,
            "worker_identity_fingerprint": self.worker_identity_fingerprint,
            "ok": False,
            "result": None,
            "error_kind": error_kind,
            "error": error[:400],
            "worker_hmac": sig,
        }

    def _ok_envelope(self, *, request_id: str, result: dict[str, Any], secret_hex: str) -> dict[str, Any]:
        sig = compute_response_hmac(
            secret_hex,
            protocol_version=self.protocol_version,
            request_id=request_id,
            worker_instance_id=self.worker_instance_id,
            worker_identity_fingerprint=self.worker_identity_fingerprint,
            ok=True,
            payload=result,
        )
        return {
            "protocol_version": self.protocol_version,
            "request_id": request_id,
            "worker_instance_id": self.worker_instance_id,
            "worker_identity_fingerprint": self.worker_identity_fingerprint,
            "ok": True,
            "result": result,
            "error_kind": None,
            "error": None,
            "worker_hmac": sig,
        }

    def handle_rpc(self, envelope: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(envelope, dict):
            return self._error_envelope(request_id="unknown", error_kind="bad_request", error="Envelope must be a JSON object")
        req_id = str(envelope.get("request_id") or "unknown")[:128]
        client_proto = str(envelope.get("protocol_version") or "")
        enrollment = self.read_enrollment()
        secret_hex = str(enrollment.get("hmac_secret_hex") or "") if enrollment else None

        if client_proto != self.protocol_version:
            return self._error_envelope(
                request_id=req_id,
                error_kind="incompatible_protocol",
                error=f"Worker runs protocol {self.protocol_version!r}; supervisor requested {client_proto!r}",
                secret_hex=secret_hex,
            )
        if not enrollment or not secret_hex:
            return self._error_envelope(
                request_id=req_id,
                error_kind="not_enrolled",
                error="Worker enrollment secret has not been provisioned",
            )
        enrollment_id = str(envelope.get("enrollment_id") or "")
        if not hmac.compare_digest(enrollment_id, str(enrollment.get("enrollment_id") or "")):
            return self._error_envelope(
                request_id=req_id,
                error_kind="auth_failed",
                error="Enrollment ID mismatch",
            )
        try:
            ts = int(envelope.get("timestamp"))
        except (TypeError, ValueError):
            return self._error_envelope(request_id=req_id, error_kind="bad_request", error="Invalid timestamp")
        now_epoch = int(time.time())
        if abs(now_epoch - ts) > MAX_CLOCK_SKEW_SEC:
            return self._error_envelope(
                request_id=req_id,
                error_kind="clock_skew",
                error="Request timestamp outside allowed 300s replay window",
                secret_hex=secret_hex,
            )
        method = str(envelope.get("method") or "")
        params = envelope.get("params")
        if not isinstance(params, dict):
            return self._error_envelope(request_id=req_id, error_kind="bad_request", error="Params must be an object")

        expected_hmac = compute_request_hmac(
            secret_hex,
            protocol_version=client_proto,
            request_id=req_id,
            timestamp=ts,
            enrollment_id=enrollment_id,
            method=method,
            params=params,
        )
        supplied_hmac = str(envelope.get("client_hmac") or "")
        if not hmac.compare_digest(supplied_hmac, expected_hmac):
            return self._error_envelope(
                request_id=req_id,
                error_kind="auth_failed",
                error="Invalid request HMAC signature",
            )

        with self.transaction() as db:
            db.execute("DELETE FROM seen_requests WHERE created_epoch < ?", (now_epoch - MAX_CLOCK_SKEW_SEC * 2,))
            if db.execute("SELECT 1 FROM seen_requests WHERE request_id=?", (req_id,)).fetchone():
                return self._error_envelope(
                    request_id=req_id,
                    error_kind="replay_detected",
                    error="Duplicate request_id rejected",
                    secret_hex=secret_hex,
                )
            db.execute("INSERT INTO seen_requests(request_id, created_epoch) VALUES (?, ?)", (req_id, now_epoch))

        if enrollment.get("revoked") and method != "revoke":
            return self._error_envelope(
                request_id=req_id,
                error_kind="worker_revoked",
                error="Worker enrollment has been revoked by the owner",
                secret_hex=secret_hex,
            )

        try:
            result = self._dispatch_method(method, params, enrollment)
        except FencedOutError as exc:
            return self._error_envelope(
                request_id=req_id,
                error_kind=exc.error_kind,
                error=str(exc),
                secret_hex=secret_hex,
            )
        except ValueError as exc:
            return self._error_envelope(
                request_id=req_id,
                error_kind="invalid_params",
                error=str(exc),
                secret_hex=secret_hex,
            )
        except Exception as exc:  # noqa: BLE001
            return self._error_envelope(
                request_id=req_id,
                error_kind="worker_error",
                error=str(exc),
                secret_hex=secret_hex,
            )
        return self._ok_envelope(request_id=req_id, result=result, secret_hex=secret_hex)

    @staticmethod
    def _write_confined_bytes(root_dir: Path, rel_path: str, raw: bytes) -> Path:
        clean_rel = clean_relative_path(rel_path)
        root_resolved = root_dir.resolve()
        root_resolved.mkdir(parents=True, exist_ok=True, mode=0o700)
        cur = root_resolved
        parts = PurePosixPath(clean_rel).parts
        for seg in parts[:-1]:
            cur = cur / seg
            if cur.is_symlink():
                raise ValueError(f"Symlink directory refused in worker path {clean_rel!r}")
            cur.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = cur / parts[-1]
        if target.is_symlink():
            raise ValueError(f"Symlink file refused in worker path {clean_rel!r}")
        if not str(target.resolve(strict=False)).startswith(str(root_resolved) + os.sep):
            raise ValueError(f"Escaped worker directory in {clean_rel!r}")
        tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp.replace(target)
        return target

    def _emit_event(self, db: sqlite3.Connection, *, dispatch_id: str, kind: str, data: dict[str, Any]) -> str:
        ev_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO worker_events(event_id, dispatch_id, kind, data_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (ev_id, dispatch_id, kind, canonical_json(data), utc_now()),
        )
        return ev_id

    def _upload_snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        snapshot_id = str(params.get("snapshot_id") or "").strip()
        manifest_sha256 = str(params.get("manifest_sha256") or "").strip().lower()
        snapshot_sha256 = str(params.get("snapshot_sha256") or "").strip().lower()
        files_in = params.get("files")
        mem_in = params.get("selected_memory")
        if not snapshot_id or len(manifest_sha256) != 64 or len(snapshot_sha256) != 64:
            raise ValueError("upload_snapshot requires snapshot_id, manifest_sha256, and snapshot_sha256")
        if not isinstance(files_in, list) or not isinstance(mem_in, list):
            raise ValueError("upload_snapshot files and selected_memory must be arrays")

        with self.transaction() as db:
            existing = db.execute("SELECT * FROM worker_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            if existing is not None:
                if existing["snapshot_sha256"] != snapshot_sha256 or existing["manifest_sha256"] != manifest_sha256:
                    raise ValueError("Snapshot ID reused with mismatched manifest/snapshot digest")
                return {
                    "uploaded": True,
                    "reused": True,
                    "snapshot_id": snapshot_id,
                    "manifest_sha256": manifest_sha256,
                    "snapshot_sha256": snapshot_sha256,
                    "byte_size": int(existing["byte_size"]),
                }

        decoded_files: list[tuple[str, bytes, dict[str, Any]]] = []
        files_meta: list[dict[str, Any]] = []
        total_bytes = 0
        seen_paths: set[str] = set()
        for entry in files_in:
            if not isinstance(entry, dict):
                raise ValueError("Invalid snapshot file entry")
            rel = clean_relative_path(str(entry.get("relative_path") or ""))
            if rel in seen_paths:
                raise ValueError(f"Duplicate relative_path {rel!r} in snapshot")
            seen_paths.add(rel)
            expected_sha = str(entry.get("sha256") or "").strip().lower()
            expected_size = int(entry.get("byte_size", -1))
            b64 = str(entry.get("content_b64") or "")
            raw = base64.b64decode(b64.encode("ascii"), validate=True)
            if len(raw) != expected_size:
                raise ValueError(f"Snapshot file {rel!r} byte size mismatch ({len(raw)} != {expected_size})")
            actual_sha = hashlib.sha256(raw).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError(f"Snapshot file {rel!r} SHA-256 mismatch")
            total_bytes += len(raw)
            if total_bytes > 12 * 1024 * 1024:
                raise ValueError("Snapshot bundle exceeds 12 MiB limit")
            meta = {"relative_path": rel, "byte_size": len(raw), "sha256": actual_sha}
            files_meta.append(meta)
            decoded_files.append((rel, raw, meta))

        mem_meta: list[dict[str, Any]] = []
        mem_records: list[dict[str, Any]] = []
        for item in mem_in:
            if not isinstance(item, dict):
                raise ValueError("Invalid snapshot memory entry")
            fid = str(item.get("fact_id") or "").strip()
            sens = str(item.get("sensitivity") or "").strip()
            txt = str(item.get("text") or "")
            expected_sha = str(item.get("sha256") or "").strip().lower()
            actual_sha = hashlib.sha256(
                canonical_json({"fact_id": fid, "sensitivity": sens, "text": txt}).encode("utf-8")
            ).hexdigest()
            if not fid or actual_sha != expected_sha:
                raise ValueError(f"Snapshot memory item {fid!r} SHA-256 mismatch")
            raw_m = txt.encode("utf-8")
            total_bytes += len(raw_m)
            mem_meta.append({"fact_id": fid, "sensitivity": sens, "sha256": actual_sha})
            mem_records.append({"fact_id": fid, "sensitivity": sens, "text": txt, "sha256": actual_sha})

        computed_snap_sha = compute_snapshot_sha256(files_meta, mem_meta)
        if computed_snap_sha != snapshot_sha256:
            raise ValueError(
                f"Snapshot digest mismatch: worker computed {computed_snap_sha[:16]}…, expected {snapshot_sha256[:16]}…"
            )

        snap_root = self.state_dir / "snapshots" / re.sub(r"[^a-zA-Z0-9_-]", "_", snapshot_id)[:80]
        files_dir = snap_root / "files"
        files_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for rel, raw, _ in decoded_files:
            self._write_confined_bytes(files_dir, rel, raw)
        _write_private_json(snap_root / "memory.json", {"version": 1, "selected_memory": mem_records})

        with self.transaction() as db:
            db.execute(
                """INSERT OR IGNORE INTO worker_snapshots(
                   snapshot_id, manifest_sha256, snapshot_sha256, files_json, selected_memory_json,
                   bundle_dir, byte_size, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snapshot_id,
                    manifest_sha256,
                    snapshot_sha256,
                    canonical_json(files_meta),
                    canonical_json(mem_records),
                    str(snap_root),
                    total_bytes,
                    utc_now(),
                ),
            )
        return {
            "uploaded": True,
            "reused": False,
            "snapshot_id": snapshot_id,
            "manifest_sha256": manifest_sha256,
            "snapshot_sha256": snapshot_sha256,
            "byte_size": total_bytes,
        }

    def _job_ack_payload(self, row: sqlite3.Row, *, reconciled: bool) -> dict[str, Any]:
        return {
            "accepted": True,
            "reconciled": reconciled,
            "dispatch_id": row["dispatch_id"],
            "logical_task_id": row["logical_task_id"],
            "fencing_token": int(row["fencing_token"]),
            "manifest_sha256": row["manifest_sha256"],
            "snapshot_sha256": row["snapshot_sha256"],
            "remote_status": row["status"],
            "cancel_state": row["cancel_state"],
            "lease_expires_at": row["lease_expires_at"],
            "worker_instance_id": self.worker_instance_id,
            "accepted_at": row["created_at"],
        }

    def _submit_job(self, params: dict[str, Any], enrollment: dict[str, Any]) -> dict[str, Any]:
        dispatch_id = str(params.get("dispatch_id") or "").strip()
        logical_task_id = str(params.get("logical_task_id") or "").strip()
        idempotency_key = str(params.get("idempotency_key") or "").strip()
        snapshot_id = str(params.get("snapshot_id") or "").strip()
        manifest_sha256 = str(params.get("manifest_sha256") or "").strip().lower()
        snapshot_sha256 = str(params.get("snapshot_sha256") or "").strip().lower()
        kind = str(params.get("kind") or "one_off_job").strip()
        objective = str(params.get("objective") or "").strip()
        fencing_token = int(params.get("fencing_token", 0))
        lease_seconds = int(params.get("lease_seconds", 300))
        max_steps = max(1, min(64, int(params.get("max_steps", 6))))
        max_seconds = max(5, min(86400, int(params.get("max_seconds", 300))))
        wakeup_interval = params.get("wakeup_interval_seconds")
        wakeup_interval_sec = int(wakeup_interval) if wakeup_interval is not None else None
        allow_inf = bool(params.get("allow_remote_inference", False))
        allow_tls = bool(params.get("allow_remote_tools", False))
        allowed_tools = [str(t) for t in (params.get("allowed_tools") or [])]
        req_laptop_paths = [str(p) for p in (params.get("required_laptop_paths") or [])]
        remote_actions = list(params.get("remote_actions") or [])
        initial_checkpoint = params.get("checkpoint") if isinstance(params.get("checkpoint"), dict) else {}

        if not dispatch_id or not logical_task_id or not idempotency_key or not snapshot_id or not objective:
            raise ValueError("submit_job missing required identity/snapshot/objective fields")
        if fencing_token < 1 or lease_seconds < 10:
            raise ValueError("submit_job requires fencing_token >= 1 and lease_seconds >= 10")
        for t in allowed_tools:
            if t not in SUPPORTED_TOOLS:
                raise ValueError(f"Unsupported worker tool {t!r}")

        with self.transaction() as db:
            if db.execute("SELECT 1 FROM worker_deleted_tombstones WHERE dispatch_id=?", (dispatch_id,)).fetchone():
                raise ValueError("DISPATCH_DELETED: dispatch was permanently deleted and cannot be resubmitted")

            # 1. Idempotent reconciliation on repeated submission (`A20`).
            existing = db.execute(
                "SELECT * FROM worker_jobs WHERE dispatch_id=? OR (logical_task_id=? AND idempotency_key=?)",
                (dispatch_id, logical_task_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["dispatch_id"] != dispatch_id
                    or existing["logical_task_id"] != logical_task_id
                    or existing["idempotency_key"] != idempotency_key
                    or existing["manifest_sha256"] != manifest_sha256
                    or existing["snapshot_sha256"] != snapshot_sha256
                    or int(existing["fencing_token"]) != fencing_token
                ):
                    raise ValueError("IDEMPOTENCY_CONFLICT: repeated submission did not match original job parameters")
                return self._job_ack_payload(existing, reconciled=True)

            # 2. Monotonic fencing check (`A20` split-brain prevention).
            fence = db.execute("SELECT * FROM worker_fences WHERE logical_task_id=?", (logical_task_id,)).fetchone()
            if fence is not None and fencing_token <= int(fence["highest_fencing_token"]):
                raise FencedOutError(
                    f"Fencing token {fencing_token} <= current highest token {fence['highest_fencing_token']} for {logical_task_id!r}",
                    error_kind="fenced_out",
                )

            # 3. Verify separate remote execution classes (`R12`).
            if allow_inf and not bool(enrollment.get("allow_remote_inference", False)):
                raise ValueError("R12_DENIED: remote model inference is disabled on this worker")
            if (allow_tls or allowed_tools) and not bool(enrollment.get("allow_remote_tools", False)):
                raise ValueError("R12_DENIED: remote tool execution is disabled on this worker")

            # 4. Verify uploaded snapshot & manifest hashes match.
            snap = db.execute("SELECT * FROM worker_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            if snap is None:
                raise ValueError(f"Snapshot {snapshot_id!r} has not been uploaded to worker")
            if snap["manifest_sha256"] != manifest_sha256 or snap["snapshot_sha256"] != snapshot_sha256:
                raise ValueError("Submitted manifest/snapshot digest does not match uploaded worker snapshot")
            snap_bundle_dir = Path(snap["bundle_dir"])
            snap_files = json.loads(snap["files_json"] or "[]")

        # Materialize isolated per-dispatch workspace from verified snapshot.
        safe_disp = re.sub(r"[^a-zA-Z0-9_-]", "_", dispatch_id)[:80]
        job_root = self.state_dir / "jobs" / safe_disp
        ws_dir = job_root / "workspace"
        ws_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        src_files_dir = snap_bundle_dir / "files"
        for fmeta in snap_files:
            rel = clean_relative_path(str(fmeta["relative_path"]))
            src_path = src_files_dir / rel
            raw_bytes = src_path.read_bytes()
            if hashlib.sha256(raw_bytes).hexdigest() != str(fmeta["sha256"]).lower():
                raise RuntimeError(f"Snapshot file {rel!r} corrupted before workspace materialization")
            self._write_confined_bytes(ws_dir, rel, raw_bytes)

        stamp = utc_now()
        lease_exp = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat()
        with self.transaction() as db:
            fence = db.execute("SELECT * FROM worker_fences WHERE logical_task_id=?", (logical_task_id,)).fetchone()
            if fence is not None and fencing_token <= int(fence["highest_fencing_token"]):
                raise FencedOutError(
                    f"Fencing token {fencing_token} <= current highest token {fence['highest_fencing_token']} for {logical_task_id!r}",
                    error_kind="fenced_out",
                )
            # Fence out any older active job for the same logical_task_id.
            older_rows = db.execute(
                """SELECT dispatch_id FROM worker_jobs
                   WHERE logical_task_id=? AND status IN ('queued','leased','running','waiting_input','checkpointed')""",
                (logical_task_id,),
            ).fetchall()
            for old in older_rows:
                db.execute(
                    """UPDATE worker_jobs SET status='cancelled', error_kind='fenced_out',
                       error='Superseded by higher fencing token', updated_at=?, ended_at=?
                       WHERE dispatch_id=?""",
                    (stamp, stamp, old["dispatch_id"]),
                )
                db.execute(
                    "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state='scheduled'",
                    (stamp, old["dispatch_id"]),
                )
                self._emit_event(
                    db,
                    dispatch_id=old["dispatch_id"],
                    kind="worker.job_fenced_out",
                    data={"dispatch_id": old["dispatch_id"], "superseded_by_token": fencing_token},
                )

            db.execute(
                """INSERT INTO worker_fences(logical_task_id, highest_fencing_token, dispatch_id, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(logical_task_id) DO UPDATE SET
                     highest_fencing_token=excluded.highest_fencing_token,
                     dispatch_id=excluded.dispatch_id,
                     updated_at=excluded.updated_at""",
                (logical_task_id, fencing_token, dispatch_id, stamp),
            )
            db.execute(
                """INSERT INTO worker_jobs(
                   dispatch_id, logical_task_id, idempotency_key, snapshot_id, manifest_sha256, snapshot_sha256,
                   kind, objective, allowed_tools_json, allow_remote_inference, allow_remote_tools,
                   max_steps, steps_completed, max_seconds, wakeup_interval_seconds, required_laptop_paths_json,
                   remote_actions_json, checkpoint_json, fencing_token, lease_seconds, lease_expires_at,
                   status, cancel_state, output_summary, missing_dependency, error_kind, error, workspace_dir,
                   created_at, updated_at, ended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 'leased', 'none', '', NULL, NULL, NULL, ?, ?, ?, NULL)""",
                (
                    dispatch_id,
                    logical_task_id,
                    idempotency_key,
                    snapshot_id,
                    manifest_sha256,
                    snapshot_sha256,
                    kind,
                    objective,
                    canonical_json(allowed_tools),
                    int(allow_inf),
                    int(allow_tls),
                    max_steps,
                    max_seconds,
                    wakeup_interval_sec,
                    canonical_json(req_laptop_paths),
                    canonical_json(remote_actions),
                    canonical_json(initial_checkpoint),
                    fencing_token,
                    lease_seconds,
                    lease_exp,
                    str(ws_dir),
                    stamp,
                    stamp,
                ),
            )
            db.execute(
                """INSERT INTO worker_wakeups(
                   wakeup_id, dispatch_id, kind, eligible_at_epoch, interval_seconds, cursor_sha256, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, 'scheduled', ?, ?)""",
                (
                    str(uuid.uuid4()),
                    dispatch_id,
                    "interval" if wakeup_interval_sec else "initial",
                    time.time(),
                    wakeup_interval_sec,
                    stamp,
                    stamp,
                ),
            )
            self._emit_event(
                db,
                dispatch_id=dispatch_id,
                kind="worker.job_accepted",
                data={
                    "dispatch_id": dispatch_id,
                    "logical_task_id": logical_task_id,
                    "fencing_token": fencing_token,
                    "manifest_sha256": manifest_sha256,
                    "snapshot_sha256": snapshot_sha256,
                    "lease_expires_at": lease_exp,
                },
            )
            created = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
        return self._job_ack_payload(created, reconciled=False)

    @staticmethod
    def _strip_runtime_ckpt_keys(raw_ckpt_json: str | None) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_ckpt_json or "{}")
            ckpt_obj = dict(parsed) if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            ckpt_obj = {}
        ckpt_obj.pop("runner_pid", None)
        ckpt_obj.pop("in_flight_step", None)
        return ckpt_obj

    def _assert_step_eligible(self, db: sqlite3.Connection, dispatch_id: str, fencing_token: int) -> sqlite3.Row:
        row = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown dispatch_id {dispatch_id!r}")
        fence = db.execute("SELECT * FROM worker_fences WHERE logical_task_id=?", (row["logical_task_id"],)).fetchone()
        if fence is None or int(fence["highest_fencing_token"]) != fencing_token or fence["dispatch_id"] != dispatch_id:
            raise FencedOutError(
                f"Dispatch {dispatch_id!r} with token {fencing_token} is fenced out by token "
                f"{fence['highest_fencing_token'] if fence else 'none'}",
                error_kind="fenced_out",
            )
        if row["cancel_state"] != "none" or row["status"] in ("cancelled", "lease_expired"):
            err_k = "lease_expired" if row["status"] == "lease_expired" or row["cancel_state"] == "lease_expired" else "cancelled"
            raise FencedOutError(f"Dispatch {dispatch_id!r} is {err_k} ({row['cancel_state']})", error_kind=err_k)
        now_dt = datetime.now(timezone.utc)
        exp_dt = datetime.fromisoformat(row["lease_expires_at"]).astimezone(timezone.utc)
        if exp_dt <= now_dt:
            raise FencedOutError(f"Lease expired at {row['lease_expires_at']}", error_kind="lease_expired")
        return row

    def _apply_ineligible_transition(
        self,
        db: sqlite3.Connection,
        dispatch_id: str,
        exc: FencedOutError,
        ckpt: dict[str, Any] | None = None,
    ) -> None:
        stamp = utc_now()
        db.execute(
            "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
            (stamp, dispatch_id),
        )
        row = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
        if row is None:
            return
        if ckpt is not None:
            ckpt.pop("runner_pid", None)
            ckpt.pop("in_flight_step", None)
            clean_ckpt_json = canonical_json(ckpt)
        else:
            clean_ckpt_json = canonical_json(self._strip_runtime_ckpt_keys(row["checkpoint_json"]))

        cur_status = str(row["status"])
        if exc.error_kind == "lease_expired":
            if cur_status not in ("succeeded", "failed", "cancelled", "lease_expired"):
                db.execute(
                    """UPDATE worker_jobs SET status='lease_expired', cancel_state='lease_expired',
                       error_kind='lease_expired', error='Worker lease expired before step execution',
                       checkpoint_json=?, updated_at=?, ended_at=COALESCE(ended_at, ?)
                       WHERE dispatch_id=?""",
                    (clean_ckpt_json, stamp, stamp, dispatch_id),
                )
                self._emit_event(
                    db,
                    dispatch_id=dispatch_id,
                    kind="worker.lease_expired",
                    data={"dispatch_id": dispatch_id, "lease_expires_at": row["lease_expires_at"]},
                )
            else:
                db.execute(
                    "UPDATE worker_jobs SET checkpoint_json=?, updated_at=? WHERE dispatch_id=?",
                    (clean_ckpt_json, stamp, dispatch_id),
                )
        elif exc.error_kind == "fenced_out":
            if cur_status not in ("succeeded", "failed", "lease_expired"):
                db.execute(
                    """UPDATE worker_jobs SET status='cancelled', error_kind='fenced_out',
                       error=?, checkpoint_json=?, updated_at=?, ended_at=COALESCE(ended_at, ?)
                       WHERE dispatch_id=?""",
                    (str(exc)[:300], clean_ckpt_json, stamp, stamp, dispatch_id),
                )
                if cur_status != "cancelled":
                    self._emit_event(
                        db,
                        dispatch_id=dispatch_id,
                        kind="worker.job_fenced_out",
                        data={"dispatch_id": dispatch_id, "detail": str(exc)[:240]},
                    )
        else:
            db.execute(
                "UPDATE worker_jobs SET checkpoint_json=?, updated_at=? WHERE dispatch_id=?",
                (clean_ckpt_json, stamp, dispatch_id),
            )

    def _capture_command_workspace_changes(
        self,
        db: sqlite3.Connection,
        *,
        dispatch_id: str,
        ws_dir: Path,
        snap_files_dir: Path,
        job_root: Path,
    ) -> int:
        if not ws_dir.is_dir() or ws_dir.is_symlink():
            return 0
        ws_resolved = ws_dir.resolve()
        recorded = 0
        skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv"}
        for root_str, dirnames, filenames in os.walk(ws_resolved, followlinks=False):
            root_p = Path(root_str)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in skip_dirs and not (root_p / d).is_symlink()
            )
            for fname in sorted(filenames):
                if fname == ".session" or fname.startswith(".fyp-") or fname == ".env" or fname.startswith(".env."):
                    continue
                lower_f = fname.lower()
                if lower_f.endswith((".pem", ".key", ".p12", ".pfx")):
                    continue
                fpath = root_p / fname
                if fpath.is_symlink():
                    continue
                try:
                    st = fpath.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 4 * 1024 * 1024:
                    continue
                try:
                    rel_posix = fpath.relative_to(ws_resolved).as_posix()
                    clean_rel = clean_relative_path(rel_posix)
                    raw_bytes = fpath.read_bytes()
                except (OSError, ValueError):
                    continue
                if b"\x00" in raw_bytes:
                    continue
                try:
                    raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                new_sha = hashlib.sha256(raw_bytes).hexdigest()
                prev_cs = db.execute(
                    "SELECT remote_after_sha256 FROM worker_changesets WHERE dispatch_id=? AND relative_path=?",
                    (dispatch_id, clean_rel),
                ).fetchone()
                if prev_cs is not None:
                    if str(prev_cs["remote_after_sha256"]) == new_sha:
                        continue
                else:
                    orig_f = snap_files_dir / clean_rel
                    if orig_f.is_file() and not orig_f.is_symlink():
                        if hashlib.sha256(orig_f.read_bytes()).hexdigest() == new_sha:
                            continue
                cs_meta = self._record_changeset(
                    db,
                    dispatch_id=dispatch_id,
                    snap_files_dir=snap_files_dir,
                    relative_path=clean_rel,
                    new_bytes=raw_bytes,
                )
                art_meta = self._record_artifact(
                    db,
                    dispatch_id=dispatch_id,
                    job_root=job_root,
                    relative_name=f"changes/{clean_rel}",
                    raw=raw_bytes,
                    media_type="text/plain",
                )
                self._emit_event(
                    db,
                    dispatch_id=dispatch_id,
                    kind="worker.changeset_recorded",
                    data={
                        "dispatch_id": dispatch_id,
                        "changeset_id": cs_meta["changeset_id"],
                        "artifact_id": art_meta["artifact_id"],
                        "relative_path": clean_rel,
                        "base_sha256": cs_meta["base_sha256"],
                        "remote_after_sha256": cs_meta["remote_after_sha256"],
                    },
                )
                recorded += 1
        return recorded


    @staticmethod
    def _resolve_confined_path(
        ws_dir: Path,
        raw_rel: str,
        *,
        must_exist_file: bool = False,
        must_exist_dir: bool = False,
    ) -> tuple[str, Path]:
        ws_resolved = ws_dir.resolve()
        ws_resolved.mkdir(parents=True, exist_ok=True, mode=0o700)
        trimmed = (raw_rel or "").strip()
        if trimmed in ("", "."):
            if must_exist_file:
                raise _MissingDependencyError("Expected a file path inside approved snapshot workspace, got '.'")
            return ".", ws_resolved
        try:
            clean_rel = clean_relative_path(trimmed)
        except ValueError as exc:
            raise _PolicyViolationError(f"Path outside confined remote workspace refused: {trimmed!r}") from exc
        cur = ws_resolved
        for seg in PurePosixPath(clean_rel).parts:
            cur = cur / seg
            if cur.is_symlink():
                raise _PolicyViolationError(f"Symlink refused in confined remote workspace: {clean_rel!r}")
        resolved_target = cur.resolve(strict=False)
        if resolved_target != ws_resolved and not str(resolved_target).startswith(str(ws_resolved) + os.sep):
            raise _PolicyViolationError(f"Escaped confined remote workspace: {clean_rel!r}")
        if must_exist_file and not resolved_target.is_file():
            raise _MissingDependencyError(
                f"Required file {clean_rel!r} is missing from the approved snapshot workspace while laptop is disconnected"
            )
        if must_exist_dir and not resolved_target.is_dir():
            raise _MissingDependencyError(
                f"Required directory {clean_rel!r} is missing from the approved snapshot workspace while laptop is disconnected"
            )
        return clean_rel, resolved_target

    @staticmethod
    def _compute_job_scope_sha256(
        ws_dir: Path,
        selected_memory_json: str,
        objective: str,
        remote_actions_json: str,
    ) -> str:
        ws_resolved = ws_dir.resolve()
        file_digests: list[dict[str, Any]] = []
        if ws_resolved.is_dir():
            for p in sorted(ws_resolved.rglob("*")):
                if p.is_symlink() or not p.is_file():
                    continue
                if p.name.endswith(".tmp") and p.name.startswith("."):
                    continue
                rel = p.relative_to(ws_resolved).as_posix()
                raw = p.read_bytes()
                file_digests.append(
                    {
                        "path": rel,
                        "size": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                )
        payload = {
            "version": 1,
            "files": file_digests,
            "selected_memory_sha256": hashlib.sha256((selected_memory_json or "[]").encode("utf-8")).hexdigest(),
            "objective_sha256": hashlib.sha256((objective or "").encode("utf-8")).hexdigest(),
            "actions_sha256": hashlib.sha256((remote_actions_json or "[]").encode("utf-8")).hexdigest(),
        }
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()

    def _record_artifact(
        self,
        db: sqlite3.Connection,
        *,
        dispatch_id: str,
        job_root: Path,
        relative_name: str,
        raw: bytes,
        media_type: str = "text/markdown",
    ) -> dict[str, Any]:
        clean_name = clean_relative_path(relative_name)
        art_dir = job_root / "artifacts"
        art_path = self._write_confined_bytes(art_dir, clean_name, raw)
        sha = hashlib.sha256(raw).hexdigest()
        stamp = utc_now()
        existing = db.execute(
            "SELECT artifact_id FROM worker_artifacts WHERE dispatch_id=? AND relative_name=?",
            (dispatch_id, clean_name),
        ).fetchone()
        if existing is not None:
            art_id = str(existing["artifact_id"])
            db.execute(
                """UPDATE worker_artifacts
                   SET sha256=?, byte_size=?, media_type=?, file_path=?, created_at=?
                   WHERE artifact_id=?""",
                (sha, len(raw), media_type, str(art_path), stamp, art_id),
            )
        else:
            art_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO worker_artifacts(
                   artifact_id, dispatch_id, relative_name, sha256, byte_size, media_type, file_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (art_id, dispatch_id, clean_name, sha, len(raw), media_type, str(art_path), stamp),
            )
        return {
            "artifact_id": art_id,
            "relative_name": clean_name,
            "sha256": sha,
            "byte_size": len(raw),
            "media_type": media_type,
        }

    def _record_changeset(
        self,
        db: sqlite3.Connection,
        *,
        dispatch_id: str,
        snap_files_dir: Path,
        relative_path: str,
        new_bytes: bytes,
    ) -> dict[str, Any]:
        clean_rel = clean_relative_path(relative_path)
        orig_file = snap_files_dir / clean_rel
        if orig_file.is_file() and not orig_file.is_symlink():
            base_bytes = orig_file.read_bytes()
            base_sha256: str | None = hashlib.sha256(base_bytes).hexdigest()
            base_text = base_bytes.decode("utf-8", errors="replace")
        else:
            base_sha256 = None
            base_text = ""
        after_sha256 = hashlib.sha256(new_bytes).hexdigest()
        after_text = new_bytes.decode("utf-8", errors="replace")
        diff_text = "".join(
            difflib.unified_diff(
                base_text.splitlines(keepends=True),
                after_text.splitlines(keepends=True),
                fromfile=f"a/{clean_rel}",
                tofile=f"b/{clean_rel}",
            )
        )[:32000]
        stamp = utc_now()
        existing = db.execute(
            "SELECT changeset_id FROM worker_changesets WHERE dispatch_id=? AND relative_path=?",
            (dispatch_id, clean_rel),
        ).fetchone()
        cs_id = str(existing["changeset_id"]) if existing is not None else str(uuid.uuid4())
        db.execute(
            """INSERT INTO worker_changesets(
               changeset_id, dispatch_id, relative_path, base_sha256, remote_after_sha256, after_content, diff, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dispatch_id, relative_path) DO UPDATE SET
              remote_after_sha256=excluded.remote_after_sha256,
              after_content=excluded.after_content,
              diff=excluded.diff,
              created_at=excluded.created_at""",
            (cs_id, dispatch_id, clean_rel, base_sha256, after_sha256, after_text, diff_text, stamp),
        )
        return {
            "changeset_id": cs_id,
            "relative_path": clean_rel,
            "base_sha256": base_sha256,
            "remote_after_sha256": after_sha256,
        }

    def recover_interrupted_jobs(self) -> int:
        """Recover any `running` jobs whose runner process exited/crashed without repeating committed steps."""
        recovered = 0
        stamp = utc_now()
        with self.transaction() as db:
            running_rows = db.execute("SELECT * FROM worker_jobs WHERE status='running'").fetchall()
            for row in running_rows:
                dispatch_id = str(row["dispatch_id"])
                try:
                    ckpt = json.loads(row["checkpoint_json"] or "{}")
                    if not isinstance(ckpt, dict):
                        ckpt = {}
                except json.JSONDecodeError:
                    ckpt = {}
                runner_pid = int(ckpt.get("runner_pid") or 0)
                if runner_pid > 1 and runner_pid != os.getpid() and _pid_alive(runner_pid):
                    continue
                in_flight = ckpt.get("in_flight_step")
                if isinstance(in_flight, dict) and in_flight.get("tool") == "command.run":
                    ckpt.pop("runner_pid", None)
                    db.execute(
                        """UPDATE worker_jobs SET
                           status='waiting_input',
                           missing_dependency='Worker crashed during non-idempotent command.run; owner reconciliation required',
                           error_kind='uncertain_step_crash',
                           error='Interrupted during command.run subprocess execution',
                           checkpoint_json=?,
                           updated_at=?
                           WHERE dispatch_id=?""",
                        (canonical_json(ckpt), stamp, dispatch_id),
                    )
                    db.execute(
                        "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state='scheduled'",
                        (stamp, dispatch_id),
                    )
                    self._emit_event(
                        db,
                        dispatch_id=dispatch_id,
                        kind="worker.job_interrupted_uncertain",
                        data={"dispatch_id": dispatch_id, "step_index": in_flight.get("step_index")},
                    )
                    recovered += 1
                    continue

                ckpt.pop("runner_pid", None)
                ckpt.pop("in_flight_step", None)
                steps_done = int(row["steps_completed"] or 0)
                new_status = "checkpointed" if steps_done > 0 else "leased"
                db.execute(
                    "UPDATE worker_jobs SET status=?, checkpoint_json=?, updated_at=? WHERE dispatch_id=?",
                    (new_status, canonical_json(ckpt), stamp, dispatch_id),
                )
                has_sched = db.execute(
                    "SELECT 1 FROM worker_wakeups WHERE dispatch_id=? AND state='scheduled'",
                    (dispatch_id,),
                ).fetchone()
                if has_sched is None and row["cancel_state"] == "none":
                    db.execute(
                        """INSERT INTO worker_wakeups(
                           wakeup_id, dispatch_id, kind, eligible_at_epoch, interval_seconds, cursor_sha256, state, created_at, updated_at
                        ) VALUES (?, ?, 'recovery', ?, ?, NULL, 'scheduled', ?, ?)""",
                        (
                            str(uuid.uuid4()),
                            dispatch_id,
                            time.time(),
                            row["wakeup_interval_seconds"],
                            stamp,
                            stamp,
                        ),
                    )
                self._emit_event(
                    db,
                    dispatch_id=dispatch_id,
                    kind="worker.job_recovered",
                    data={"dispatch_id": dispatch_id, "resuming_from_step": steps_done, "status": new_status},
                )
                recovered += 1
        return recovered

    def _execute_job_step(
        self,
        *,
        dispatch_id: str,
        step_idx: int,
        action: dict[str, Any],
        ws_dir: Path,
        job_root: Path,
        snap_files_dir: Path,
        selected_memory: list[dict[str, Any]],
        objective: str,
        allowed_tools: set[str],
        allow_remote_tools: bool,
        allow_remote_inference: bool,
        remaining_seconds: float,
    ) -> tuple[str, str, bytes | None]:
        """Execute one confined worker step; returns `(tool_name, summary, written_bytes_if_write)`."""
        if not isinstance(action, dict):
            raise ValueError(f"Step {step_idx} action must be an object")
        tool = str(action.get("tool") or "").strip()
        if tool == "_snapshot.inspect":
            files_list: list[str] = []
            for p in sorted(ws_dir.rglob("*")):
                if p.is_file() and not p.is_symlink() and not (p.name.startswith(".") and p.name.endswith(".tmp")):
                    rel = p.relative_to(ws_dir).as_posix()
                    raw = p.read_bytes()
                    files_list.append(f"- `{rel}` ({len(raw)} B, sha256 `{hashlib.sha256(raw).hexdigest()[:12]}`)")
            mem_lines = [
                f"- `{m.get('fact_id')}` [{m.get('sensitivity')}]: {str(m.get('text') or '')[:160]}"
                for m in selected_memory[:20]
            ]
            report = (
                f"# Remote Worker Autonomous Summary (`{dispatch_id[:8]}`)\n\n"
                f"- Objective: {objective}\n"
                f"- Snapshot files verified: {len(files_list)}\n"
                f"- Selected memory items: {len(selected_memory)}\n\n"
                f"## Snapshot Files\n"
                + ("\n".join(files_list) if files_list else "- (none)\n")
                + "\n\n## Approved Memory\n"
                + ("\n".join(mem_lines) if mem_lines else "- (none)\n")
                + "\n"
            )
            return tool, f"Inspected {len(files_list)} snapshot file(s) and {len(selected_memory)} memory item(s).", report.encode("utf-8")

        if tool == "inference.prompt":
            if not allow_remote_inference:
                raise _PolicyViolationError("Remote inference is not authorized for this dispatch (`R12`)")
            if not self.discover_capabilities().get("local_runtime_available"):
                raise _MissingDependencyError(
                    "Remote model inference runtime is not configured on this worker while laptop is disconnected"
                )
            prompt_txt = str(action.get("prompt") or objective)[:500]
            return tool, f"Executed remote runtime prompt ({len(prompt_txt)} chars).", None

        if tool not in SUPPORTED_TOOLS:
            raise _PolicyViolationError(f"Unsupported remote worker tool {tool!r}")
        if not allow_remote_tools or tool not in allowed_tools:
            raise _PolicyViolationError(
                f"Tool {tool!r} is not permitted by this dispatch's remote grant ({sorted(allowed_tools)})"
            )

        if tool == "workspace.list":
            rel_dir, target_dir = self._resolve_confined_path(
                ws_dir,
                str(action.get("path") or "."),
                must_exist_dir=True,
            )
            entries = sorted(
                p.relative_to(ws_dir).as_posix()
                for p in target_dir.rglob("*")
                if p.is_file() and not p.is_symlink() and not (p.name.startswith(".") and p.name.endswith(".tmp"))
            )
            return tool, f"Listed {len(entries)} file(s) under {rel_dir}: {', '.join(entries[:10])}", None

        if tool == "workspace.read":
            rel_file, target_file = self._resolve_confined_path(
                ws_dir,
                str(action.get("path") or ""),
                must_exist_file=True,
            )
            raw = target_file.read_bytes()
            sha12 = hashlib.sha256(raw).hexdigest()[:12]
            preview = raw.decode("utf-8", errors="replace").splitlines()
            first_line = preview[0][:120] if preview else ""
            return tool, f"Read {rel_file} ({len(raw)} B, sha256 {sha12}): {first_line}", None

        if tool == "workspace.search":
            rel_dir, target_dir = self._resolve_confined_path(
                ws_dir,
                str(action.get("path") or "."),
                must_exist_dir=True,
            )
            query = str(action.get("query") or "").strip()
            if not query:
                raise ValueError("workspace.search requires non-empty 'query'")
            hits: list[str] = []
            for p in sorted(target_dir.rglob("*")):
                if not p.is_file() or p.is_symlink() or (p.name.startswith(".") and p.name.endswith(".tmp")):
                    continue
                txt = p.read_bytes().decode("utf-8", errors="replace")
                for lineno, line in enumerate(txt.splitlines(), start=1):
                    if query in line:
                        hits.append(f"{p.relative_to(ws_dir).as_posix()}:{lineno}")
                        if len(hits) >= 25:
                            break
                if len(hits) >= 25:
                    break
            return tool, f"Found {len(hits)} match(es) for {query!r} in {rel_dir}: {', '.join(hits[:8])}", None

        if tool == "workspace.write":
            rel_file, _ = self._resolve_confined_path(ws_dir, str(action.get("path") or ""), must_exist_file=False)
            mode = str(action.get("mode") or "overwrite").strip().lower()
            content_str = str(action.get("content") or "")
            if mode == "append":
                existing_p = ws_dir / rel_file
                prefix = existing_p.read_bytes() if existing_p.is_file() and not existing_p.is_symlink() else b""
                new_raw = prefix + content_str.encode("utf-8")
            else:
                new_raw = content_str.encode("utf-8")
            if len(new_raw) > 4 * 1024 * 1024:
                raise ValueError("workspace.write exceeds 4 MiB single-file limit")
            return tool, f"Wrote {rel_file} ({len(new_raw)} B)", new_raw

        if tool == "command.run":
            cmd_str = str(action.get("command") or "").strip()
            if not cmd_str:
                raise ValueError("command.run requires non-empty 'command'")
            timeout_sec = max(1.0, min(15.0, float(remaining_seconds)))
            clean_env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(job_root),
                "TMPDIR": str(job_root),
                "LANG": "C.UTF-8",
            }
            proc = subprocess.Popen(
                ["/bin/sh", "-c", cmd_str],
                cwd=str(ws_dir),
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                out_b, err_b = proc.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired as exc:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                proc.communicate()
                raise TimeoutError(f"command.run timed out after {timeout_sec:.1f}s") from exc
            out_txt = out_b.decode("utf-8", errors="replace").strip()[:300]
            err_txt = err_b.decode("utf-8", errors="replace").strip()[:200]
            if proc.returncode != 0:
                raise RuntimeError(f"command.run exited {proc.returncode}: {err_txt or out_txt}")
            return tool, f"Command exited 0: {out_txt[:160]}", out_b[:65536] if out_b else None

        raise _PolicyViolationError(f"Unhandled tool {tool!r}")

    def _execute_single_wakeup(self, wakeup_row: sqlite3.Row) -> str:
        wakeup_id = str(wakeup_row["wakeup_id"])
        dispatch_id = str(wakeup_row["dispatch_id"])
        wakeup_kind = str(wakeup_row["kind"])
        prior_cursor = wakeup_row["cursor_sha256"]

        enrollment = self.read_enrollment()
        if not enrollment or enrollment.get("revoked"):
            with self.transaction() as db:
                stamp = utc_now()
                db.execute("UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE wakeup_id=?", (stamp, wakeup_id))
                db.execute(
                    """UPDATE worker_jobs SET status='cancelled', error_kind='worker_revoked',
                       error='Worker enrollment revoked before job execution', updated_at=?, ended_at=COALESCE(ended_at, ?)
                       WHERE dispatch_id=? AND status NOT IN ('succeeded','failed','cancelled','lease_expired')""",
                    (stamp, stamp, dispatch_id),
                )
            return "revoked"

        with self.transaction() as db:
            job = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
            if job is None:
                db.execute("UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE wakeup_id=?", (utc_now(), wakeup_id))
                return "missing_job"
            fencing_token = int(job["fencing_token"])
            try:
                job = self._assert_step_eligible(db, dispatch_id, fencing_token)
            except FencedOutError as exc:
                self._apply_ineligible_transition(db, dispatch_id, exc)
                db.execute("UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE wakeup_id=?", (utc_now(), wakeup_id))
                return exc.error_kind

            snap = db.execute("SELECT * FROM worker_snapshots WHERE snapshot_id=?", (job["snapshot_id"],)).fetchone()
            if snap is None:
                stamp = utc_now()
                db.execute("UPDATE worker_wakeups SET state='failed', updated_at=? WHERE wakeup_id=?", (stamp, wakeup_id))
                db.execute(
                    """UPDATE worker_jobs SET status='failed', error_kind='missing_snapshot',
                       error='Uploaded snapshot record missing on worker', updated_at=?, ended_at=?
                       WHERE dispatch_id=?""",
                    (stamp, stamp, dispatch_id),
                )
                return "missing_snapshot"

            ws_dir = Path(job["workspace_dir"])
            job_root = ws_dir.parent
            snap_files_dir = Path(snap["bundle_dir"]) / "files"
            selected_memory_json = str(snap["selected_memory_json"] or "[]")
            selected_memory = json.loads(selected_memory_json)
            objective = str(job["objective"])
            remote_actions_json = str(job["remote_actions_json"] or "[]")

            # Unchanged-state loop guard (`A14` parity) on recurring interval wakeups!
            current_scope_sha = self._compute_job_scope_sha256(
                ws_dir, selected_memory_json, objective, remote_actions_json
            )
            if wakeup_kind == "interval" and prior_cursor and prior_cursor == current_scope_sha:
                stamp = utc_now()
                interval_sec = int(wakeup_row["interval_seconds"] or job["wakeup_interval_seconds"] or 60)
                db.execute(
                    "UPDATE worker_wakeups SET state='skipped_unchanged', updated_at=? WHERE wakeup_id=?",
                    (stamp, wakeup_id),
                )
                db.execute(
                    """INSERT INTO worker_wakeups(
                       wakeup_id, dispatch_id, kind, eligible_at_epoch, interval_seconds, cursor_sha256, state, created_at, updated_at
                    ) VALUES (?, ?, 'interval', ?, ?, ?, 'scheduled', ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        dispatch_id,
                        time.time() + interval_sec,
                        interval_sec,
                        current_scope_sha,
                        stamp,
                        stamp,
                    ),
                )
                self._emit_event(
                    db,
                    dispatch_id=dispatch_id,
                    kind="worker.wakeup_skipped_unchanged",
                    data={
                        "dispatch_id": dispatch_id,
                        "wakeup_id": wakeup_id,
                        "cursor_sha256": current_scope_sha,
                    },
                )
                return "skipped_unchanged"

            try:
                ckpt = json.loads(job["checkpoint_json"] or "{}")
                if not isinstance(ckpt, dict):
                    ckpt = {}
            except json.JSONDecodeError:
                ckpt = {}
            ckpt["runner_pid"] = os.getpid()
            stamp = utc_now()
            db.execute("UPDATE worker_wakeups SET state='running', updated_at=? WHERE wakeup_id=?", (stamp, wakeup_id))
            db.execute(
                "UPDATE worker_jobs SET status='running', checkpoint_json=?, updated_at=? WHERE dispatch_id=?",
                (canonical_json(ckpt), stamp, dispatch_id),
            )
            self._emit_event(
                db,
                dispatch_id=dispatch_id,
                kind="worker.job_started",
                data={
                    "dispatch_id": dispatch_id,
                    "wakeup_id": wakeup_id,
                    "fencing_token": fencing_token,
                    "resumed_steps_completed": int(job["steps_completed"] or 0),
                },
            )

            req_laptop_paths = json.loads(job["required_laptop_paths_json"] or "[]")
            raw_actions = json.loads(remote_actions_json)
            allowed_tools = set(json.loads(job["allowed_tools_json"] or "[]"))
            allow_remote_tools = bool(job["allow_remote_tools"])
            allow_remote_inference = bool(job["allow_remote_inference"])
            max_steps = max(1, int(job["max_steps"]))
            max_seconds = max(5, int(job["max_seconds"]))
            wakeup_interval_sec = int(job["wakeup_interval_seconds"]) if job["wakeup_interval_seconds"] is not None else None
            snapshot_id = str(job["snapshot_id"])

        def _transition_missing_dependency(msg: str) -> str:
            with self.transaction() as db2:
                stamp2 = utc_now()
                ckpt.pop("runner_pid", None)
                ckpt.pop("in_flight_step", None)
                db2.execute(
                    """UPDATE worker_jobs SET
                       status='waiting_input', missing_dependency=?, error_kind='missing_dependency',
                       error=?, checkpoint_json=?, updated_at=?
                       WHERE dispatch_id=?""",
                    (msg[:500], msg[:500], canonical_json(ckpt), stamp2, dispatch_id),
                )
                db2.execute(
                    "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                    (stamp2, dispatch_id),
                )
                self._emit_event(
                    db2,
                    dispatch_id=dispatch_id,
                    kind="worker.missing_dependency",
                    data={
                        "dispatch_id": dispatch_id,
                        "snapshot_id": snapshot_id,
                        "missing_dependency": msg[:400],
                    },
                )
            return "waiting_input"

        # 1. Check declared laptop-only / unsynced path dependencies (`A18`) BEFORE fabricating anything!
        try:
            for req_p in req_laptop_paths:
                rp = str(req_p or "").strip()
                if not rp:
                    continue
                if rp.startswith("/") or rp.startswith("~") or "\\" in rp or ".." in PurePosixPath(rp).parts:
                    raise _MissingDependencyError(
                        f"Laptop-only path {rp!r} was not included in approved snapshot {snapshot_id} and cannot be read while laptop is disconnected"
                    )
                clean_rp = clean_relative_path(rp)
                if not (ws_dir / clean_rp).is_file():
                    raise _MissingDependencyError(
                        f"Unsynced workspace path {clean_rp!r} is absent from approved snapshot {snapshot_id} while laptop is disconnected"
                    )
            if allow_remote_inference and not allow_remote_tools and not raw_actions:
                if not self.discover_capabilities().get("local_runtime_available"):
                    raise _MissingDependencyError(
                        "Remote model inference runtime is not configured on this worker while laptop is disconnected"
                    )
        except _MissingDependencyError as exc:
            return _transition_missing_dependency(str(exc))

        effective_actions: list[dict[str, Any]] = (
            list(raw_actions) if raw_actions else [{"tool": "_snapshot.inspect"}]
        )
        if len(effective_actions) > max_steps:
            effective_actions = effective_actions[:max_steps]

        completed_indices: list[int] = [int(i) for i in (ckpt.get("completed_step_indices") or [])]
        step_outputs: dict[str, str] = dict(ckpt.get("step_outputs") or {})
        run_started_mono = time.monotonic()

        for step_idx, action in enumerate(effective_actions):
            if step_idx in completed_indices:
                continue

            elapsed = time.monotonic() - run_started_mono
            remaining = float(max_seconds) - elapsed
            if remaining <= 0:
                with self.transaction() as db_budget:
                    stamp_b = utc_now()
                    ckpt.pop("runner_pid", None)
                    ckpt.pop("in_flight_step", None)
                    db_budget.execute(
                        """UPDATE worker_jobs SET status='checkpointed', checkpoint_json=?,
                           output_summary=?, updated_at=? WHERE dispatch_id=?""",
                        (
                            canonical_json(ckpt),
                            "; ".join(step_outputs.values())[:3500],
                            stamp_b,
                            dispatch_id,
                        ),
                    )
                    db_budget.execute(
                        "UPDATE worker_wakeups SET state='completed', updated_at=? WHERE wakeup_id=?",
                        (stamp_b, wakeup_id),
                    )
                    self._emit_event(
                        db_budget,
                        dispatch_id=dispatch_id,
                        kind="worker.job_checkpointed",
                        data={"dispatch_id": dispatch_id, "reason": "wall_clock_budget", "step_index": step_idx},
                    )
                return "checkpointed"

            # Re-verify enrollment, fencing token, cancellation, and lease before EVERY step!
            cur_enroll = self.read_enrollment()
            if not cur_enroll or cur_enroll.get("revoked"):
                with self.transaction() as db_rev:
                    stamp_r = utc_now()
                    ckpt.pop("runner_pid", None)
                    ckpt.pop("in_flight_step", None)
                    db_rev.execute(
                        """UPDATE worker_jobs SET status='cancelled', error_kind='worker_revoked',
                           error='Worker revoked mid-job', checkpoint_json=?, updated_at=?, ended_at=?
                           WHERE dispatch_id=?""",
                        (canonical_json(ckpt), stamp_r, stamp_r, dispatch_id),
                    )
                    db_rev.execute(
                        "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                        (stamp_r, dispatch_id),
                    )
                return "revoked"

            try:
                with self.transaction() as db_pre:
                    self._assert_step_eligible(db_pre, dispatch_id, fencing_token)
                    if isinstance(action, dict) and str(action.get("tool") or "").strip() == "command.run":
                        ckpt["in_flight_step"] = {"step_index": step_idx, "tool": "command.run"}
                        db_pre.execute(
                            "UPDATE worker_jobs SET checkpoint_json=?, updated_at=? WHERE dispatch_id=?",
                            (canonical_json(ckpt), utc_now(), dispatch_id),
                        )
            except FencedOutError as exc:
                with self.transaction() as db_f:
                    self._apply_ineligible_transition(db_f, dispatch_id, exc, ckpt)
                return exc.error_kind

            try:
                tool_name, summary, payload_bytes = self._execute_job_step(
                    dispatch_id=dispatch_id,
                    step_idx=step_idx,
                    action=action,
                    ws_dir=ws_dir,
                    job_root=job_root,
                    snap_files_dir=snap_files_dir,
                    selected_memory=selected_memory,
                    objective=objective,
                    allowed_tools=allowed_tools,
                    allow_remote_tools=allow_remote_tools,
                    allow_remote_inference=allow_remote_inference,
                    remaining_seconds=remaining,
                )
            except _MissingDependencyError as exc:
                return _transition_missing_dependency(str(exc))
            except _PolicyViolationError as exc:
                with self.transaction() as db_pol:
                    stamp_p = utc_now()
                    ckpt.pop("runner_pid", None)
                    ckpt.pop("in_flight_step", None)
                    db_pol.execute(
                        """UPDATE worker_jobs SET status='failed', error_kind='permission_denied',
                           error=?, checkpoint_json=?, updated_at=?, ended_at=?
                           WHERE dispatch_id=?""",
                        (str(exc)[:400], canonical_json(ckpt), stamp_p, stamp_p, dispatch_id),
                    )
                    db_pol.execute(
                        "UPDATE worker_wakeups SET state='failed', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                        (stamp_p, dispatch_id),
                    )
                    self._emit_event(
                        db_pol,
                        dispatch_id=dispatch_id,
                        kind="worker.step_denied",
                        data={"dispatch_id": dispatch_id, "step_index": step_idx, "reason": str(exc)[:300]},
                    )
                return "permission_denied"
            except Exception as exc:  # noqa: BLE001
                with self.transaction() as db_err:
                    stamp_e = utc_now()
                    ckpt.pop("runner_pid", None)
                    ckpt.pop("in_flight_step", None)
                    err_kind = "timeout" if isinstance(exc, TimeoutError) else "step_failed"
                    db_err.execute(
                        """UPDATE worker_jobs SET status='failed', error_kind=?,
                           error=?, checkpoint_json=?, updated_at=?, ended_at=?
                           WHERE dispatch_id=?""",
                        (err_kind, str(exc)[:400], canonical_json(ckpt), stamp_e, stamp_e, dispatch_id),
                    )
                    db_err.execute(
                        "UPDATE worker_wakeups SET state='failed', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                        (stamp_e, dispatch_id),
                    )
                    self._emit_event(
                        db_err,
                        dispatch_id=dispatch_id,
                        kind="worker.job_failed",
                        data={"dispatch_id": dispatch_id, "step_index": step_idx, "error_kind": err_kind, "error": str(exc)[:300]},
                    )
                return "failed"

            # Commit step outcome, workspace write/changeset/artifact, and checkpoint atomically!
            try:
                with self.transaction() as db_commit:
                    self._assert_step_eligible(db_commit, dispatch_id, fencing_token)
                    if tool_name == "workspace.write" and payload_bytes is not None:
                        rel_file = clean_relative_path(str(action.get("path") or ""))
                        self._write_confined_bytes(ws_dir, rel_file, payload_bytes)
                        cs_meta = self._record_changeset(
                            db_commit,
                            dispatch_id=dispatch_id,
                            snap_files_dir=snap_files_dir,
                            relative_path=rel_file,
                            new_bytes=payload_bytes,
                        )
                        art_meta = self._record_artifact(
                            db_commit,
                            dispatch_id=dispatch_id,
                            job_root=job_root,
                            relative_name=f"changes/{rel_file}",
                            raw=payload_bytes,
                            media_type="text/plain",
                        )
                        self._emit_event(
                            db_commit,
                            dispatch_id=dispatch_id,
                            kind="worker.changeset_recorded",
                            data={
                                "dispatch_id": dispatch_id,
                                "changeset_id": cs_meta["changeset_id"],
                                "artifact_id": art_meta["artifact_id"],
                                "relative_path": rel_file,
                                "base_sha256": cs_meta["base_sha256"],
                                "remote_after_sha256": cs_meta["remote_after_sha256"],
                            },
                        )
                    elif tool_name == "_snapshot.inspect" and payload_bytes is not None:
                        art_meta = self._record_artifact(
                            db_commit,
                            dispatch_id=dispatch_id,
                            job_root=job_root,
                            relative_name=f"{dispatch_id[:8]}-summary.md",
                            raw=payload_bytes,
                            media_type="text/markdown",
                        )
                        self._emit_event(
                            db_commit,
                            dispatch_id=dispatch_id,
                            kind="worker.artifact_created",
                            data={
                                "dispatch_id": dispatch_id,
                                "artifact_id": art_meta["artifact_id"],
                                "relative_name": art_meta["relative_name"],
                                "sha256": art_meta["sha256"],
                                "byte_size": art_meta["byte_size"],
                            },
                        )
                    elif tool_name == "command.run":
                        self._capture_command_workspace_changes(
                            db_commit,
                            dispatch_id=dispatch_id,
                            ws_dir=ws_dir,
                            snap_files_dir=snap_files_dir,
                            job_root=job_root,
                        )
                        if payload_bytes is not None:
                            art_meta = self._record_artifact(
                                db_commit,
                                dispatch_id=dispatch_id,
                                job_root=job_root,
                                relative_name=f"step-{step_idx}-stdout.txt",
                                raw=payload_bytes,
                                media_type="text/plain",
                            )
                            self._emit_event(
                                db_commit,
                                dispatch_id=dispatch_id,
                                kind="worker.artifact_created",
                                data={
                                    "dispatch_id": dispatch_id,
                                    "artifact_id": art_meta["artifact_id"],
                                    "relative_name": art_meta["relative_name"],
                                    "sha256": art_meta["sha256"],
                                    "byte_size": art_meta["byte_size"],
                                },
                            )

                    completed_indices.append(step_idx)
                    step_outputs[str(step_idx)] = summary
                    ckpt.pop("in_flight_step", None)
                    ckpt["completed_step_indices"] = list(completed_indices)
                    ckpt["step_outputs"] = dict(step_outputs)
                    ckpt["last_step_at"] = utc_now()
                    stamp_c = utc_now()
                    db_commit.execute(
                        """UPDATE worker_jobs SET
                           steps_completed=steps_completed+1,
                           checkpoint_json=?,
                           output_summary=?,
                           updated_at=?
                           WHERE dispatch_id=?""",
                        (
                            canonical_json(ckpt),
                            "; ".join(step_outputs[k] for k in sorted(step_outputs, key=lambda x: int(x)))[:3500],
                            stamp_c,
                            dispatch_id,
                        ),
                    )
                    self._emit_event(
                        db_commit,
                        dispatch_id=dispatch_id,
                        kind="worker.step_completed",
                        data={
                            "dispatch_id": dispatch_id,
                            "step_index": step_idx,
                            "tool": tool_name,
                            "summary": summary[:240],
                        },
                    )
            except FencedOutError as exc:
                with self.transaction() as db_fc:
                    self._apply_ineligible_transition(db_fc, dispatch_id, exc, ckpt)
                return exc.error_kind

            if self.on_step_committed is not None:
                self.on_step_committed(dispatch_id, step_idx)

        # Settle completed cycle (`checkpointed` + next scheduled wakeup if recurring, else `succeeded`).
        post_scope_sha = self._compute_job_scope_sha256(
            ws_dir, selected_memory_json, objective, remote_actions_json
        )
        final_summary = "; ".join(step_outputs[k] for k in sorted(step_outputs, key=lambda x: int(x)))[:3500]
        with self.transaction() as db_done:
            stamp_d = utc_now()
            ckpt.pop("runner_pid", None)
            ckpt.pop("in_flight_step", None)
            ckpt["cursor_sha256"] = post_scope_sha
            ckpt["cycle_count"] = int(ckpt.get("cycle_count") or 0) + 1
            db_done.execute(
                "UPDATE worker_wakeups SET state='completed', cursor_sha256=?, updated_at=? WHERE wakeup_id=?",
                (post_scope_sha, stamp_d, wakeup_id),
            )
            if wakeup_interval_sec is not None and wakeup_interval_sec > 0:
                ckpt["last_cycle_outputs"] = dict(step_outputs)
                ckpt["completed_step_indices"] = []
                ckpt["step_outputs"] = {}
                db_done.execute(
                    """UPDATE worker_jobs SET
                       status='checkpointed', checkpoint_json=?, output_summary=?,
                       missing_dependency=NULL, error_kind=NULL, error=NULL, updated_at=?
                       WHERE dispatch_id=?""",
                    (canonical_json(ckpt), final_summary, stamp_d, dispatch_id),
                )
                db_done.execute(
                    """INSERT INTO worker_wakeups(
                       wakeup_id, dispatch_id, kind, eligible_at_epoch, interval_seconds, cursor_sha256, state, created_at, updated_at
                    ) VALUES (?, ?, 'interval', ?, ?, ?, 'scheduled', ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        dispatch_id,
                        time.time() + wakeup_interval_sec,
                        wakeup_interval_sec,
                        post_scope_sha,
                        stamp_d,
                        stamp_d,
                    ),
                )
                self._emit_event(
                    db_done,
                    dispatch_id=dispatch_id,
                    kind="worker.cycle_checkpointed",
                    data={
                        "dispatch_id": dispatch_id,
                        "cycle_count": ckpt["cycle_count"],
                        "cursor_sha256": post_scope_sha,
                        "next_wakeup_in_seconds": wakeup_interval_sec,
                        "summary": final_summary[:240],
                    },
                )
                return "checkpointed"

            db_done.execute(
                """UPDATE worker_jobs SET
                   status='succeeded', checkpoint_json=?, output_summary=?,
                   missing_dependency=NULL, error_kind=NULL, error=NULL, updated_at=?, ended_at=?
                   WHERE dispatch_id=?""",
                (canonical_json(ckpt), final_summary, stamp_d, stamp_d, dispatch_id),
            )
            self._emit_event(
                db_done,
                dispatch_id=dispatch_id,
                kind="worker.job_completed",
                data={
                    "dispatch_id": dispatch_id,
                    "steps_completed": len(completed_indices),
                    "cursor_sha256": post_scope_sha,
                    "summary": final_summary[:300],
                },
            )
        return "succeeded"

    def execute_pending_work(self, *, max_jobs: int = 8) -> dict[str, Any]:
        """Run crash recovery and execute due `worker_wakeups` independently of the laptop."""
        with self._exec_lock:
            recovered = self.recover_interrupted_jobs()
            processed = 0
            outcomes: list[dict[str, Any]] = []
            while processed < max(1, int(max_jobs)):
                now_ts = time.time()
                with self.transaction() as db:
                    due = db.execute(
                        """SELECT * FROM worker_wakeups
                           WHERE state='scheduled' AND eligible_at_epoch <= ?
                           ORDER BY eligible_at_epoch ASC LIMIT 1""",
                        (now_ts,),
                    ).fetchone()
                if due is None:
                    break
                outcome = self._execute_single_wakeup(due)
                outcomes.append(
                    {
                        "wakeup_id": due["wakeup_id"],
                        "dispatch_id": due["dispatch_id"],
                        "outcome": outcome,
                    }
                )
                processed += 1
            return {
                "recovered_jobs": recovered,
                "processed_wakeups": processed,
                "outcomes": outcomes,
            }

    def fencing_check(self, *, dispatch_id: str, fencing_token: int) -> dict[str, Any]:
        with self.transaction() as db:
            row = self._assert_step_eligible(db, dispatch_id, int(fencing_token))
            return {
                "eligible": True,
                "dispatch_id": row["dispatch_id"],
                "fencing_token": int(row["fencing_token"]),
                "lease_expires_at": row["lease_expires_at"],
            }

    def _dispatch_method(
        self,
        method: str,
        params: dict[str, Any],
        enrollment: dict[str, Any],
    ) -> dict[str, Any]:
        if method == "enroll":
            updated = dict(enrollment)
            updated["revoked"] = False
            updated["allow_remote_inference"] = bool(params.get("allow_remote_inference", False))
            updated["allow_remote_tools"] = bool(params.get("allow_remote_tools", False))
            updated["enrolled_at"] = updated.get("enrolled_at") or utc_now()
            updated["updated_at"] = utc_now()
            _write_private_json(self.enrollment_path, updated)
            return {
                "enrolled": True,
                "enrollment_id": updated["enrollment_id"],
                "worker_instance_id": self.worker_instance_id,
                "worker_identity_fingerprint": self.worker_identity_fingerprint,
                "protocol_version": self.protocol_version,
                "allow_remote_inference": updated["allow_remote_inference"],
                "allow_remote_tools": updated["allow_remote_tools"],
                "capabilities": self.discover_capabilities(),
                "server_time": utc_now(),
            }
        if method == "probe":
            if "allow_remote_inference" in params or "allow_remote_tools" in params:
                updated = dict(enrollment)
                if "allow_remote_inference" in params:
                    updated["allow_remote_inference"] = bool(params["allow_remote_inference"])
                if "allow_remote_tools" in params:
                    updated["allow_remote_tools"] = bool(params["allow_remote_tools"])
                updated["updated_at"] = utc_now()
                _write_private_json(self.enrollment_path, updated)
                enrollment = updated
            return {
                "ok": True,
                "enrollment_id": enrollment["enrollment_id"],
                "worker_instance_id": self.worker_instance_id,
                "worker_identity_fingerprint": self.worker_identity_fingerprint,
                "protocol_version": self.protocol_version,
                "allow_remote_inference": bool(enrollment.get("allow_remote_inference", False)),
                "allow_remote_tools": bool(enrollment.get("allow_remote_tools", False)),
                "capabilities": self.discover_capabilities(),
                "server_time": utc_now(),
            }
        if method == "set_execution_classes":
            updated = dict(enrollment)
            updated["allow_remote_inference"] = bool(params.get("allow_remote_inference", False))
            updated["allow_remote_tools"] = bool(params.get("allow_remote_tools", False))
            updated["updated_at"] = utc_now()
            _write_private_json(self.enrollment_path, updated)
            return {
                "allow_remote_inference": updated["allow_remote_inference"],
                "allow_remote_tools": updated["allow_remote_tools"],
                "updated_at": updated["updated_at"],
            }
        if method == "revoke":
            updated = dict(enrollment)
            updated["revoked"] = True
            updated["revoke_reason"] = str(params.get("reason") or "owner_revoked")[:300]
            updated["revoked_at"] = utc_now()
            updated["updated_at"] = utc_now()
            _write_private_json(self.enrollment_path, updated)
            with self.transaction() as db:
                stamp = utc_now()
                db.execute(
                    "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE state='scheduled'",
                    (stamp,),
                )
                db.execute(
                    """UPDATE worker_jobs SET status='cancelled', error_kind='worker_revoked',
                       error='Worker revoked by owner', updated_at=?, ended_at=COALESCE(ended_at, ?)
                       WHERE status IN ('queued','leased','running','waiting_input','checkpointed')""",
                    (stamp, stamp),
                )
            if self.daemon_pid_path.is_file():
                try:
                    dpid = int(self.daemon_pid_path.read_text(encoding="utf-8").strip())
                    if dpid > 1 and dpid != os.getpid():
                        os.kill(dpid, signal.SIGTERM)
                except (OSError, ValueError):
                    pass
            return {"revoked": True, "revoked_at": updated["revoked_at"]}
        if method == "upload_snapshot":
            return self._upload_snapshot(params)
        if method == "submit_job":
            return self._submit_job(params, enrollment)
        if method == "run_due":
            return self.execute_pending_work(max_jobs=max(1, min(32, int(params.get("max_jobs", 8)))))
        if method == "query_job":
            dispatch_id = str(params.get("dispatch_id") or "").strip()
            with self.transaction() as db:
                row = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
                if row is None:
                    return {"found": False, "dispatch_id": dispatch_id}
                return {"found": True, **self._job_ack_payload(row, reconciled=True)}
        if method == "fencing_check":
            dispatch_id = str(params.get("dispatch_id") or "").strip()
            fencing_token = int(params.get("fencing_token", 0))
            try:
                with self.transaction() as db:
                    row = self._assert_step_eligible(db, dispatch_id, fencing_token)
                    return {
                        "eligible": True,
                        "dispatch_id": dispatch_id,
                        "fencing_token": int(row["fencing_token"]),
                        "lease_expires_at": row["lease_expires_at"],
                    }
            except FencedOutError as exc:
                with self.transaction() as db_inel:
                    self._apply_ineligible_transition(db_inel, dispatch_id, exc)
                raise
        if method == "renew_lease":
            dispatch_id = str(params.get("dispatch_id") or "").strip()
            fencing_token = int(params.get("fencing_token", 0))
            lease_seconds = max(10, min(86400, int(params.get("lease_seconds", 300))))
            try:
                with self.transaction() as db:
                    self._assert_step_eligible(db, dispatch_id, fencing_token)
                    new_exp = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat()
                    db.execute(
                        "UPDATE worker_jobs SET lease_seconds=?, lease_expires_at=?, updated_at=? WHERE dispatch_id=?",
                        (lease_seconds, new_exp, utc_now(), dispatch_id),
                    )
                    return {"renewed": True, "dispatch_id": dispatch_id, "lease_expires_at": new_exp}
            except FencedOutError as exc:
                with self.transaction() as db_inel:
                    self._apply_ineligible_transition(db_inel, dispatch_id, exc)
                raise
        if method == "advance_fence":
            logical_task_id = str(params.get("logical_task_id") or "").strip()
            fencing_token = int(params.get("fencing_token", 0))
            if not logical_task_id or fencing_token < 1:
                raise ValueError("advance_fence requires logical_task_id and fencing_token >= 1")
            stamp = utc_now()
            with self.transaction() as db:
                fence = db.execute("SELECT * FROM worker_fences WHERE logical_task_id=?", (logical_task_id,)).fetchone()
                if fence is not None:
                    cur_high = int(fence["highest_fencing_token"])
                    if fencing_token == cur_high and str(fence["dispatch_id"]) == "reclaimed_local":
                        return {"advanced": True, "logical_task_id": logical_task_id, "highest_fencing_token": fencing_token}
                    if fencing_token <= cur_high:
                        raise FencedOutError(
                            f"Cannot advance fence to {fencing_token} <= {cur_high}",
                            error_kind="fenced_out",
                        )
                active_rows = db.execute(
                    """SELECT dispatch_id, checkpoint_json FROM worker_jobs
                       WHERE logical_task_id=? AND status IN ('queued','leased','running','waiting_input','checkpointed')""",
                    (logical_task_id,),
                ).fetchall()
                for r in active_rows:
                    cleaned_ckpt = canonical_json(self._strip_runtime_ckpt_keys(r["checkpoint_json"]))
                    db.execute(
                        """UPDATE worker_jobs SET status='cancelled', error_kind='fenced_out',
                           error='Ownership reclaimed with higher fencing token', checkpoint_json=?, updated_at=?, ended_at=?
                           WHERE dispatch_id=?""",
                        (cleaned_ckpt, stamp, stamp, r["dispatch_id"]),
                    )
                    db.execute(
                        "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                        (stamp, r["dispatch_id"]),
                    )
                    self._emit_event(
                        db,
                        dispatch_id=r["dispatch_id"],
                        kind="worker.job_fenced_out",
                        data={"dispatch_id": r["dispatch_id"], "reclaimed_by_token": fencing_token},
                    )
                db.execute(
                    """INSERT INTO worker_fences(logical_task_id, highest_fencing_token, dispatch_id, updated_at)
                       VALUES (?, ?, 'reclaimed_local', ?)
                       ON CONFLICT(logical_task_id) DO UPDATE SET
                         highest_fencing_token=excluded.highest_fencing_token,
                         dispatch_id='reclaimed_local',
                         updated_at=excluded.updated_at""",
                    (logical_task_id, fencing_token, stamp),
                )
            return {"advanced": True, "logical_task_id": logical_task_id, "highest_fencing_token": fencing_token}
        if method == "sync_state":
            return self._sync_state(params)
        if method == "fetch_artifact":
            return self._fetch_artifact(params)
        if method == "cancel_job":
            return self._cancel_job(params)
        if method == "purge_deleted":
            return self._purge_deleted(params)
        raise ValueError(f"Unsupported worker RPC method {method!r}")

    @staticmethod
    def _secure_wipe_tree(target: Path) -> None:
        """Overwrite regular files with zeros before unlinking a worker job/snapshot directory (`A22`)."""
        try:
            if not target.exists() and not target.is_symlink():
                return
            if target.is_symlink() or target.is_file():
                if not target.is_symlink() and target.is_file():
                    size = target.stat().st_size
                    if size > 0:
                        with target.open("r+b") as fh:
                            remaining = size
                            zeros = b"\x00" * min(65536, size)
                            while remaining > 0:
                                chunk = zeros if remaining >= len(zeros) else b"\x00" * remaining
                                fh.write(chunk)
                                remaining -= len(chunk)
                            fh.flush()
                            os.fsync(fh.fileno())
                target.unlink(missing_ok=True)
                return
            for root_s, _, files in os.walk(target, topdown=False, followlinks=False):
                root_p = Path(root_s)
                for fname in files:
                    fpath = root_p / fname
                    try:
                        if not fpath.is_symlink() and fpath.is_file():
                            size = fpath.stat().st_size
                            if size > 0:
                                with fpath.open("r+b") as fh:
                                    remaining = size
                                    zeros = b"\x00" * min(65536, size)
                                    while remaining > 0:
                                        chunk = zeros if remaining >= len(zeros) else b"\x00" * remaining
                                        fh.write(chunk)
                                        remaining -= len(chunk)
                                    fh.flush()
                                    os.fsync(fh.fileno())
                        fpath.unlink(missing_ok=True)
                    except OSError:
                        pass
            shutil.rmtree(target, ignore_errors=True)
        except OSError:
            pass

    def _sync_state(self, params: dict[str, Any]) -> dict[str, Any]:
        after_seq = max(0, int(params.get("after_event_seq", 0)))
        limit = max(1, min(500, int(params.get("limit", 100))))
        filter_ids_raw = params.get("dispatch_ids")
        filter_set = (
            {str(x).strip() for x in filter_ids_raw if str(x).strip()}
            if isinstance(filter_ids_raw, list) and filter_ids_raw
            else None
        )
        with self.transaction() as db:
            tombstoned = {
                str(r["dispatch_id"])
                for r in db.execute("SELECT dispatch_id FROM worker_deleted_tombstones").fetchall()
            }
            ev_rows = db.execute(
                "SELECT * FROM worker_events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, limit + 1),
            ).fetchall()
            has_more = len(ev_rows) > limit
            ev_slice = ev_rows[:limit]
            next_cursor = int(ev_slice[-1]["seq"]) if ev_slice else after_seq
            events_out: list[dict[str, Any]] = []
            for ev in ev_slice:
                d_id = str(ev["dispatch_id"])
                if d_id in tombstoned:
                    continue
                if filter_set is not None and d_id not in filter_set:
                    continue
                try:
                    ev_data = json.loads(ev["data_json"] or "{}")
                except json.JSONDecodeError:
                    ev_data = {}
                events_out.append(
                    {
                        "seq": int(ev["seq"]),
                        "event_id": str(ev["event_id"]),
                        "dispatch_id": d_id,
                        "kind": str(ev["kind"]),
                        "data": ev_data if isinstance(ev_data, dict) else {},
                        "created_at": str(ev["created_at"]),
                    }
                )

            jobs_out: list[dict[str, Any]] = []
            for j in db.execute("SELECT * FROM worker_jobs ORDER BY updated_at ASC").fetchall():
                d_id = str(j["dispatch_id"])
                if d_id in tombstoned or (filter_set is not None and d_id not in filter_set):
                    continue
                jobs_out.append(
                    {
                        "dispatch_id": d_id,
                        "logical_task_id": str(j["logical_task_id"]),
                        "fencing_token": int(j["fencing_token"]),
                        "status": str(j["status"]),
                        "cancel_state": str(j["cancel_state"]),
                        "steps_completed": int(j["steps_completed"]),
                        "output_summary": str(j["output_summary"] or ""),
                        "missing_dependency": j["missing_dependency"],
                        "error_kind": j["error_kind"],
                        "error": j["error"],
                        "lease_expires_at": str(j["lease_expires_at"]),
                        "checkpoint_json": str(j["checkpoint_json"] or "{}"),
                        "updated_at": str(j["updated_at"]),
                        "ended_at": j["ended_at"],
                    }
                )

            artifacts_out: list[dict[str, Any]] = []
            for a in db.execute("SELECT * FROM worker_artifacts ORDER BY created_at ASC").fetchall():
                d_id = str(a["dispatch_id"])
                if d_id in tombstoned or (filter_set is not None and d_id not in filter_set):
                    continue
                artifacts_out.append(
                    {
                        "artifact_id": str(a["artifact_id"]),
                        "dispatch_id": d_id,
                        "relative_name": str(a["relative_name"]),
                        "sha256": str(a["sha256"]),
                        "byte_size": int(a["byte_size"]),
                        "media_type": str(a["media_type"]),
                        "created_at": str(a["created_at"]),
                    }
                )

            changesets_out: list[dict[str, Any]] = []
            for c in db.execute("SELECT * FROM worker_changesets ORDER BY created_at ASC").fetchall():
                d_id = str(c["dispatch_id"])
                if d_id in tombstoned or (filter_set is not None and d_id not in filter_set):
                    continue
                changesets_out.append(
                    {
                        "changeset_id": str(c["changeset_id"]),
                        "dispatch_id": d_id,
                        "relative_path": str(c["relative_path"]),
                        "base_sha256": c["base_sha256"],
                        "remote_after_sha256": str(c["remote_after_sha256"]),
                        "after_content": str(c["after_content"]),
                        "diff": str(c["diff"]),
                        "created_at": str(c["created_at"]),
                    }
                )

        return {
            "events": events_out,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "jobs": jobs_out,
            "artifacts": artifacts_out,
            "changesets": changesets_out,
            "server_time": utc_now(),
        }

    def _fetch_artifact(self, params: dict[str, Any]) -> dict[str, Any]:
        artifact_id = str(params.get("artifact_id") or "").strip()
        if not artifact_id:
            raise ValueError("fetch_artifact requires artifact_id")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM worker_artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
            if row is None:
                raise ValueError(f"Artifact {artifact_id!r} not found on worker")
            if db.execute(
                "SELECT 1 FROM worker_deleted_tombstones WHERE dispatch_id=?",
                (row["dispatch_id"],),
            ).fetchone():
                raise ValueError(f"Artifact {artifact_id!r} belongs to a purged dispatch")
            fpath = Path(row["file_path"])
            expected_sha = str(row["sha256"]).lower()
            rel_name = str(row["relative_name"])
            disp_id = str(row["dispatch_id"])
            media_type = str(row["media_type"])
            created_at = str(row["created_at"])

        if not fpath.is_file() or fpath.is_symlink():
            raise ValueError(f"Artifact file missing on worker for {artifact_id!r}")
        raw = fpath.read_bytes()
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError(f"Worker artifact {artifact_id!r} SHA-256 mismatch")
        return {
            "artifact_id": artifact_id,
            "dispatch_id": disp_id,
            "relative_name": rel_name,
            "sha256": actual_sha,
            "byte_size": len(raw),
            "media_type": media_type,
            "created_at": created_at,
            "content_b64": base64.b64encode(raw).decode("ascii"),
        }

    def _cancel_job(self, params: dict[str, Any]) -> dict[str, Any]:
        dispatch_id = str(params.get("dispatch_id") or "").strip()
        reason = str(params.get("reason") or "owner_cancelled")[:300]
        if not dispatch_id:
            raise ValueError("cancel_job requires dispatch_id")
        stamp = utc_now()
        with self.transaction() as db:
            if db.execute(
                "SELECT 1 FROM worker_deleted_tombstones WHERE dispatch_id=?",
                (dispatch_id,),
            ).fetchone():
                return {
                    "acknowledged": True,
                    "found": False,
                    "dispatch_id": dispatch_id,
                    "already_terminal": True,
                    "remote_status": "cancelled",
                    "cancel_state": "confirmed_cancelled",
                    "ended_at": stamp,
                }
            row = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (dispatch_id,)).fetchone()
            if row is None:
                return {
                    "acknowledged": False,
                    "found": False,
                    "dispatch_id": dispatch_id,
                }
            db.execute(
                "UPDATE worker_wakeups SET state='cancelled', updated_at=? WHERE dispatch_id=? AND state IN ('scheduled','running')",
                (stamp, dispatch_id),
            )
            cur_status = str(row["status"])
            if cur_status in ("succeeded", "failed", "lease_expired"):
                return {
                    "acknowledged": True,
                    "found": True,
                    "already_terminal": True,
                    "dispatch_id": dispatch_id,
                    "remote_status": cur_status,
                    "cancel_state": "lease_expired" if cur_status == "lease_expired" else str(row["cancel_state"]),
                    "ended_at": row["ended_at"],
                }
            if cur_status != "cancelled" or str(row["cancel_state"]) != "confirmed_cancelled":
                cleaned_ckpt = canonical_json(self._strip_runtime_ckpt_keys(row["checkpoint_json"]))
                db.execute(
                    """UPDATE worker_jobs SET
                       status='cancelled', cancel_state='confirmed_cancelled',
                       error_kind=COALESCE(error_kind, 'cancelled'),
                       error=COALESCE(error, ?),
                       checkpoint_json=?,
                       updated_at=?, ended_at=COALESCE(ended_at, ?)
                       WHERE dispatch_id=?""",
                    (reason, cleaned_ckpt, stamp, stamp, dispatch_id),
                )
                self._emit_event(
                    db,
                    dispatch_id=dispatch_id,
                    kind="worker.job_cancelled",
                    data={"dispatch_id": dispatch_id, "reason": reason, "cancelled_at": stamp},
                )
            return {
                "acknowledged": True,
                "found": True,
                "already_terminal": False,
                "dispatch_id": dispatch_id,
                "remote_status": "cancelled",
                "cancel_state": "confirmed_cancelled",
                "ended_at": row["ended_at"] or stamp,
            }

    def _purge_deleted(self, params: dict[str, Any]) -> dict[str, Any]:
        deletion_id = str(params.get("deletion_id") or "").strip()
        dispatch_ids = [str(x).strip() for x in (params.get("dispatch_ids") or []) if str(x).strip()]
        extra_snap_ids = [str(x).strip() for x in (params.get("snapshot_ids") or []) if str(x).strip()]
        if not deletion_id:
            raise ValueError("purge_deleted requires deletion_id")
        stamp = utc_now()
        dirs_to_wipe: list[Path] = []
        wiped_snaps: list[str] = []

        with self.transaction() as db:
            candidate_snaps: set[str] = set(extra_snap_ids)
            for disp_id in dispatch_ids:
                j_row = db.execute("SELECT * FROM worker_jobs WHERE dispatch_id=?", (disp_id,)).fetchone()
                if j_row is not None:
                    candidate_snaps.add(str(j_row["snapshot_id"]))
                    ws_p = Path(j_row["workspace_dir"])
                    dirs_to_wipe.append(ws_p.parent)
                safe_d = re.sub(r"[^a-zA-Z0-9_-]", "_", disp_id)[:80]
                dirs_to_wipe.append(self.state_dir / "jobs" / safe_d)

                db.execute("DELETE FROM worker_wakeups WHERE dispatch_id=?", (disp_id,))
                db.execute("DELETE FROM worker_artifacts WHERE dispatch_id=?", (disp_id,))
                db.execute("DELETE FROM worker_changesets WHERE dispatch_id=?", (disp_id,))
                db.execute("DELETE FROM worker_events WHERE dispatch_id=?", (disp_id,))
                db.execute("DELETE FROM worker_jobs WHERE dispatch_id=?", (disp_id,))
                db.execute("DELETE FROM worker_fences WHERE dispatch_id=?", (disp_id,))
                db.execute(
                    """INSERT INTO worker_deleted_tombstones(dispatch_id, deletion_id, wiped_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(dispatch_id) DO UPDATE SET
                         deletion_id=excluded.deletion_id, wiped_at=excluded.wiped_at""",
                    (disp_id, deletion_id, stamp),
                )

            for snap_id in sorted(candidate_snaps):
                still_used = db.execute(
                    "SELECT 1 FROM worker_jobs WHERE snapshot_id=? LIMIT 1",
                    (snap_id,),
                ).fetchone()
                if still_used is None:
                    s_row = db.execute(
                        "SELECT bundle_dir FROM worker_snapshots WHERE snapshot_id=?",
                        (snap_id,),
                    ).fetchone()
                    if s_row is not None:
                        dirs_to_wipe.append(Path(s_row["bundle_dir"]))
                    safe_s = re.sub(r"[^a-zA-Z0-9_-]", "_", snap_id)[:80]
                    dirs_to_wipe.append(self.state_dir / "snapshots" / safe_s)
                    db.execute("DELETE FROM worker_snapshots WHERE snapshot_id=?", (snap_id,))
                    wiped_snaps.append(snap_id)

        for dpath in dirs_to_wipe:
            self._secure_wipe_tree(dpath)

        with self._lock:
            try:
                self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                if not self.db.in_transaction:
                    self.db.execute("VACUUM")
                    self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass

        return {
            "purged": True,
            "deletion_id": deletion_id,
            "wiped_dispatch_ids": dispatch_ids,
            "wiped_snapshot_ids": wiped_snaps,
            "wiped_at": stamp,
        }


class _HttpsWorkerHandler(BaseHTTPRequestHandler):
    worker_state: WorkerState
    max_body_bytes: int = 16 * 1024 * 1024

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/worker/rpc":
            self._send_json(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("content-length", "-1"))
        except ValueError:
            length = -1
        if length < 0 or length > self.max_body_bytes:
            self._send_json(413, {"error": "invalid_body_size"})
            return
        raw = self.rfile.read(length)
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return
        resp = self.worker_state.handle_rpc(envelope)
        code = 200 if resp.get("ok") else (401 if resp.get("error_kind") == "auth_failed" else 409)
        self._send_json(code, resp)

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        encoded = canonical_json(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)


def create_https_worker_server(
    state: WorkerState,
    *,
    host: str,
    port: int,
    certfile: Path,
    keyfile: Path,
) -> ThreadingHTTPServer:
    handler_cls = type("BoundHttpsWorkerHandler", (_HttpsWorkerHandler,), {"worker_state": state})
    server = ThreadingHTTPServer((host, port), handler_cls)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(certfile), keyfile=str(keyfile))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server


def _run_daemon_loop(
    state: WorkerState,
    *,
    poll_interval: float = 0.5,
    max_runtime_sec: int = 0,
) -> int:
    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    state.daemon_pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
    state.daemon_pid_path.chmod(0o600)
    _write_private_json(
        state.daemon_meta_path,
        {
            "pid": os.getpid(),
            "systemd_invocation": bool(os.environ.get("INVOCATION_ID")),
            "started_at": utc_now(),
        },
    )
    started_mono = time.monotonic()
    try:
        while not stop_event.is_set():
            try:
                state.execute_pending_work()
            except Exception:  # noqa: BLE001
                pass
            if max_runtime_sec > 0 and (time.monotonic() - started_mono) >= max_runtime_sec:
                break
            stop_event.wait(poll_interval)
    finally:
        state.daemon_pid_path.unlink(missing_ok=True)
        state.daemon_meta_path.unlink(missing_ok=True)
        state.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FYP self-contained remote worker daemon")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init-enrollment")
    p_init.add_argument("--state-dir", required=True)
    p_init.add_argument("--protocol-version", default=PROTOCOL_VERSION)
    p_init.add_argument("--dmi-dir", default=None)

    p_rpc = sub.add_parser("rpc")
    p_rpc.add_argument("--state-dir", required=True)
    p_rpc.add_argument("--protocol-version", default=PROTOCOL_VERSION)
    p_rpc.add_argument("--dmi-dir", default=None)

    p_https = sub.add_parser("serve-https")
    p_https.add_argument("--state-dir", required=True)
    p_https.add_argument("--host", default="127.0.0.1")
    p_https.add_argument("--port", type=int, required=True)
    p_https.add_argument("--cert", required=True)
    p_https.add_argument("--key", required=True)
    p_https.add_argument("--protocol-version", default=PROTOCOL_VERSION)
    p_https.add_argument("--dmi-dir", default=None)

    p_daemon = sub.add_parser("daemon")
    p_daemon.add_argument("--state-dir", required=True)
    p_daemon.add_argument("--poll-interval", type=float, default=0.5)
    p_daemon.add_argument("--max-runtime-sec", type=int, default=0)
    p_daemon.add_argument("--dmi-dir", default=None)

    args = parser.parse_args(argv)
    dmi_arg = Path(args.dmi_dir) if getattr(args, "dmi_dir", None) else None
    if args.cmd == "init-enrollment":
        payload = json.loads(sys.stdin.read())
        st = WorkerState(Path(args.state_dir), advertised_protocol_version=args.protocol_version, dmi_dir=dmi_arg)
        try:
            st.write_enrollment(
                enrollment_id=str(payload["enrollment_id"]),
                hmac_secret_hex=str(payload["hmac_secret_hex"]),
            )
            sys.stdout.write(
                canonical_json(
                    {
                        "ok": True,
                        "worker_instance_id": st.worker_instance_id,
                        "worker_identity_fingerprint": st.worker_identity_fingerprint,
                        "protocol_version": st.protocol_version,
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
        finally:
            st.close()
        return 0

    if args.cmd == "rpc":
        envelope = json.loads(sys.stdin.read())
        st = WorkerState(Path(args.state_dir), advertised_protocol_version=args.protocol_version, dmi_dir=dmi_arg)
        try:
            resp = st.handle_rpc(envelope)
            sys.stdout.write(canonical_json(resp) + "\n")
            sys.stdout.flush()
        finally:
            st.close()
        return 0

    if args.cmd == "serve-https":
        st = WorkerState(Path(args.state_dir), advertised_protocol_version=args.protocol_version, dmi_dir=dmi_arg)
        srv = create_https_worker_server(
            st,
            host=args.host,
            port=args.port,
            certfile=Path(args.cert),
            keyfile=Path(args.key),
        )
        stop_bg = threading.Event()

        def _bg_worker() -> None:
            while not stop_bg.is_set():
                try:
                    st.execute_pending_work()
                except Exception:  # noqa: BLE001
                    pass
                stop_bg.wait(0.25)

        t_bg = threading.Thread(target=_bg_worker, name="https-worker-scheduler", daemon=True)
        t_bg.start()
        try:
            srv.serve_forever()
        finally:
            stop_bg.set()
            srv.server_close()
            t_bg.join(timeout=2.0)
            st.close()
        return 0

    if args.cmd == "daemon":
        st = WorkerState(Path(args.state_dir), dmi_dir=dmi_arg)
        return _run_daemon_loop(st, poll_interval=args.poll_interval, max_runtime_sec=args.max_runtime_sec)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
