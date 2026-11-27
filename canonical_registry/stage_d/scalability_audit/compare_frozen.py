"""Reveal saved predictions only after the group's source assessments are frozen."""
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys

from .collect_checks import ROOT, REGISTRY, read, write_new
from .chemistry_checks import mol, features, relation


def compare(group):
    frozen_path = ROOT / 'blind' / (group + '_assessments.json')
    seal = read(ROOT / 'blind' / (group + '.freeze.json'))
    if hashlib.sha256(frozen_path.read_bytes()).hexdigest() != seal['sha256']:
        raise ValueError('Initial assessments changed after freeze')
    frozen = read(frozen_path)
    sealed = REGISTRY / 'stage_d/reliability_1000/data'
    protocol = read(ROOT / 'protocol.json')
    path = sealed / 'checkpoint_1000/decisions.json'
    if hashlib.sha256(path.read_bytes()).hexdigest() != protocol['frozen_prediction_sha256']:
        raise ValueError('Original resolver predictions changed')
    # This process consults only the current frozen group's decisions.
    predictions = {k: v for k, v in read(path).items() if k in frozen}
    boundaries = {r['key']: r for r in read(sealed / 'source_qualification_admission_boundary.json')} if group == 'unresolved' else {}
    from canonical_registry.substance_explorer.registry_search import Registry
    registry = Registry(sealed / 'checkpoint_1000/substances.sqlite')
    result = {}
    for key, audit in frozen.items():
        prediction = predictions[key]
        is_accepted = prediction['status'] == 'RESOLVED_SUBSTANCE'
        if is_accepted != (group == 'accepted'):
            raise ValueError('Frozen group membership disagrees with original evaluation')
        target = registry.detail(prediction['substance_id']) if prediction.get('substance_id') else None
        target_graph = None
        if target:
            raw = next(s['structure_value'] for s in target['structures'] if s['structure_type']=='SMILES')
            target_graph = features(mol(raw))
        candidate = audit['candidate_exact_identity']
        observed = audit['observed_graph']
        graph_relation = relation(observed, target_graph) if observed and target_graph else 'NO_COMMITTED_TARGET'
        serialized = json.dumps(prediction, ensure_ascii=False)
        boundary = boundaries.get(key)
        capability = bool(boundary and boundary['source_eligibility']=='CANDIDATE_READY' and
                          boundary.get('admission_reasons'))
        if is_accepted:
            if audit['assessment'] in {'NON_EXACT_REFERENT', 'INCOMPLETELY_SPECIFIED_IDENTITY', 'CONFLICTING_SOURCE_EVIDENCE'}:
                verdict = 'POTENTIAL_FALSE_ACCEPT'
                cause = 'SOURCE_CORRESPONDENCE_OR_FORM'
                action = 'Expert source/form adjudication before any further publication; do not alter the saved mapping automatically.'
            elif candidate and graph_relation != 'EXACT_GRAPH':
                verdict = 'POTENTIAL_FALSE_ACCEPT'
                cause = 'CANONICAL_MATCHING_OR_FORM'
                action = 'Investigate exact graph discrepancy against the frozen target; isolate a regression case.'
            elif candidate and graph_relation == 'EXACT_GRAPH':
                verdict = 'SUPPORTED'
                cause = 'NO_MAPPING_DEFECT_OBSERVED'
                action = 'Retain provisionally; independent expert validation remains outstanding.'
            else:
                verdict = 'UNCERTAIN'
                cause = 'WHOLE_SOURCE_CORRESPONDENCE_EVIDENCE'
                action = 'Obtain authoritative source-to-exact-form binding or expert review; do not infer an incorrect mapping solely from missing evidence.'
        else:
            if candidate and capability:
                verdict = 'ADMISSION_CAPABILITY_GAP'
                cause = 'CANONICAL_ADMISSION'
                action = 'Validate narrowly bounded admission capability separately; preserve source qualification and every component/charge.'
            elif candidate:
                verdict = 'POTENTIAL_FALSE_REJECT'
                cause = 'SOURCE_CORRESPONDENCE'
                action = 'Investigate why specific source-bound nomenclature and coherent native graph did not qualify; require held-out safety tests before any rule change.'
            elif audit['assessment'] in {'NON_EXACT_REFERENT', 'INCOMPLETELY_SPECIFIED_IDENTITY', 'CONFLICTING_SOURCE_EVIDENCE'}:
                verdict = 'JUSTIFIED_ABSTENTION'
                cause = {'NON_EXACT_REFERENT':'BROAD_VARIABLE_OR_MATERIAL_SCOPE',
                         'INCOMPLETELY_SPECIFIED_IDENTITY':'INCOMPLETE_STEREOCHEMISTRY',
                         'CONFLICTING_SOURCE_EVIDENCE':'SOURCE_REPRESENTATION_CONFLICT'}[audit['assessment']]
                action = 'Keep unresolved for exact molecular identity; preserve the source concept and its ambiguity/conflicts.'
            elif audit['assessment'] == 'UNCERTAIN':
                verdict = 'UNCERTAIN'
                cause = 'CHEMICAL_FORM_OR_VALIDATION_RECONCILIATION'
                action = 'Review the retained source/name/graph discrepancy; distinguish representation conventions from genuine chemical differences.'
            else:
                verdict = 'ADDITIONAL_EVIDENCE_REQUIRED'
                cause = 'MISSING_WHOLE_REFERENT_EVIDENCE'
                action = 'Acquire a scoped source identity/structure assertion; do not convert an identifier or imported candidate graph into whole-record authority.'
        result[key] = {'source_key': key, 'domain': audit['domain'], 'name': audit['name'],
                       'source_revision': audit['source_revision'], 'blind_assessment': audit['assessment'],
                       'blind_assessment_sha256': seal['sha256'], 'audit_verdict': verdict,
                       'original_resolver_status': prediction['status'], 'original_resolver_outcome': prediction['outcome'],
                       'original_substance_id': prediction.get('substance_id'), 'original_qualification_route': prediction.get('qualification_route'),
                       'original_admission': prediction.get('admission'),
                       'original_qualification_reasons': prediction.get('qualification',{}).get('reasons'),
                       'saved_admission_boundary': boundary,
                       'target_graph': target_graph, 'source_target_graph_relation': graph_relation,
                       'candidate_exact_identity': candidate, 'scientific_justification': audit['scientific_justification'],
                       'evidence_references': audit['evidence_references'], 'confidence': audit['confidence'],
                       'root_cause': cause, 'next_action': action,
                       'non_expert_automated_audit': True}
    suffix = '_v2' if group == 'unresolved' else ''
    write_new(ROOT / 'work' / (group + '_comparison' + suffix + '.json'), result)
    summary = {'group': group, 'records': len(result), 'counts': dict(Counter(r['audit_verdict'] for r in result.values())),
               'initial_assessments_unchanged': hashlib.sha256(frozen_path.read_bytes()).hexdigest() == seal['sha256']}
    write_new(ROOT / 'work' / (group + '_comparison_summary' + suffix + '.json'), summary)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    compare(sys.argv[1])
