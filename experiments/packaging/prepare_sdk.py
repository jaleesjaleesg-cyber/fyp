"""Extract signature-checked Fedora RPMs into a private build SDK; no scripts."""

import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".local/packaging"


def main():
    sdk = STATE / "sdk"
    sdk.mkdir(parents=True, exist_ok=True)
    packages = sorted(p for p in (STATE / "rpms").glob("*.rpm")
                      if p.name.endswith((".x86_64.rpm", ".noarch.rpm")))
    if not packages:
        raise RuntimeError("Download the documented Fedora build RPMs first")
    manifest = []
    with (STATE / "sdk-extraction.log").open("w") as log:
        for package in packages:
            verified = subprocess.run(["rpmkeys", "--checksig", str(package)], capture_output=True, text=True, check=True)
            if "signatures OK" not in verified.stdout:
                raise RuntimeError("RPM signature verification did not confirm a trusted signature: " + package.name)
            producer = subprocess.Popen(["rpm2cpio", str(package)], stdout=subprocess.PIPE, stderr=log)
            try:
                subprocess.run(["bwrap", "--ro-bind", "/", "/", "--bind", str(sdk), str(sdk),
                                "--chdir", str(sdk), "--", "cpio", "-idm", "--quiet", "--no-absolute-filenames"],
                               stdin=producer.stdout, stdout=log, stderr=log, check=True)
                producer.stdout.close()
                if producer.wait() != 0:
                    raise RuntimeError("RPM payload extraction failed")
            finally:
                if producer.poll() is None:
                    producer.kill()
                    producer.wait()
            manifest.append({"file": package.name, "bytes": package.stat().st_size,
                             "sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                             "trusted_signature_verified": True})
    # Devel packages can depend on already installed runtime libraries omitted
    # by dnf download --resolve. Supply those targets from the unchanged host.
    linked = []
    for link in (sdk / "usr/lib64").glob("*.so*"):
        if link.is_symlink() and not link.exists():
            target = link.parent / link.readlink()
            host = Path("/usr/lib64") / target.name
            if not target.exists() and not target.is_symlink() and host.is_file():
                target.symlink_to(host)
                linked.append(target.name)
    result = {"packages": manifest, "host_runtime_targets": linked,
              "install_scripts_executed": False, "global_packages_installed": False,
              "scope": "Private SDK tailored to Fedora 44 x86_64 build host"}
    (ROOT / "docs/development/evidence/packaging-sdk.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"verified_packages": len(manifest), "private_sdk": str(sdk), "host_library_links": len(linked)}))


if __name__ == "__main__":
    main()
