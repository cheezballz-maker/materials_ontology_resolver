"""Profile identical full SQLite scans with different connection page budgets."""
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
from statistics import median
from time import perf_counter

import psutil
from canonical_registry.stage_c import fixture
from .baseline import ROOT, STAGE_D, atomic, read, sha
from .sqlite_profile import PAGE_CACHE_KIB


def sources():
    initial = read(STAGE_D / 'cohort/manifest.json')['initial_pins']
    out = {}
    for n in (1000, 5000, 10000):
        folder = STAGE_D / 'checkpoints' / str(n)
        pin = read(folder / 'recovery_fingerprints.json')
        out[n] = folder / 'substance_recovery.sqlite', pin['backup_registry_sha256']
    return initial, out


def inspect(db):
    proc = psutil.Process()
    old = proc.io_counters()
    t = perf_counter()
    integrity = db.execute('PRAGMA integrity_check').fetchall()
    after_integrity = perf_counter()
    foreign = db.execute('PRAGMA foreign_key_check').fetchall()
    finish = perf_counter()
    new = proc.io_counters()
    return {'integrity': integrity, 'foreign_key': foreign,
            'integrity_seconds': after_integrity - t, 'foreign_key_seconds': finish - after_integrity,
            'total_seconds': finish - t, 'read_bytes': new.read_bytes - old.read_bytes,
            'read_count': new.read_count - old.read_count, 'rss': proc.memory_info().rss}


def profile():
    assert read(ROOT / 'recovery/test_results.json')['all_pass']
    initial, snapshots = sources()
    folder = ROOT / 'benchmark_starting_fixture'
    if not (folder / 'fixture.json').exists():
        fixture.initialize(folder, initial, compact=True)
    permit, _, meta = fixture.open_fixture(folder)
    snapshots[0] = permit.path, meta['initial_clone_digests']['Substance']
    rows = []
    for n, (path, fingerprint) in sorted(snapshots.items()):
        assert sha(path) == fingerprint, n
        for round_number, order in enumerate((('default', 'page_cache'), ('page_cache', 'default'),
                                               ('default', 'page_cache')), 1):
            for mode in order:
                with closing(fixture.reader(path)) as db:
                    db.execute('PRAGMA query_only=ON')
                    db.execute('PRAGMA mmap_size=0')
                    if mode == 'page_cache':
                        db.execute(f'PRAGMA cache_size=-{PAGE_CACHE_KIB}')
                    cache_size, = db.execute('PRAGMA cache_size').fetchone()
                    assert db.execute('PRAGMA mmap_size').fetchone() == (0,)
                    db.execute('BEGIN')
                    for connection_state in ('fresh_connection', 'repeated_same_connection'):
                        result = inspect(db)
                        assert result['integrity'] == [('ok',)] and result['foreign_key'] == []
                        rows.append({'checkpoint': n, 'mode': mode, 'trial': round_number,
                                     'connection_state': connection_state, 'cache_size_pragma': cache_size,
                                     'database_bytes': path.stat().st_size, **result})
            print('GUARD_PROFILE', n, round_number, flush=True)
        assert sha(path) == fingerprint
    groups = defaultdict(list)
    for r in rows:
        groups[(r['checkpoint'], r['mode'], r['connection_state'])].append(r)
    summary = {'/'.join(map(str, k)): {metric: median(v[metric] for v in group)
                                      for metric in ('integrity_seconds', 'foreign_key_seconds',
                                                     'total_seconds', 'read_bytes', 'read_count', 'rss')}
               for k, group in groups.items()}
    atomic(ROOT / 'sql_guard_profile.json', {'records': rows, 'medians': summary,
        'sqlite_version': sqlite3.sqlite_version, 'mmap_enabled': False,
        'measurement_scope': 'Both complete PRAGMAs in a consistent query-only database snapshot. '
                             'Fresh connection and repeated connection are reported separately. '
                             'Host page-cache temperature was uncontrolled. I/O is per-process API read volume.',
        'unchanged_snapshots': {str(n): fingerprint for n, (_, fingerprint) in snapshots.items()}})


if __name__ == '__main__':
    profile()
