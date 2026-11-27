"""Repeat local acquisition with separate timing of existing native adapter and gate."""
from collections import defaultdict
from contextlib import ExitStack
from time import perf_counter

from rdkit import rdBase
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from canonical_registry.stage_d.sustained_scalability_10000.inputs import Runtime
from .acquisition import Acquisition
from .correspondence import bind_document
from .diagnostic import OLD, ROOT, packet, read, write
from .evaluate import attach_docs
from .summarize import metrics


def main():
    assert (ROOT / 'heldout/results.json').exists(), 'MEASURE_ONLY_AFTER_HELDOUT_REFERENCE_AND_OUTCOMES_FROZEN'
    manifest = read(ROOT / 'cohort.json')['entries']
    previous = read(ROOT / 'acquisition_development.json') | read(ROOT / 'acquisition_heldout.json')
    dev = read(ROOT / 'development_corrected/results.json')
    test = read(ROOT / 'heldout/results.json')
    observed = dev['records'] | test['records']
    docs = dev['source_documents'] | test['source_documents']
    result = {}
    started = perf_counter()
    with ExitStack() as stack, rdBase.BlockLogs():
        acquisition = Acquisition(stack)
        startup = perf_counter() - started
        permit, concepts, _ = fixture.open_fixture(ROOT / 'heldout/fixture')
        config = read(OLD / 'run/config.json')
        config['concept_registry'] = str(concepts.path)
        runtime = Runtime(stack, config, permit)
        adapter_translate = acquisition.adapter.translate
        evaluator_evaluate = acquisition.evaluator.evaluate
        times = defaultdict(list)

        def logged(method, stage):
            def call(*args, **kw):
                start = perf_counter()
                try:
                    return method(*args, **kw)
                finally:
                    times[stage].append(perf_counter() - start)
            return call

        acquisition.adapter.translate = logged(adapter_translate, 'native_translation')
        acquisition.evaluator.evaluate = logged(evaluator_evaluate, 'shared_native_qualification')
        for row in manifest:
            times.clear()
            key = row['key']
            old = packet(key)
            record = decode(old['source'])
            retrieved, timing = acquisition.acquire(record)
            assert digest(retrieved) == previous[key]['result_digest'], key
            lookup = runtime.engine(old['engine']).stage_c.lookup
            start = perf_counter()
            baseline, _, _ = lookup.evaluate(record.referent, old['candidates'], old['total'])
            timing['baseline_source_qualification'] = perf_counter() - start
            assert baseline['reasons'] == observed[key]['previous_reasons'], key
            updated, _ = bind_document(record, docs.get(key), acquisition, retrieved)
            original_documents = lookup.scope_documents
            try:
                document = docs.get(key)
                if document and document['relationship'] == 'EXACT_MOLECULAR_SPECIFICATION':
                    attach_docs(lookup, [document])
                start = perf_counter()
                improved, _, _ = lookup.evaluate(updated.referent, old['candidates'], old['total'])
                timing['improved_source_qualification'] = perf_counter() - start
            finally:
                lookup.scope_documents = original_documents
            assert improved['reasons'] == observed[key]['result']['qualification']['reasons'], key
            result[key] = {'group': row['group'], 'matches': len(retrieved['candidates']),
                           'timings': timing, 'measured_stage_calls': dict(times)}
    write(ROOT / 'separate_stage_timings.json', {'records': result, 'index_and_tool_readiness_seconds': startup,
          'native_translation_uncached_seconds': metrics([s for r in result.values()
              for s in r['measured_stage_calls'].get('native_translation', [])]),
          'shared_native_qualification_uncached_seconds': metrics([s for r in result.values()
              for s in r['measured_stage_calls'].get('shared_native_qualification', [])]),
          'baseline_source_qualification_seconds': metrics([r['timings']['baseline_source_qualification']
                                                            for r in result.values()]),
          'improved_source_qualification_seconds': metrics([r['timings']['improved_source_qualification']
                                                            for r in result.values()]),
          'network_calls': 0, 'storage': {'search_index_bytes': (ROOT / 'chebi_full256_search.sqlite').stat().st_size,
              'retained_candidate_json_bytes': sum((ROOT / ('acquisition_' + phase + '.json')).stat().st_size
                                                   for phase in ('development', 'heldout'))},
          'reproduced_retrieval_and_translation_records': len(result),
          'method': 'Post-evaluation repeat of same indexed terms, candidate IDs, native revision, graph and decision. '
                    'Timed call subsets exclude per-record cache hits by construction.'})


if __name__ == '__main__':
    main()
