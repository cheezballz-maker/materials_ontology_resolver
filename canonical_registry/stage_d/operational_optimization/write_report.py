"""Render the executive report only after all measured validation has passed."""
from statistics import median
from .baseline import ROOT,BASE
from .compare import load
from .run import atomic


def main():
    p=load(ROOT/'performance_comparison.json');a=p['original'];b=p['optimized']
    comparison=load(ROOT/'record_level_comparison.json');growth=load(ROOT/'registry_size_results.json')
    tests=load(ROOT/'regressions/summary.json');guard=load(ROOT/'integrity_verification.json')
    assert comparison['changed_chemical_decisions']==0 and tests['all_pass'] and guard['pass'] and growth['all_pass']
    assert load(ROOT/'failures/results.json')['pass']
    replay={arm:load(ROOT/'runs'/f'{arm}_full_1000/replay.json') for arm in ('original','optimized')}
    assert all(v['pass'] and v['records']==1000 for v in replay.values())
    for arm in (a,b):assert arm['counts']=={'RESOLVED_SUBSTANCE':204,'UNRESOLVED':796}
    def f(value):return f'{value:,.2f}'
    def reduction(before,after):return f'{100*(before-after)/before:.1f}% lower' if after<=before else f'{100*(after-before)/before:.1f}% higher'
    def metric(label,before,after,unit='s'):
        return f'| {label} | {f(before)} {unit} | {f(after)} {unit} | {reduction(before,after)} |'
    stages=lambda arm,label:arm['stages'][label]['inclusive_total']
    ops=[('Transaction-local canonical reads','Repeated canonical SELECTs after the same logical digest.','Reuse only rows from this snapshot construction; preserve fresh locking, digests and all checks.',
          'snapshot_database_read'),
         ('Immutable derived facts','Repeated descriptor/constitution SQLite reads.','Bounded checked JSON memory tier; exact input/version keys, copied results.','derived_cache_lookup'),
         ('Implementation fingerprint','Repeated source-file byte reads.','Reuse bytes/digests while file tokens agree; bind RDKit build and parser SHA.','derivation_version_fingerprint'),
         ('Advisory constitution rosters','Identical rewrites and accumulated snapshot rosters.','Check/reuse identical rosters; retain two per engine, with live-partition fallback.',None),
         ('Candidate route construction','Graph route maps built for graphless queries.','Defer graph maps until needed; keep names, identifiers and complete fallback.','candidate_index_construction')]
    findings=[]
    for component,problem,change,clock in ops:
        measured=(f"{f(stages(a,clock))} → {f(stages(b,clock))} s" if clock else
                  f"Derived file {a['derived_index_bytes']/1048576:.2f} → {b['derived_index_bytes']/1048576:.2f} MiB")
        findings.append(f'| {component} | {problem} | {change} | {measured} |')
    perf=[metric('Resolver initialization¹',a['cold_initialization_seconds'],b['cold_initialization_seconds']),
          metric('1,000-record processing',a['processing_seconds'],b['processing_seconds']),
          f"| Records/minute² | {f(a['records_per_minute'])} | {f(b['records_per_minute'])} | {100*(b['records_per_minute']/a['records_per_minute']-1):.1f}% higher |"]
    for state,label in [('RESOLVED_SUBSTANCE','exact'),('UNRESOLVED','unresolved')]:
        for stat,name in [('median','Median'),('p95','P95')]:
            perf.append(metric(f'{name} {label} transaction',a['transactions'][state][stat],b['transactions'][state][stat]))
    for label,key in [('Registry inventory','inventory_seconds'),('Complete matcher (inclusive)','complete_matching_seconds'),
                     ('Exact chemical comparison','chemical_comparison_seconds'),
                      ('Integrity/snapshot, excluding inventory','integrity_snapshot_excluding_inventory_seconds')]:
        perf.append(metric(label,a[key],b[key]))
    perf.append(metric('Peak process-tree RSS',a['resources']['peak_process_tree_rss']/1048576,b['resources']['peak_process_tree_rss']/1048576,'MiB'))
    size_rows=[]
    for row in growth['rows']:
        med=lambda kind:row['operations'][kind]['median']
        size_rows.append(f"| {row['initial_canonical_ids']:,} | {f(row['cold_inventory_plus_match_seconds'])} | {f(row['warm_inventory_plus_match']['median'])} | {f(med('creation'))} / {f(med('reuse'))} / {f(med('unresolved'))} | {row['resource']['peak_process_tree_rss']/1048576:.0f} |")
    original_reps=[r['processing_seconds'] for r in p['repeated_24_record_experiments']['original']]
    optimized_reps=[r['processing_seconds'] for r in p['repeated_24_record_experiments']['optimized']]
    times=lambda values:', '.join(f'{v:.1f}' for v in values)
    anatomy=[]
    for arm in ('original','optimized'):
        data=load(ROOT/'anomalies'/arm/'results.json');observations=data['observations']
        argon=[r for r in observations if r['case']=='argon(0)'];doc=[r for r in observations if r['case']=='docosane']
        anatomy.append({'arm':arm,'argon_cold_seconds':argon[0]['seconds'],
            'argon_warm_seconds':[r['seconds'] for r in argon[1:]],
            'argon_cold_comparison_seconds':argon[0]['stages']['matching_chemical_comparison']['inclusive'],
            'docosane_seconds':[r['seconds'] for r in doc]})
    matched_anomalies={arm:[{'key':r['key'],'seconds':r['process_seconds'],
        'python_cpu_seconds':r['process_cpu_seconds'],'non_cpu_wall_seconds':r['non_cpu_wall_seconds'],
        'comparison_seconds':r['stages'].get('matching_chemical_comparison',{}).get('inclusive'),
        'lock_seconds':r['stages'].get('sql_lock_acquisition',{}).get('inclusive'),
        'commit_seconds':r['stages'].get('sql_commit',{}).get('inclusive')}
        for r in load(ROOT/'runs'/f'{arm}_full_1000/measurements.json') if r['key'] in ('CHEBI:49474','CIC_00029493')]
        for arm in ('original','optimized')}
    atomic(ROOT/'anomaly_analysis.json',{'measurements':anatomy,'full_matched_cohort_observations':matched_anomalies,'historical_root_cause':'NOT_ESTABLISHED',
        'observed_cold_argon_cost':'Cold candidate characterization/indexing dominates the total; the historical 44.93-second comparison was not reproduced.',
        'operational_failure_controls':'failures/results.json','historical_docosane_pause_reproduced':False})
    tail=lambda arm,state:f"{arm['transactions'][state]['p99']:.2f}"
    resources=lambda arm:'/'.join(f"{arm['resources'][k]/1048576:.0f}" for k in ['peak_python_rss','peak_java_rss','peak_process_tree_rss'])
    body=f'''# Stage D — Operational Scalability Optimization

## 1. Executive conclusion

The four changed matching-infrastructure modules reduce repeated canonical reads, deterministic characterization I/O, implementation fingerprinting and unnecessary index work. Controlled 1,000-record processing fell from **{a['processing_seconds']:,.1f} to {b['processing_seconds']:,.1f} seconds ({100*(1-b['processing_seconds']/a['processing_seconds']):.1f}% lower)**. All 1,000 record-level chemical outcomes and committed targets match both the newly measured original and the latest validated 204-mapping reference. All five canonical tables are identical across those fixtures.

**CONDITIONAL — OPERATIONAL_ISSUES_REMAIN.** Engineering behavior is verified through a 10,000-identity disposable registry; cold locked initialization and growing audit volume still constrain unattended integration. Ontology v0.8.0, the pinned enhanced OPSIN artifact, chemical policy and authoritative registries are unchanged. No MCP implementation, 10,000-source experiment or full INCI canonicalization was performed.

## 2. Bottlenecks and implemented optimizations

| Component | Demonstrated bottleneck | Implemented change | Measured component cost |
|---|---|---|---|
{chr(10).join(findings)}

These are combined-intervention measurements, not isolated causal ablations. Row reuse eliminates duplicate queries but its local projection/read clock increased; no isolated latency gain is established for that change. Complete matching was already selective; its chemical comparator was retained. No canonical inventory, presence/absence, admission or association decision is cached across transactions. Full/partial SQLite integrity checks, foreign-key checks, final digests, write locks and atomic audit/checkpoint publication retain their existing frequencies. [Changes, invariants and limitations](stage_d/operational_optimization/implementation_records.json); [source diffs](stage_d/operational_optimization/implementation_diffs/).

## 3. Performance results

Both arms used fresh processes, identical sealed 650 CosIng/350 ChEBI inputs, identical 562-identity starting content and empty caches inside the permitted managed directory. Runs were sequential on the same Windows/Python/RDKit host. OS cache and ambient OneDrive/host activity were uncontrolled. Historical 1,459.4/3,140.6-second observations are excluded: their conditions differ, and the prior conformance harness silently used an invalid derived-cache location. [Methods and hardware](stage_d/operational_optimization/METHODS.md).

| Measurement | Original | Optimized | Observed change |
|---|---:|---:|---:|
{chr(10).join(perf)}

¹ Source loading plus resolver construction after imports/preflight/cloning/cache verification. ² Engine processing only; source translation, checkpoints and initialization are separate. Transaction statistics use the actual service clock (204 exact/796 unresolved), not whole-record timing. Snapshot cost subtracts nested inventory; other stage columns overlap and are not additive. P99 exact: {tail(a,'RESOLVED_SUBSTANCE')} → {tail(b,'RESOLVED_SUBSTANCE')} s; unresolved: {tail(a,'UNRESOLVED')} → {tail(b,'UNRESOLVED')} s. Measured post-setup wall: {a['wall_after_clone_seconds']:.1f} → {b['wall_after_clone_seconds']:.1f} s, including checkpoints ({a['checkpoint_verification_seconds']:.1f} → {b['checkpoint_verification_seconds']:.1f} s).

Three identical 24-record processing repeats: **{times(original_reps)} → {times(optimized_reps)} s**; median {median(original_reps):.1f} → {median(optimized_reps):.1f} s. Each preserved 16 exact/8 unresolved results. Full-cohort measurements have one run per arm; these are instrumented observations, not production throughput guarantees. Peak Python/JVM/tree RSS: {resources(a)} → {resources(b)} MiB; peaks are not additive. Registry/derived file storage: {a['registry_bytes']/1048576:.2f}/{a['derived_index_bytes']/1048576:.2f} → {b['registry_bytes']/1048576:.2f}/{b['derived_index_bytes']/1048576:.2f} MiB. [Raw runs and comparison](stage_d/operational_optimization/performance_comparison.json).

| Starting identities | Cold locked inventory + match (s) | Warm median (s) | Creation / reuse / unresolved medians (s) | Peak tree MiB |
|---:|---:|---:|---:|---:|
{chr(10).join(size_rows)}

Size fixtures add policy/official-InChI-validated **synthetic finite molecules**, not real source identities. Each then executes three actual creation, reuse and abstention probes; final size is starting size +3. Warm medians have n=3, so no p95/p99 claims. The 10,000-ID registry/derived files were {growth['rows'][-1]['registry_bytes']/1048576:.2f}/{growth['rows'][-1]['derived_index_bytes']/1048576:.2f} MiB; Python/JVM peaks were {growth['rows'][-1]['resource']['peak_python_rss']/1048576:.0f}/{growth['rows'][-1]['resource']['peak_java_rss']/1048576:.0f} MiB. [Per-size clocks, maxima, I/O, storage and integrity](stage_d/operational_optimization/registry_size_results.json). This is not a completed 10,000-source resolution experiment.

## 4. Correctness and integrity

| Metric | Baseline | Optimized |
|---|---:|---:|
| Exact mappings (CosIng / ChEBI) | 204 (22 / 182) | 204 (22 / 182) |
| Unresolved | 796 | 796 |
| New identities / existing reuse | 194 / 10 | 194 / 10 |
| Cross-domain reuse / exact aliases | 9 / 21 | 9 / 21 |
| Initial → final identities | 562 → 756 | 562 → 756 |
| Changed chemical decisions / duplicate identities | 0 / 0 | 0 / 0 |
| Regression results | Previously passed | 244 core + 1,617 retained + 19 new: all passed |
| Integrity / 1,000-checkpoint replay | Passed | Passed; replay changed no fixture/cache bytes |

[Every-record comparison](stage_d/operational_optimization/record_level_comparison.json) covers qualification, full graph/fixed-H identity, committed target, admission, association, aliases, forms and abstention reasons. Committed current revisions/aliases are checked against the actual databases. Checkpoints verify canonical graph uniqueness, source associations, aliases, foreign keys, historical audit payloads and RDF publication. Test totals include subtests; the additional core round-trip case and the corrected pre-transaction crash-harness attempt are [documented](stage_d/operational_optimization/harness_corrections.json). These ancestry-related source controls do not independently certify real-world chemical accuracy.

Actual process death with a populated hot rollback journal restored all checked tables; retry created once. A bounded lock timeout produced an operational failure with no committed receipt; retry reused the identity. Concurrent duplicate admission, changed graphs, rollback, corrupt/advisory caches, complete retrieval and restart tests passed. [Failure controls](stage_d/operational_optimization/failures/results.json); [regression results](stage_d/operational_optimization/regressions/summary.json).

Historical DOCOSANE's 885-second pause did not recur: optimized creation/rollback probes were {min(anatomy[1]['docosane_seconds']):.2f}–{max(anatomy[1]['docosane_seconds']):.2f} s. Actual argon is **CHEBI:49474**; optimized cold total was {anatomy[1]['argon_cold_seconds']:.2f} s, with comparison {anatomy[1]['argon_cold_comparison_seconds']:.2f} s; warm totals were {times(anatomy[1]['argon_warm_seconds'])} s. Historical 44.93-second comparison and the DOCOSANE root cause remain unconfirmed. [Anomaly evidence](stage_d/operational_optimization/anomaly_analysis.json). [Final integrity seal](stage_d/operational_optimization/integrity_verification.json) verifies 5,594 protected paths, 130 chemical-policy modules and the unchanged parser/ontology; authoritative changes: **0**.

## 5. Scalability recommendation

**CONDITIONAL — OPERATIONAL_ISSUES_REMAIN**

1. The 10,000-ID cold locked inventory/match took {growth['rows'][-1]['cold_inventory_plus_match_seconds']:.1f} seconds. Warm-up, queued access and a supervised whole-record deadline need validation before unattended MCP use. Existing 10-second bridge/60-second database limits and tested rollback/recovery remain; no preemptive whole-record comparison timeout was added.
2. Inventory/digests and transaction integrity still scan live data/history. Size fixtures retain the seed's history plus nine probes, not the audit volume of 10,000 incoming source decisions. Long-lived audit growth and tail latency need measurement during the next controlled scaling milestone.

The measured 10,000-ID footprint and warm costs support further monitored scaling. They establish neither a 30,000-INCI runtime nor production readiness. Keep the single-writer, bounded, checkpointed workflow and immutable-worker/restart cache contract; do not weaken identity or integrity checks to meet throughput targets.
'''
    report=BASE/'STAGE_D_OPERATIONAL_SCALABILITY_OPTIMIZATION_REPORT.md'
    report.write_text(body,encoding='utf8')
    print(report,'WORDS',len(body.split()),flush=True)

if __name__=='__main__':main()
