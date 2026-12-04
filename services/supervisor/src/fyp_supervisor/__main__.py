"""One owned supervisor per private profile; per-launch credential rotation."""
import argparse
import ctypes
import fcntl
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import uvicorn
from contextlib import closing
import sqlite3
from fyp_supervisor.api import create_app
from fyp_supervisor.store import SCHEMA_VERSION, Store
from fyp_supervisor.native_runtime import NativeRuntime


def _list_db_backups(state: Path) -> list[str]:
    if not state.is_dir():
        return []
    found = []
    for p in state.iterdir():
        if p.is_file() and not p.is_symlink() and (
            p.name.startswith("canonical.sqlite.before-v")
            or p.name.startswith("canonical.sqlite.pre-upgrade-")
        ):
            found.append(str(p))
    return sorted(found)


def _inspect_db_state(state: Path) -> int:
    if state.is_symlink():
        print(json.dumps({"error": "Profile symlinks are not supported"}))
        return 1
    db_path = state / "canonical.sqlite"
    if not db_path.exists():
        print(
            json.dumps(
                {
                    "exists": False,
                    "supervisor_schema_version": SCHEMA_VERSION,
                    "db_user_version": 0,
                    "compatible": True,
                    "needs_migration": False,
                    "backups": _list_db_backups(state),
                }
            )
        )
        return 0
    if db_path.is_symlink():
        print(json.dumps({"error": "Database symlinks are not accepted"}))
        return 1
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    compatible = user_version <= SCHEMA_VERSION
    print(
        json.dumps(
            {
                "exists": True,
                "supervisor_schema_version": SCHEMA_VERSION,
                "db_user_version": user_version,
                "compatible": compatible,
                "needs_migration": 0 < user_version < SCHEMA_VERSION,
                "backups": _list_db_backups(state),
            }
        )
    )
    return 0 if compatible else 2


def _create_db_backup(state: Path, backup_target: Path) -> int:
    if state.is_symlink() or backup_target.is_symlink():
        print(json.dumps({"error": "Symlinks are not supported for profile backups"}))
        return 1
    db_path = state / "canonical.sqlite"
    if not db_path.is_file() or db_path.is_symlink():
        print(json.dumps({"backed_up": False, "reason": "no_database"}))
        return 0
    if backup_target.exists():
        print(json.dumps({"error": f"Backup target already exists: {backup_target}"}))
        return 1
    lock_fd = os.open(state / "supervisor.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"error": "Stop the running supervisor before backing up or migrating the profile database"}))
            return 3
        backup_target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup_target.touch(mode=0o600, exist_ok=False)
        backup_target.chmod(0o600)
        with closing(sqlite3.connect(db_path, timeout=5)) as src_db:
            user_version = int(src_db.execute("PRAGMA user_version").fetchone()[0])
            with closing(sqlite3.connect(backup_target)) as dst_db:
                src_db.backup(dst_db)
        print(
            json.dumps(
                {
                    "backed_up": True,
                    "source_user_version": user_version,
                    "backup_path": str(backup_target),
                }
            )
        )
        return 0
    finally:
        os.close(lock_fd)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=Path(".local/dev/profile"))
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--runtime-home", type=Path, help="Verified runtime directory (default: <state>/runtime/engine)")
    parser.add_argument("--models-dir", type=Path, help="Runtime model store (default: <state>/models)")
    parser.add_argument("--no-runtime-autostart", action="store_true")
    parser.add_argument("--isolated-secrets", action="store_true", help="Store external credentials in profile 0600 vault instead of OS keyring")
    parser.add_argument("--background-service", action="store_true", help="Run detached as an explicitly enabled local background service")
    parser.add_argument("--check-db-state", action="store_true", help="Inspect profile database schema compatibility without starting or migrating")
    parser.add_argument("--create-db-backup", type=Path, help="Create an atomic 0600 SQLite backup of <state>/canonical.sqlite and exit")
    args = parser.parse_args()
    os.umask(0o077)
    if args.check_db_state:
        return _inspect_db_state(args.state)
    if args.create_db_backup is not None:
        return _create_db_backup(args.state, args.create_db_backup)
    if args.background_service:
        try:
            if os.getsid(0) != os.getpid():
                os.setsid()
        except OSError:
            pass
        try:
            ctypes.CDLL(None).prctl(1, 0)
        except Exception:
            pass
    elif args.parent_pid is not None:
        if ctypes.CDLL(None).prctl(1, 15) != 0:  # Linux parent-death SIGTERM.
            raise RuntimeError("Unable to establish supervisor parent ownership")
        if os.getppid() != args.parent_pid:
            return 1
    state = args.state.resolve()
    if args.state.is_symlink():
        raise RuntimeError("Profile symlinks are not supported")
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.chmod(0o700)
    lock = os.open(state / "supervisor.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError("This profile already has an active supervisor") from None
    store = Store(state / "canonical.sqlite", isolated_secrets=args.isolated_secrets)
    if args.background_service and store.setting("background_service") != "enabled":
        store.set_setting("background_service", "enabled")
    bg_enabled = store.setting("background_service") == "enabled"
    detached_mode = bool(args.background_service or (args.parent_pid is None and bg_enabled))
    if bg_enabled and args.parent_pid is not None:
        # Clear kernel parent-death SIGTERM when background_service was already enabled by the owner.
        try:
            ctypes.CDLL(None).prctl(1, 0)
        except Exception:
            pass
        detached_mode = True
    token = secrets.token_urlsafe(32)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    runtime = NativeRuntime(store, state, runtime_home=args.runtime_home and args.runtime_home.resolve(),
                             models_dir=args.models_dir and args.models_dir.resolve())
    app = create_app(store, token, stop=lambda: setattr(server, "should_exit", True), runtime=runtime,
                     autostart_runtime=not args.no_runtime_autostart, detached_mode=detached_mode, parent_pid=args.parent_pid)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on", ws="websockets-sansio"))
    descriptor = state / "connection.json"
    temporary = state / "connection.partial"
    temporary.write_text(json.dumps({"version": 1, "url": f"http://127.0.0.1:{port}", "token": token,
                                     "pid": os.getpid(), "identity": store.public_identity(),
                                     "background_service": bg_enabled}))
    temporary.chmod(0o600)
    temporary.replace(descriptor)
    try:
        server.run(sockets=[listener])
    finally:
        descriptor.unlink(missing_ok=True)
        listener.close()
        store.close()
        os.close(lock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
