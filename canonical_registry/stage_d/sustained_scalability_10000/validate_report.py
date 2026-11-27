"""Final read-only evidence/link checks; no repair or registry mutation."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from .baseline import ROOT, BASE, read, atomic, sha


def main():
    report = BASE / 'STAGE_D_SUSTAINED_10000_RECORD_SCALABILITY_VALIDATION_REPORT.md'
    text = report.read_text(encoding='utf8')
    assert len(re.findall(r'^## ', text, re.M)) == 6
    links = re.findall(r'\]\(([^)]+)\)', text)
    missing = [target for target in links if not (report.parent / target).is_file()]
    assert not missing, missing
    meta = read(ROOT / 'run/fixture/fixture.json')
    final = ROOT / 'checkpoints/10000/substance_recovery.sqlite'
    aliases = {}
    for label, path in [('baseline', Path(meta['pins']['Substance']['path'])), ('final', final)]:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            aliases[label] = db.execute('SELECT count(*) FROM substance_alias').fetchone()[0]
            if label == 'final':
                aliases['validated_assertions'] = db.execute('SELECT count(*) FROM stage_c_exact_alias').fetchone()[0]
                aliases['distinct_validated_pairs'] = db.execute('SELECT count(*) FROM '
                    '(SELECT DISTINCT substance_id,alias FROM stage_c_exact_alias)').fetchone()[0]
    assert aliases == {'baseline': 300, 'final': 328, 'validated_assertions': 28, 'distinct_validated_pairs': 28}
    config = read(ROOT / 'run/config.json')
    for name, expected in config['execution_harness'].items():
        assert sha(ROOT / name) == expected, name
    assert sha(ROOT / 'cohort/manifest.json') == read(ROOT / 'cohort/seal.json')['sha256']
    for phase in ('before', 'after'):
        summary = read(ROOT / 'regressions' / phase / 'summary.json')
        assert summary['all_pass']
        assert all(g['failures'] == g['errors'] == g['skipped'] == 0 for g in summary['groups'].values())
    assert read(ROOT / 'recovery/results.json')['all_pass']
    assert read(ROOT / 'analysis/held_and_competing_source_audit/results.json')['pass']
    assert read(ROOT / 'protected_integrity.json')['production_changes'] == 0
    atomic(ROOT / 'analysis/report_validation.json', {'pass': True, 'sections': 6,
        'words': len(text.split()), 'working_links': len(links), 'missing_links': missing,
        'alias_delta_and_validation': aliases, 'frozen_core_execution_pins_unchanged': True,
        'cohort_manifest_unchanged': True, 'registry_changes_performed_by_validation': 0,
        'report_sha256': sha(report)})
    print('REPORT_AND_EVIDENCE_VALIDATION_PASS', len(text.split()), len(links), aliases)


if __name__ == '__main__':
    main()
