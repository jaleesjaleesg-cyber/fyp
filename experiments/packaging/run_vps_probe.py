"""Operator-only probe using a private credential-aware execute(source) helper."""

import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import tarfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", type=Path, required=True,
                        help="Private local operator module providing execute(source, timeout)")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    state = root / ".local/packaging"
    archive = state / "sidecar-vps.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(state / "sidecar/fyp-supervisor", arcname="service")
    data = archive.read_bytes()
    spec = importlib.util.spec_from_file_location("private_operator_transport", args.transport)
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    payload = Path(__file__).with_name("vps_payload.py").read_text()
    payload += "\nmain(" + repr(base64.b64encode(data).decode()) + ", " + repr(hashlib.sha256(data).hexdigest()) + ")\n"
    report = json.loads(transport.execute(payload, timeout=130))
    report["artifact_sha256"] = hashlib.sha256(data).hexdigest()
    report["source_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                [Path(__file__), Path(__file__).with_name("vps_payload.py"), Path(__file__).with_name("service.py")]}
    target = root / "docs/development/evidence/vps-packaging-probe.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"passed": report.get("passed"), "existing_services_unchanged": report["existing_services_unchanged"],
                      "owned_files_removed": report["owned_files_removed"], "evidence": str(target)}))


if __name__ == "__main__":
    main()
