"""Validated model artifacts for experiments and the future product adapter.

Standard library only. No model code is executed during catalog scanning.
This is a reusable integrity/catalog core, not the finished Models UI.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import stat
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_manifest(bundle: Path) -> dict:
    if bundle.is_symlink() or (bundle / "model.json").is_symlink():
        raise ValueError("Symlink bundle/manifest rejected")
    with artifact_reader(bundle, "model.json") as stream:
        if os.fstat(stream.fileno()).st_size > 1024 * 1024:
            raise ValueError("Manifest too large")
        raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Manifest changed while reading")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected model manifest object")
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported model manifest version")
    for key in ("id", "version", "quantization"):
        if not isinstance(data.get(key), str) or not LABEL.fullmatch(data[key]):
            raise ValueError("Invalid " + key)
    if data.get("format") not in {"gguf", "safetensors", "ollama-oci"}:
        raise ValueError("Unsupported artifact format")
    files = data.get("files")
    if not isinstance(files, list) or not files or len(files) > 4096:
        raise ValueError("Expected bounded nonempty file list")
    seen = set()
    for item in files:
        if not isinstance(item, dict):
            raise ValueError("Expected artifact object")
        rel = item.get("path", "")
        if not isinstance(rel, str):
            raise ValueError("Artifact path must be a string")
        pure = PurePosixPath(rel)
        if (not isinstance(rel, str) or not rel or pure.is_absolute()
                or any(p in {"", ".", ".."} for p in rel.split("/"))
                or "\\" in rel or ":" in rel or "\x00" in rel
                or rel.split("/")[0] in {"model.json", ".validation.json"} or rel in seen):
            raise ValueError("Unsafe or duplicate model path")
        seen.add(rel)
        if type(item.get("size")) is not int or item["size"] <= 0:
            raise ValueError("Invalid artifact size")
        if not DIGEST.fullmatch(item.get("sha256", "")):
            raise ValueError("Missing SHA-256")
    return data


@contextmanager
def artifact_reader(bundle: Path, relative: str):
    """Open every path component without following a symlink (Linux prototype)."""
    directory = os.open(bundle, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = PurePosixPath(relative).parts
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Artifact is not a regular file")
            yield stream
    finally:
        os.close(directory)


def validate_bundle(bundle: Path) -> dict:
    data = read_manifest(bundle)
    for item in data["files"]:
        path = bundle / item["path"]
        current = bundle
        for part in PurePosixPath(item["path"]).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Symlink artifact rejected")
        with artifact_reader(bundle, item["path"]) as stream:
            if os.fstat(stream.fileno()).st_size != item["size"]:
                raise ValueError("Missing/incomplete artifact: " + item["path"])
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                raise ValueError("Checksum mismatch: " + item["path"])
            if data["format"] == "gguf" and path.suffix == ".gguf":
                stream.seek(0)
                if stream.read(4) != b"GGUF":
                    raise ValueError("Invalid GGUF magic")
    # Integrity is separate from license provenance and runtime compatibility.
    return data


@contextmanager
def store_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / ".catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def import_bundle(bundle: Path, root: Path) -> Path:
    data = validate_bundle(bundle)
    with store_lock(root):
        target = root / "packages" / data["id"] / data["version"] / data["quantization"]
        if target.exists():
            if cached_validation(target) != data:
                raise ValueError("Immutable model identity already has different contents")
            return target
        staging = Path(tempfile.mkdtemp(prefix=".import-", dir=root))
        try:
            for item in data["files"]:
                source = bundle / item["path"]
                dest = staging / item["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                # O_NOFOLLOW protects the leaf even if it changed after validation.
                with artifact_reader(bundle, item["path"]) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            atomic_json(staging / "model.json", data)
            record_validation(staging, data)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return target


def fingerprint(bundle: Path, data: dict) -> dict:
    result = {}
    for relative in ["model.json", *[i["path"] for i in data["files"]]]:
        with artifact_reader(bundle, relative) as stream:
            s = os.fstat(stream.fileno())
            result[relative] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
    return result


def record_validation(bundle: Path, data: dict):
    before = fingerprint(bundle, data)
    validate_bundle(bundle)  # Hash the actual private copy before publishing.
    if before != fingerprint(bundle, data):
        raise ValueError("Model changed during validation")
    atomic_json(bundle / ".validation.json", {"manifest_sha256": sha256(bundle / "model.json"),
                "fingerprint": before})


def cached_validation(bundle: Path) -> dict:
    data = read_manifest(bundle)
    record = bundle / ".validation.json"
    if record.exists() and not record.is_symlink():
        prior = json.loads(record.read_text())
        if prior.get("manifest_sha256") == sha256(bundle / "model.json") and prior.get("fingerprint") == fingerprint(bundle, data):
            return data
    record_validation(bundle, data)
    return data


def catalog(root: Path) -> dict:
    ready, rejected = [], []
    for path in sorted((root / "packages").glob("*/*/*/model.json")):
        try:
            data = cached_validation(path.parent)
            ready.append({"id": data["id"], "version": data["version"],
                          "quantization": data["quantization"], "format": data["format"],
                          "path": str(path.parent), "status": "integrity_validated",
                          "runtime_ready": False,
                          "provenance": data.get("provenance", "owner_supplied")})
        except (ValueError, OSError, KeyError, TypeError) as exc:
            rejected.append({"path": str(path.parent), "error": str(exc)})
    return {"schema_version": 1, "models": ready, "rejected": rejected}


def scan_incoming(root: Path) -> dict:
    imported, rejected = [], []
    for manifest in sorted((root / "incoming").glob("*/model.json")):
        try:
            imported.append(str(import_bundle(manifest.parent, root)))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            rejected.append({"path": str(manifest.parent), "error": str(exc)})
    return {"imported": imported, "rejected": rejected, "catalog": catalog(root)}


def watch(root: Path, interval: float):
    """Filesystem metadata polling only; never performs an update/download check."""
    previous = None
    while True:
        snapshot = []
        for area in ["incoming", "packages"]:
            for path in sorted((root / area).rglob("*")):
                if path.name.startswith(".") or not path.is_file():
                    continue
                s = path.lstat()
                snapshot.append((str(path), s.st_size, s.st_mtime_ns, s.st_ctime_ns))
        if snapshot != previous:
            print(json.dumps(scan_incoming(root)), flush=True)
            previous = snapshot
        time.sleep(interval)


def registry_manifest(model: str) -> bytes:
    name, tag = model.split(":", 1)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name) or not LABEL.fullmatch(tag):
        raise ValueError("Only explicit official Ollama library name:tag sources supported")
    # This path only runs for an explicit download/update command, never catalog().
    return subprocess.check_output([
        "curl", "-4", "--fail", "--silent", "--show-error", "--location",
        "--proto", "=https", "--proto-redir", "=https", "--max-time", "60",
        "https://registry.ollama.ai/v2/library/" + name + "/manifests/" + tag,
    ])


def discover(repository: str) -> dict:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", repository):
        raise ValueError("Invalid official library repository")
    raw = subprocess.check_output(["curl", "-4", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
        "--max-time", "60", "https://ollama.com/library/" + repository + "/tags"])
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = set()
        def handle_starttag(self, tag, attrs):
            href = dict(attrs).get("href", "")
            prefix = "/library/" + repository + ":"
            if tag == "a" and href.startswith(prefix):
                value = href[len(prefix):].split("?", 1)[0]
                if LABEL.fullmatch(value) and "cloud" not in value.lower():
                    self.tags.add(value)
    parsed = Links()
    parsed.feed(raw.decode())
    return {"repository": repository, "source_url": "https://ollama.com/library/" + repository + "/tags",
            "variants": [{"model": repository + ":" + tag, "qualified": False} for tag in sorted(parsed.tags)],
            "note": "Discovery only; resolve and pin the selected artifact before download/load."}


def parallel_blob(url: str, partial: Path, size: int, workers=4):
    """Resume a large artifact with verified HTTP ranges and bounded workers."""
    initial = partial.stat().st_size if partial.exists() else 0
    if initial > size:
        raise ValueError("Oversized partial artifact")
    if initial == size:
        return
    width = (size - initial + workers - 1) // workers
    ranges = [(start, min(start + width, size) - 1) for start in range(initial, size, width)]

    def acquire_range(pair):
        start, end = pair
        piece = partial.with_name(partial.name + f".range-{start}-{end}")
        expected = end - start + 1
        for attempt in range(6):
            have = piece.stat().st_size if piece.exists() else 0
            if have == expected:
                return piece
            if have > expected:
                raise ValueError("Oversized range artifact")
            offset = start + have
            tail = piece.with_suffix(piece.suffix + ".tail")
            headers = piece.with_suffix(piece.suffix + ".headers")
            result = subprocess.run([
                "curl", "-4", "-fLsS", "--proto", "=https", "--proto-redir", "=https",
                "--connect-timeout", "20", "--max-time", "900", "--max-filesize", str(expected - have),
                "--range", f"{offset}-{end}", "--dump-header", str(headers),
                "--write-out", "%{http_code}", "--output", str(tail), url,
            ], capture_output=True, text=True)
            received = tail.stat().st_size if tail.exists() else 0
            found = re.findall(r"(?im)^content-range:\s*bytes (\d+)-(\d+)/(\d+)", headers.read_text() if headers.exists() else "")
            valid = result.stdout.strip() == "206" and found and tuple(map(int, found[-1])) == (offset, end, size)
            if not received and result.returncode and result.stdout.strip() in {"000", "408", "425", "429", "500", "502", "503", "504"}:
                tail.unlink(missing_ok=True)
                headers.unlink(missing_ok=True)
                time.sleep(min(2 ** attempt, 10))
                continue
            if not valid or received > expected - have:
                tail.unlink(missing_ok=True)
                raise ValueError("Server did not honor the requested bounded byte range")
            if received:
                with piece.open("ab") as dest, tail.open("rb") as source:
                    shutil.copyfileobj(source, dest)
            tail.unlink(missing_ok=True)
            headers.unlink(missing_ok=True)
            if piece.exists() and piece.stat().st_size == expected:
                return piece
            time.sleep(min(2 ** attempt, 10))
        raise RuntimeError("Range download retry budget exhausted")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pieces = list(pool.map(acquire_range, ranges))
    # An interrupted merge is rolled back to its original prefix on restart.
    checkpoint = partial.with_name(partial.name + ".merge.json")
    atomic_json(checkpoint, {"initial": initial})
    try:
        with partial.open("ab") as dest:
            for piece in pieces:
                with piece.open("rb") as source:
                    shutil.copyfileobj(source, dest, 8 * 1024 * 1024)
            dest.flush()
            os.fsync(dest.fileno())
        if partial.stat().st_size != size:
            raise ValueError("Merged artifact size mismatch")
    except BaseException:
        with partial.open("ab") as dest:
            dest.truncate(initial)
        raise
    finally:
        checkpoint.unlink(missing_ok=True)
    for piece in pieces:
        piece.unlink()


def acquire_ollama(profile: dict, cache: Path, *, on_progress=print) -> dict:
    raw = registry_manifest(profile["model"])
    expected = profile["manifest_sha256"]
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Official tag changed; review and pin new manifest before downloading")
    data = json.loads(raw)
    name, tag = profile["model"].split(":", 1)
    blobs = cache / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    missing = 0
    for item in [data["config"], *data["layers"]]:
        digest = item["digest"].removeprefix("sha256:")
        if not DIGEST.fullmatch(digest) or type(item["size"]) is not int or item["size"] <= 0:
            raise ValueError("Malformed registry blob")
        target = blobs / ("sha256-" + digest)
        if not target.exists():
            missing += item["size"]
    if shutil.disk_usage(cache).free < 2 * missing + 4 * 1024**3:
        raise ValueError("Insufficient disk for artifacts plus working reserve")
    verified = []
    for item in [data["config"], *data["layers"]]:
        digest = item["digest"].removeprefix("sha256:")
        target = blobs / ("sha256-" + digest)
        if not (target.is_file() and target.stat().st_size == item["size"] and sha256(target) == digest):
            partial = target.with_name(target.name + ".partial")
            checkpoint = partial.with_name(partial.name + ".merge.json")
            if checkpoint.exists():
                with partial.open("ab") as dest:
                    dest.truncate(json.loads(checkpoint.read_text())["initial"])
                checkpoint.unlink()
            if partial.exists() and partial.stat().st_size == item["size"] and sha256(partial) == digest:
                os.replace(partial, target)
                verified.append({"sha256": digest, "size": item["size"]})
                continue
            if partial.exists() and partial.stat().st_size >= item["size"]:
                partial.unlink()
            on_progress("Downloading verified model artifact: " + str(item["size"]) + " bytes")
            if item["size"] >= 8 * 1024**3:
                url = "https://registry.ollama.ai/v2/library/" + name + "/blobs/sha256:" + digest
                parallel_blob(url, partial, item["size"])
                if sha256(partial) != digest:
                    raise ValueError("Parallel artifact integrity failure")
                os.replace(partial, target)
                verified.append({"sha256": digest, "size": item["size"]})
                continue
            command = [
                "curl", "-4", "--fail", "--silent", "--show-error", "--location",
                "--proto", "=https", "--proto-redir", "=https", "--retry", "3",
                "--connect-timeout", "20", "--max-time", "3600", "--continue-at", "-",
                "--output", str(partial),
                "https://registry.ollama.ai/v2/library/" + name + "/blobs/sha256:" + digest,
            ]
            # curl's default --retry does not cover a truncated transfer (18).
            # Restarting the command reevaluates --continue-at - against the
            # preserved partial size instead of discarding a large download.
            for attempt in range(5):
                result = subprocess.run(command)
                if result.returncode == 0:
                    break
                if attempt == 4:
                    result.check_returncode()
                time.sleep(min(2 ** attempt, 10))
            if partial.stat().st_size != item["size"] or sha256(partial) != digest:
                raise ValueError("Downloaded blob failed integrity validation")
            os.replace(partial, target)
        verified.append({"sha256": digest, "size": item["size"]})
    manifest = cache / "manifests/registry.ollama.ai/library" / name / tag
    manifest.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".manifest-", dir=manifest.parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, manifest)
    return {"model": profile["model"], "manifest_sha256": expected, "verified_blobs": verified}


def register_ollama(profile: dict, cache: Path, root: Path) -> Path:
    """Publish downloaded variants in the same catalog without copying weights.

    Caller holds store_lock. Private cache and catalog must share a filesystem.
    The backend and catalog share immutable blobs through hard links.
    """
    name, tag = profile["model"].split(":", 1)
    if not LABEL.fullmatch(name) or not LABEL.fullmatch(profile["quantization"]) or not DIGEST.fullmatch(profile["manifest_sha256"]):
        raise ValueError("Invalid immutable profile identity")
    target = root / "packages" / name / profile["manifest_sha256"] / profile["quantization"]
    if target.exists():
        cached_validation(target)
        return target
    raw_path = cache / "manifests/registry.ollama.ai/library" / name / tag
    raw = raw_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != profile["manifest_sha256"]:
        raise ValueError("Pinned manifest not present in private cache")
    oci = json.loads(raw)
    staging = Path(tempfile.mkdtemp(prefix=".download-", dir=root))
    try:
        files = []
        (staging / "blobs").mkdir()
        for blob in {b["digest"]: b for b in [oci["config"], *oci["layers"]]}.values():
            digest = blob["digest"].removeprefix("sha256:")
            filename = "blobs/sha256-" + digest
            os.link(cache / filename, staging / filename, follow_symlinks=False)
            files.append({"path": filename, "size": blob["size"], "sha256": digest})
        (staging / "ollama-manifest.json").write_bytes(raw)
        files.append({"path": "ollama-manifest.json", "size": len(raw), "sha256": profile["manifest_sha256"]})
        data = {"schema_version": 1, "id": name, "version": profile["manifest_sha256"],
                "quantization": profile["quantization"], "format": "ollama-oci", "files": files,
                "provenance": "official_ollama_snapshot", "source_model": profile["model"],
                "source_url": profile["source_url"]}
        atomic_json(staging / "model.json", data)
        record_validation(staging, data)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / ".local/model-store")
    parser.add_argument("--offline", action="store_true", help="Reject source discovery, checks, and downloads")
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser("import")
    imp.add_argument("bundle", type=Path)
    commands.add_parser("scan")
    commands.add_parser("list")
    d = commands.add_parser("discover")
    d.add_argument("repository")
    r = commands.add_parser("resolve")
    r.add_argument("model")
    w = commands.add_parser("watch")
    w.add_argument("--interval", type=float, default=3)
    for name in ["download", "check-updates"]:
        p = commands.add_parser(name)
        p.add_argument("--profile", required=True)
        p.add_argument("--profiles", type=Path, default=ROOT / "experiments/cloud/profiles.json")
    args = parser.parse_args()
    if args.offline and args.command in {"discover", "resolve", "download", "check-updates"}:
        raise ValueError("Offline mode denies all model-source network operations")
    if args.command == "watch":
        if args.interval < 1:
            raise ValueError("Minimum polling interval is 1 second")
        watch(args.root, args.interval)
        return
    if args.command == "discover":
        result = discover(args.repository)
    elif args.command == "resolve":
        raw = registry_manifest(args.model)
        data = json.loads(raw)
        result = {"model": args.model, "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                  "download_bytes": sum(b["size"] for b in [data["config"], *data["layers"]]),
                  "runtime_ready": False, "note": "Add reviewed hardware/context/capability metadata before serving."}
    elif args.command == "import":
        result = {"imported": str(import_bundle(args.bundle, args.root))}
    elif args.command == "scan":
        result = scan_incoming(args.root)
    elif args.command == "list":
        result = catalog(args.root)
    else:
        p = json.loads(args.profiles.read_text())["profiles"][args.profile]
        if args.command == "check-updates":
            actual = hashlib.sha256(registry_manifest(p["model"])).hexdigest()
            result = {"model": p["model"], "changed": actual != p["manifest_sha256"],
                      "pinned_sha256": p["manifest_sha256"], "observed_sha256": actual}
        else:
            with store_lock(args.root):
                result = acquire_ollama(p, args.root / "ollama")
                result["catalog_path"] = str(register_ollama(p, args.root / "ollama", args.root))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
