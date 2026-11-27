"""Render the six-section executive report from completed, verified artifacts."""
from pathlib import Path
from .baseline import ROOT, BASE, read, atomic, sha
from .run import CHECKPOINTS


def main():
    a = read(ROOT / 'analysis/aggregate_results.json')
    storage = read(ROOT / 'analysis/storage_results.json')
    held = read(ROOT / 'analysis/held_and_competing_source_audit/results.json')
    target = read(ROOT / 'analysis/ordinary_audit_targets.json')
    events = read(ROOT / 'analysis/execution_events.json')
    forecast = read(ROOT / 'analysis/full_inci_planning_scenarios.json')
    protected = read(ROOT / 'protected_integrity.json')
    assert held['pass'] and protected['pass'] and read(ROOT / 'resume_status.json')['pass']
    assert a['highest_verified_checkpoint'] == a['completed_decisions'] == 10000
    ms = [a['checkpoints'][str(n)] for n in CHECKPOINTS]
    last = ms[-1]
    assert all(m['integrity_and_replay_pass'] for m in ms)
    assert last['totals']['exact'] == 624 and last['totals']['created'] == 601
    d = 'stage_d/sustained_scalability_10000'
    def table(rows):
        return '\n'.join(['| Metric | 1,000 | 2,500 | 5,000 | 7,500 | 10,000 |',
            '|---|---:|---:|---:|---:|---:|',
            *['| ' + title + ' | ' + ' | '.join(fn(m) for m in ms) + ' |' for title, fn in rows]])
    result_table = table([
        ('Records attempted', lambda m: f"{m['totals']['attempted']:,}"),
        ('Completed decisions', lambda m: f"{m['totals']['completed']:,}"),
        ('CosIng exact / input', lambda m: f"{m['by_source']['CosIng']['exact']:,} / {m['by_source']['CosIng']['completed']:,}"),
        ('ChEBI exact / input', lambda m: f"{m['by_source']['ChEBI']['exact']:,} / {m['by_source']['ChEBI']['completed']:,}"),
        ('Total exact Substance mappings', lambda m: str(m['totals']['exact'])),
        ('ChemicalConcept outcomes', lambda m: str(m['totals']['chemical_concept'])),
        ('Unresolved', lambda m: f"{m['totals']['unresolved']:,}"),
        ('Failed source decisions', lambda m: str(m['totals']['operational_failures'])),
        ('New canonical identities', lambda m: str(m['totals']['created'])),
        ('Existing-ID reuse operations', lambda m: str(m['totals']['reused'])),
        ('Cross-domain reuse events', lambda m: str(m['cross_domain_reuse'])),
        ('New exact aliases', lambda m: str(m['totals']['aliases'])),
        ('Registry integrity and replay', lambda m: 'PASS'),
    ])
    def latency(status, statistic):
        return lambda m: f"{m['latency'][status][statistic]:.2f}"
    operational_table = table([
        ('Cumulative engine time, min', lambda m: f"{m['measured_processing_seconds']/60:.1f}"),
        ('Elapsed execution time, min', lambda m: f"{m['end_to_end_seconds']/60:.1f}"),
        ('Records/min: engine / elapsed', lambda m: f"{m['records_per_measured_processing_minute']:.1f} / {60*m['totals']['completed']/m['end_to_end_seconds']:.1f}"),
        ('Exact transaction median, s', latency('RESOLVED_SUBSTANCE', 'median')),
        ('Exact transaction p95, s', latency('RESOLVED_SUBSTANCE', 'p95')),
        ('Exact transaction p99, s', latency('RESOLVED_SUBSTANCE', 'p99')),
        ('Unresolved transaction median, s', latency('UNRESOLVED', 'median')),
        ('Unresolved transaction p95 / p99, s', lambda m: f"{m['latency']['UNRESOLVED']['p95']:.2f} / {m['latency']['UNRESOLVED']['p99']:.2f}"),
        ('Registry inventory, inclusive s', lambda m: f"{m['stages']['registry_chemical_inventory']['inclusive']:.1f}"),
        ('SQL integrity + FK, exclusive s', lambda m: f"{m['stages']['sql_integrity_check']['exclusive']+m['stages']['sql_foreign_key_check']['exclusive']:.1f}"),
        ('Checkpoint audit / replay, s', lambda m: f"{m['checkpoint_seconds']:.1f} / {m['replay_seconds']:.1f}"),
        ('Canonical Substance count', lambda m: f"{m['growth']['table_counts']['substance_identity']:,}"),
        ('Source associations / revisions / events', lambda m: ' / '.join(f"{m['growth']['table_counts'][t]:,}" for t in ('concept_substance_association','source_concept_revision','concept_resolution_event'))),
        ('Registry file / derived cache, MiB', lambda m: f"{m['registry_bytes']/2**20:.1f} / {m['derived_cache_bytes']/2**20:.1f}"),
        ('Audit TEXT/BLOB volume, MiB', lambda m: f"{storage[str(m['checkpoint'])]['audit_history_stored_column_bytes']/2**20:.1f}"),
        ('Peak worker + Java tree RSS, MiB', lambda m: f"{m['peak_rss']['tree']/2**20:.1f}"),
        ('Record timeouts / driver recoveries', lambda m: '0 / ' + ('1' if m['checkpoint'] >= 7500 else '0')),
    ])
    sql_seconds = last['stages']['sql_integrity_check']['exclusive'] + last['stages']['sql_foreign_key_check']['exclusive']
    io = last['python_io_delta']
    text = f'''# Stage D — Sustained 10,000-Record Scalability Validation

## 1. Executive conclusion

**Highest completed and verified checkpoint: 10,000 records**, in one growing disposable registry. All five scheduled gates and the additional 6,796-record recovery gate passed. There were **624 exact mappings, 9,376 unresolved decisions, 601 new fixture identities and 23 reuses**. Production changes: **0**.

Chemical consistency was preserved under the frozen ontology v0.8.0, parser, matching and admission policies. Broad or insufficiently established identities remained unlinked. Sustained execution completed, but required one verified continuation after a Windows progress-file publication error. Engine time was **6.22 hours**; elapsed execution was **7.12 hours**. Readiness is **conditional**, particularly for unattended operation. These are consistency and engineering results, not independently measured chemical precision or recall.

## 2. Operational safeguards and cohort

The local supervisor accepts requests only after source/code pins, tools, locked registry preparation and warm-up report READY. Deadlines were frozen at **600 s initialization, 70 s continuous lock wait, 120 s active record work and 240 s whole-record wall time**; existing bridge/SQLite limits remained 10/60 s. Prior cold/warm measurements informed these budgets. One queue owner and one worker are enforced. Cancellation terminates the worker and native children, then checks the actual committed request before retry. Durable request packets, source revisions and idempotency keys are preserved. Operational failure is recorded separately from chemical abstention.

**16 engineering recovery controls passed**, including real uncommitted-journal rollback, lock timeout, immediately-after-commit receipt loss, supervisor death, restart, repeated evidence and cache reconstruction. Both retained regression runs passed **244 core + 1,617 retained + 19 optimization test/subtest results**, across 62 files, with no errors, failures or skips. These runs bracketed safeguard validation before cohort execution; synthetic controls are not real-world accuracy evidence. [Regression results]({d}/regressions/after/summary.json).

The original **650 CosIng + 350 ChEBI** records retained their order, payloads, revisions and approved documentary evidence. All 1,000 semantic decisions, associations, aliases and canonical-table digest matched the prior run: **204 exact / 796 unresolved**. The remaining **5,850 CosIng + 3,150 ChEBI** records were hash-ranked using seed `stage-d-sustained-10000-v1-2026-11-27`, excluding only original keys, then hash-mixed after the prefix. Frames were all **30,360 registered CosIng concepts** and **238,150 indexed primary ChEBI FULL256 record keys**; redirects/deprecated records were retained. No graph, outcome or parser-success filter was used. No warehouse queries or new runtime providers were introduced. Initial inventory: **562 Substances**, using the existing lossless historical-audit packing.

At record **6,796**, the chemical decision committed and its result was saved, but replacing `progress.json` failed with Windows access denied. Full-prefix source/chemical checks and fresh-worker replay passed without changing registry/cache bytes before resumption. A reader-handle experiment reproduced a sufficient failure mechanism; the actual holder was not identified. An exploratory expectation that delete-sharing would avoid the error failed and is retained. Monitoring switched to append-only logs; frozen execution code was unchanged. There was no recurrence. [Methods]({d}/METHODS.md), [frozen sampling]({d}/cohort/sampling_report.json), [recovery controls]({d}/recovery/results.json), [actual incident]({d}/incidents/progress_replace_6796/verified_recovery.json), [reader observations]({d}/incidents/observer_io_observation.json).

## 3. Resolution results

{result_table}

Final coverage: **CosIng 29/6,500 = 0.446%; ChEBI 595/3,500 = 17.00%**. Newly sampled population only: **CosIng 7/5,850 = 0.120%; ChEBI 413/3,150 = 13.11%**. The original controls' rates were 3.38%/52.00%; they are not representative yield estimates. There were **642 qualified candidates**, of which **18 remained unadmitted**. The 28 promotions were distinct validated alias pairs; global aliases increased **300 → 328**. All checkpoints completed; none is extrapolated. [Per-source and population results]({d}/analysis/aggregate_results.json).

## 4. Chemical reliability

All **29 saved scientific controls passed**. Every accepted mapping was freshly source-qualified, checked against original revision/evidence bindings, and completely matched to its committed target with unchanged admission and official validation. Full graph/fixed-H, stereochemistry, isotope, charge and component signatures were compared; source correspondence and alias receipts were checked separately. Accepted cases included **247 stereochemical, 48 charged and 20 multicomponent** triage cases, with overlap. No isotope admission occurred; isotope boundary regressions passed. [Scientific controls]({d}/known_controls/source_controls.json).

Documentary assessment covered **all 624 accepted cases**, all cross-domain members, **100 ordinary unresolved records per source**, and a seeded ordinary accepted subset of **100 ChEBI / all 14 available CosIng cases**. Native-label alias ineligibility was conservatively triaged; it is not itself a demonstrated nomenclature disagreement. A supplementary pass reproduced **all 3,146 held/admission-withheld judgments**, without registry changes. Initial assessments and selections remain available. No unsupported exact correspondence, collapsed form, duplicate canonical graph, incorrect alias or source-integrity defect was detected by these checks. This is automated documentary assessment, not independent expert ground truth.

There were **13 cross-domain reuse groups/events**: nine original overlap demonstrations and four groups with newly sampled members. For example, the sampled **ISOPROPYL ALCOHOL** concept reused the established propan-2-ol target; the source concepts remained distinct. **Guanine** representation disagreement and **trimagnesium phosphate** composition contradiction remained held. Shared source ancestry is not independent corroboration.

Principal CosIng reasons were **3,515 nondiscrete-scope signals**, **1,915 definition-scope reviews**, **1,481 insufficient evidence paths** and **1,021 missing whole-referent bindings**; counts overlap. There were **60 name interpretations not established**, **344 records with explicit conflict reason codes**, **35 with unspecified/unconfirmed dimensions**, and **17 with composition/whole-form gaps**. Mixtures and incomplete specifications remain distinct from proven molecular identities. Missing qualifying evidence does not identify a particular unavailable provider or prove a parser defect. ChEBI additionally had 371 unvalidated reported structures and 303 descriptor disagreements. There were no current timeout reason codes disguised as chemical abstentions. [Audit targets]({d}/analysis/ordinary_audit_targets.json), [held-case assessment]({d}/analysis/held_and_competing_source_audit/results.json), [reason mapping]({d}/analysis/abstention_categories.json), [reuse evidence]({d}/checkpoints/10000/cross_domain_reuse.json).

## 5. Operational scalability

{operational_table}

Engine time excludes translation, readiness, checkpoint/replay and interruption recovery; elapsed time includes them through the sealed checkpoint, excluding subsequent offline analyses. Transaction percentiles use the transaction span. Inclusive stages overlap and must not be added. Checkpoint times are for that gate, not cumulative. Audit volume is logical stored TEXT/BLOB bytes, excluding numeric storage, row/page/index overhead; `dbstat` was unavailable. RSS covers the chemistry worker and Java descendants; controller/checkpoint RAM was not separately profiled. Final Python/Java peaks were **{last['peak_rss']['python']/2**20:.1f}/{last['peak_rss']['java']/2**20:.1f} MiB**. Python I/O counters recorded **{io['read_bytes']/2**40:.2f} TiB read / {io['write_bytes']/2**30:.2f} GiB written**, including cached I/O and excluding JVM/controller activity; physical-disk throughput was not measured.

SQL integrity/FK work consumed **{sql_seconds/last['measured_processing_seconds']*100:.1f}%** of engine time, versus **1.7%** in complete matching. CosIng segment means rose **1.28 → 1.67 → 2.22 → 3.50 s** across successive expansion blocks. Inventory and audit history covary, so their causal effects cannot be separated here. Identical final-snapshot full-guard repetitions varied **1.58–11.17 s** with unchanged hashes, demonstrating additional unattributed execution variability. **Arsenocholine** took 39.7 s, including 38.1 s chemical comparison; the maximum unresolved transaction was 55.0 s. The earlier **DOCOSANE** anomaly remains historically unattributed; current completion/reuse does not establish its cause or permanent resolution.

There were **0 record/lock timeouts, 0 request retries and 0 failed source decisions**, plus the **one recovered driver publication interruption**. Eight worker initializations included five scheduled checkpoint restarts and the recovery/continuation workers. **32,796 checkpoint replay hits** caused no registry, concept or cache mutation. The 601 new identities grew the inventory to **1,163**, so this is a 10,000-source-record experiment, not a 10,000-canonical-identity live-workload demonstration. All **10,270 protected paths and 92 implementation modules** were unchanged. [Stages/resources]({d}/analysis/aggregate_results.json), [events]({d}/analysis/execution_events.json), [fixed-snapshot guards]({d}/analysis/guard_cost_results.json), [storage]({d}/analysis/storage_results.json), [protected integrity]({d}/protected_integrity.json).

For the **23,860 unexercised CosIng records**, budget approximately **17–60 hours** on the measured workstation. The scenarios retain growing audit inventory, unchanged evidence/cache and policy, 2,500-record checkpoints, complete-prefix replay and all backups. They use observed CosIng guard-time-per-MiB distributions, 0.75–1.25× observed mixed-cohort storage growth and an upper 25% runtime contingency; they do not assume constant throughput or uniform mapping yield. Projected registry size is **1.19–1.58 GB**; modeled additional storage is **10–13 GiB**, suggesting **15–20 GiB free-space allowance**. Retain the 16-GiB host with **4–8 GiB application headroom as a planning allowance**, not a measured full-INCI bound. The time range includes 1.5–3.2 hours of initialization/checkpoint/replay overhead. Changed payload mix, substantially more qualified structures or worse execution conditions invalidate the envelope. No authoritative full-INCI admission was performed. [Explicit planning assumptions]({d}/analysis/full_inci_planning_scenarios.json).

## 6. Final readiness decision

**CONDITIONAL — SPECIFIC_ISSUES_REMAIN**

**Full INCI:** feasible as a monitored, resumable batch within the stated planning envelope; unattended operation requires publication hardening. Low newly sampled CosIng coverage is an evidence/scope finding, not permission to relax admission.

**MCP:** the warmed, serialized backend is suitable for controlled integration work. An unattended service or production-write deployment is not validated by this disposable experiment; MCP itself was not implemented.

Two specific operational gates remain:

1. **Post-commit progress publication can terminate the driver.** Add bounded, auditable publication recovery or an append-only derived progress mechanism. Acceptance: injected reader-lock/publication failures before and after commit preserve decisions and evidence, cause zero lost/duplicate identities or associations, and resume without manual data repair.
2. **MCP execution/timeout behavior is untested, with materially variable guard latency.** Carry READY, one-writer ownership, deadlines, durable request identity and commit reconciliation into the thin adapter. Acceptance: disconnect/timeout/retry tests never leave an uncontrolled writer or duplicate a commit; documented request and startup budgets cover the measured latency envelope, with identical frozen chemical decisions.

No broad semantic redesign, ontology change, coverage-driven policy relaxation or additional full manual audit is justified by this experiment.
'''
    path = BASE / 'STAGE_D_SUSTAINED_10000_RECORD_SCALABILITY_VALIDATION_REPORT.md'
    assert text.count('\n## ') == 6
    path.write_text(text, encoding='utf8')
    assert len(text.split()) <= 2300, len(text.split())
    atomic(ROOT / 'analysis/closure_manifest.json', {
        'report': str(path), 'report_sha256': sha(path), 'report_words': len(text.split()),
        'highest_verified_checkpoint': 10000, 'production_changes': 0,
        'core_execution_pins': read(ROOT / 'run/config.json')['execution_harness'],
        'post_execution_analysis_hashes': {p.name: sha(p) for p in ROOT.glob('*.py')
                                         if p.name in ('analysis.py','storage_analysis.py','source_storage.py',
                                            'post_audit.py','completion_analysis.py','forecast.py','guard_cost_analysis.py','report.py')},
        'evidence': {str(p.relative_to(ROOT)): sha(p) for p in (
            ROOT/'protected_integrity.json', ROOT/'resume_status.json',
            ROOT/'analysis/held_and_competing_source_audit/results.json',
            ROOT/'analysis/ordinary_audit_targets.json', ROOT/'analysis/full_inci_planning_scenarios.json')}})
    print('REPORT_CREATED', path, 'WORDS', len(text.split()), flush=True)


if __name__ == '__main__':
    main()
