"""Experimental page-cache profile scoped to a single authorized writer."""
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import creation_authorization
from registry_identity_adapter import RegistrySnapshot

PAGE_CACHE_KIB = 65536


@contextmanager
def require_valid_snapshots():
    """Treat a failed existing SQL guard as an operational failure."""
    original = RegistrySnapshot.for_locked_writer

    def checked(cls, db, *, after_canonical_insert=None):
        snapshot = original(db, after_canonical_insert=after_canonical_insert)
        if snapshot.sqlite_integrity != [('ok',)] or snapshot.foreign_key_errors:
            raise RuntimeError('E1_LOCKED_REGISTRY_INTEGRITY_FAILURE')
        return snapshot

    with patch.object(RegistrySnapshot, 'for_locked_writer', classmethod(checked)):
        yield


@contextmanager
def writer_profile(path, enabled):
    if not enabled:
        yield
        return
    original = creation_authorization.connect
    authorized_path = Path(path).resolve(strict=True)

    def connect(permit):
        db = original(permit)
        if Path(permit.path).resolve(strict=True) != authorized_path:
            return db
        try:
            if db.in_transaction or db.execute('PRAGMA foreign_keys').fetchone() != (1,):
                raise RuntimeError('PAGE_CACHE_REQUIRES_PROTECTED_CONNECTION')
            if db.execute('PRAGMA mmap_size').fetchone() != (0,):
                raise RuntimeError('PAGE_CACHE_REQUIRES_MMAP_DISABLED')
            db.execute(f'PRAGMA cache_size=-{PAGE_CACHE_KIB}')
            if db.execute('PRAGMA cache_size').fetchone() != (-PAGE_CACHE_KIB,):
                raise RuntimeError('PAGE_CACHE_REQUEST_FAILED')
            return db
        except BaseException:
            db.close()
            raise

    with patch.object(creation_authorization, 'connect', connect):
        yield
