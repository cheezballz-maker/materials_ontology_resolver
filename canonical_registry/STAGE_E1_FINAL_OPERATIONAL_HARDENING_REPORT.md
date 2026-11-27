# Stage E1 — Final Operational Hardening

## 1. Executive conclusion

The resolver is operationally ready for a controlled, single-writer batch of all 30,360 registered CosIng concepts. The final checks found no chemical decision changes, duplicate transaction effects or changes to protected inputs. Stage E1 executed in disposable registries. Stage E2 is prepared and has processed zero records.

## 2. Publication and recovery hardening

Stage D committed record 6,796 before Windows denied replacement of the progress file. A real reader handle reproduced WinError 5. The original holder remains unidentified. Stage E1 makes up to three publication attempts and records failures. Four failed publications left two chemical decisions safely committed. The next publication caught up after the reader released the file.

On restart, the single-owner driver verifies and terminates a known orphan worker, waits for READY, and reconstructs the ordered prefix from frozen request packets and committed revision, evidence, event and association receipts. A missing or invalid progress file can be rebuilt. Missing durable evidence stops execution. The original initialization, lock, active-record and whole-record deadlines remain 600, 70, 120 and 240 seconds.

All 8 recovery controls passed. They cover reader locks before and after commit, repeated degradation, missing or corrupt progress, actual worker termination in a transaction, lost commit acknowledgment, and driver termination followed by receipt-based resume. Post-commit publication can lag while a reader holds the file. A cold two-writer probe hit SQLite's existing timeout without a duplicate commit. The operating configuration retains one owner. [Recovery results](stage_e/operational_hardening/recovery/repeat/test_results.json) · [Integrity inventory](stage_e/operational_hardening/INTEGRITY_AND_RECOVERY.md)

## 3. SQL integrity optimization

Stage D spent 15,342 seconds in SQL integrity and FK verification, 68.5% of engine time. Complete matching accounted for 1.7%. 64 MiB page-cache target on the authorized writer, with mmap disabled. The existing transaction and checkpoint scans, foreign keys and audit verification remain in place.

| Operation | Original cost | Updated cost | Implemented change | Integrity preserved |
|---|---:|---:|---:|---|
| Full checks, starting registry | 2.06 s | 2.12 s | 64 MiB page cache | Yes |
| Full checks, 1,000 records | 3.10 s | 2.99 s | 64 MiB page cache | Yes |
| Full checks, 5,000 records | 6.50 s | 5.95 s | 64 MiB page cache | Yes |
| Full checks, 10,000 records | 13.79 s | 9.83 s | 64 MiB page cache | Yes |

Results are medians of three fresh-connection pairs with identical full integrity and FK scans. At 10,000 records, process read volume changed from 1,308 to 909 MiB per scan pair. OS cache temperature was uncontrolled. Across the matched run, SQL guard time was 942 → 824 s and median time per record was 1.83 → 1.97 s. The two runs shared the frozen evidence and ran at different times on the same host. Dropping scans, replacing them with quick checks, relying on stale cache results, and relying solely on row-level constraints were rejected because their coverage differs. [Scan measurements](stage_e/operational_hardening/sql_guard_profile.json) · [SQL selection](stage_e/operational_hardening/sql_selection.json)

## 4. Correctness and operational validation

**Matched replay.** Zero differences across 1,000 records using the same frozen evidence. Each arm produced 204 exact mappings, 796 unresolved decisions, 194 creations, 10 reuses, nine cross-domain reuse groups and 21 aliases. The comparison covered qualification, graph and chemical form, admission, committed target and association, aliases and abstention reasons. Canonical table digests agreed and both full replays verified without file changes. The original arm resumed from 465 verified receipts after an operational timeout. The unchanged and E1 engine timings were 0.66 h across 1000 timed commits and 0.61 h across 1000 timed commits. Verification took 19.3 and 10.7 seconds. Elapsed time from first worker launch through verified replay was 1.83 h and 0.71 h, including host delays. [Record-level comparison](stage_e/operational_hardening/matched_1000/record_level_comparison.json)

**Latest INCI acquisition.** All 300 diagnostic decisions and all 29 prior exact controls agreed. Four earlier recoveries remained exact, with no additional exact mappings in this cohort. The retained ChEBI retrieval digests, binding checks and alias decisions matched. [INCI comparison](stage_e/operational_hardening/inci_regression/comparison.json)

**Transactions on accumulated history.** Each paired arm used the same nine engineering controls for creation, reuse and abstention on verified historical database copies. The observed tail is the maximum of nine transactions. Checkpoint times include decoded historical audit verification. A summary serialization error required a fresh recovery probe. The paired measurements were preserved.

| Snapshot | Median transaction | Observed tail | Full checkpoint verification |
|---|---:|---:|---:|
| Starting registry | 0.91 → 0.91 s | 1.15 → 1.09 s | 8.5 → 8.1 s |
| 1,000 records | 0.84 → 0.87 s | 1.22 → 1.26 s | 9.6 → 9.1 s |
| 5,000 records | 1.43 → 1.37 s | 1.95 → 2.22 s | 9.6 → 9.9 s |
| 10,000 records | 2.20 → 1.87 s | 3.75 → 2.86 s | 11.8 → 11.6 s |

The 10,000-record pair ended at 563.4 MiB with 1,642.0 MiB of distinct logical audit payloads. Worker tree peak RSS in that pair was 282 → 352 MiB. The large-snapshot interruption probes recovered both a rolled-back attempt and a committed request with lost acknowledgment. Two concurrent source concepts created one canonical identity under each cache profile. Deliberate duplicate graphs, orphan rows, corrupted audits, invalid receipts, stale snapshots and an unauthorized path were detected. The retained suites reported 1,886 tests across 63 files, with 0 skipped and zero failures. All 60,017 protected file digests agreed with the E1 seal. The previous Stage D derived-cache change was recorded in that baseline. [Snapshot probes](stage_e/operational_hardening/recovery/transaction_probes/verified.json) · [Integrity controls](stage_e/operational_hardening/recovery/sql_integrity_controls/verified.json) · [Regression summary](stage_e/operational_hardening/regressions/after/summary.json) · [Protected integrity](stage_e/operational_hardening/protected_integrity.json)

## 5. Stage E2 readiness

**`READY_FOR_FULL_COSING_PROCESSING`**

Process all 30,360 frozen revisions against a fresh authorized clone of the 562-Substance development baseline. Use the pinned v0.8.0 ontology, existing OPSIN and source adapters, local ChEBI release and qualified INCI evidence. Revalidate any reuse against current registry and source receipts. Historical fixture IDs require the existing admission and provenance checks. Record a disposition for every concept, including abstention, with no minimum mapping rate.

Use one writer, the existing deadlines and a verified checkpoint after 1,000 records and at each 2,500-record boundary thereafter. Reserve 4–8 GiB of available application RAM and 20 GiB free disk. Plan for approximately 17–61 hours including initialization, verification and replay, with a final SQLite footprint of 0.9–1.4 GiB. The range uses full guard costs as the database grows and includes a current-host sensitivity bound. It is a capacity estimate based on 5,850 historical CosIng records, mixed-cohort storage growth and the existing checkpoint workload. The 10,000-record probes bound observed behavior only through that checkpoint. [E2 plan and input pins](stage_e/operational_hardening/e2_preparation.json)
