"""Exercise real concurrent admission against the same authorized disposable registry."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from threading import Barrier
from tempfile import mkdtemp

from rdkit import rdBase
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.enrichment.workflow import ChemicalInput
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from canonical_registry.stage_d.sustained_scalability_10000.inputs import Runtime
from canonical_registry.stage_d.sustained_scalability_10000.execution import request_key
from canonical_registry.stage_d.sustained_scalability_10000.recovery import item
from creation_authorization import connect_creation
from creation_transaction import CreationTransactionFailure
import derived_index
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy

from .baseline import ROOT, atomic, connection_mode, read, sha
from .guard_profile import sources
from .progress import receipt
from .snapshot_probes import clone, counts
from .sqlite_profile import writer_profile


def test_one(folder, source, fingerprint, tuned):
    config_path, permit = clone(folder, source, fingerprint, tuned)
    config = read(config_path)
    derived_index.CACHE = Path(config['cache'])
    items = [item('e1-parallel-' + part, 'CCCCCCCCCCCCCCCCBr', '1-bromohexadecane')
             for part in ('one', 'two')]
    with closing(fixture.reader(permit.path)) as db:
        before = counts(db)
    ready = Barrier(2, timeout=120)

    def process(value, *, contend=True):
        with ExitStack() as stack:
            runtime = Runtime(stack, config, permit)
            record = decode(value['source'])
            if contend:
                ready.wait()
            return runtime.engine('recovery').process(record, (), 0)

    retried = []
    with connection_mode(False), writer_profile(permit.path, tuned), rdBase.BlockLogs():
        with ExitStack() as stack, closing(connect_creation(permit)) as db:
            runtime = Runtime(stack, config, permit)
            db.execute('BEGIN IMMEDIATE')
            snap = RegistrySnapshot.for_locked_writer(db)
            water = MolecularInputAdapter().interpret(ChemicalInput('', smiles='O', source_system='Warmup',
                source_record_id='readiness'), None, runtime.bridge)[1]
            result = RegistryMatcher(snap, official_validator=runtime.bridge.official).match(
                water.incoming, RetrievalPolicy(max_candidates=None))
            assert result['retrieval']['search_complete'] and not snap.foreign_key_errors
            db.rollback()
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = []
            for i, task in enumerate([workers.submit(process, value) for value in items]):
                try:
                    outcomes.append(task.result())
                except CreationTransactionFailure as exc:
                    assert isinstance(exc.__cause__, sqlite3.OperationalError)
                    assert 'database is locked' in str(exc.__cause__)
                    assert exc.phase == 'LOCKED_MATCHING'
                    outcomes.append(None)
                    retried.append(i)
        for i in retried:
            outcomes[i] = process(items[i], contend=False)
    assert {row['outcome'] for row in outcomes} == {'NEW_SUBSTANCE_CREATED', 'EXISTING_SUBSTANCE_REUSED'}
    assert len({row['substance_id'] for row in outcomes}) == 1
    with closing(fixture.reader(permit.path)) as db:
        after = counts(db)
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        for value, actual in zip(items, outcomes, strict=True):
            packet = {'source': value['source'], 'evidence_version': config['evidence_version'],
                      'candidates': (), 'total': 0}
            packet['request'] = request_key(packet)
            assert receipt(db, packet, verify_payload=True)['event_id'] == actual['event_id']
    differences = {key: after[key] - n for key, n in before.items()}
    assert differences == {'substance_identity': 1, 'current_exact_association': 2, 'creation_request': 2,
                           'concept_resolution_event': 6, 'stage_c_request': 2}, differences
    return {'pass': True, 'page_cache': tuned, 'count_deltas': differences,
            'outcomes': [row['outcome'] for row in outcomes], 'safe_lock_retries': len(retried)}


def main(repeat=False):
    assert read(ROOT / 'sql_selection.json')['invalid_state_controls_passed']
    source, fingerprint = sources()[1][1000]
    base = ROOT / 'recovery/concurrent_admission'
    base.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix='candidate_', dir=base)) if repeat else base
    a = test_one(folder / 'original', source, fingerprint, False)
    b = test_one(folder / 'page_cache', source, fingerprint, True)
    assert sha(source) == fingerprint
    atomic(base / 'verified.json', {'pass': True, 'controls': [a, b], 'unchanged_snapshot': fingerprint,
           'fixture_location': str(folder)})
    print('E1_CONCURRENT_ADMISSION_VALIDATED', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--repeat', action='store_true')
    main(parser.parse_args().repeat)
