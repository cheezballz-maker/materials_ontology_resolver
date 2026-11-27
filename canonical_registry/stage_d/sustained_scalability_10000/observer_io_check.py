"""Windows-only engineering reproduction of observer/atomic-rename sharing."""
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
    folder = ROOT / 'incidents' / ('observer_io_' + uuid4().hex)
    folder.mkdir(parents=True)
    checks = []
    for sharing, expected in ((3, 'ACCESS_DENIED'), (7, 'REPLACED')):
        target, pending = folder / f'{sharing}.json', folder / f'{sharing}.pending'
        target.write_text('original', encoding='utf8')
        pending.write_text('replacement', encoding='utf8')
        handle = kernel.CreateFileW(str(target), 0x80000000, sharing, None, 3, 0x80, None)
        assert handle != ctypes.c_void_p(-1).value, ctypes.get_last_error()
        try:
            try:
                os.replace(pending, target)
                actual, error = 'REPLACED', None
            except PermissionError as exc:
                actual, error = 'ACCESS_DENIED', exc.winerror
        finally:
            kernel.CloseHandle(handle)
        assert actual == expected and (error is None or error == 5)
        checks.append({'reader_sharing': 'READ|WRITE' if sharing == 3 else 'READ|WRITE|DELETE',
                       'expected': expected, 'actual': actual, 'winerror': error, 'pass': True})
    atomic(ROOT / 'incidents/observer_io_results.json', {
        'all_pass': True, 'cases': checks, 'execution_folder': str(folder),
        'interpretation': 'Reproduces a sufficient mechanism and validates delete-sharing readers. '
                          'Does not identify the actual holder in the 6796-record incident.',
        'registry_writes': 0, 'frozen_implementation_changes': 0})
    print('OBSERVER_IO_CONTROLS_PASS', checks)


if __name__ == '__main__':
    main()
