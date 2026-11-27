"""Run the unchanged Stage D transaction with optional, qualified INCI acquisition."""
import argparse
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter

from rdkit import rdBase
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.evaluate import integrity
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.stage_d.sustained_scalability_10000.inputs import Runtime
from .acquisition import Acquisition
from .correspondence import bind_document
from .diagnostic import ROOT, OLD, baseline, packet, read, sha, write
import derived_index

CODE = ('chebi_candidates.py', 'acquisition.py', 'correspondence.py', 'evaluate.py')


def frozen_code():
    return {name: sha(ROOT / name) for name in CODE}


def reviewed_documents(phase, scopes):
    path = ROOT / ('documentary_sources.json' if phase == 'development' else 'documentary_sources_heldout.json')
    reviewed = read(path)
    documents = {}
    for key, row in reviewed['records'].items():
        assert key in scopes and scopes[key]['revision'] == packet(key)['source']['revision']['source_revision']
        evidence = packet(key)['source']['referent']['evidence']
        assert row['designation'] == evidence['designation']
        documents[key] = {**row, 'source_reference': evidence['source_reference'],
                          'source_revision': evidence['source_revision'], 'retrieved': reviewed['reviewed_on'],
                          'source_system': evidence['source_reference'].partition(':')[0]}
    return documents, sha(path)


def attach_docs(lookup, docs):
    lookup.scope_documents = list(lookup.scope_documents or ()) + list(docs)


def evaluate(phase):
    root = ROOT / ('development_corrected' if phase == 'development' else phase)
    root.mkdir(exist_ok=True)
    if (root / 'results.json').exists():
        raise FileExistsError(root / 'results.json')
    groups = {'development', 'targeted'} if phase == 'development' else {'heldout'}
    if phase == 'heldout':
        assert read(ROOT / 'implementation_freeze.json')['code'] == frozen_code()
        blind = read(ROOT / 'heldout_assessment_freeze.json')
        for filename, expected in blind['files'].items():
            assert sha(ROOT / filename) == expected
    entries = [r for r in read(ROOT / 'cohort.json')['entries'] if r['group'] in groups]
    scopes = {key: r for group in groups for key, r in read(ROOT / ('scope_' + group + '.json'))['records'].items()}
    documents, doc_hash = reviewed_documents(phase, scopes)
    acquisition = read(ROOT / ('acquisition_' + phase + '.json'))
    controls = read(ROOT / 'controls.json') if phase == 'development' else []
    checks_before = {path: sha(path) for path in (
        Path(read(OLD / 'run/fixture/fixture.json')['capability']['path']),
        Path(read(OLD / 'run/fixture/fixture.json')['concept']),
        Path(read(OLD / 'run/config.json')['cache']))}
    expected_release = read(ROOT / 'search_index_manifest.json')
    evidence_version = digest([frozen_code(), sha(ROOT / 'cohort.json'), expected_release, doc_hash, phase])
    manifest = read(OLD / 'cohort/manifest.json')
    fixture.initialize(root / 'fixture', manifest['initial_pins'], compact=True)
    permit, concepts, meta = fixture.open_fixture(root / 'fixture')
    config = read(OLD / 'run/config.json')
    config.update(concept_registry=str(concepts.path), evidence_version=evidence_version)
    cache = Path(config['cache']).parent / ('inci_coverage_' + root.name + '.sqlite')
    if cache.exists():
        raise FileExistsError(cache)
    derived_index.CACHE = cache
    output, control_results, replay_packets = {}, {}, []
    with ExitStack() as stack, rdBase.BlockLogs():
        runtime = Runtime(stack, config, permit)
        acquired = Acquisition(stack)
        for group in runtime.engines.values():
            attach_docs(group.stage_c.lookup, (d for d in documents.values()
                                              if d['relationship'] == 'EXACT_MOLECULAR_SPECIFICATION'))
        # Keep the 29 known positive controls as a separate fixture evaluation
        # stratum, and use the exact historical evidence in their saved packets.
        for i, item in enumerate(entries + controls, 1):
            key = item['key']
            old = packet(key)
            record = decode(old['source'])
            engine = runtime.engine(old['engine'])
            expected = baseline(key)
            assert record.revision.source_revision == item['revision']
            if key in acquisition:
                assert item['packet_sha256'] == sha(OLD / 'run/packets' / (key + '.json'))
                recheck, timing = acquired.acquire(record)
                assert digest(recheck) == acquisition[key]['result_digest'], key
                record, binding = bind_document(record, documents.get(key), acquired, recheck)
            else:
                binding, timing = {'assessment': 'ORIGINAL_POSITIVE_CONTROL'}, {}
            start = perf_counter()
            actual = engine.process(record, old['candidates'], old['total'])
            elapsed = perf_counter() - start
            exact = actual['status'] == 'RESOLVED_SUBSTANCE'
            if key in acquisition:
                assert expected['status'] == 'UNRESOLVED'
                if exact:
                    assert actual['search_complete'] and actual['current_mapping']
                    assert binding['assessment'] == 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH'
                    assert actual['qualification']['specificity']['inchikey'] == binding['graph_key']
                    assert actual['exact_alias'] is None
                output[key] = {'group': item['group'], 'before': expected['status'], 'after': actual['status'],
                               'previous_reasons': expected['qualification']['reasons'],
                               'source_assessment': scopes[key], 'correspondence': binding, 'result': actual,
                               'timing_seconds': {**timing, 'resolver_end_to_end': elapsed,
                                   'total_with_acquisition': elapsed + timing['acquisition_total'] + binding['seconds']}}
            else:
                assert exact and structure_signature(actual['qualification']['specificity']) == structure_signature(
                    expected['qualification']['specificity']), key
                assert actual['exact_alias'] == expected['exact_alias'], key
                control_results[key] = {'pass': True, 'source_revision': actual['source_revision'],
                                        'saved_status': expected['status'], 'new_status': actual['status'],
                                        'fixture_target': actual['substance_id'], 'alias': actual['exact_alias']}
            replay_packets.append((engine, record, old, actual))
            if i % 25 == 0 or key in documents:
                print('EVALUATED', i, key, actual['status'], binding['assessment'], actual['qualification']['reasons'], flush=True)
        checks, logical, _ = integrity(permit, concepts, meta, [r[3] for r in replay_packets])
        before_replay = {str(p): sha(p) for p in (permit.path, concepts.path, cache)}
        for engine, record, old, actual in replay_packets:
            again = engine.process(record, old['candidates'], old['total'])
            assert again['checkpoint_replay'] and digest(chemical_decision(actual)) == digest(chemical_decision(again))
        assert before_replay == {str(p): sha(p) for p in (permit.path, concepts.path, cache)}
    assert checks_before == {path: sha(path) for path in checks_before}
    write(root / 'results.json', {'records': output, 'controls': control_results,
          'source_documents': documents, 'cohort_sha256': sha(ROOT / 'cohort.json'),
          'evidence_version': evidence_version, 'code': frozen_code(), 'integrity': checks,
          'registry_logical_digest': logical, 'unchanged_replay_hashes': before_replay,
          'unchanged_prior_run_hashes': {str(p): v for p, v in checks_before.items()},
          'replayed': len(replay_packets), 'no_authoritative_writes': True})


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('phase', choices=['development', 'heldout'])
    evaluate(cli.parse_args().phase)
