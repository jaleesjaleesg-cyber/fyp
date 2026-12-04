from pathlib import Path
source = Path(SPECPATH)
root = source.parents[1]
a = Analysis([str(source / "entry.py")],
    pathex=[str(source / "src"), str(root / "packages/contracts/src")],
    binaries=[], datas=[
        (str(source / "src/fyp_supervisor/catalog.json"), "fyp_supervisor"),
        (str(source / "src/fyp_supervisor/acp_worker.mjs"), "fyp_supervisor"),
        (str(source / "src/fyp_supervisor/worker_daemon.py"), "fyp_supervisor"),
        (str(root / "vendor/deepseek-acp/LICENSE"), "vendor/deepseek-acp"),
        (str(root / "vendor/deepseek-acp/SAFETY.md"), "vendor/deepseek-acp"),
    ],
    hiddenimports=["websockets.sync.client", "uvicorn.logging", "uvicorn.protocols.http.h11_impl",
                   "uvicorn.protocols.websockets.websockets_impl",
                   "uvicorn.protocols.websockets.websockets_sansio_impl", "uvicorn.lifespan.on"],
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[], noarchive=False)
a.binaries = [item for item in a.binaries if Path(item[0]).name != "libgcc_s.so.1"]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="fyp-supervisor", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=True)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="fyp-supervisor")
