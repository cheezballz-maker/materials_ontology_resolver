"""Corrupt only private snapshot copies to verify operational safety boundaries."""
import argparse
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import zlib

from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.compact_history import verify_history
import derived_index
from creation_authorization import connect_creation
from fixture_registry import PRODUCTION, registry_digest
from registry_identity_adapter import RegistrySnapshot

from .baseline import CACHE, ROOT, STAGE_D, atomic, connection_mode, historical_packet, read, sha
from .guard_profile import sources
from .progress import receipt
from .snapshot_probes import check_checkpoint, clone
from .sqlite_profile import require_valid_snapshots, writer_profile
from canonical_registry.stage_d.sustained_scalability_10000.execution import permit_from


def rejects(operation, errors, expected):
    try:
        operation()
    except errors as exc:
        assert expected in str(exc), (expected, str(exc))
        return str(exc)
    raise AssertionError('EXPECTED_REJECTION_NOT_OBSERVED:' + expected)


def main():
    assert read(ROOT / 'recovery/test_results.json')['all_pass']
    assert (ROOT / 'sql_guard_profile.json').is_file()
    case_root = ROOT / 'recovery/sql_integrity_controls'
    case_root.mkdir(exist_ok=False)
    derived_index.CACHE = CACHE / 'integrity_controls.sqlite'
    _, snapshots = sources()
    source, fingerprint = snapshots[1000]
    _, _, baseline = fixture.open_fixture(ROOT / 'benchmark_starting_fixture')
    history = baseline['compaction']
    cases = []
    with connection_mode(False):
        _, permit = clone(case_root / 'orphan_rows', source, fingerprint, False)
        with closing(sqlite3.connect(permit.path)) as db, db:
            # Fault injector only. Operational connections reject this pragma.
            db.execute('PRAGMA foreign_keys=OFF')
            db.execute("INSERT INTO substance_alias VALUES('E1_NONEXISTENT','orphan alias control')")
            db.execute('DROP TRIGGER immutable_association_target')
            row, = db.execute('SELECT association_id FROM current_exact_association LIMIT 1').fetchone()
            db.execute("UPDATE concept_substance_association SET substance_id='E1_NONEXISTENT' WHERE association_id=?", (row,))
        for mode in (False, True):
            with writer_profile(permit.path, mode), closing(connect_creation(permit)) as db:
                violations = {row[0] for row in db.execute('PRAGMA foreign_key_check')}
                assert {'substance_alias', 'concept_substance_association'} <= violations
                assert db.execute('PRAGMA foreign_keys').fetchone() == (1,)
                rejects(lambda: db.execute('PRAGMA foreign_keys=OFF'), sqlite3.DatabaseError, 'not authorized')
                cases.append({'case': 'ORPHAN_ALIAS_AND_ASSOCIATION', 'tuned': mode,
                              'foreign_key_violations': sorted(violations), 'pass': True})

        _, permit = clone(case_root / 'duplicate_graph', source, fingerprint, False)
        with closing(connect_creation(permit)) as db, db:
            graph, = db.execute("SELECT structure_value FROM substance_structure WHERE structure_type='SMILES' LIMIT 1").fetchone()
            db.execute("INSERT INTO substance_identity VALUES('E1_DUPLICATE_GRAPH','Duplicate control','ACCEPTED')")
            db.execute("INSERT INTO substance_structure VALUES('E1_DUPLICATE_GRAPH','SMILES',?)", (graph,))
        cases.append({'case': 'DUPLICATE_CANONICAL_GRAPH', 'pass': True,
                      'proof': rejects(lambda: check_checkpoint(permit, history), AssertionError, 'DUPLICATE_CANONICAL_GRAPH')})

        _, permit = clone(case_root / 'audit_corruption', source, fingerprint, False)
        with closing(sqlite3.connect(permit.path)) as db, db:
            db.execute('DROP TRIGGER audit_payload_no_update')
            first, = db.execute("SELECT json_extract(decision_json,'$.audit_sha256') "
                                "FROM concept_resolution_event ORDER BY rowid LIMIT 1").fetchone()
            db.execute('UPDATE resolution_audit_payload SET compressed=? WHERE sha256=?', (zlib.compress(b'{}'), first))
        with closing(fixture.reader(permit.path)) as db:
            assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            cases.append({'case': 'AUDIT_PAYLOAD_CORRUPTION', 'pass': True,
                          'proof': rejects(lambda: verify_history(db, history), ValueError, 'INVALID_AUDIT_PAYLOAD')})

        _, permit = clone(case_root / 'receipt_faults', source, fingerprint, False)
        item = read(STAGE_D / 'cohort/manifest.json')['selection'][999]
        packet = historical_packet(item['key'])
        with closing(sqlite3.connect(permit.path)) as db:
            assert receipt(db, packet, verify_payload=True)
            db.execute('BEGIN IMMEDIATE')
            db.execute('DROP TRIGGER stage_c_request_append_only_update')
            db.execute("UPDATE stage_c_request SET result_json=json_set(result_json,'$.source_revision','wrong') "
                       'WHERE source_key=?', (packet['request'],))
            cases.append({'case': 'INCONSISTENT_COMMITTED_RECEIPT', 'pass': True,
                          'proof': rejects(lambda: receipt(db, packet, verify_payload=True), RuntimeError,
                                           'COMMITTED_RECEIPT_INCONSISTENT')})
            db.rollback()
            db.execute('BEGIN IMMEDIATE')
            db.execute('DROP TRIGGER stage_c_request_append_only_delete')
            db.execute('DELETE FROM stage_c_exact_alias WHERE source_key=?', (packet['request'],))
            db.execute('DELETE FROM stage_c_request WHERE source_key=?', (packet['request'],))
            cases.append({'case': 'CREATION_WITH_MISSING_STAGE_C_RECEIPT', 'pass': True,
                          'proof': rejects(lambda: receipt(db, packet, verify_payload=True), RuntimeError,
                                           'CREATION_COMMITTED_WITHOUT_STAGE_D_RECEIPT')})
            db.rollback()
        for mode in (False, True):
            with writer_profile(permit.path, mode), closing(connect_creation(permit)) as db:
                db.execute('BEGIN IMMEDIATE')
                old = RegistrySnapshot.for_locked_writer(db)
                assert old.can_reuse_locked(db, registry_digest(db))
                db.execute("INSERT INTO substance_identity VALUES('E1_STALE_CONTROL','Stale control','ACCEPTED')")
                assert not old.can_reuse_locked(db, registry_digest(db))
                db.rollback()
                assert not old.can_reuse_locked(db, registry_digest(db))
            cases.append({'case': 'STALE_TRANSACTION_SNAPSHOT', 'tuned': mode, 'pass': True})
    assert sha(source) == fingerprint
    before = sha(PRODUCTION)
    unauthorized = replace(permit, association=replace(permit.association, path=Path(PRODUCTION)))
    cases.append({'case': 'UNAUTHORIZED_AUTHORITATIVE_PATH', 'pass': True,
                  'proof': rejects(lambda: connect_creation(unauthorized), PermissionError, 'ONLY_ISOLATED_FIXTURES_WRITABLE')})
    assert sha(PRODUCTION) == before
    atomic(case_root / 'verified.json', {'pass': True, 'cases': cases, 'original_checkpoint': fingerprint,
           'production_digest': before, 'scope': 'Disposable cloned fault injection only'})
    print('E1_INTEGRITY_CONTROLS', len(cases), flush=True)


def test_live_cutoff():
    folder = ROOT / 'recovery/sql_integrity_controls'
    assert read(folder / 'verified.json')['pass']
    permit = permit_from(read(folder / 'orphan_rows/config.json')['permit'])
    derived_index.CACHE = CACHE / 'integrity_controls.sqlite'
    before = sha(permit.path)
    cases = []
    for tuned in (False, True):
        with (connection_mode(False), writer_profile(permit.path, tuned), require_valid_snapshots(),
              closing(connect_creation(permit)) as db):
            db.execute('BEGIN IMMEDIATE')
            proof = rejects(lambda: RegistrySnapshot.for_locked_writer(db), RuntimeError,
                            'E1_LOCKED_REGISTRY_INTEGRITY_FAILURE')
            db.rollback()
        assert sha(permit.path) == before
        cases.append({'tuned': tuned, 'result': proof, 'registry_digest_unchanged': True})
    atomic(folder / 'live_guard_cutoff.json', {'pass': True, 'cases': cases})
    print('E1_LIVE_INTEGRITY_FAILURE_STOPS_TRANSACTION', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--verify-live-cutoff', action='store_true')
    (test_live_cutoff if parser.parse_args().verify_live_cutoff else main)()
