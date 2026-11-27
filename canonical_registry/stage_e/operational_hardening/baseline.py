"""Run the unchanged Stage D worker on a fresh matched fixture for Stage E1."""
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from canonical_registry.stage_c import fixture
from canonical_registry.stage_d import evaluate
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.stage_d.sustained_scalability_10000 import execution
from canonical_registry.stage_d.sustained_scalability_10000.baseline import atomic, implementation, read, sha
from canonical_registry.stage_d.sustained_scalability_10000.lease import FileLease
from canonical_registry.identity_sufficiency.contract import digest

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parents[1]
STAGE_D = BASE / 'stage_d/sustained_scalability_10000'
INCI = BASE / 'stage_d/inci_coverage_evidence_acquisition'
CACHE = BASE / 'canonical_registry_matching/evaluation/stage_e1'


def safe_key(key):
    return key.replace(':', '_')


def setup(folder, *, read_cache):
    manifest_path = STAGE_D / 'cohort/manifest.json'
    manifest = read(manifest_path)
    assert read(STAGE_D / 'cohort/seal.json')['sha256'] == sha(manifest_path)
    assert implementation() == manifest['implementation']
    if (folder / 'config.json').exists():
        return folder / 'config.json', manifest
    folder.mkdir(parents=True, exist_ok=True)
    permit, concept, meta = fixture.initialize(folder / 'fixture', manifest['initial_pins'], compact=True)
    assert meta['baseline_counts']['Substance'] == 562
    CACHE.mkdir(parents=True, exist_ok=True)
    config = read(STAGE_D / 'run/config.json')
    config.update(permit=json.loads(json.dumps(asdict(permit), default=str)),
                  concept_registry=str(concept.path), cache=str(CACHE / (folder.name + '.sqlite')))
    config['stage_e_read_cache'] = read_cache
    config['stage_e_reference_manifest_sha256'] = sha(manifest_path)
    path = folder / 'config.json'
    atomic(path, config)
    return path, manifest


def stage_d_supervisor(config):
    # Only configuration discovery is relocated. Stage D worker and its
    # self-verification still use the original, sealed Stage D code paths.
    with patch.object(execution, 'ROOT', ROOT):
        return execution.Supervisor(config)


@contextmanager
def connection_mode(enabled):
    setting = 'RESOLVER_POC_SQLITE_READ_CACHE'
    with patch.dict(os.environ, {setting: str(int(enabled))}):
        yield


def historical_packet(key):
    return read(STAGE_D / 'run/packets' / (safe_key(key) + '.json'))


def finish(folder, controller, results, pairs, started, initializations):
    controller.stop()
    permit, concepts, meta = fixture.open_fixture(folder / 'fixture')
    before = perf_counter()
    checks, logical, _ = evaluate.integrity(permit, concepts, meta, list(results.values()))
    verification_seconds = perf_counter() - before
    controller.start()
    initializations.append(controller.initializations[-1])
    paths = (permit.path, concepts.path, Path(controller.config['cache']))
    hashes = {str(p): sha(p) for p in paths}
    replay_start = perf_counter()
    for item, packet in pairs:
        actual, timing, _ = controller.submit(item, packet=packet)
        assert timing['reconciled'] and digest(chemical_decision(actual)) == digest(
            chemical_decision(results[item['key']]))
    assert hashes == {str(p): sha(p) for p in paths}
    counts = Counter(row['status'] for row in results.values())
    assert counts == {'RESOLVED_SUBSTANCE': 204, 'UNRESOLVED': 796}
    assert sum(r['outcome'] == 'NEW_SUBSTANCE_CREATED' for r in results.values()) == 194
    assert sum(r['outcome'] == 'EXISTING_SUBSTANCE_REUSED' for r in results.values()) == 10
    assert sum(bool(r['exact_alias']) for r in results.values()) == 21
    details = {'pass': True, 'records': len(results), 'counts': counts, 'checks': checks,
               'canonical_digest': logical, 'initializations': initializations,
               'checkpoint_seconds': verification_seconds, 'replay_seconds': perf_counter() - replay_start,
               'end_to_end_seconds': perf_counter() - started, 'replayed': len(pairs),
               'unchanged_replay_hashes': hashes, 'read_cache': controller.config['stage_e_read_cache']}
    atomic(folder / 'verified.json', details)
    return details


def main():
    start = perf_counter()
    folder = ROOT / 'baseline_1000'
    path, manifest = setup(folder, read_cache=False)
    results, pairs = {}, []
    with connection_mode(False), FileLease(folder / 'owner.lock'):
        execution.recover_orphan(path)
        controller = stage_d_supervisor(path)
        try:
            from .progress import receipt
            permit = execution.permit_from(controller.config['permit'])
            for item in manifest['selection'][:1000]:
                pairs.append((item, historical_packet(item['key'])))
            recovered_only = []
            with closing(fixture.reader(permit.path)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                commit_count = db.execute('SELECT COUNT(*) FROM stage_c_request').fetchone()[0]
                assert 0 <= commit_count <= len(pairs), 'BASELINE_PREFIX_COUNT_INVALID'
                for item, packet in pairs[:commit_count]:
                    key = item['key']
                    verified = receipt(db, packet, verify_payload=True)
                    assert verified, ('BASELINE_PREFIX_UNVERIFIED', key)
                    previous = read(STAGE_D / 'run/decisions' / (safe_key(key) + '.json'))
                    assert digest(chemical_decision(verified)) == digest(chemical_decision(previous)), key
                    mirror = folder / 'decisions' / (safe_key(key) + '.json')
                    if mirror.exists():
                        assert digest(chemical_decision(read(mirror))) == digest(chemical_decision(verified)), key
                    else:
                        atomic(mirror, verified)
                    if not (folder / 'timings' / (safe_key(key) + '.json')).exists():
                        recovered_only.append(key)
                    results[key] = verified
            if commit_count:
                atomic(folder / 'resume_evidence.json', {'verified_prefix': commit_count,
                       'committed_without_timing_mirror': recovered_only,
                       'baseline_engine_unchanged': True, 'deadlines': controller.limits})
                print('BASELINE_RESUMED_VERIFIED_PREFIX', commit_count, flush=True)
            ready = controller.start()
            for number, (item, packet) in enumerate(pairs[commit_count:], commit_count + 1):
                result, timing, _ = controller.submit(item, packet=packet)
                if not result:
                    raise RuntimeError((item['key'], timing))
                historical = read(STAGE_D / 'run/decisions' / (safe_key(item['key']) + '.json'))
                assert digest(chemical_decision(result)) == digest(chemical_decision(historical)), item['key']
                results[item['key']] = result
                atomic(folder / 'timings' / (safe_key(item['key']) + '.json'), timing)
                atomic(folder / 'decisions' / (safe_key(item['key']) + '.json'), result)
                if number % 25 == 0:
                    print('BASELINE_MATCHED', number, flush=True)
            print('BASELINE_VERIFIED', finish(folder, controller, results, pairs, start, [ready])['counts'], flush=True)
        finally:
            controller.stop()


if __name__ == '__main__':
    main()
