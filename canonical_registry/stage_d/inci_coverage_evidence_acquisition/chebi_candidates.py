"""Read-only candidate retrieval over a release-bound sidecar of ChEBI assertions."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter
import unicodedata

from canonical_registry.stage_d.chebi_full.reader import FIELDS, INDEX, OIO, Reader
from .diagnostic import ROOT, sha, write

SEARCH = ROOT / 'chebi_full256_search.sqlite'
LIMIT = 12
NAME_PREDICATES = {FIELDS['name'], *(OIO + 'has' + k + 'Synonym'
                                    for k in ('Exact', 'Related', 'Broad', 'Narrow'))}


def normalize(value):
    return ' '.join(unicodedata.normalize('NFC', value).casefold().split())


def build():
    if SEARCH.exists():
        raise FileExistsError(SEARCH)
    pending = SEARCH.with_suffix('.pending')
    if pending.exists():
        raise FileExistsError(pending)
    t = perf_counter()
    native_digest = sha(INDEX)
    with Reader() as native, closing(sqlite3.connect(pending)) as out:
        out.executescript("""
            CREATE TABLE terms(kind TEXT, value TEXT, accession TEXT, predicate TEXT,
                PRIMARY KEY(kind,value,accession,predicate)) WITHOUT ROWID;
            CREATE TABLE provenance(key TEXT PRIMARY KEY,value TEXT);
        """)
        batch = []
        for accession, assertions in native.db.execute('SELECT accession,assertions FROM record'):
            for assertion in json.loads(assertions):
                pred, value = assertion['predicate'], assertion['value']
                if not value:
                    continue
                if pred in NAME_PREDICATES and len(value) <= 500:
                    batch.append(('NAME', normalize(value), accession, pred))
                elif pred == FIELDS['xrefs']:
                    ns, _, code = value.partition(':')
                    mapping = {'cas': 'CAS', 'ec': 'EC', 'einecs': 'EC'}
                    if ns.lower() in mapping and code.strip():
                        batch.append((mapping[ns.lower()], code.strip(), accession, pred))
                elif pred == FIELDS['inchikey'] and re.fullmatch('[A-Z]{14}-[A-Z]{10}-[A-Z]', value):
                    batch.append(('INCHIKEY', value, accession, pred))
                elif pred == FIELDS['formula'] and re.fullmatch(r'(?:[A-Z][a-z]?\d*)+(?:[+-]\d*)?', value):
                    batch.append(('FORMULA', value, accession, pred))
            if len(batch) >= 25000:
                out.executemany('INSERT OR IGNORE INTO terms VALUES(?,?,?,?)', batch)
                batch.clear()
        out.executemany('INSERT OR IGNORE INTO terms VALUES(?,?,?,?)', batch)
        out.executemany('INSERT INTO provenance VALUES(?,?)',
                        [('release', '256'), ('native_sha256', native_digest)])
        counts = dict(out.execute('SELECT kind,count(*) FROM terms GROUP BY kind'))
        assert out.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        out.commit()
    assert sha(INDEX) == native_digest
    pending.rename(SEARCH)
    write(ROOT / 'search_index_manifest.json', {'release': '256', 'native_sha256': native_digest,
          'index_sha256': sha(SEARCH), 'build_code_sha256': sha(Path(__file__)),
          'bytes': SEARCH.stat().st_size, 'build_seconds': perf_counter() - t, 'term_counts': counts})


class CandidateIndex:
    def __init__(self):
        manifest = json.loads((ROOT / 'search_index_manifest.json').read_text(encoding='utf8'))
        if sha(SEARCH) != manifest['index_sha256'] or sha(INDEX) != manifest['native_sha256']:
            raise ValueError('CHEBI_SEARCH_SOURCE_VERSION_CHANGED')
        self.db = sqlite3.connect(SEARCH.resolve().as_uri() + '?mode=ro', uri=True)
        self.db.execute('PRAGMA query_only=ON')
        if dict(self.db.execute('SELECT key,value FROM provenance')) != {
                'release': '256', 'native_sha256': manifest['native_sha256']}:
            self.db.close()
            raise ValueError('CHEBI_SEARCH_PROVENANCE_MISMATCH')

    def close(self):
        self.db.close()

    def retrieve(self, terms):
        """An over-budget search reports truncation and cannot authorize evidence."""
        query = sorted(set(terms))
        hits, truncated = {}, len(query) > 32
        for kind, value in query[:32]:
            rows = self.db.execute(
                'SELECT accession FROM terms WHERE kind=? AND value=? GROUP BY accession ORDER BY accession LIMIT ?',
                (kind, value, LIMIT + 1)).fetchall()
            truncated |= len(rows) > LIMIT
            for (accession,) in rows[:LIMIT]:
                predicates = self.db.execute(
                    'SELECT predicate FROM terms WHERE kind=? AND value=? AND accession=? ORDER BY predicate',
                    (kind, value, accession)).fetchall()
                hits.setdefault(accession, []).append(
                    {'channel': kind, 'value': value, 'predicates': [p[0] for p in predicates]})
        strength = {'INCHIKEY': 5, 'CAS': 4, 'EC': 4, 'NAME': 2, 'FORMULA': 1}
        order = sorted(hits, key=lambda key: (-max(strength[x['channel']] for x in hits[key]),
                                               -len(hits[key]), key))
        return {'release': '256', 'terms': query, 'truncated': bool(truncated or len(order) > LIMIT),
                'candidates': [{'accession': key, 'routes': hits[key]} for key in order[:LIMIT]]}


if __name__ == '__main__':
    build()
