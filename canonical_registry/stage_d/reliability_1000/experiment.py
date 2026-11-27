"""Sequential, sealed evaluation using the existing Stage C/D implementation.

No chemistry, source adapter, admission or persistence policy is implemented here.
"""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import sqlite3
from time import perf_counter

import psutil
from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import read, write, file_digest
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.run import LOCAL_CACHE
from canonical_registry.stage_d.adapters import documented_cosing_source
from canonical_registry.stage_d.chebi_full import controls
from canonical_registry.stage_d.chebi_full.evaluate import engines, PRIOR, DATA as PREVIOUS, CACHE as OLD_CACHE
from canonical_registry.stage_d.evaluate import protected, sealed_inputs, integrity, COSING_TARGETS, FORM_CONTROLS
from .baseline import DATA, verify
from .timing import StageTimings
import derived_index

BENCHMARK = ['CIC_00018580', 'CIC_00016716', 'CIC_00019456',
             'CHEBI:52342', 'CHEBI:41237', 'CHEBI:30764',
             'CHEBI:17522', 'CHEBI:89718', 'CHEBI:17561', 'CHEBI:16375',
             'CHEBI:15366', 'CHEBI:30089', 'CHEBI:31404', 'CHEBI:15377']
CHECKPOINTS = (100, 250, 500, 1000)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix('.pending')
    write(pending, data)
    pending.replace(path)


def gate_a():
    import xml.etree.ElementTree as ET
    paths = [DATA / name for name in ('gate_a_tests.xml', 'instrumentation_tests.xml')]
    suites = [suite for path in paths for suite in ET.parse(path).getroot().iter('testsuite')]
    result = {field: sum(int(s.attrib.get(field, 0)) for s in suites)
              for field in ('tests', 'failures', 'errors', 'skipped')}
    result['seconds'] = sum(float(s.attrib.get('time', 0)) for s in suites)
    result['xml_sha256'] = {p.name:file_digest(p) for p in paths}
    result['pass'] = not (result['failures'] or result['errors'] or result['skipped'])
    if not result['pass']:
        raise ValueError('GATE_A_NOT_CLEAN')
    atomic(DATA / 'gate_a.json', result)
    return result


def chemical_controls():
    # Redirect only the report destination. The native source and adapter stay fixed.
    original = controls.DATA
    try:
        controls.DATA = DATA
        controls.run()
    finally:
        controls.DATA = original


def selection():
    inspection = read(DATA / 'cohort_inspection.json')
    path = PRIOR / 'phase_1000_inputs.json'
    if file_digest(path) != inspection['prior_selection_sha256']:
        raise ValueError('ORIGINAL_COHORT_CHANGED')
    spec = read(path)
    if spec[:100] != read(PRIOR / 'phase_100_inputs.json') or len(spec) != 1000:
        raise ValueError('ORIGINAL_FIRST_100_CHANGED')
    return [{k: v for k, v in item.items() if k in ('key', 'domain', 'stratum', 'revision')}
            for item in spec]


def source_job(item, native, adapter, jobs, cyst):
    key = item['key']
    if item['domain'] == 'ChEBI':
        translated = adapter.translate(key)
        return translated.source, native, 0, (), translated.analysis
    (cysteine,) = cyst['registration']
    if key == cysteine['concept']:
        return documented_cosing_source(cysteine, cyst['reported_claims']), native, 0, (), None
    engine, source, total, found = jobs[key]
    return source, engine, total, found, None


def semantic(result):
    q = result['qualification']
    return {'status': result['status'], 'outcome': result['outcome'],
            'graph': structure_signature(q['specificity']) if q.get('specificity') else None,
            'eligibility': q['eligibility'], 'reasons': q['reasons'],
            'alias': result['exact_alias'], 'admission': result['admission'],
            'search_complete': result['search_complete']}


def clone(name):
    return fixture.initialize(DATA / name / 'fixture', protected()[3], compact=True)


def use_cache(name):
    path = LOCAL_CACHE.with_name('stage_d_reliability_' + name + '.sqlite')
    if not path.exists():
        shutil.copyfile(OLD_CACHE, path)
    return path


def prepare_manifest():
    gate_a()
    if not read(DATA / 'controlled_cases.json')['all_pass']:
        raise ValueError('CHEMICAL_GATE_NOT_PASSED')
    current_adapter = file_digest(Path(controls.__file__).with_name('adapter.py'))
    if any(c['analysis']['adapter_sha256'] != current_adapter
           for c in read(DATA / 'controlled_cases.json')['cases'].values()):
        raise ValueError('CHEMICAL_CONTROLS_USED_ANOTHER_ADAPTER')
    spec = selection()
    source_seal, _, _, _ = sealed_inputs()
    manifest = {'selection': spec, 'prior_selection_sha256': file_digest(PRIOR / 'phase_1000_inputs.json'),
                'source_inputs': source_seal, 'controls': file_digest(DATA / 'controlled_cases.json'),
                'code': {p.name: file_digest(p) for p in Path(__file__).parent.glob('*.py')},
                'adapter': file_digest(Path(controls.__file__).with_name('adapter.py')),
                'read_cache_enabled': os.environ.get('RESOLVER_POC_SQLITE_READ_CACHE') == '1'}
    path = DATA / 'manifest.json'
    if path.exists() and read(path) != manifest:
        frozen = read(path)
        core = lambda value: {k:v for k,v in value.items() if k!='code'}
        amendment = read(DATA / 'harness_amendment.json')
        if (core(frozen) != core(manifest) or
            amendment['original_manifest_sha256'] != file_digest(path) or
            amendment['original_code'] != frozen['code'] or
            amendment['corrected_code'] != manifest['code']):
            raise ValueError('FROZEN_EXPERIMENT_CHANGED')
        # Keep the original source evidence/request version across a reporting-only repair.
        return frozen
    if not path.exists():
        write(path, manifest)
    return manifest


def benchmark(name):
    gate_a()
    if not read(DATA / 'controlled_cases.json')['all_pass']:
        raise ValueError('CHEMICAL_GATE_NOT_PASSED')
    folder = DATA / name
    folder.mkdir(exist_ok=False)
    t = perf_counter()
    permit, concepts, meta = clone(name)
    clone_seconds = perf_counter() - t
    _, rows, warehouse, cyst = sealed_inputs()
    spec = {r['key']: r for r in selection()}
    items = [spec[k] for k in BENCHMARK]
    cache = derived_index.CACHE
    derived_index.CACHE = use_cache(name)
    measurements, outcomes, full_results = [], {}, []
    try:
        with ExitStack() as stack, rdBase.BlockLogs(), StageTimings() as clock:
            t = perf_counter()
            native, adapter, jobs = engines(stack, permit, concepts, rows, warehouse, digest(['benchmark-v1', BENCHMARK]))
            initialization = perf_counter() - t
            for item in items:
                t = perf_counter()
                with clock.record() as stages:
                    source, engine, total, found, analysis = source_job(item, native, adapter, jobs, cyst)
                    translated_at = perf_counter()
                    result = engine.process(source, found, total)
                if result.pop('checkpoint_replay', False):
                    raise ValueError('BENCHMARK_EXPECTED_FRESH_OPERATION')
                outcomes[item['key']] = semantic(result)
                full_results.append(result)
                measurements.append({'key': item['key'], 'domain': item['domain'], 'status': result['status'],
                    'outcome': result['outcome'], 'translation_seconds': translated_at-t,
                    'process_seconds': perf_counter()-translated_at, 'stages': stages})
                print(name, item['key'], result['status'], round(perf_counter()-t, 3), flush=True)
            checked, canonical, _ = integrity(permit, concepts, meta, full_results)
            # Replay uses exactly the same source reconstruction, without any committed writes.
            before = [file_digest(p) for p in (permit.path, concepts.path, derived_index.CACHE)]
            t = perf_counter()
            for item in items:
                source, engine, total, found, _ = source_job(item, native, adapter, jobs, cyst)
                result = engine.process(source, found, total)
                if not result.pop('checkpoint_replay', False) or semantic(result) != outcomes[item['key']]:
                    raise ValueError('BENCHMARK_REPLAY_CHANGED')
            replay_seconds = perf_counter()-t
            if before != [file_digest(p) for p in (permit.path, concepts.path, derived_index.CACHE)]:
                raise ValueError('BENCHMARK_REPLAY_WROTE')
        atomic(folder/'results.json', {'name': name, 'records': len(items), 'baseline': meta['baseline_digest'],
            'baseline_counts': meta['baseline_counts'], 'clone_seconds': clone_seconds,
            'initialization_seconds': initialization, 'measurements': measurements, 'outcomes': outcomes,
            'integrity': checked, 'canonical': canonical, 'replay_seconds': replay_seconds,
            'read_cache': os.environ.get('RESOLVER_POC_SQLITE_READ_CACHE') == '1',
            'cache_seed_sha256':file_digest(OLD_CACHE), 'cache_path':str(derived_index.CACHE),
            'python':__import__('sys').version, 'rdkit':rdBase.rdkitVersion,
            'sqlite':sqlite3.sqlite_version, 'platform':__import__('platform').platform()})
    finally:
        derived_index.CACHE = cache


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('gate-a', 'controls', 'benchmark', 'freeze'))
    parser.add_argument('--name')
    args = parser.parse_args()
    if args.operation == 'gate-a':
        print(gate_a())
    elif args.operation == 'controls':
        chemical_controls()
    elif args.operation == 'benchmark':
        if not args.name or not args.name.replace('_','').isalnum():
            parser.error('A simple unique benchmark name is required')
        benchmark(args.name)
    else:
        print(digest(prepare_manifest()))
