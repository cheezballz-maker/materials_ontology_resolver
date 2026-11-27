"""Summarize source-first judgments and independently preserved engine results."""
from collections import Counter
from math import sqrt
from statistics import median
from .diagnostic import ROOT, read, write
from canonical_registry.identity_sufficiency.contract import structure_signature

LIMITED_SCOPE = {'PARTIAL_MOLECULAR', 'VARIABLE', 'BROAD_CLASS', 'BIOLOGICAL_COMPLEX', 'MIXTURE_PREPARATION'}
CAUSES = (
    'Legitimate non-discrete or underspecified referent',
    'Insufficient source evidence',
    'Recoverable evidence not acquired',
    'Source adapter deficiency',
    'Shared qualification deficiency',
    'Genuine OPSIN deficiency',
    'Conflicting chemical evidence',
    'Unsupported admission',
    'Other / uncertain',
)


def metrics(values):
    values = sorted(values)
    if not values:
        return {}
    return {'n': len(values), 'median': median(values),
            'p95': values[int(.95 * (len(values) - 1))], 'maximum': values[-1], 'total': sum(values)}


def principal(scope, reasons, result, result_summary, native, doc):
    conflicts = sorted(code for code in reasons if any(s in code for s in ('DISAGREE', 'CONFLICT', 'CONTRADICT')))
    factors = set(conflicts)
    if scope in LIMITED_SCOPE:
        factors.add('ORIGINAL_SCOPE_OR_IDENTITY_DIMENSION_LIMITS')
    if native:
        factors.add('CHEBI_HAS_QUALIFIED_NATIVE_GRAPH')
    if not doc:
        factors.add('NO_REVIEWED_INGREDIENT_DEFINITION_BINDING')
    if 'SOURCE_ATTESTED_NONDISCRETE_SCOPE' in reasons and scope == 'PARTIAL_MOLECULAR':
        factors.add('BROAD_SCOPE_REASON_OVERSTATES_SOURCE_FIRST_ASSESSMENT')
    if result_summary['after'] == 'RESOLVED_SUBSTANCE':
        return CAUSES[2], sorted(factors)
    if (result['qualification']['eligibility'] == 'CANDIDATE_READY'
            and result_summary['correspondence']['assessment'] == 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH'):
        return CAUSES[7], sorted(factors)
    if scope in LIMITED_SCOPE:
        return CAUSES[0], sorted(factors)
    if conflicts:
        return CAUSES[6], sorted(factors)
    if scope in {'DISCRETE', 'POTENTIALLY_DISCRETE'}:
        return CAUSES[1], sorted(factors)
    return CAUSES[8], sorted(factors)


def interval(count, n):
    p, z = count / n, 1.96
    midpoint = (p + z*z/(2*n))/(1+z*z/n)
    halfwidth = z * sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return [max(0, midpoint-halfwidth), min(1, midpoint+halfwidth)]


def main():
    dev = read(ROOT / 'development_corrected/results.json')
    test = read(ROOT / 'heldout/results.json')
    recovered, records, by_group, timing = {}, {}, {}, {}
    examples = read(ROOT / 'historical_operations.json')
    for phase, run in (('development', dev), ('heldout', test)):
        acquisition = read(ROOT / ('acquisition_' + phase + '.json'))
        for key, row in run['records'].items():
            group = row['group']
            detail = by_group.setdefault(group, Counter())
            timings = timing.setdefault(group, {})
            for name, value in row['timing_seconds'].items():
                timings.setdefault(name, []).append(value)
            for name, value in acquisition[key]['timing_seconds'].items():
                timings.setdefault('diagnostic_' + name, []).append(value)
            candidates = acquisition[key]['retrieval']['candidates']
            native = [c for c in candidates if c['qualification']['resolution_pathway'] == 'SUBSTANCE']
            qualified_nonformula = [c for c in native if any(r['channel'] != 'FORMULA' for r in c['routes'])]
            competing = {structure_signature(c['qualification']['specificity']) for c in qualified_nonformula}
            d = row['result']
            phase_documents = run['source_documents']
            scope = row['source_assessment']['scope']
            cause, secondary = principal(scope, row['previous_reasons'], d, row, native, phase_documents.get(key))
            link = row['correspondence']['assessment'] == 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH'
            detail.update({'n': 1, 'baseline_exact': int(row['before'] == 'RESOLVED_SUBSTANCE'),
                           'updated_exact': int(row['after'] == 'RESOLVED_SUBSTANCE'),
                           'scope:' + scope: 1, 'cause:' + cause: 1, 'retrieved': int(bool(candidates)),
                           'hit_count': len(candidates), 'qualified_native': int(bool(native)),
                           'qualified_native_nonformula': int(bool(qualified_nonformula)),
                           'multiple_nonformula_graphs': int(len(competing) > 1),
                           'truncated': int(acquisition[key]['retrieval']['truncated']),
                           'exact_documentary_binding': int(link),
                           'supported_and_admitted': int(row['after'] == 'RESOLVED_SUBSTANCE' and link),
                           'unsupported_mapping': int(row['after'] == 'RESOLVED_SUBSTANCE' and not link),
                           'evidence_limited_or_uncertain': int(row['after'] == 'UNRESOLVED' and cause != CAUSES[0]
                                                                 and cause != CAUSES[7])})
            for channel in {r['channel'] for c in candidates for r in c['routes']}:
                detail['retrieval_hit:' + channel] += 1
            if 'SOURCE_ATTESTED_NONDISCRETE_SCOPE' in row['previous_reasons']:
                detail['historical_nondiscrete_scope:' + scope] += 1
            if row['after'] == 'RESOLVED_SUBSTANCE':
                recovered[key] = {'group': group, 'designation': d['designation'],
                                  'baseline_reason_codes': row['previous_reasons'],
                                  'evidence': row['correspondence'], 'document': phase_documents[key],
                                  'identity_evidence_pathway': d['qualification']['evidence_pathway'],
                                  'admission': d['admission'], 'target': d['substance_id'],
                                  'canonical_matching': d['matching_status'], 'complete': d['search_complete'],
                                  'canonical_alias': d['exact_alias']}
            records[key] = {'designation': d['designation'], 'revision': d['source_revision'],
                            'group': group, 'source_scope': scope, 'principal': cause, 'secondary': secondary,
                            'historical_reasons': row['previous_reasons'], 'updated_eligibility': d['qualification']['eligibility'],
                            'updated_status': row['after'], 'documentary_path': row['correspondence'],
                            'historical_operation_flags': examples[key]['indicators']}
    assert len(records) == 300
    representative = by_group['development'] + by_group['heldout']
    write(ROOT / 'root_causes.json', {'records': records, 'samples': by_group,
          'representative': representative, 'targeted': by_group['targeted'],
          'interval_method': 'Descriptive Wilson sampling interval, conditional on triage labels, '
                             'from the 240 previously unresolved representative records. Not a classifier accuracy estimate.',
          'representative_scope_limited_fraction': representative['cause:' + CAUSES[0]] / 240,
          'representative_scope_limited_wilson95': interval(representative['cause:' + CAUSES[0]], 240),
          'cause_precedence': 'Confirmed recovery or downstream admission hold, then supported source-scope '
                              'limitation, explicit conflicts, insufficient source evidence and uncertainty. '
                              'A source mismatch is secondary if the original referent is independently non-discrete.'})
    write(ROOT / 'recovered_mappings.json', recovered)
    write(ROOT / 'performance.json', {'samples': {g: {k: metrics(v) for k, v in stages.items()}
                                                   for g, stages in timing.items()},
                                      'timing_definition': 'Per-record wall clocks, including warm-cache reuse. '
                                                           'Acquisition and binding are timed before the fixture transaction.'})
    print({k: dict(v) for k, v in by_group.items()})


if __name__ == '__main__':
    main()
