"""Investigate source terms and translate shortlisted native records with existing tools."""
import argparse
from contextlib import closing, ExitStack
from functools import lru_cache
import re
from tempfile import TemporaryDirectory
from time import perf_counter

from rdkit import rdBase
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Evaluator, digest
from canonical_registry.providers import Bridge
from canonical_registry.stage_d.chebi_full.adapter import Adapter
from canonical_registry.stage_d.chebi_full.reader import Reader
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from .chebi_candidates import CandidateIndex, normalize
from .diagnostic import ROOT, packet, read, write


def open_bridge(stack):
    bridge = Bridge(build_directory=stack.enter_context(TemporaryDirectory(dir=ROOT)))
    stack.callback(bridge.close)
    request = bridge.request

    def checked(*args, **kwargs):
        response = request(*args, **kwargs)
        if response[0] == 'ERROR' and len(response) < 4:
            raise OSError('CHEMISTRY_TOOL_TRANSPORT_FAILURE: ' + str(response[2]))
        return response

    bridge.request = checked
    return bridge


def source_terms(record):
    source = record.referent
    terms = {('NAME', normalize(source.evidence.designation))}
    for namespace in ('CAS', 'EC'):
        terms.update((namespace, v) for v in source.identifiers.get(namespace, ()) if v)
    for claim in source.evidence.claims:
        if not claim.value or len(claim.value) > 1200:
            continue
        if claim.kind == 'REPORTED_NAME' and len(claim.value) <= 350:
            terms.add(('NAME', normalize(claim.value)))
        elif claim.kind in {'SMILES', 'INCHI'}:
            try:
                graph = describe(claim.value, claim.kind.lower())
            except (ValueError, RuntimeError):
                continue
            terms.add(('INCHIKEY', graph['inchikey']))
        elif claim.kind == 'FORMULA' and re.fullmatch(r'(?:[A-Z][a-z]?\d*)+(?:[+-]\d*)?', claim.value):
            terms.add(('FORMULA', claim.value))
        elif claim.kind == 'DEFINITION' and re.fullmatch(r'(?:[A-Z][a-z]?\d*)+',
                claim.value.strip()):
            terms.add(('FORMULA', claim.value.strip()))
    return terms


class Acquisition:
    def __init__(self, stack):
        self.bridge = open_bridge(stack)
        self.index = stack.enter_context(closing(CandidateIndex()))
        self.adapter = Adapter(stack.enter_context(Reader()), self.bridge.opsin)
        self.evaluator = Evaluator(self.bridge.official)

    @lru_cache(maxsize=512)
    def interpreted(self, accession):
        translation = self.adapter.translate(accession)
        decision = self.evaluator.evaluate(translation.source.referent.evidence)
        return translation, decision

    def acquire(self, record):
        start = perf_counter()
        terms = source_terms(record)
        t = perf_counter()
        result = self.index.retrieve(terms)
        retrieval = perf_counter() - t
        translated = 0.
        for item in result['candidates']:
            t = perf_counter()
            native, decision = self.interpreted(item['accession'])
            translated += perf_counter() - t
            referent = native.source.referent
            item.update(native_revision=native.source.revision.source_revision,
                        release_packet_revision=native.source.revision.payload['native_source']['revision'],
                        designation=referent.evidence.designation, identifiers=referent.identifiers,
                        lifecycle=native.source.revision.payload['native_source']['lifecycle'],
                        native_holds=native.analysis['holds'], native_binding=native.analysis['binding'],
                        qualification={k: decision[k] for k in ('eligibility', 'resolution_pathway', 'reasons',
                                                                 'specificity', 'supporting_claim_ids')})
        return result, {'term_preparation': perf_counter() - start - retrieval - translated,
                        'retrieval': retrieval, 'translation_and_native_qualification': translated,
                        'acquisition_total': perf_counter() - start}


def inspect(group_names):
    entries = read(ROOT / 'cohort.json')['entries']
    selected = [item for item in entries if item['group'] in group_names]
    labels = {}
    for group in group_names:
        labels.update(read(ROOT / ('scope_' + group + '.json'))['records'])
    with ExitStack() as stack, rdBase.BlockLogs():
        acquirer = Acquisition(stack)
        results = {}
        for i, row in enumerate(selected, 1):
            key = row['key']
            source = decode(packet(key)['source'])
            assert source.revision.source_revision == row['revision'] == labels[key]['revision']
            result, timings = acquirer.acquire(source)
            parser = []
            names = [('INCI_DESIGNATION_DIAGNOSTIC', source.referent.evidence.designation)]
            names.extend(('REPORTED_IUPAC', c.value) for c in source.referent.evidence.claims
                         if c.kind == 'REPORTED_NAME' and c.namespace == 'IUPAC')
            for role, name in dict.fromkeys(names):
                if len(name) <= 350:
                    parsed = acquirer.bridge.opsin(name)
                    graph = None
                    if parsed.get('status') == 'SUCCESS':
                        try:
                            graph = describe(parsed['smiles'])
                        except (ValueError, RuntimeError):
                            pass
                    parser.append({'role': role, 'original': name, 'parser': parsed, 'strict_graph': graph,
                                   'issue': 'NAME_INTERPRETATION_ONLY' if graph else 'UNPARSED_OR_INVALID_GRAPH'})
            results[key] = {'group': row['group'], 'source_revision': row['revision'], 'retrieval': result,
                            'timing_seconds': timings, 'parser_checks': parser, 'result_digest': digest(result)}
            if i % 25 == 0:
                print('ACQUISITION', i, len(selected), flush=True)
    suffix = 'development' if set(group_names) == {'development', 'targeted'} else 'heldout'
    write(ROOT / ('acquisition_' + suffix + '.json'), results)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('phase', choices=['development', 'heldout'])
    args = p.parse_args()
    inspect(['development', 'targeted'] if args.phase == 'development' else ['heldout'])
