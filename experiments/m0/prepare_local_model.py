"""Import the pinned public OCI model into the private experiment cache.

Downloads only the reviewed model's public registry blobs. Verifies all SHA-256
digests and sizes before making its manifest visible to the local runtime.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/m0"
MODEL = os.environ.get("FYP_LOCAL_MODEL", "qwen3:0.6b")
MANIFESTS = {
    "qwen3:0.6b": "7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435",
    "qwen3:1.7b": "8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7",
}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    assert MODEL in MANIFESTS, "Unreviewed model profile"
    name, tag = MODEL.split(":", 1)
    source = STATE / ("downloads/" + name + "-" + tag + "-manifest.json")
    assert sha256(source) == MANIFESTS[MODEL], "Unexpected model manifest"
    data = json.loads(source.read_text())
    blobs = STATE / "models/blobs"
    blobs.mkdir(parents=True, exist_ok=True)

    def acquire(blob):
        digest = blob["digest"]
        expected = digest.split(":", 1)[1]
        target = blobs / digest.replace(":", "-")
        if target.is_file() and target.stat().st_size == blob["size"] and sha256(target) == expected:
            return {"digest": digest, "size": blob["size"], "reused": True}
        temporary = target.with_name(target.name + ".partial")
        subprocess.run([
            "curl", "-4", "--fail", "--location", "--connect-timeout", "15",
            "--max-time", "900", "--silent", "--show-error", "--continue-at", "-",
            "--output", str(temporary),
            "https://registry.ollama.ai/v2/library/" + name + "/blobs/" + digest,
        ], check=True)
        assert temporary.stat().st_size == blob["size"], "Wrong blob size"
        assert sha256(temporary) == expected, "Blob integrity failure"
        os.replace(temporary, target)
        return {"digest": digest, "size": blob["size"], "reused": False}

    with ThreadPoolExecutor(max_workers=3) as pool:
        records = list(pool.map(acquire, [data["config"], *data["layers"]]))
    manifest = STATE / ("models/manifests/registry.ollama.ai/library/" + name + "/" + tag)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = manifest.with_name(tag + ".partial")
    temporary.write_bytes(source.read_bytes())
    os.replace(temporary, manifest)
    report = {"model": MODEL, "manifest_sha256": MANIFESTS[MODEL], "blobs": records, "verified": True}
    (ROOT / ("docs/development/evidence/local-model-integrity-" + tag + ".json")).write_text(json.dumps(report, indent=2) + "\n")
    print("Verified and imported all model blobs:", len(records), flush=True)


if __name__ == "__main__":
    main()
