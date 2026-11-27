"""Observe filesystem behavior; do not infer the incident's unidentified holder."""
import ctypes
from ctypes import wintypes
import os
from uuid import uuid4
from .baseline import ROOT, atomic


def main():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    folder = ROOT / 'incidents' / ('observer_observation_' + uuid4().hex)
    folder.mkdir(parents=True)
    observations = []
    for sharing in (3, 7):
        target, pending = folder / f'{sharing}.json', folder / f'{sharing}.pending'
        target.write_text('original', encoding='utf8')
        pending.write_text('replacement', encoding='utf8')
        handle = kernel.CreateFileW(str(target), 0x80000000, sharing, None, 3, 0x80, None)
        assert handle != ctypes.c_void_p(-1).value
        error = None
        try:
            try:
                os.replace(pending, target)
                during = 'REPLACED'
            except OSError as exc:
                during, error = 'BLOCKED', {'type': type(exc).__name__, 'winerror': exc.winerror,
                                            'message': str(exc)}
        finally:
            kernel.CloseHandle(handle)
        if pending.exists():
            os.replace(pending, target)
        closed = target.read_text(encoding='utf8') == 'replacement'
        assert closed
        observations.append({'reader_share_flags': sharing, 'while_handle_open': during,
                             'error': error, 'replacement_after_handle_closed': closed})
    atomic(ROOT / 'incidents/observer_io_observation.json', {
        'observations': observations, 'execution_folder': str(folder),
        'earlier_probe': 'observer_io_check.py expected DELETE sharing to permit replacement; '
                         'that expectation failed. Its files are retained and it is not a passing gate.',
        'causality_limit': 'A reproducible sufficient mechanism, not identification of the incident holder.',
        'monitoring_change_only': 'Observe the append-only execution log; do not open mutable progress.json '
                                  'while the runner is publishing it.',
        'registry_writes': 0, 'frozen_implementation_changes': 0})
    print(observations)


if __name__ == '__main__':
    main()
