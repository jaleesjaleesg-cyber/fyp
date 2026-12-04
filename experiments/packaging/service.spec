# PyInstaller specification for the disposable native packaging proof.
from pathlib import Path

source = Path(SPECPATH)
root = source.parents[1]
a = Analysis(
    [str(source / "service.py")],
    pathex=[str(root / ".local/m0/venv/lib/python3.11/site-packages")],
    binaries=[], datas=[], hiddenimports=[], hookspath=[], hooksconfig={},
    runtime_hooks=[], excludes=[], noarchive=False,
)
# libgcc is an OS runtime paired with the host glibc. The Fedora build host's
# libgcc needs a glibc ABI absent on Ubuntu 24.04. The Rust module itself only
# needs glibc <=2.39; use each supported host's tested libgcc instead.
a.binaries = [entry for entry in a.binaries if Path(entry[0]).name != "libgcc_s.so.1"]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="fyp-supervisor",
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=True, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="fyp-supervisor")
