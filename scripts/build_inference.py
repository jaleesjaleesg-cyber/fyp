"""Build selected native libraries and our private worker, CPU or CUDA.

CUDA builds require the target's CUDA toolkit/driver. No AI application is
installed. Build on the oldest supported ABI host; architecture defaults to
native for explicit CUDA target builds, never assumed portable across GPUs.

Backend bundles are staged in a private sibling directory, hash-verified
against backend.json, and atomically published into the target directory via
Linux renameat2(RENAME_EXCHANGE) (or atomic os.replace fallback) so an active
fyp-inference worker executable is never opened for in-place write (FLG-028)
and no symlinks are introduced into the verified backend directory.
"""
from pathlib import Path
import argparse
import ctypes
import errno
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

AT_FDCWD = -100
RENAME_EXCHANGE = 2
_SYS_RENAMEAT2 = {
    'x86_64': 316,
    'aarch64': 276,
}

LICENSE_SOURCES = (
    ('vendor/llama.cpp/LICENSE', 'LICENSE.llama.cpp'),
    ('vendor/LICENSE.nlohmann', 'LICENSE.nlohmann'),
    ('vendor/llama.cpp/vendor/nlohmann/json.hpp', 'NOTICE.json.hpp'),
    ('vendor/model-templates/LICENSE.Qwen', 'LICENSE.Qwen'),
    ('vendor/patches/LICENSE.Ollama', 'LICENSE.registry-compat'),
)


def verify_sources(root=ROOT):
    """Verify every vendored file is recorded, unmodified or a recorded patch, and nothing else exists."""
    provenance = json.loads((root / 'vendor/llama.cpp.provenance.json').read_text())
    patches = {item['file']: item for item in provenance.get('local_patches', [])}
    for name, digest in provenance['unmodified_files'].items():
        if name in patches:
            patch = patches[name]
            if patch['original_sha256'] != digest or hashlib.sha256((root / patch['patch']).read_bytes()).hexdigest() != patch['patch_sha256']:
                raise RuntimeError('Native patch provenance mismatch: ' + name)
            digest = patch['sha256']
        if hashlib.sha256((root / 'vendor/llama.cpp' / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError('Vendored source changed without a recorded patch: ' + name)
    # CMake globs vendored sources, so any unrecorded file or link could be compiled in.
    vendor = root / 'vendor/llama.cpp'
    recorded = set(provenance['unmodified_files']) | set(patches)
    extra = []
    if vendor.is_symlink():
        extra.append('. (link)')
    for directory, dirs, files in os.walk(vendor):
        for entry in dirs + files:
            path = Path(directory) / entry
            relative = path.relative_to(vendor).as_posix()
            if path.is_symlink():
                extra.append(relative + ' (link)')
            elif entry in files and relative not in recorded:
                extra.append(relative)
    if extra:
        raise RuntimeError('Vendored source contains unrecorded files: ' + ', '.join(sorted(extra)[:10]))
    template = json.loads((root / 'vendor/model-templates/provenance.json').read_text())
    if hashlib.sha256((root / 'vendor/model-templates/qwen3-coder-next.jinja').read_bytes()).hexdigest() != template['sha256']:
        raise RuntimeError('Template reference changed without provenance')
    for extra_tmpl in template.get('additional_templates', []):
        if hashlib.sha256((root / 'vendor/model-templates' / extra_tmpl['file']).read_bytes()).hexdigest() != extra_tmpl['sha256']:
            raise RuntimeError('Template reference changed without provenance: ' + extra_tmpl['file'])
    return provenance


def verify_staged_backend(home: Path, *, expected_revision: str | None = None) -> dict:
    """Validate backend directory integrity with the same symlink-free rules as NativeRuntime.verify_backend."""
    home = Path(home)
    if home.is_symlink():
        raise ValueError('Backend directory symlinks are refused')
    if not home.is_dir():
        raise ValueError('Backend directory does not exist')
    manifest_path = home / 'backend.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('Backend manifest is missing or a symlink')
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('engine') != 'fyp-native':
        raise ValueError('Unsupported native backend engine')
    if expected_revision is not None and manifest.get('backend_revision') != expected_revision:
        raise ValueError('Unsupported native backend revision')
    files = manifest.get('files')
    if not isinstance(files, dict) or 'fyp-inference' not in files:
        raise ValueError('Native worker is missing from the manifest')
    for name, expected in files.items():
        if Path(name).name != name:
            raise ValueError('Invalid backend manifest path')
        path = home / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Backend entry {name} is missing or a symlink')
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'Native backend failed integrity verification: {name}')
    if manifest.get('build', {}).get('cuda') and 'fyp-inference-cpu' not in files:
        raise ValueError('CUDA backend is missing its verified CPU worker')
    actual_regular = {p.name for p in home.iterdir() if p.name != 'backend.json'}
    if actual_regular != set(files):
        raise ValueError('Backend directory contains unrecorded files')
    for exe_name in ('fyp-inference', 'fyp-inference-cpu'):
        if exe_name in files and not os.access(home / exe_name, os.X_OK):
            raise ValueError(f'Backend worker {exe_name} is not executable')
    return manifest


def _rename_exchange(src: Path, dst: Path) -> None:
    """Atomically swap two sibling directories on Linux via renameat2(..., RENAME_EXCHANGE)."""
    if sys.platform != 'linux':
        raise OSError(errno.ENOSYS, 'renameat2 is only supported on Linux')
    sysno = _SYS_RENAMEAT2.get(platform.machine())
    if sysno is None:
        raise OSError(errno.ENOSYS, f'renameat2 syscall number not mapped for {platform.machine()}')
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    rc = libc.syscall(
        ctypes.c_long(sysno),
        ctypes.c_int(AT_FDCWD),
        ctypes.c_char_p(os.fsencode(str(src))),
        ctypes.c_int(AT_FDCWD),
        ctypes.c_char_p(os.fsencode(str(dst))),
        ctypes.c_uint(RENAME_EXCHANGE),
    )
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _fsync_dir(directory: Path) -> None:
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_regular_fsync(src: Path, dst: Path, mode: int) -> None:
    if src.is_symlink():
        raise ValueError(f'Refusing to stage symlink source: {src}')
    data = src.read_bytes()
    fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), mode)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fchmod(fd, mode)
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_and_publish_backend(
    *,
    worker_binary: Path,
    dest: Path,
    backend_revision: str,
    cuda: bool = False,
    cuda_architectures: str | None = None,
    cpu_worker_binary: Path | None = None,
    root: Path = ROOT,
    force_fallback: bool = False,
) -> tuple[dict, str]:
    """Stage a complete native backend bundle, verify hashes, and publish atomically into dest."""
    dest = Path(dest)
    if dest.is_symlink():
        raise ValueError('Destination backend path cannot be a symlink')
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    stage_dir = parent / f'.{dest.name}.stage-{os.getpid()}-{secrets.token_hex(6)}'
    stage_dir.mkdir(mode=0o755, exist_ok=False)
    try:
        _copy_regular_fsync(Path(worker_binary), stage_dir / 'fyp-inference', 0o755)
        if cuda:
            if cpu_worker_binary is None:
                raise ValueError('CUDA backend publication requires cpu_worker_binary')
            _copy_regular_fsync(Path(cpu_worker_binary), stage_dir / 'fyp-inference-cpu', 0o755)
        for source_rel, target_name in LICENSE_SOURCES:
            _copy_regular_fsync(Path(root) / source_rel, stage_dir / target_name, 0o644)
        files = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(stage_dir.iterdir(), key=lambda item: item.name)
            if p.is_file() and p.name != 'backend.json'
        }
        manifest = {
            'version': 1,
            'engine': 'fyp-native',
            'backend_revision': backend_revision,
            'build': {
                'cuda': bool(cuda),
                'cuda_architectures': cuda_architectures if cuda else None,
            },
            'files': files,
        }
        manifest_bytes = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
        manifest_fd = os.open(
            str(stage_dir / 'backend.json'),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
            0o644,
        )
        try:
            os.write(manifest_fd, manifest_bytes)
            os.fchmod(manifest_fd, 0o644)
            os.fsync(manifest_fd)
        finally:
            os.close(manifest_fd)
        _fsync_dir(stage_dir)
        verify_staged_backend(stage_dir, expected_revision=backend_revision)

        if not dest.exists():
            os.replace(stage_dir, dest)
            _fsync_dir(parent)
            method = 'os_replace_initial'
        else:
            if not dest.is_dir() or dest.is_symlink():
                raise ValueError('Existing backend destination must be a non-symlink directory')
            exchanged = False
            if not force_fallback:
                try:
                    _rename_exchange(stage_dir, dest)
                    exchanged = True
                except OSError as exc:
                    if exc.errno not in {errno.ENOSYS, errno.EINVAL, errno.EXDEV, getattr(errno, 'EOPNOTSUPP', 95)}:
                        raise
            if exchanged:
                _fsync_dir(parent)
                # stage_dir now points at the retired directory inode; unlinking its
                # dentries never touches or truncates an open/executing worker inode.
                shutil.rmtree(stage_dir)
                method = 'renameat2_exchange'
            else:
                # Safe atomic per-file replacement fallback: stage and fsync all fresh sibling
                # regular inodes inside dest BEFORE running back-to-back os.replace() calls
                # (binaries/licenses first, backend.json last) so fsync latency never widens
                # the per-file replacement window.
                staged_names = [name for name in sorted(files)]
                pending_replaces: list[tuple[Path, Path]] = []
                for name in staged_names:
                    tmp_target = dest / f'.{name}.tmp-{os.getpid()}-{secrets.token_hex(4)}'
                    mode = 0o755 if name in {'fyp-inference', 'fyp-inference-cpu'} else 0o644
                    _copy_regular_fsync(stage_dir / name, tmp_target, mode)
                    pending_replaces.append((tmp_target, dest / name))
                tmp_manifest = dest / f'.backend.json.tmp-{os.getpid()}-{secrets.token_hex(4)}'
                _copy_regular_fsync(stage_dir / 'backend.json', tmp_manifest, 0o644)
                for src_tmp, dst_final in pending_replaces:
                    os.replace(src_tmp, dst_final)
                if not cuda:
                    (dest / 'fyp-inference-cpu').unlink(missing_ok=True)
                os.replace(tmp_manifest, dest / 'backend.json')
                for leftover in list(dest.iterdir()):
                    if leftover.name != 'backend.json' and leftover.name not in files:
                        if leftover.is_dir() and not leftover.is_symlink():
                            shutil.rmtree(leftover)
                        else:
                            leftover.unlink(missing_ok=True)
                _fsync_dir(dest)
                shutil.rmtree(stage_dir)
                method = 'os_replace_files'
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)

    verified = verify_staged_backend(dest, expected_revision=backend_revision)
    return verified, method


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cuda', action='store_true')
    parser.add_argument('--cuda-architectures', default='native')
    parser.add_argument('--jobs', type=int, default=2)
    parser.add_argument('--destination', type=Path)
    args = parser.parse_args()
    if not 1 <= args.jobs <= 64:
        parser.error('--jobs must be 1..64')
    if not re.fullmatch(r'native|[0-9]+(?:[-](?:real|virtual))?(?:;[0-9]+(?:[-](?:real|virtual))?)*', args.cuda_architectures):
        parser.error('Invalid CUDA architecture list')
    build = ROOT / ('.local/native/build-cuda' if args.cuda else '.local/native/build')
    dest = args.destination or ROOT / '.local/native/backend'
    provenance = verify_sources()
    options = ['-DFYP_CUDA=' + ('ON' if args.cuda else 'OFF')]
    if args.cuda:
        options += ['-DCMAKE_CUDA_ARCHITECTURES=' + args.cuda_architectures]
    subprocess.run(
        [
            'cmake',
            '-S',
            str(ROOT / 'services/inference'),
            '-B',
            str(build),
            '-G',
            ('Ninja' if shutil.which('ninja') else 'Unix Makefiles'),
            '-DCMAKE_BUILD_TYPE=Release',
            *options,
        ],
        check=True,
    )
    subprocess.run(['cmake', '--build', str(build), '--target', 'fyp-inference', '-j', str(args.jobs)], check=True)
    cpu_worker = None
    if args.cuda:
        cpu = ROOT / '.local/native/cpu-backend'
        subprocess.run([sys.executable, str(Path(__file__).resolve()), '--jobs', str(args.jobs), '--destination', str(cpu)], check=True)
        cpu_worker = cpu / 'fyp-inference'
    manifest, publication_method = stage_and_publish_backend(
        worker_binary=build / 'fyp-inference',
        dest=dest,
        backend_revision=provenance['revision'],
        cuda=args.cuda,
        cuda_architectures=args.cuda_architectures if args.cuda else None,
        cpu_worker_binary=cpu_worker,
        root=ROOT,
    )
    print(json.dumps({'backend': str(dest), 'publication_method': publication_method, 'manifest': manifest}))


if __name__ == '__main__':
    main()
