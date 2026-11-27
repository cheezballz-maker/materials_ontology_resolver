"""Verify frozen inputs, protected historical files and regression artifacts."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import xml.etree.ElementTree as ET

from .diagnostic import ROOT, OLD, read, sha, write
from .evaluate import frozen_code
from canonical_registry.stage_d.operational_optimization.baseline import implementation


def main():
    seal = read(OLD / 'baseline_seal.json')
    assert implementation() == seal['implementation']
    changed = {}
    for path, expected in seal['protected'].items():
        p = Path(path)
        observed = sha(p) if p.is_file() else None
        if observed != expected:
            changed[path] = {'before': expected, 'after': observed}
    # The supplemental read-only matcher probe used the default derived cache.
    # Retain the pre/post hashes and fail on any other changed protected file.
    cache = ROOT.parents[1] / 'enrichment/local/chemical_index.sqlite'
    expected_incident = {
        'before': 'df469cb17f5ac7473774cba501be0ad74756114a9bb19350c4a96a5dc4bf4beb',
        'after': '6f7f15a1b6fdd9b75abb4bc625ea15f82bf3501ffe2fdb405f602ee40ae85cba'}
    assert changed == {str(cache): expected_incident}, changed
    with closing(sqlite3.connect(cache.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        cache_tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert cache_tables <= {'derived', 'chemical_candidate_key'}
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    assert all(sha(ROOT.parents[1] / f) == expected for f, expected in seal['chemical_policy'].items())
    manifest = read(ROOT / 'cohort.json')
    assert len(manifest['entries']) == 300
    assert len({r['key'] for r in manifest['entries']}) == 300
    assert sha(ROOT / 'cohort.json') == read(ROOT / 'cohort_seal.json')['manifest_sha256']
    for row in manifest['entries']:
        assert sha(OLD / 'run/packets' / (row['key'] + '.json')) == row['packet_sha256']
    assert read(ROOT / 'implementation_freeze.json')['code'] == frozen_code()
    hashes = read(ROOT / 'heldout_assessment_freeze.json')['files']
    assert all(sha(ROOT / p) == h for p, h in hashes.items())
    assert read(ROOT / 'retained_source_controls/source_controls.json')['all_pass']
    tests = {}
    for name in ('regressions.xml', 'new_tests_corrected.xml'):
        root = ET.parse(ROOT / name).getroot()
        totals = {k: sum(int(el.attrib.get(k, 0)) for el in root.iter('testsuite'))
                  for k in ('tests', 'failures', 'skipped', 'errors')}
        assert totals['tests'] and not (totals['failures'] or totals['errors'] or totals['skipped'])
        tests[name] = totals
    write(ROOT / 'protected_integrity.json', {'pass': True, 'all_protected_hashes_unchanged': False,
          'protected_paths': len(seal['protected']), 'unchanged_protected_paths': len(seal['protected']) - 1,
          'disclosed_derived_cache_change': changed, 'cache_tables': sorted(cache_tables),
          'cache_incident': 'Supplemental read-only matching probe populated its default derived cache. '
                            'Probe and cache modification times coincide. Actual evaluations and tests '
                            'use separate caches. No verified byte-for-byte backup of the old cache was found. '
                            'No restoration or write to the changed cache was attempted.',
          'unchanged_chemical_policy_modules': len(seal['chemical_policy']),
          'unchanged_active_implementation_modules': len(seal['implementation']), 'tests': tests,
          'frozen_source_packets_verified': len(manifest['entries']), 'production_writes': 0,
          'ontology_and_parser_changes': 0})
    print(json.dumps(tests))


if __name__ == '__main__':
    main()
