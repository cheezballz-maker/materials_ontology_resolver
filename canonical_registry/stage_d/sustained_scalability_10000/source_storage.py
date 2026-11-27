"""Stored source-evidence/audit bytes by source in the final recovery backup."""
from collections import defaultdict
from contextlib import closing
import sqlite3
from .baseline import ROOT, read, atomic
from .run import CHECKPOINTS, keyfile
from .storage_analysis import quote


def main():
    n = max(i for i in CHECKPOINTS if (ROOT / 'checkpoints' / str(i) / 'verified.json').exists())
    manifest = read(ROOT / 'cohort/manifest.json')
    domains = {}
    for item in manifest['selection'][:n]:
        row = read(ROOT / 'run/decisions' / keyfile(item['key']))
        domains[row['source_concept_id']] = (item['domain'], item['population'])
    path = ROOT / 'checkpoints' / str(n) / 'substance_recovery.sqlite'
    totals = defaultdict(lambda: defaultdict(lambda: {'rows': 0, 'stored_column_bytes': 0}))
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if not any(s in table.lower() for s in ('audit', 'event', 'revision', 'request', 'creation_record')):
                continue
            columns = [r[1] for r in db.execute('PRAGMA table_info(' + quote(table) + ')')]
            if 'concept_id' not in columns:
                continue
            expr = '+'.join('case when typeof(' + quote(c) + ") in ('text','blob') then "
                            'coalesce(length(cast(' + quote(c) + ' AS blob)),0) else 0 end' for c in columns)
            for concept, count, size in db.execute('SELECT concept_id,count(*),sum(' + expr + ') FROM ' +
                                                   quote(table) + ' GROUP BY concept_id'):
                if concept not in domains:
                    continue
                domain, population = domains[concept]
                for key in (domain, domain + '/' + population):
                    totals[key][table]['rows'] += count
                    totals[key][table]['stored_column_bytes'] += size
    result = {group: {'tables': dict(tables),
                      'total_stored_column_bytes': sum(t['stored_column_bytes'] for t in tables.values())}
              for group, tables in totals.items()}
    atomic(ROOT / 'analysis/source_storage_results.json', {'checkpoint': n, 'sources': result,
        'method': 'Only audit/history tables with concept_id can be directly attributed. '
                  'TEXT/BLOB value bytes exclude numeric storage, SQLite page/index overhead and unattributable shared records. '
                  'Source assignments use the frozen cohort, not name inference.'})
    print({key: value['total_stored_column_bytes'] for key, value in result.items()})


if __name__ == '__main__':
    main()
