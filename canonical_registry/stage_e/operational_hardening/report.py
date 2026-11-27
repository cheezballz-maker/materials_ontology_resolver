"""Derive the lean executive report from completed, verified Stage E1 artifacts."""
import json
from statistics import median

from .baseline import BASE, ROOT, atomic, read

MIB = 1024 ** 2


def hours(seconds):
    return f'{seconds / 3600:.2f} h'


def execution_metrics(folder):
    rows = [read(path) for path in (folder / 'timings').glob('*.json')]
    assert rows and len(rows) <= 1000
    with (folder / 'execution.jsonl').open(encoding='utf8') as journal:
        started = json.loads(journal.readline())['wall_time']
    complete = (folder / 'verified.json').stat().st_mtime
    return {'timed_commits': len(rows), 'engine_seconds': sum(row['process_seconds'] for row in rows),
            'elapsed_first_worker_to_verified_replay_seconds': complete - started,
            'median_record_seconds': median(row['record_seconds'] for row in rows),
            'read_bytes': sum(row['io_delta']['read_bytes'] for row in rows),
            'guard_seconds': sum(row['stages'].get(k, {}).get('exclusive', 0) for row in rows
                                 for k in ('sql_integrity_check', 'sql_foreign_key_check'))}


def main():
    def result(path):
        return read(ROOT / path)

    recovery = result('recovery/repeat/test_results.json')
    controls = result('recovery/sql_integrity_controls/verified.json')
    live_cutoff = result('recovery/sql_integrity_controls/live_guard_cutoff.json')
    concurrency = result('recovery/concurrent_admission/verified.json')
    owner_exclusion = result('recovery/owner_exclusion/verified.json')
    baseline = result('baseline_1000/verified.json')
    after = result('matched_1000/verified.json')
    matched = result('matched_1000/record_level_comparison.json')
    inci = result('inci_regression/comparison.json')
    stage_b = result('sql_selection.json')
    snapshots = result('recovery/transaction_probes/verified.json')
    regressions = result('regressions/after/summary.json')
    protected = result('protected_integrity.json')
    prep = result('e2_preparation.json')
    scans = result('sql_guard_profile.json')['medians']
    assert recovery['all_pass'] and regressions['all_pass']
    assert all(x['pass'] for x in (controls, live_cutoff, concurrency, owner_exclusion,
                                  baseline, after, inci, snapshots, protected))
    assert not matched['changed_chemical_decisions'] and not prep['processed_records']
    assert prep['prepared_records'] == 30360
    assert baseline['canonical_digest'] == after['canonical_digest']
    outcome = 'READY_FOR_FULL_COSING_PROCESSING'

    timings = {arm: execution_metrics(ROOT / name) for arm, name in (
        ('default', 'baseline_1000'), ('stage_e1', 'matched_1000'),
    )}
    a, b = timings['default'], timings['stage_e1']
    matched_costs = (
        f"Across the matched run, SQL guard time was {a['guard_seconds']:.0f} → {b['guard_seconds']:.0f} s "
        f"and median time per record was {a['median_record_seconds']:.2f} → {b['median_record_seconds']:.2f} s. "
        "The two runs shared the frozen evidence and ran at different times on the same host."
    )
    adoption = stage_b['apply_page_cache']
    if adoption:
        change = ('64 MiB page-cache target on the authorized writer, with mmap disabled. '
                  'The existing transaction and checkpoint scans, foreign keys and audit verification remain in place.')
    else:
        change = ('The original SQLite connection settings and all checks were retained. '
                  'The candidate cache is confined to the benchmark.')
    scan_rows, txn_rows = [], []
    for n in (0, 1000, 5000, 10000):
        a, b = [scans[f'{n}/{mode}/fresh_connection'] for mode in ('default', 'page_cache')]
        label = "Starting registry" if n == 0 else f"{n:,} records"
        action = '64 MiB page cache' if adoption else 'Original settings retained'
        scan_rows.append(f"| Full checks, {label.lower()} | {a['total_seconds']:.2f} s | "
                         f"{b['total_seconds']:.2f} s | {action} | Yes |")
        a, b = [snapshots['arms'][str(n)][mode] for mode in ('default', 'page_cache')]
        a_stat, b_stat = (r['statistics']['transaction_seconds'] for r in (a, b))
        txn_rows.append(f"| {label} | {a_stat['median']:.2f} → {b_stat['median']:.2f} s | "
                        f"{a_stat['max']:.2f} → {b_stat['max']:.2f} s | "
                        f"{a['checkpoint']['checkpoint_verification_seconds']:.1f} → "
                        f"{b['checkpoint']['checkpoint_verification_seconds']:.1f} s |")
    larger = snapshots['arms']['10000']['page_cache']
    smaller = snapshots['arms']['10000']['default']
    ten_default, ten_candidate = [scans[f'10000/{mode}/fresh_connection'] for mode in ('default', 'page_cache')]
    tests = sum(x['tests'] for x in regressions['groups'].values())
    skipped = sum(x['skipped'] for x in regressions['groups'].values())
    lower, upper = [prep['planning_scenarios']['retained_guard_cost'][k] for k in ('lower', 'upper')]
    current_host = prep['planning_scenarios'].get('current_host_sensitivity')
    upper_hours = max(upper['total_hours'], current_host['upper']['total_hours'] if current_host else 0)
    verify = [x['checkpoint_seconds'] for x in (baseline, after)]
    timed = [timings[arm]['timed_commits'] for arm in ('default', 'stage_e1')]
    walls = [hours(timings[arm]['elapsed_first_worker_to_verified_replay_seconds'])
             for arm in ('default', 'stage_e1')]
    baseline_resume = result('baseline_1000/resume_evidence.json') if (ROOT / 'baseline_1000/resume_evidence.json').exists() else None
    resumed = (f" The original arm resumed from {baseline_resume['verified_prefix']} verified receipts after an "
               "operational timeout." if baseline_resume else '')
    report = f"""# Stage E1 — Final Operational Hardening

## 1. Executive conclusion

The resolver is operationally ready for a controlled, single-writer batch of all 30,360 registered CosIng concepts. The final checks found no chemical decision changes, duplicate transaction effects or changes to protected inputs. Stage E1 executed in disposable registries. Stage E2 is prepared and has processed zero records.

## 2. Publication and recovery hardening

Stage D committed record 6,796 before Windows denied replacement of the progress file. A real reader handle reproduced WinError 5. The original holder remains unidentified. Stage E1 makes up to three publication attempts and records failures. Four failed publications left two chemical decisions safely committed. The next publication caught up after the reader released the file.

On restart, the single-owner driver verifies and terminates a known orphan worker, waits for READY, and reconstructs the ordered prefix from frozen request packets and committed revision, evidence, event and association receipts. A missing or invalid progress file can be rebuilt. Missing durable evidence stops execution. The original initialization, lock, active-record and whole-record deadlines remain 600, 70, 120 and 240 seconds.

All {len(recovery['cases'])} recovery controls passed. They cover reader locks before and after commit, repeated degradation, missing or corrupt progress, actual worker termination in a transaction, lost commit acknowledgment, and driver termination followed by receipt-based resume. Post-commit publication can lag while a reader holds the file. A cold two-writer probe hit SQLite's existing timeout without a duplicate commit. The operating configuration retains one owner. [Recovery results](stage_e/operational_hardening/recovery/repeat/test_results.json) · [Integrity inventory](stage_e/operational_hardening/INTEGRITY_AND_RECOVERY.md)

## 3. SQL integrity optimization

Stage D spent 15,342 seconds in SQL integrity and FK verification, 68.5% of engine time. Complete matching accounted for 1.7%. {change}

| Operation | Original cost | Updated cost | Implemented change | Integrity preserved |
|---|---:|---:|---:|---|
{chr(10).join(scan_rows)}

Results are medians of three fresh-connection pairs with identical full integrity and FK scans. At 10,000 records, process read volume changed from {ten_default['read_bytes'] / MIB:,.0f} to {ten_candidate['read_bytes'] / MIB:,.0f} MiB per scan pair. OS cache temperature was uncontrolled. {matched_costs} Dropping scans, replacing them with quick checks, relying on stale cache results, and relying solely on row-level constraints were rejected because their coverage differs. [Scan measurements](stage_e/operational_hardening/sql_guard_profile.json) · [SQL selection](stage_e/operational_hardening/sql_selection.json)

## 4. Correctness and operational validation

**Matched replay.** Zero differences across 1,000 records using the same frozen evidence. Each arm produced 204 exact mappings, 796 unresolved decisions, 194 creations, 10 reuses, nine cross-domain reuse groups and 21 aliases. The comparison covered qualification, graph and chemical form, admission, committed target and association, aliases and abstention reasons. Canonical table digests agreed and both full replays verified without file changes.{resumed} The unchanged and E1 engine timings were {hours(timings['default']['engine_seconds'])} across {timed[0]} timed commits and {hours(timings['stage_e1']['engine_seconds'])} across {timed[1]} timed commits. Verification took {verify[0]:.1f} and {verify[1]:.1f} seconds. Elapsed time from first worker launch through verified replay was {walls[0]} and {walls[1]}, including host delays. [Record-level comparison](stage_e/operational_hardening/matched_1000/record_level_comparison.json)

**Latest INCI acquisition.** All 300 diagnostic decisions and all 29 prior exact controls agreed. Four earlier recoveries remained exact, with no additional exact mappings in this cohort. The retained ChEBI retrieval digests, binding checks and alias decisions matched. [INCI comparison](stage_e/operational_hardening/inci_regression/comparison.json)

**Transactions on accumulated history.** Each paired arm used the same nine engineering controls for creation, reuse and abstention on verified historical database copies. The observed tail is the maximum of nine transactions. Checkpoint times include decoded historical audit verification. A summary serialization error required a fresh recovery probe. The paired measurements were preserved.

| Snapshot | Median transaction | Observed tail | Full checkpoint verification |
|---|---:|---:|---:|
{chr(10).join(txn_rows)}

The 10,000-record pair ended at {larger['checkpoint']['database_bytes'] / MIB:,.1f} MiB with {larger['checkpoint']['logical_audit_payload_bytes'] / MIB:,.1f} MiB of distinct logical audit payloads. Worker tree peak RSS in that pair was {smaller['statistics']['worker_tree_peak_bytes']['max'] / MIB:,.0f} → {larger['statistics']['worker_tree_peak_bytes']['max'] / MIB:,.0f} MiB. The large-snapshot interruption probes recovered both a rolled-back attempt and a committed request with lost acknowledgment. Two concurrent source concepts created one canonical identity under each cache profile. Deliberate duplicate graphs, orphan rows, corrupted audits, invalid receipts, stale snapshots and an unauthorized path were detected. The retained suites reported {tests:,} tests across {regressions['test_files']} files, with {skipped} skipped and zero failures. All {protected['protected_paths']:,} protected file digests agreed with the E1 seal. The previous Stage D derived-cache change was recorded in that baseline. [Snapshot probes](stage_e/operational_hardening/recovery/transaction_probes/verified.json) · [Integrity controls](stage_e/operational_hardening/recovery/sql_integrity_controls/verified.json) · [Regression summary](stage_e/operational_hardening/regressions/after/summary.json) · [Protected integrity](stage_e/operational_hardening/protected_integrity.json)

## 5. Stage E2 readiness

**`{outcome}`**

Process all 30,360 frozen revisions against a fresh authorized clone of the 562-Substance development baseline. Use the pinned v0.8.0 ontology, existing OPSIN and source adapters, local ChEBI release and qualified INCI evidence. Revalidate any reuse against current registry and source receipts. Historical fixture IDs require the existing admission and provenance checks. Record a disposition for every concept, including abstention, with no minimum mapping rate.

Use one writer, the existing deadlines and a verified checkpoint after 1,000 records and at each 2,500-record boundary thereafter. Reserve 4–8 GiB of available application RAM and 20 GiB free disk. Plan for approximately {lower['total_hours']:.0f}–{upper_hours:.0f} hours including initialization, verification and replay, with a final SQLite footprint of {lower['final_registry_gib']:.1f}–{upper['final_registry_gib']:.1f} GiB. The range uses full guard costs as the database grows and includes a current-host sensitivity bound. It is a capacity estimate based on {prep['timing_basis_cosing_records']:,} historical CosIng records, mixed-cohort storage growth and the existing checkpoint workload. The 10,000-record probes bound observed behavior only through that checkpoint. [E2 plan and input pins](stage_e/operational_hardening/e2_preparation.json)
"""
    destination = BASE / 'STAGE_E1_FINAL_OPERATIONAL_HARDENING_REPORT.md'
    temporary = destination.with_suffix('.pending')
    temporary.write_text(report, encoding='utf8')
    temporary.replace(destination)
    assert sum(line.startswith('## ') for line in report.splitlines()) == 5
    atomic(ROOT / 'report_verification.json', {'pass': True, 'verdict': outcome, 'path': str(destination),
           'matched_timings': timings, 'report_words': len(report.split())})
    print('STAGE_E1_REPORT_VERIFIED', destination, flush=True)


if __name__ == '__main__':
    main()
