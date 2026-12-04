"""Opaque credential references, OS keyring / isolated 0600 vault storage, and secret redaction.

Raw provider API keys never enter canonical SQLite tables, prompts, context
manifests, events, `.session` projections, portable exports, or ordinary logs.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading
from typing import Iterable

from fyp_contracts.models import identifier

CREDENTIAL_REF_RE = re.compile(r"^cred_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# Content-free patterns used both to scrub error/log strings (B501) and to block
# accidental credential transmission in outbound context / tool results (B503).
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)")),
    ("google_api_key", re.compile(r"\b(?:AIza[0-9A-Za-z_-]{20,}|AQ\.[0-9A-Za-z_-]{30,})\b")),
    ("api_secret_key", re.compile(r"\bsk-(?:ant-|proj-|live-|test-|deepseek-)?[0-9A-Za-z_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,})\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_token", re.compile(r"(?i)\b(authorization\s*[:=]\s*bearer\s+)[^\s\"',;)}\]]+")),
    ("header_api_key", re.compile(r"(?i)\b(x-goog-api-key\s*[:=]\s*|x-api-key\s*[:=]\s*)[^\s\"',;)}\]]+")),
    ("query_api_key", re.compile(r"(?i)([?&](?:api_)?key=)[^&\s\"')>\]]+")),
)


class CredentialError(RuntimeError):
    """Raised when a secret cannot be stored, retrieved, or validated safely."""


def new_credential_ref() -> str:
    return f"cred_{identifier()}"


def validate_credential_ref(ref: str) -> str:
    if not isinstance(ref, str) or not CREDENTIAL_REF_RE.fullmatch(ref):
        raise ValueError("Invalid credential reference")
    return ref


def validate_secret_value(secret: str, *, allow_multiline: bool = False) -> str:
    if not isinstance(secret, str):
        raise ValueError("API key must be text")
    if allow_multiline:
        cleaned = secret.strip()
        if len(cleaned) < 8 or len(cleaned) > 16384:
            raise ValueError("Credential secret must be between 8 and 16384 characters")
        if any(ord(ch) == 0 or (ord(ch) < 0x20 and ch not in ("\n", "\r", "\t")) or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError("Credential secret contains unsupported control characters")
        return cleaned + ("\n" if "PRIVATE KEY-----" in cleaned else "")
    cleaned = secret.strip()
    if len(cleaned) < 8 or len(cleaned) > 512:
        raise ValueError("API key must be between 8 and 512 characters")
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("API key cannot contain spaces or control characters")
    return cleaned


def credential_fingerprint(secret: str) -> str:
    """One-way 64-bit hex digest prefix; reveals zero plaintext characters."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]


def redact_secrets(text: str | None, known_secrets: Iterable[str] = ()) -> str:
    if not text:
        return ""
    scrubbed = str(text)
    for raw in known_secrets:
        if isinstance(raw, str) and len(raw) >= 6:
            if raw in scrubbed:
                scrubbed = scrubbed.replace(raw, "[REDACTED_SECRET]")
            stripped = raw.strip()
            if len(stripped) >= 6 and stripped in scrubbed:
                scrubbed = scrubbed.replace(stripped, "[REDACTED_SECRET]")
    for kind, pattern in SECRET_PATTERNS:
        if kind in {"bearer_token", "header_api_key", "query_api_key"}:
            scrubbed = pattern.sub(r"\1[REDACTED_SECRET]", scrubbed)
        else:
            scrubbed = pattern.sub("[REDACTED_SECRET]", scrubbed)
    return scrubbed


def scan_for_secrets(text: str | None, known_secrets: Iterable[str] = ()) -> list[dict[str, str]]:
    """Detect credential-like material in text without echoing the secret value."""
    if not text:
        return []
    findings: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in known_secrets:
        cand = raw.strip() if isinstance(raw, str) else ""
        if len(cand) >= 6 and cand in text and "configured_credential" not in seen:
            seen.add("configured_credential")
            findings.append({"kind": "configured_credential", "detail": "Matches a configured credential secret"})
    for kind, pattern in SECRET_PATTERNS:
        if kind not in seen and pattern.search(text):
            seen.add(kind)
            findings.append({"kind": kind, "detail": f"Contains {kind.replace('_', ' ')} pattern"})
    return findings


class MemoryCredentialVault:
    backend_name = "memory_test"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, str] = {}

    def put(self, ref: str, secret: str, *, label: str = "", allow_multiline: bool = False) -> str:
        validate_credential_ref(ref)
        cleaned = validate_secret_value(secret, allow_multiline=allow_multiline)
        with self._lock:
            self._items[ref] = cleaned
        return self.backend_name

    def get(self, ref: str, *, backend: str | None = None) -> str:
        validate_credential_ref(ref)
        with self._lock:
            if ref not in self._items:
                raise CredentialError("Configured API key is missing from the credential store; re-enter the key to reconnect.")
            return self._items[ref]

    def delete(self, ref: str, *, backend: str | None = None) -> None:
        validate_credential_ref(ref)
        with self._lock:
            self._items.pop(ref, None)

    def known_secrets(self) -> list[str]:
        with self._lock:
            return list(self._items.values())


class ProfileFileVault:
    """Owner-only (0600) profile-local secret vault outside SQLite, .session, and exports."""

    backend_name = "profile_vault_0600"

    def __init__(self, profile_dir: Path) -> None:
        self._dir = Path(profile_dir) / "secrets"
        self._file = self._dir / "credentials.json"
        self._lock = threading.Lock()

    def _ensure_dir(self) -> None:
        if self._dir.is_symlink():
            raise CredentialError("Secret directory symlinks are not supported")
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._dir.chmod(0o700)

    def _read_unlocked(self) -> dict[str, str]:
        if not self._file.exists():
            return {}
        if self._file.is_symlink():
            raise CredentialError("Secret vault symlinks are not supported")
        st = self._file.stat()
        if not stat.S_ISREG(st.st_mode):
            raise CredentialError("Secret vault must be a regular file")
        if st.st_mode & 0o077:
            self._file.chmod(0o600)
        try:
            payload = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CredentialError("Secret vault could not be read") from exc
        items = payload.get("credentials") if isinstance(payload, dict) else None
        if not isinstance(items, dict):
            return {}
        return {k: v for k, v in items.items() if isinstance(k, str) and isinstance(v, str)}

    def _write_unlocked(self, items: dict[str, str]) -> None:
        self._ensure_dir()
        if not items:
            if self._file.exists() and not self._file.is_symlink():
                size = self._file.stat().st_size
                fd = os.open(self._file, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    if size > 0:
                        os.write(fd, b"\x00" * size)
                        os.fsync(fd)
                finally:
                    os.close(fd)
                self._file.unlink(missing_ok=True)
            return
        raw = (json.dumps({"version": 1, "credentials": items}, sort_keys=True) + "\n").encode("utf-8")
        staging = self._dir / f"credentials.{identifier()}.tmp"
        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            view = memoryview(raw)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            staging.unlink(missing_ok=True)
            raise
        os.close(fd)
        staging.replace(self._file)

    def put(self, ref: str, secret: str, *, label: str = "", allow_multiline: bool = False) -> str:
        validate_credential_ref(ref)
        cleaned = validate_secret_value(secret, allow_multiline=allow_multiline)
        with self._lock:
            items = self._read_unlocked()
            items[ref] = cleaned
            self._write_unlocked(items)
        return self.backend_name

    def get(self, ref: str, *, backend: str | None = None) -> str:
        validate_credential_ref(ref)
        with self._lock:
            items = self._read_unlocked()
            if ref not in items:
                raise CredentialError("Configured API key is missing from the profile vault; re-enter the key to reconnect.")
            return items[ref]

    def delete(self, ref: str, *, backend: str | None = None) -> None:
        validate_credential_ref(ref)
        with self._lock:
            items = self._read_unlocked()
            if ref in items:
                del items[ref]
                self._write_unlocked(items)

    def known_secrets(self) -> list[str]:
        with self._lock:
            try:
                return list(self._read_unlocked().values())
            except CredentialError:
                return []


class SecretServiceVault:
    """Linux Freedesktop Secret Service keyring via `secret-tool` stdin (no argv secrets)."""

    backend_name = "os_keyring_secret_service"
    SERVICE = "fyp-personal-assistant"

    def __init__(self, profile_dir: Path) -> None:
        self._profile_tag = hashlib.sha256(str(Path(profile_dir).resolve()).encode("utf-8")).hexdigest()[:16]
        self._binary = shutil.which("secret-tool")

    def _env(self) -> dict[str, str]:
        keep = {"PATH", "HOME", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY", "LANG"}
        env = {k: v for k, v in os.environ.items() if k in keep}
        env.setdefault("PATH", "/usr/bin:/bin")
        return env

    def available(self) -> bool:
        return bool(self._binary and os.environ.get("DBUS_SESSION_BUS_ADDRESS"))

    def put(self, ref: str, secret: str, *, label: str = "", allow_multiline: bool = False) -> str:
        validate_credential_ref(ref)
        cleaned = validate_secret_value(secret, allow_multiline=allow_multiline)
        if not self.available():
            raise CredentialError("OS Secret Service keyring is unavailable in this session")
        safe_label = re.sub(r"[^\x20-\x7E]", "", label or "Personal Assistant External Provider")[:80]
        try:
            proc = subprocess.run(
                [
                    str(self._binary),
                    "store",
                    f"--label={safe_label}",
                    "service",
                    self.SERVICE,
                    "profile_tag",
                    self._profile_tag,
                    "credential_ref",
                    ref,
                ],
                input=cleaned.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=self._env(),
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CredentialError("OS keyring timed out or could not be reached") from exc
        if proc.returncode != 0:
            raise CredentialError("OS keyring refused storing the credential")
        return self.backend_name

    def get(self, ref: str, *, backend: str | None = None) -> str:
        validate_credential_ref(ref)
        if not self.available():
            raise CredentialError("OS keyring is not reachable in this session")
        try:
            proc = subprocess.run(
                [
                    str(self._binary),
                    "lookup",
                    "service",
                    self.SERVICE,
                    "profile_tag",
                    self._profile_tag,
                    "credential_ref",
                    ref,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._env(),
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CredentialError("OS keyring lookup timed out") from exc
        if proc.returncode != 0:
            raise CredentialError("Configured API key was not found in the OS keyring; re-enter the key to reconnect.")
        value = proc.stdout.decode("utf-8", errors="strict").rstrip("\r\n")
        if not value:
            raise CredentialError("Configured API key in the OS keyring is empty")
        return value + ("\n" if "PRIVATE KEY-----" in value else "")

    def delete(self, ref: str, *, backend: str | None = None) -> None:
        validate_credential_ref(ref)
        if not self.available():
            return
        try:
            subprocess.run(
                [
                    str(self._binary),
                    "clear",
                    "service",
                    self.SERVICE,
                    "profile_tag",
                    self._profile_tag,
                    "credential_ref",
                    ref,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self._env(),
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


class CredentialStore:
    """Dispatches between OS Secret Service keyring and isolated 0600 profile vault."""

    def __init__(self, profile_dir: Path, *, isolated: bool = False) -> None:
        self._isolated = bool(isolated or os.environ.get("FYP_CREDENTIAL_BACKEND") == "vault")
        self._keyring = SecretServiceVault(profile_dir)
        self._vault = ProfileFileVault(profile_dir)
        # Session-memory cache of fingerprints/secrets written in this process ONLY
        # for immediate secret-redaction checks without unnecessary D-Bus lookups.
        self._session_secrets_lock = threading.Lock()
        self._session_secrets: dict[str, str] = {}

    def put(self, ref: str, secret: str, *, label: str = "", allow_multiline: bool = False) -> str:
        validate_credential_ref(ref)
        cleaned = validate_secret_value(secret, allow_multiline=allow_multiline)
        backend: str
        if not self._isolated and self._keyring.available():
            try:
                backend = self._keyring.put(ref, cleaned, label=label, allow_multiline=allow_multiline)
            except CredentialError:
                backend = self._vault.put(ref, cleaned, label=label, allow_multiline=allow_multiline)
        else:
            backend = self._vault.put(ref, cleaned, label=label, allow_multiline=allow_multiline)
        with self._session_secrets_lock:
            self._session_secrets[ref] = cleaned
        return backend

    def get(self, ref: str, *, backend: str | None = None) -> str:
        validate_credential_ref(ref)
        if backend == SecretServiceVault.backend_name:
            value = self._keyring.get(ref)
        elif backend == ProfileFileVault.backend_name:
            value = self._vault.get(ref)
        elif not self._isolated and self._keyring.available():
            try:
                value = self._keyring.get(ref)
            except CredentialError:
                value = self._vault.get(ref)
        else:
            value = self._vault.get(ref)
        with self._session_secrets_lock:
            self._session_secrets[ref] = value
        return value

    def delete(self, ref: str, *, backend: str | None = None) -> None:
        validate_credential_ref(ref)
        with self._session_secrets_lock:
            self._session_secrets.pop(ref, None)
        if backend in {None, SecretServiceVault.backend_name}:
            self._keyring.delete(ref)
        if backend in {None, ProfileFileVault.backend_name}:
            self._vault.delete(ref)

    def known_secrets(self) -> list[str]:
        with self._session_secrets_lock:
            cached = list(self._session_secrets.values())
        for item in self._vault.known_secrets():
            if item not in cached:
                cached.append(item)
        return cached
