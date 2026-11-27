"""Stage or restore only the files listed in the private transfer manifest."""
import argparse
from contextlib import contextmanager, nullcontext
import csv
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import shutil


HANDOVER = Path('migration/desktop_handover')
CONTROL_FILES = ('MANUAL_TRANSFER_MANIFEST.csv', 'TRANSFER_CHECKSUMS.sha256',
                 'TRANSFER_TOTALS.json', 'GIT_STATE.json', 'DATABASE_INVENTORY.json',
                 'DESKTOP_SETUP.md')


@contextmanager
def frozen_sqlite(path):
    """Hold a Windows read handle that denies write and delete sharing."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for suffix in ('-wal', '-shm', '-journal'):
            if Path(str(path) + suffix).exists():
                raise RuntimeError(f'SQLite sidecar for {path}. Close the writer before transfer.')
        yield
    finally:
        kernel.CloseHandle(handle)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def safe(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        raise PermissionError(name)
    if any(parent.is_symlink() or getattr(parent, 'is_junction', lambda: False)()
           for parent in (path, *path.parents) if parent.is_relative_to(root)):
        raise PermissionError(name)
    return path


def verified_copy(source, target, size, digest):
    if source.stat().st_size != size or sha(source) != digest:
        raise RuntimeError(f'Input integrity failed for {source}')
    if target.exists():
        if target.stat().st_size != size or sha(target) != digest:
            raise FileExistsError(f'Different bytes already exist at {target}')
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.transfer-pending')
    with source.open('rb') as reader, temporary.open('xb') as writer:
        shutil.copyfileobj(reader, writer, 8 * 1024 * 1024)
    if temporary.stat().st_size != size or sha(temporary) != digest or sha(source) != digest:
        raise RuntimeError(f'Copy verification failed for {source}')
    temporary.rename(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('stage', 'restore'))
    parser.add_argument('--source', type=Path, default=Path.cwd())
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--include-recommended', action='store_true')
    parser.add_argument('--include-benchmark', action='store_true')
    args = parser.parse_args()
    source, dest = args.source.resolve(), args.destination.resolve()
    if source == dest:
        raise ValueError('Source and destination must differ')
    with (source / HANDOVER / 'MANUAL_TRANSFER_MANIFEST.csv').open(newline='', encoding='utf-8') as stream:
        files = list(csv.DictReader(stream))
    benchmark = set()
    if args.include_benchmark:
        config_root = source if args.mode == 'stage' else dest
        config = json.loads((config_root / HANDOVER / 'BENCHMARK_CONFIGURATION.json').read_text(encoding='utf8'))
        benchmark = {config[k]['path'] for k in ('packets', 'starting_registry', 'concept_registry')}
    count = total = 0
    for row in files:
        if row['category'] == 'recommended' and not args.include_recommended and row['relative_path'] not in benchmark:
            continue
        origin = Path(row['source_path']) if args.mode == 'stage' else safe(source, row['relative_path'])
        target = safe(dest, row['relative_path'])
        size = int(row['size_bytes'])
        with frozen_sqlite(origin) if origin.suffix == '.sqlite' else nullcontext():
            verified_copy(origin, target, size, row['sha256'])
        count += 1
        total += size
    for name in CONTROL_FILES:
        rel = HANDOVER / name
        path = safe(source, rel)
        verified_copy(path, safe(dest, rel), path.stat().st_size, sha(path))
    print(f'Checksum-verified {count} files and {total} bytes, plus transfer controls.')


if __name__ == '__main__':
    main()
