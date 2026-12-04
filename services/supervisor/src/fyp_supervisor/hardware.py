"""Read-only hardware inspection for runtime/model planning.

Reads /proc and /sys and, when present, queries `nvidia-smi`. Never installs
drivers, changes device settings, or reads account/credential data.
"""
import os
import platform
import shutil
import subprocess
from pathlib import Path
from fyp_contracts.models import Hardware, now

# Below this, an accelerator is reported but CPU inference is selected: small
# integrated GPUs (for example a 512 MiB AMD APU carve-out) are not a reliable
# offload target for the initial runtime profile.
MIN_GPU_VRAM = 4 * 1024**3
VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}


def _meminfo(root):
    values = {}
    try:
        for line in (root / "proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                values[key] = int(parts[0]) * 1024
    except OSError:
        pass
    return values.get("MemTotal", 0), values.get("MemAvailable", values.get("MemFree", 0))


def _cpu_model(root):
    try:
        for line in (root / "proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()[:200] or None
    except OSError:
        pass
    return None


def _nvidia(runner):
    if shutil.which("nvidia-smi") is None and runner is subprocess.run:
        return []
    try:
        result = runner(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                        capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    found = []
    for line in result.stdout.splitlines():
        parts=[p.strip() for p in line.split(',')]
        if len(parts)<2:continue
        name,memory=','.join(parts[:-2]),parts[-2] if len(parts)>2 else parts[-1]
        if len(parts)==2:name=parts[0]
        def amount(value):
            try:return max(0,int(float(value)*1024**2))
            except ValueError:return None
        if name:
            found.append({"version":1,"vendor":"nvidia","name":name[:200],"vram_bytes":amount(memory),
                          "vram_available_bytes":amount(parts[-1]) if len(parts)>2 else None,"source":"nvidia-smi"})
    return found


def _sysfs(root, skip_nvidia):
    found = []
    for card in sorted((root / "sys/class/drm").glob("card[0-9]*")):
        if "-" in card.name:
            continue  # connector entries such as card1-eDP-1
        device = card / "device"
        try:
            vendor = VENDORS.get((device / "vendor").read_text().strip(), "other")
        except OSError:
            continue
        if vendor == "nvidia" and skip_nvidia:
            continue
        vram = None
        try:
            vram = int((device / "mem_info_vram_total").read_text().strip())
        except (OSError, ValueError):
            pass
        found.append({"version": 1, "vendor": vendor, "name": f"{vendor.upper()} display device ({card.name})", "vram_bytes": vram, "source": "sysfs"})
    return found


def inspect(profile, *, root=Path("/"), runner=subprocess.run):
    memory_total, memory_available = _meminfo(root)
    nvidia = _nvidia(runner)
    accelerators = nvidia + _sysfs(root, skip_nvidia=bool(nvidia))
    usable = [a for a in nvidia if (a["vram_bytes"] or 0) >= MIN_GPU_VRAM]
    if usable:
        compute, reason = "gpu", f"NVIDIA accelerator with at least {MIN_GPU_VRAM // 1024**3} GiB VRAM detected"
    elif accelerators:
        compute, reason = "cpu", "No supported accelerator with enough measurable VRAM; using CPU inference"
    else:
        compute, reason = "cpu", "No accelerator detected; using CPU inference"
    try:
        free = shutil.disk_usage(Path(profile)).free
    except OSError:
        free = 0
    return Hardware.model_validate({
        "architecture": platform.machine()[:40] or "unknown", "os": platform.system()[:40] or "unknown",
        "cpu_model": _cpu_model(root), "logical_cpus": os.cpu_count() or 1,
        "memory_total_bytes": memory_total, "memory_available_bytes": memory_available,
        "profile_disk_free_bytes": free, "accelerators": accelerators,
        "selected_compute": compute, "compute_reason": reason, "inspected_at": now(),
    }, strict=False).model_dump(mode="json")
