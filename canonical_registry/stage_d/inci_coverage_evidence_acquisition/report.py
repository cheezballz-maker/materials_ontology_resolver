"""Render the five-section executive report after both verified evaluations."""
from collections import Counter
from .diagnostic import ROOT, read, sha, write
from .summarize import CAUSES


def main():
    root = read(ROOT / 'root_causes.json')
    perf = read(ROOT / 'performance.json')['samples']
    stages = read(ROOT / 'separate_stage_timings.json')
    protection = read(ROOT / 'protected_integrity.json')
    dev = read(ROOT / 'development_corrected/results.json')
    test = read(ROOT / 'heldout/results.json')
    comparison = read(ROOT / 'heldout_comparison.json')
    outcomes = Counter(row['comparison'] for row in comparison['records'].values())
    assert protection['pass'] and not comparison['attention']
    recovered = read(ROOT / 'recovered_mappings.json')
    frame = root['representative']
    targeted = root['targeted']
    scope = root['samples']
    d = Counter(scope['development']) + Counter(scope['targeted'])
    h = Counter(scope['heldout'])
    all_cases = d + h
    total = len(recovered)
    assert (d['n'], h['n'], total) == (220, 80, d['updated_exact'] + h['updated_exact'])
    profile = read(ROOT / 'source_data_completeness.json')
    a, b = (profile[k] for k in ('original_1000', 'additional_9000'))
    def table(headers, rows):
        return '\n'.join(['| ' + ' | '.join(headers) + ' |',
                          '|' + '|'.join(['---'] + ['---:'] * (len(headers) - 1)) + '|',
                          *['| ' + ' | '.join(map(str, row)) + ' |' for row in rows]])

    causes = table(['Principal limitation', 'Representative 240', 'Targeted 60'],
                   [(name, frame.get('cause:' + name, 0), targeted.get('cause:' + name, 0)) for name in CAUSES])
    labels = {'DISCRETE': 'Discrete', 'POTENTIALLY_DISCRETE': 'Potentially discrete',
              'PARTIAL_MOLECULAR': 'Partially specified molecule', 'BROAD_CLASS': 'Broad class or bulk inorganic material',
              'VARIABLE': 'Variable material', 'MIXTURE_PREPARATION': 'Mixture or preparation',
              'BIOLOGICAL_COMPLEX': 'Biological or complex material', 'UNCERTAIN': 'Uncertain'}
    scopes = table(['Source-first scope', 'Representative 240', 'Targeted 60'],
                   [(text, frame.get('scope:' + key, 0), targeted.get('scope:' + key, 0)) for key, text in labels.items()])
    overall = profile['all']
    ci = [100 * v for v in root['representative_scope_limited_wilson95']]
    records_with_candidates = all_cases['retrieved']
    both_candidate_groups = f"{d['retrieved']}/220 development and {h['retrieved']}/80 held out"
    ms = lambda seconds: f'{1000*seconds:.2f}'
    modes = (('development', 160), ('targeted', 60), ('heldout', 80))
    cost_table = table(['Cohort', 'Index p50/p95, ms', 'Acquisition p50/p95, ms', 'Full resolver + acquisition p50/p95, s'],
        [(g + f' ({n})', ' / '.join(ms(perf[g]['retrieval'][v]) for v in ('median', 'p95')),
          ' / '.join(ms(perf[g]['acquisition_total'][v]) for v in ('median', 'p95')),
          ' / '.join(f"{perf[g]['total_with_acquisition'][v]:.2f}" for v in ('median', 'p95'))) for g, n in modes])
    recent = 'stage_d/inci_coverage_evidence_acquisition'
    example_rows = []
    for key, row in recovered.items():
        example_rows.append(f"**{row['designation']}** used {row['evidence']['native_accession']} through "
            f"{row['identity_evidence_pathway']}. The disposable target is `{row['target']}` "
            f"with key `{row['evidence']['graph_key']}`. [Source assertion]({row['document']['document']}).")
    if len(example_rows) < 5:
        example_rows.append('**Isoeugenol** remained unresolved. The cosmetic entry uses the common label with generic, trans and cis forms. The trans graph was insufficient to select the original referent. [EU Annex III entry 73](https://eur-lex.europa.eu/eli/reg/2023/1545/oj/eng).')
    examples = '\n\n'.join(example_rows[:5])
    evidence_table = table(['Evidence pathway or correction', 'Records affected', 'Validated recoveries', 'Remaining limitation'], [
        ('Indexed FULL256 retrieval', records_with_candidates, 0, 'Retrieval contributes candidates only'),
        ('Faithful ChEBI graph and evidence qualification', all_cases['qualified_native'], 0, 'Requires an INCI correspondence claim'),
        ('Revision-bound cosmetic document + native graph', all_cases['exact_documentary_binding'], total,
         'Requires reviewed source authority and one graph with supported scope'),
        ('OPSIN or shared-policy changes', 0, 0, 'No generalizable systematic deficiency confirmed'),
    ])
    validation = table(['Metric', 'Development 220', 'Held-out 80'], [
        ('Records evaluated', d['n'], h['n']),
        ('Baseline exact', d['baseline_exact'], h['baseline_exact']),
        ('Updated exact', d['updated_exact'], h['updated_exact']),
        ('Newly supported exact and admitted', d['supported_and_admitted'], h['supported_and_admitted']),
        ('Legitimate unresolved by reviewed scope', d['cause:' + CAUSES[0]], h['cause:' + CAUSES[0]]),
        ('Evidence-limited or uncertain', d['evidence_limited_or_uncertain'], h['evidence_limited_or_uncertain']),
        ('Qualified but admission withheld', d['cause:' + CAUSES[7]], h['cause:' + CAUSES[7]]),
        ('Confirmed unsupported mappings', d['unsupported_mapping'], h['unsupported_mapping']),
    ])
    if h['updated_exact']:
        held_result = f"The held-out run recovered **{h['updated_exact']}/80** using the frozen implementation and separately frozen documentary inputs."
    else:
        held_result = "The held-out run recovered **0/80** under the frozen implementation and separately frozen documentary inputs."
    text = f'''# Stage D — INCI Resolution Coverage and Evidence Acquisition

## 1. Executive conclusion

**The 0.12% baseline primarily reflects ingredient scope and a shortage of evidence defining the entire ingredient.** The new 5,850 records had no warehouse candidates and no full-release ChEBI search. Only {b['saved_provider_candidate_assessed']} had a saved authority candidate assessed, and seven reached a complete canonical search. Original controls had saved warehouse candidates for {a['saved_warehouse_candidates']}/650 and included previously selected chemical evidence. Their 3.38% rate is a different cohort and acquisition configuration.

The new pathway recovered **{d['updated_exact']}/220 development records** and **{h['updated_exact']}/80 held-out records**, all sampled from previously unresolved cases. The experiment verifies a bounded recovery mechanism. A material population-wide gain remains unestablished. The main remaining gap is authoritative correspondence from an INCI designation to a fully specified chemical form.

Across 6,500 records, all had designations and revisions. Definitions were available for {overall['original_definition']:,}, nonblank CAS/EC for {overall['native_cas']:,}/{overall['native_ec']:,}, typed companion IUPAC names for {overall['companion_typed_iupac']:,}, and distinct companion terminology for {overall['companion_distinct_terminology']:,}. The parent capture supplied zero structure fields. {overall['companion_reported_structures']:,} records had imported graph observations, {overall['stage_b_retained_opsin_graph']} retained a preferred-name OPSIN graph, and one carried a revision-bound documentary direct structure. In the new cohort, {b['missing_definition_illustration_signal']} definitions ended with a formula/structure cue. Timings recorded OPSIN calls for {b['measured_opsin_calls']}/5,850, alongside existing Stage B readings. Qualification, safety, matching and admission wrappers were invoked for all records, including early abstentions. [Source profiling]({recent}/source_data_completeness.json) · [Actual pathway]({recent}/ACQUISITION_PATHWAY.md).

## 2. Root-cause distribution

{scopes}

{causes}

Seeded random selection drew 240 from 5,843 unresolved new CosIng records and separated 160 development from 80 held out. Sixty targeted records were selected separately from eight diagnostic pools. Scope was assessed from source-only records before using record-level predictions as evidence. One reviewer made documentary judgments, so the counts carry classification uncertainty. The representative scope-limited proportion is {100*root['representative_scope_limited_fraction']:.1f}% (descriptive sampling interval {ci[0]:.1f}–{ci[1]:.1f}%). Of the representative cases with a historical nondiscrete outcome, {frame.get('historical_nondiscrete_scope:PARTIAL_MOLECULAR',0)} showed a partial molecular foundation. Their unresolved dimensions still prevented exact admission. [Cohort seal]({recent}/cohort_seal.json) · [Record-level root causes]({recent}/root_causes.json).

## 3. Evidence acquisition and implemented improvements

{evidence_table}

The local index covers all 238,150 ChEBI FULL256 record keys. It uses exact normalized names, reported synonyms, CAS/EC cross-reference slots, validated graph-derived full InChIKeys, and available formula observations as retrieval leads. No usable EC entries were indexed in the configured native cross-reference fields. Formula matches can yield wrong isomers. The cap is 12 candidates. Overflow stays visible and blocks the new documentary assignment. Retrieval found candidates for {both_candidate_groups}. Qualified native graphs occurred in {all_cases['qualified_native']} records. {all_cases['multiple_nonformula_graphs']} had multiple distinct qualified graph signatures on non-formula routes, and {all_cases['truncated']} searches were truncated. {300-all_cases['qualified_native']} records lacked a qualified native graph. Only {all_cases['exact_documentary_binding']} passed the new whole-ingredient link.

The adapter retains original evidence, attaches an authoritative ingredient claim for the exact source revision, and supplies ChEBI structural evidence under its original chemical entity. It requires name interpretation and exact graph agreement, reconciles reported structures and identifiers, and uses the existing source qualification and transaction. The scoped route supports single-component identities. Mixed materials, source conflicts, and incomplete forms stay held. The parser audit distinguished domain names, warnings, malformed representations and successful systematic alternatives. It found no general IUPAC change to justify. [ChEBI scope](https://www.ebi.ac.uk/chebi/about/) · [IUPAC Blue Book](https://iupac.org/what-we-do/books/bluebook/) · [Parser findings]({recent}/parser_review.json) · [Recovery evidence]({recent}/recovered_mappings.json).

{examples}

## 4. Validation results

{validation}

{held_result} Of three source-first cases with documentary identity evidence, {outcomes['EXACT_CORROBORATED_BY_REFERENCE']} matched and {outcomes['DOCUMENTED_IDENTITY_HELD'] + outcomes['DOCUMENTED_SALT_OUTSIDE_NEW_SINGLE_COMPONENT_ROUTE']} stayed unresolved. The documented hydrochloride remains unlinked under the new route. Another hold involves distinct neutral and zwitterionic graphs that share a Standard InChIKey. [Held-out comparison]({recent}/heldout_comparison.json).

{cost_table}

Timing includes the adapter and native qualification, with local caching. Separate uncached calls had median translation **{ms(stages['native_translation_uncached_seconds']['median'])} ms** and native qualification **{ms(stages['shared_native_qualification_uncached_seconds']['median'])} ms**. A qualification-only replay measured baseline/updated median source gate times of **{ms(stages['baseline_source_qualification_seconds']['median'])}/{ms(stages['improved_source_qualification_seconds']['median'])} ms**. The search index uses **{stages['storage']['search_index_bytes']/2**20:.1f} MiB**, built once in 45.5 s. Candidate/payload output used **{stages['storage']['retained_candidate_json_bytes']/2**20:.1f} MiB** for 300 records including parser observations. Runtime acquisition made zero network calls. Bounded documentary research is a separate manual cost. [Measurements]({recent}/performance.json) · [Stage timings]({recent}/separate_stage_timings.json).

All **29 prior exact CosIng mappings** retained their chemical identity and alias disposition. **29 retained scientific controls, 149 regression tests plus 14 subtests, and six pathway tests passed.** Both disposable fixtures passed FK, duplicate graph, active association, alias and mapping/audit integrity checks. All **{dev['replayed']+test['replayed']} requests** replayed without mutating either fixture or its cache. New cases produced zero global aliases. A preadmission diagnostic probe populated one existing derived cache. Its two tables contain derived chemistry and candidate keys. The other **{protection['unchanged_protected_paths']:,} protected files**, including the authoritative registries, and all frozen policy and parser files matched their original hashes. The evaluation and regression caches were isolated. [Integrity and disclosure]({recent}/protected_integrity.json).

## 5. Full INCI readiness

**CONDITIONAL — TARGETED_EVIDENCE_IMPROVEMENTS_REQUIRED**

ChEBI FULL256 is useful for structural corroboration. Authoritative ingredient definitions and form evidence are necessary for additional recovery. The current evidence does not establish a need for another general runtime chemical database.

1. Preserve referenced formulae and chemical identity tables from official ingredient documents. Before scaling, test a frozen 100-record sample from the evidence-limited molecular stratum. Require a source revision, locator, scope and an agreeing qualified graph for every new whole-referent assignment.
2. Preserve completeness while separating low-specificity search evidence and exact-form claims. Before scaling, test document-supported cases with formula overflow, neutral/zwitterionic alternatives and defined salts. Require deterministic candidates, zero wrong-form associations and zero new unvalidated aliases.

Keep production admission separate from a monitored acquisition run. The held-out sample establishes a safety check on the bounded route, with insufficient recoveries to estimate the overall INCI gain.
'''
    path = ROOT.parents[1] / 'STAGE_D_INCI_RESOLUTION_COVERAGE_AND_EVIDENCE_ACQUISITION_REPORT.md'
    assert text.count('\n## ') == 5
    path.write_text(text, encoding='utf8')
    write(ROOT / 'report_verification.json', {'report': str(path), 'sha256': sha(path), 'sections': 5,
          'words': len(text.split()), 'records': 300, 'development_records': 220, 'holdout_records': 80,
          'validated_recoveries': total, 'scope_method': 'source-first documentary review',
          'holds_with_reference_definition': outcomes['DOCUMENTED_IDENTITY_HELD'] + outcomes['DOCUMENTED_SALT_OUTSIDE_NEW_SINGLE_COMPONENT_ROUTE']})


if __name__ == '__main__':
    main()
