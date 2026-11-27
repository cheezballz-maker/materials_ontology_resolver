"""Read-only fixed-snapshot guard measurements after the sustained workload.

This profiles existing SQLite safeguards; it never changes or bypasses them.
"""
from contextlib import closing
from pathlib import Path
import random
import sqlite3
from time import perf_counter, process_time
import psutil
from .baseline import ROOT, read, atomic, sha
from .run import CHECKPOINTS


def main():
    available = [n for n in CHECKPOINTS if (ROOT / 'checkpoints' / str(n) / 'verified.json').exists()]
    assert available and (ROOT / 'resume_status.json').exists(), 'RUN_ONLY_AFTER_SUSTAINED_EXECUTION_STOPS'
    meta = read(ROOT / 'run/fixture/fixture.json')
    paths = {str(n): ROOT / 'checkpoints' / str(n) / 'substance_recovery.sqlite' for n in available}
    paths['working_registry'] = Path(meta['capability']['path'])
    before = {key: sha(path) for key, path in paths.items()}
    sizes = {key: path.stat().st_size for key, path in paths.items()}
    orders = [list(paths), list(reversed(paths))]
    shuffled = list(paths)
    random.Random('sustained-fixed-snapshot-guards-v1').shuffle(shuffled)
    orders.append(shuffled)
    records = []
    proc = psutil.Process()
    for trial, order in enumerate(orders, 1):
        for key in order:
            path = paths[key]
            io = proc.io_counters()
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                t, cpu = perf_counter(), process_time()
                checks = db.execute('PRAGMA integrity_check').fetchall()
                integrity_seconds, integrity_cpu = perf_counter() - t, process_time() - cpu
                assert checks == [('ok',)], (key, checks)
                t, cpu = perf_counter(), process_time()
                foreign = db.execute('PRAGMA foreign_key_check').fetchall()
                foreign_seconds, foreign_cpu = perf_counter() - t, process_time() - cpu
                assert not foreign, (key, foreign)
                counts = {table: db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                          for table in ('substance_identity', 'source_concept_revision',
                                        'concept_resolution_event', 'stage_c_request')}
            after_io = proc.io_counters()
            records.append({'snapshot': key, 'trial': trial, 'bytes': sizes[key], 'counts': counts,
                'integrity_seconds': integrity_seconds, 'integrity_cpu_seconds': integrity_cpu,
                'foreign_key_seconds': foreign_seconds, 'foreign_key_cpu_seconds': foreign_cpu,
                'python_read_bytes': after_io.read_bytes - io.read_bytes,
                'python_read_count': after_io.read_count - io.read_count,
                'pass': True})
            atomic(ROOT / 'analysis/guard_cost_in_progress.json', {'last': key, 'trial': trial})
            print('FIXED_SNAPSHOT_GUARDS', key, trial, round(integrity_seconds, 3), round(foreign_seconds, 3), flush=True)
    assert before == {key: sha(path) for key, path in paths.items()}
    atomic(ROOT / 'analysis/guard_cost_results.json', {'pass': True, 'records': records,
        'unchanged_database_hashes': before,
        'method': 'Fresh read-only connections; unchanged integrity_check and foreign_key_check, '
                  'ascending/reversed/seed-shuffled snapshot orders. Hashing/connection setup are excluded '
                  'from query timings. Executed after the source workload, not concurrently with it.',
        'limits': 'Canonical inventory and audit volume covary between snapshots. These observations '
                  'do not isolate their causal effects; host load and filesystem-cache state are uncontrolled. '
                  'Python I/O counts are not physical-disk throughput.'})


if __name__ == '__main__':
    main()
