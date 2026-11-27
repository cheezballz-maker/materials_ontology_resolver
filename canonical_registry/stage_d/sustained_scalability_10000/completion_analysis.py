"""Clarify audit coverage, abstention reasons and actual supervisor events."""
from collections import Counter, defaultdict
import json
from .baseline import ROOT, read, atomic
from .run import keyfile
from canonical_registry.identity_sufficiency.contract import digest


GROUPS = {
    'broad_or_variable_scope': {'SOURCE_ATTESTED_NONDISCRETE_SCOPE', 'SOURCE_ATTESTED_VARIABLE_OR_NONDISCRETE_SCOPE',
        'CHEBI_PARTIAL_OR_VARIABLE_STRUCTURE', 'STRUCTURAL_SCOPE_UNSUPPORTED', 'UNSUPPORTED_MOLECULAR_SCOPE'},
    'composition_or_whole_form_not_established': {'CHEBI_NATIVE_FIXED_COMPOSITION_UNCONFIRMED',
        'CHEBI_FIXED_WHOLE_FORM_SPECIFICATION_UNESTABLISHED', 'SOURCE_WHOLE_BRANCH_SPECIFICATION_MISSING',
        'EXACT_FORM_UNSUPPORTED_BY_SOURCE'},
    'source_scope_review': {'SOURCE_DEFINITION_SCOPE_REQUIRES_REVIEW', 'SOURCE_DEFINITION_SCOPE_CONFLICT'},
    'name_interpretation_not_established': {'OPSIN_NAME_NOT_ESTABLISHED'},
    'insufficient_source_correspondence': {'WHOLE_REFERENT_BINDING_UNESTABLISHED',
        'AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING', 'WHOLE_REFERENT_GRAPH_UNESTABLISHED',
        'CANDIDATE_OR_EXISTING_FORM_CHECK_UNRESOLVED'},
    'no_qualifying_evidence_path_or_missing_prior_evidence': {'NO_SUFFICIENT_EVIDENCE_PATH',
        'STAGE_B_PROCESSING_INCOMPLETE'},
    'bounded_authority_candidate_retrieval': {'AUTHORITY_CANDIDATE_RETRIEVAL_TRUNCATED'},
    'unspecified_or_unconfirmed_dimensions': {'UNSPECIFIED_STEREO_NOT_SOURCE_DEFINED', 'MOLECULAR_NAME_UNDERSPECIFIED',
        'CHEBI_NATIVE_CHARGE_UNCONFIRMED', 'STEREO_COMPARISON_INCOMPLETE',
        'MOLECULAR_FORMULA_COMPARISON_INCOMPLETE', 'SOURCE_IDENTIFIER_SCOPE_AMBIGUOUS'},
    'reported_structure_not_validated': {'CHEBI_NATIVE_STRUCTURE_INVALID', 'INVALID_REPORTED_GRAPH',
        'TYPED_STRUCTURE_NOT_VALIDATED'},
    'official_validation_unconfirmed_or_warning': {'OFFICIAL_INCHI_UNCONFIRMED', 'INCHI_WARNING_REQUIRES_REVIEW'},
}


def main():
    assert read(ROOT / 'resume_status.json')['pass']
    manifest = read(ROOT / 'cohort/manifest.json')
    domain = {s['key']: s['domain'] for s in manifest['selection']}
    selection = read(ROOT / 'checkpoints/10000/audit_selection.json')
    documentary = read(ROOT / 'checkpoints/10000/documentary_audit.json')
    categories = defaultdict(Counter)
    eligibilities = defaultdict(Counter)
    withheld = {}
    actual_timeout_codes = Counter()
    for spec in manifest['selection']:
        key, source = spec['key'], spec['domain']
        row = read(ROOT / 'run/decisions' / keyfile(key))
        q = row['qualification']
        eligibilities[source][q['eligibility']] += 1
        if row['status'] != 'UNRESOLVED':
            continue
        codes = set(q['reasons'])
        for category, members in GROUPS.items():
            if codes & members:
                categories[source][category] += 1
        if any(any(s in code for s in ('CONFLICT', 'DISAGREE', 'CONTRADICT', 'COMPETING')) for code in codes):
            categories[source]['representation_identifier_or_claim_conflict'] += 1
        if q['eligibility'] == 'CANDIDATE_READY':
            categories[source]['qualified_but_canonical_admission_withheld'] += 1
            withheld[key] = {'designation': row['designation'], 'matching_status': row['matching_status'],
                'admission': row['admission'], 'candidate_diagnostics': row['candidate_diagnostics'],
                'qualification_reasons': q['reasons']}
        actual_timeout_codes.update(code for code in codes if 'TIMEOUT' in code or 'TIMED_OUT' in code)
    atomic(ROOT / 'analysis/abstention_categories.json', {
        'nonexclusive_categories': {s: dict(c) for s, c in categories.items()},
        'rule_code_mapping': {k: sorted(v) for k, v in GROUPS.items()},
        'eligibilities': {s: dict(c) for s, c in eligibilities.items()},
        'qualified_but_withheld': withheld, 'current_reason_codes_containing_timeout': dict(actual_timeout_codes),
        'limits': 'Categories overlap. No qualifying path does not identify a particular unavailable provider. '
                  'OPSIN_NAME_NOT_ESTABLISHED is not a proven parser defect. Prior Stage B incompleteness '
                  'is missing historical evidence, not a runtime failure in this experiment.'})
    # Every accepted case was already documentarily assessed. Make a reproducible
    # ordinary subset explicit without treating native label non-promotion as a
    # demonstrated disagreement or changing any frozen assessment.
    ordinary = defaultdict(list)
    for key, assessment in documentary['assessments'].items():
        if assessment['status'] != 'RESOLVED_SUBSTANCE':
            continue
        flags = set(selection['all_flagged'].get(key, [])) - {'DOMAIN_AND_SYSTEMATIC_DESIGNATION_DIFFER'}
        comparison = assessment['source_correspondence'].get('systematic_designation_comparison')
        if not flags and comparison in (None, 'EXACT'):
            ordinary[domain[key]].append(key)
    seed = 'sustained-ordinary-accepted-target-v1'
    targets = {}
    for source in ('CosIng', 'ChEBI'):
        keys = sorted(ordinary[source], key=lambda key: digest([seed, source, key]))[:100]
        assert all(key in documentary['assessments'] for key in keys)
        targets[source] = {'available': len(ordinary[source]), 'selected': keys, 'n': len(keys),
            'first_assessments_preserved': True,
            'unresolved_n': selection['ordinary_samples'][source + '/UNRESOLVED']['n']}
    atomic(ROOT / 'analysis/ordinary_audit_targets.json', {'seed': seed, 'targets': targets,
        'method': 'Seeded subset of already frozen all-accepted documentary assessments. Excludes charge, '
                  'stereo, isotope, components, complex graphs, cross-domain reuse and actual non-exact '
                  'designation comparisons. Native-label alias ineligibility alone is not a demonstrated '
                  'nomenclature conflict. No original risk flag or chemical judgment was edited.',
        'timing': 'Summary subset selected after all accepted assessments were frozen; not blinded adjudication.'})
    events = Counter()
    completed = set()
    starts = []
    with (ROOT / 'run/execution.jsonl').open(encoding='utf8') as journal:
        for line in journal:
            row = json.loads(line)
            events[row['event']] += 1
            if row['event'] == 'REQUEST_COMPLETED':
                completed.add(row['key'])
            if row['event'] == 'INITIALIZATION_STARTED':
                starts.append(row)
    assert len(completed) == 10000
    atomic(ROOT / 'analysis/execution_events.json', {'event_counts': dict(events),
        'unique_completed_source_requests': len(completed), 'worker_initializations': len(starts),
        'unplanned_driver_publication_interruptions': 1, 'verified_driver_continuations': 1,
        'actual_source_request_retry_events': events['REQUEST_RETRY'],
        'actual_record_operational_failure_events': events['OPERATIONAL_FAILURE'],
        'planned_official_checkpoint_restarts': 5, 'additional_recovery_audit_worker_initializations': 1,
        'scope': 'Actual experiment journal only; excludes synthetic recovery controls.'})
    print({'ordinary_accepted_targets': {s: v['n'] for s, v in targets.items()},
           'event_counts': dict(events), 'timeout_reason_codes': dict(actual_timeout_codes)})


if __name__ == '__main__':
    main()
