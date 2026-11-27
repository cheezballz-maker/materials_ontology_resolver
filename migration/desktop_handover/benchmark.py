"""Replay the sealed migration benchmark through the existing Stage E1 supervisor."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import shutil
from statistics import median
from time import perf_counter
from uuid import uuid4

from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.stage_e.operational_hardening.baseline import (
    BASE, ROOT, STAGE_D, FileLease, atomic, connection_mode, implementation, read, sha,
)
from canonical_registry.stage_e.operational_hardening.progress import Queue, Supervisor, recover_owner
from canonical_registry.stage_e.operational_hardening.snapshot_probes import check_checkpoint, clone

HANDOVER = Path(__file__).resolve().parent
PROJECT = BASE.parent


def run(config_path, *, limit=None):
    config = read(config_path)
    packet_path = PROJECT / config['packets']['path']
    assert sha(packet_path) == config['packets']['sha256']
    rows = read(packet_path)
    assert len(rows) == config['records']
    if limit:
        assert 1 <= limit <= len(rows)
        rows = rows[:limit]
    assert implementation() == config['implementation']
    seed = PROJECT / config['starting_registry']['path']
    concepts = PROJECT / config['concept_registry']['path']
    assert sha(concepts) == config['concept_registry']['sha256']
    start = perf_counter()
    folder = ROOT / 'recovery' / ('migration_' + uuid4().hex)
    settings_path, permit = clone(folder, seed, config['starting_registry']['sha256'], True)
    from canonical_registry.chemical_concept_registry.registry import FIXTURES, fixture_path
    concept_copy = fixture_path(FIXTURES / f'{folder.name}.sqlite')
    with concepts.open('rb') as source, concept_copy.open('xb') as destination:
        shutil.copyfileobj(source, destination)
    assert sha(concept_copy) == config['concept_registry']['sha256']
    settings = read(settings_path)
    settings.update(mode='experiment', concept_registry=str(concept_copy),
                    evidence_version=config['evidence_version'], deadlines=config['deadlines'],
                    execution_harness={str(STAGE_D / name): value for name, value in config['execution_harness'].items()},
                    source_indexes={str(PROJECT / k): v for k, v in config['source_indexes'].items()})
    atomic(settings_path, settings)
    with closing(fixture.reader(permit.path)) as db:
        preceding = [k for k, in db.execute('SELECT source_key FROM stage_c_request')]
    measurements, outcomes = [], []
    with connection_mode(False), FileLease(folder / 'owner.lock'):
        recover_owner(settings_path)
        controller = Supervisor(settings_path)
        plan = [row['plan'] for row in rows]
        packets = {row['plan']['key']: row['packet'] for row in rows}
        queue = Queue(controller, folder, plan, preceding_requests=preceding)
        try:
            assert not queue.reconstruct(packets)
            tick = perf_counter()
            ready = controller.start()
            initialization = perf_counter() - tick
            for n, row in enumerate(rows, 1):
                plan_item, packet = row['plan'], row['packet']
                actual, timing = queue.process(plan_item, packet=packet)
                observed = digest(chemical_decision(actual))
                assert observed == row['decision_sha256'], ('BENCHMARK_DECISION_MISMATCH', plan_item['key'])
                measurements.append(timing)
                outcomes.append({'key': plan_item['key'], 'status': actual['status'],
                                 'outcome': actual['outcome'], 'decision_sha256': observed})
                if n % 10 == 0:
                    print('MIGRATION_BENCHMARK', n, '/', len(rows), flush=True)
            controller.stop()
            before_replay = sha(permit.path)
            assert queue.reconstruct(packets) == list(packets)
            assert sha(permit.path) == before_replay
            checkpoint = check_checkpoint(permit, config['history'])
        finally:
            controller.stop()
    assert sha(seed) == config['starting_registry']['sha256']
    assert sha(concepts) == config['concept_registry']['sha256']
    assert sha(concept_copy) == config['concept_registry']['sha256']
    transactions = [m['stages']['creation_or_reuse_transaction']['inclusive'] for m in measurements]
    sql = {k: sum(m['stages'].get(k, {}).get('exclusive', 0) for m in measurements)
           for k in ('sql_integrity_check', 'sql_foreign_key_check')}
    return {'pass': True, 'records': len(outcomes), 'counts': dict(Counter(r['outcome'] for r in outcomes)),
            'seconds': {'initialization': initialization, 'total_elapsed': perf_counter() - start,
                        'median_transaction': median(transactions), 'max_transaction': max(transactions), **sql},
            'memory_peak_worker_tree_bytes': max(m['worker_peaks']['tree'] for m in measurements),
            'process_read_bytes': sum(m['io_delta']['read_bytes'] for m in measurements),
            'sqlite_page_cache_kib': 65536, 'sqlite_mmap': False, 'initialization': ready,
            'checkpoint': checkpoint, 'decisions': outcomes, 'run_relative_path': folder.relative_to(PROJECT).as_posix()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=HANDOVER / 'BENCHMARK_CONFIGURATION.json')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit('Output already exists. Use a new report filename.')
    result = run(args.config, limit=args.limit)
    atomic(args.output, result)
    print(json.dumps({'pass': True, 'records': result['records'], 'seconds': result['seconds']}, indent=2))
