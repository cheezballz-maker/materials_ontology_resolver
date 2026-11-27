"""Read-only storage analysis of retained checkpoint backups.

Windows SQLite lacks dbstat in this environment. Count stored column bytes
explicitly instead of claiming unavailable per-table allocated-page sizes.
"""
from contextlib import closing
import sqlite3
from .baseline import ROOT, read, atomic
from .run import CHECKPOINTS


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def main():
    results = {}
    for number in CHECKPOINTS:
        folder = ROOT / 'checkpoints' / str(number)
        if not (folder / 'verified.json').exists():
            continue
        path = folder / 'substance_recovery.sqlite'
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            audit = [t for t in tables if any(s in t.lower() for s in
                     ('audit', 'event', 'revision', 'request', 'creation_record'))]
            sizes = {}
            for table in audit:
                columns = [r[1] for r in db.execute('PRAGMA table_info(' + quote(table) + ')')]
                expr = '+'.join('case when typeof(' + quote(c) + ") in ('text','blob') then "
                                'coalesce(length(cast(' + quote(c) + ' AS blob)),0) else 0 end' for c in columns)
                count, size = db.execute('SELECT count(*),coalesce(sum(' + expr + '),0) FROM ' + quote(table)).fetchone()
                sizes[table] = {'rows': count, 'stored_column_bytes': size}
            results[str(number)] = {
                'canonical_database_file_bytes': path.stat().st_size,
                'audit_history_stored_column_bytes': sum(v['stored_column_bytes'] for v in sizes.values()),
                'audit_tables': sizes,
                'allocated_audit_pages': None,
                'method': 'Sum SQLite length(cast(column AS blob)) for TEXT/BLOB values across '
                          'audit/event/revision/request/creation_record tables. Compressed audit payloads '
                          'are counted in their stored form. Excludes numeric storage and SQLite '
                          'row/page/index overhead; this is logical text/blob volume, not physical allocation.'}
        metrics = read(folder / 'metrics.json')
        assert results[str(number)]['canonical_database_file_bytes'] == metrics['registry_bytes']
    atomic(ROOT / 'analysis/storage_results.json', results)
    print({n: {'database_bytes': r['canonical_database_file_bytes'],
               'audit_column_bytes': r['audit_history_stored_column_bytes']} for n, r in results.items()})


if __name__ == '__main__':
    main()
