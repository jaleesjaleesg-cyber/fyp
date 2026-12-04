"""Inspect only a fresh FYP Colab runtime; do not access Drive or account files."""

from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess


def collect():
    report = {
        "captured_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "purpose": "FYP model-experiment resource verification",
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "cpu_count": __import__("os").cpu_count(),
        "drive_accessed": False,
    }
    for line in Path("/proc/meminfo").read_text().splitlines():
        name, value = line.split(":", 1)
        if name in {"MemTotal", "MemAvailable"}:
            report[name + "_bytes"] = int(value.split()[0]) * 1024
    disk = shutil.disk_usage("/content")
    report["content_disk"] = {"total_bytes": disk.total, "free_bytes": disk.free}
    result = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total,memory.free,driver_version", "--format=csv,noheader"],
        capture_output=True, text=True, timeout=15,
    )
    report["nvidia_smi"] = {"exit_code": result.returncode, "output": result.stdout.strip(), "error": result.stderr.strip()}
    report["packages"] = {}
    for name in ["torch", "transformers", "accelerate", "huggingface-hub"]:
        try:
            report["packages"][name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            report["packages"][name] = None
    try:
        import torch
        report["cuda_available"] = torch.cuda.is_available()
        if report["cuda_available"]:
            report["cuda_device"] = torch.cuda.get_device_name(0)
            report["cuda_vram_bytes"] = torch.cuda.get_device_properties(0).total_memory
            # Exercise CUDA rather than treating a device name as a working GPU.
            a = torch.tensor([[1.0, 2.0]], device="cuda")
            b = torch.tensor([[3.0], [4.0]], device="cuda")
            report["cuda_smoke_result"] = float((a @ b).item())
            assert report["cuda_smoke_result"] == 11.0
    except ImportError:
        report["cuda_available"] = "torch not installed"
    return report


if __name__ == "__main__":
    print("FYP_RESOURCE_JSON_START")
    print(json.dumps(collect(), indent=2))
    print("FYP_RESOURCE_JSON_END")
