"""Exercise real transactions against byte-verified private copies of Stage D checkpoints."""
import argparse
from contextlib import closing
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import secrets
import shutil
import sqlite3
from statistics import median
from time import perf_counter
import uuid

from rdkit import rdBase
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.compact_history import verify_history
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.stage_d.sustained_scalability_10000.recovery import item
from audit_payload import decode
from creation_authorization import CreationPermit, connect_creation
from fixture_registry import FixturePermit, ROOT as FIXTURES, registry_digest, validate_path

from .baseline import CACHE, FileLease, ROOT, STAGE_D, atomic, connection_mode, implementation, read, sha
from .guard_profile import sources
from .progress import Queue, Supervisor, recover_owner
from .sqlite_profile import PAGE_CACHE_KIB, writer_profile


def clone(folder, source, fingerprint, enabled, *, force_page_spill=False):
    folder.mkdir(parents=True, exist_ok=False)
    assert folder.resolve().is_relative_to((ROOT / 'recovery').resolve())
    path = validate_path(FIXTURES / ('stage_e1_' + uuid.uuid4().hex + '.sqlite'))
    assert sha(source) == fingerprint
    with source.open('rb') as origin, path.open('xb') as private:
        shutil.copyfileobj(origin, private, 8 * 1024 * 1024)
    assert sha(path) == sha(source) == fingerprint
    association_token, creation_token = secrets.token_hex(32), secrets.token_hex(32)
    token_hash = lambda token: hashlib.sha256(token.encode()).hexdigest()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        fixture_id, = db.execute('SELECT fixture_id FROM fixture_authorization').fetchone()
        assert db.execute('SELECT COUNT(*) FROM fixture_authorization').fetchone() == (1,)
        db.execute('UPDATE fixture_authorization SET token_hash=?', (token_hash(association_token),))
        db.execute('UPDATE creation_authorization SET token_hash=?', (token_hash(creation_token),))
        db.execute('CREATE TABLE sustained_recovery_fixture(marker TEXT PRIMARY KEY)')
        db.execute("INSERT INTO sustained_recovery_fixture VALUES('RECOVERY_ONLY')")
    permit = CreationPermit(FixturePermit(path, fixture_id, association_token), creation_token)
    cache = CACHE / 'snapshot_probes' / (folder.name + '.sqlite')
    cache.parent.mkdir(parents=True, exist_ok=True)
    config = {'mode': 'recovery', 'build_root': str(folder / 'build'),
              'permit': json.loads(json.dumps(asdict(permit), default=str)), 'cache': str(cache),
              'implementation': implementation(), 'evidence_version': 'stage-e1-transaction-probes-v1',
              'stage_e_read_cache': enabled, 'force_page_spill': force_page_spill}
    config_path = folder / 'config.json'
    atomic(config_path, config)
    return config_path, permit


def check_checkpoint(permit, history, *, verify_events=True):
    start = perf_counter()
    with closing(fixture.reader(permit.path)) as db, rdBase.BlockLogs():
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        checked = perf_counter()
        verify_history(db, history)
        graph_signatures = [structure_signature(describe(smiles)) for smiles, in db.execute(
            "SELECT structure_value FROM substance_structure WHERE structure_type='SMILES'")]
        assert None not in graph_signatures
        assert len(set(graph_signatures)) == len(graph_signatures), 'DUPLICATE_CANONICAL_GRAPH'
        assert db.execute('SELECT concept_id FROM current_exact_association GROUP BY concept_id HAVING COUNT(*)>1').fetchone() is None
        assert db.execute('SELECT 1 FROM stage_c_request r WHERE r.event_id IS NOT NULL AND NOT EXISTS '
                          '(SELECT 1 FROM creation_request c WHERE c.idempotency_key=r.source_key '
                          'AND c.event_id=r.event_id)').fetchone() is None, 'CREATION_RECEIPT_MISSING'
        if verify_events:
            for _, stored in db.execute('SELECT event_id,decision_json FROM concept_resolution_event '
                                        'ORDER BY rowid LIMIT -1 OFFSET ?', (history['events'],)):
                decode(db, stored)
        logical, compressed = db.execute(
            'SELECT COALESCE(SUM(json_bytes),0),COALESCE(SUM(length(compressed)),0) FROM resolution_audit_payload'
        ).fetchone()
        inline, = db.execute(
            "SELECT COALESCE(SUM(length(CAST(decision_json AS BLOB))),0) FROM concept_resolution_event "
            "WHERE json_extract(decision_json,'$.format') IS NOT 'zlib-json-v1'"
        ).fetchone()
        result = {'canonical_digest': registry_digest(db), 'canonical_substances': len(graph_signatures),
                  'logical_audit_payload_bytes': logical + inline, 'compressed_audit_payload_bytes': compressed,
                  'database_bytes': permit.path.stat().st_size,
                  'sql_seconds': checked - start, 'checkpoint_verification_seconds': perf_counter() - start}
    return result


def plan():
    tests = []
    for i, (graph, name) in enumerate((('CCCCCCCCCCCCCCCCBr', '1-bromohexadecane'),
                                       ('CCCCCCCCCCCCCCCI', '1-iodopentadecane'),
                                       ('CCCCCCCCCCCCCCCCCF', '1-fluoroheptadecane'))):
        tests.extend((item(f'e1-create-{i}', graph, name), item(f'e1-reuse-{i}', graph, name)))
        abstain = item(f'e1-abstain-{i}', graph, 'Unspecified mixed wax engineering control')
        abstain['source']['referent']['evidence']['claims'] = ()
        abstain['source']['revision']['payload'].pop('graph')
        tests.append(abstain)
    return tests


def counts(db):
    return {table: db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for table in (
        'substance_identity', 'current_exact_association', 'creation_request', 'concept_resolution_event',
        'stage_c_request',
    )}


def p95(values):
    return sorted(values)[math.ceil(.95 * len(values)) - 1]


def statistics(rows):
    total = lambda row, stage, kind='exclusive': row['stages'].get(stage, {}).get(kind, 0)
    items = {
        'integrity_seconds': [total(row, 'sql_integrity_check') for row in rows],
        'foreign_key_seconds': [total(row, 'sql_foreign_key_check') for row in rows],
        'transaction_seconds': [total(row, 'creation_or_reuse_transaction', 'inclusive') for row in rows],
        'association_seconds': [total(row, 'source_association', 'inclusive') for row in rows],
        'driver_end_to_end_seconds': [row['driver_end_to_end_seconds'] for row in rows],
        'process_read_bytes': [row['io_delta']['read_bytes'] for row in rows],
        'process_read_operations': [row['io_delta']['read_count'] for row in rows],
        'worker_tree_peak_bytes': [row['worker_peaks']['tree'] for row in rows],
    }
    return {key: {'total': sum(values), 'median': median(values), 'p95_observed': p95(values),
                  'max': max(values), 'n': len(values)} for key, values in items.items()}


def arm(folder, source, fingerprint, history, enabled, *, test_recovery=False):
    start = perf_counter()
    config, permit = clone(folder, source, fingerprint, enabled, force_page_spill=test_recovery)
    items = plan()
    with closing(fixture.reader(permit.path)) as db:
        old = frozenset(key for key, in db.execute('SELECT source_key FROM stage_c_request'))
        before_counts = counts(db)
    with connection_mode(False), writer_profile(permit.path, enabled), closing(connect_creation(permit)) as db:
        settings = {k: db.execute('PRAGMA ' + k).fetchone()[0]
                    for k in ('cache_size', 'mmap_size', 'foreign_keys')}
        assert settings['mmap_size'] == 0 and settings['foreign_keys'] == 1
        assert not enabled or settings['cache_size'] == -PAGE_CACHE_KIB
    rows, failures = [], []
    with connection_mode(False), FileLease(folder / 'owner.lock'):
        recover_owner(config)
        controller = Supervisor(config)
        queue = Queue(controller, folder, items, preceding_requests=old)
        try:
            assert not queue.reconstruct()
            ready = controller.start()
            for index, record in enumerate(items):
                fault = None
                if test_recovery and index in (0, 1):
                    fault = {'phase': 'BEFORE_COMMIT' if index == 0 else 'AFTER_COMMIT', 'action': 'exit'}
                t = perf_counter()
                result, timing = queue.process(record, fault=fault)
                timing |= {'key': record['key'], 'driver_end_to_end_seconds': perf_counter() - t,
                           'outcome': result['outcome']}
                if fault:
                    assert timing['failures']
                    assert timing['attempts'] == (2 if index == 0 else 1)
                    failures.append(timing)
                else:
                    rows.append(timing)
                if index % 3 == 0:
                    assert result['outcome'] == 'NEW_SUBSTANCE_CREATED', (record['key'], result['outcome'])
                elif index % 3 == 1:
                    assert result['outcome'] == 'EXISTING_SUBSTANCE_REUSED', (record['key'], result['outcome'])
                    assert result['substance_id'] == list(queue.results.values())[-2]['substance_id']
                else:
                    assert result['status'] == 'UNRESOLVED' and not result['substance_id']
            controller.stop()
            before = sha(permit.path)
            assert queue.reconstruct() == [row['key'] for row in items]
            assert sha(permit.path) == before
            with closing(fixture.reader(permit.path)) as db:
                committed = counts(db)
            differences = {key: committed[key] - initial for key, initial in before_counts.items()}
            assert differences == {
                'substance_identity': 3, 'current_exact_association': 6, 'creation_request': 9,
                # Match evaluation, association disposition and outer
                # resolve-or-create are distinct append-only events.
                'concept_resolution_event': 27, 'stage_c_request': 9,
            }, differences
            checkpoint = check_checkpoint(permit, history)
        finally:
            controller.stop()
    return {'profile': settings, 'ready': ready, 'wall_seconds_including_clone_and_verified_checkpoint': perf_counter() - start,
            'statistics': statistics(rows), 'first_record': rows[0], 'warm_records': rows[1:],
            'fault_records': failures, 'committed_count_deltas': differences, 'checkpoint': checkpoint,
            'decision_digests': {k: digest(chemical_decision(v)) for k, v in queue.results.items()},
            'verified_restart_receipts': len(queue.results), 'previous_checkpoint_receipts': len(old)}


def main(pilot):
    assert read(ROOT / 'recovery/test_results.json')['all_pass']
    if not pilot:
        assert read(ROOT / 'matched_1000/verified.json')['pass']
        assert read(ROOT / 'inci_regression/comparison.json')['pass']
    folder = ROOT / 'recovery' / ('sql_pilot' if pilot else 'transaction_probes')
    folder.mkdir(exist_ok=True)
    _, snapshots = sources()
    starting, _, starting_meta = fixture.open_fixture(ROOT / 'benchmark_starting_fixture')
    snapshots[0] = starting.path, starting_meta['initial_clone_digests']['Substance']
    reports = {}
    for n in ((0,) if pilot else (0, 1000, 5000, 10000)):
        source, fingerprint = snapshots[n]
        reports[str(n)] = {}
        for profile in (('default', 'page_cache') if n in (0, 5000) else ('page_cache', 'default')):
            artifact = folder / f'{n}_{profile}.json'
            if not artifact.exists():
                result = arm(folder / f'{n}_{profile}', source, fingerprint, starting_meta['compaction'],
                             profile == 'page_cache')
                atomic(artifact, result)
            reports[str(n)][profile] = read(artifact)
            print('SNAPSHOT_PROBE_COMPLETE', n, profile, flush=True)
        a, b = (reports[str(n)][mode] for mode in ('default', 'page_cache'))
        assert a['decision_digests'] == b['decision_digests']
        assert a['checkpoint']['canonical_digest'] == b['checkpoint']['canonical_digest']
        assert sha(source) == fingerprint
    if not pilot:
        source, fingerprint = snapshots[10000]
        selected = read(ROOT / 'sql_selection.json')['apply_page_cache']
        evidence = folder / 'recovery_10000.json'
        if not evidence.exists():
            destination = folder / 'faults_10000'
            if destination.exists():
                destination = folder / ('faults_10000_' + uuid.uuid4().hex[:8])
            recovered = arm(destination, source, fingerprint, starting_meta['compaction'],
                            selected, test_recovery=True)
            atomic(evidence, recovered | {'fixture': str(destination)})
        reports['recovery_10000'] = read(evidence)
        assert sha(source) == fingerprint
    atomic(folder / 'verified.json', {'pass': True, 'arms': reports,
           'scope': 'Synthetic transaction probes on physical copies of sealed real accumulated history',
           'io_scope': 'Process read volume includes OS-cached requests and non-SQLite input reads',
           'quantile_scope': 'Nearest-rank observed p95 is the maximum in each nine-record arm'})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pilot', action='store_true')
    main(parser.parse_args().pilot)
