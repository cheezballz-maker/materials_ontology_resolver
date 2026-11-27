"""Replay the frozen 1,000 records through Stage E1 in a fresh disposable registry."""
from collections import Counter
from time import perf_counter

from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision, targets

from .baseline import (
    FileLease, ROOT, STAGE_D, atomic, connection_mode, finish, historical_packet, read, safe_key, setup,
)
from .progress import Queue, Supervisor, recover_owner


def exact_groups(results, plan):
    domain = {item['key']: item['domain'] for item in plan}
    targets_by_source = {}
    for key, row in results.items():
        if row['status'] == 'RESOLVED_SUBSTANCE':
            # The same target must be represented by separately qualified
            # records in the two frozen experiment domains.
            targets_by_source.setdefault(row['substance_id'], set()).add(domain[key])
    return sorted(sid for sid, domains in targets_by_source.items() if len(domains) > 1)


def all_results(folder, plan):
    return {item['key']: read(folder / 'decisions' / (safe_key(item['key']) + '.json')) for item in plan}


def compare(folder, queue, plan):
    reference_run, baseline_run = STAGE_D / 'run', ROOT / 'baseline_1000'
    reference = all_results(reference_run, plan)
    before = all_results(baseline_run, plan)
    after, canonical_digest = targets(folder, queue)
    before_targets, before_digest = targets(baseline_run, before)
    groups = exact_groups(queue, plan)
    assert groups == exact_groups(before, plan) == exact_groups(reference, plan)
    assert len(groups) == 9 and canonical_digest == before_digest
    rows = []
    for key, decision in queue.items():
        comparisons = {name: chemical_decision(data[key]) for name, data in
                       [('historical', reference), ('fresh_baseline', before), ('stage_e1', queue)]}
        outcome_digests = {name: digest(view) for name, view in comparisons.items()}
        identical = len(set(outcome_digests.values())) == 1 and before_targets[key] == after[key]
        rows.append({'key': key, 'equivalent': identical, 'decisions': outcome_digests,
                     'committed_target': after[key],
                     **({'disagreement': comparisons, 'before_target': before_targets[key]} if not identical else {})})
    differences = sum(not row['equivalent'] for row in rows)
    atomic(folder / 'record_level_comparison.json', {
        'records': rows, 'changed_chemical_decisions': differences,
        'status_counts': Counter(row['status'] for row in queue.values()),
        'cross_domain_targets': groups, 'canonical_table_digest': canonical_digest})
    assert not differences, 'MATCHED_CHEMICAL_DECISION_REGRESSION'


def main():
    start = perf_counter()
    assert read(ROOT / 'recovery/test_results.json')['all_pass']
    selection = read(ROOT / 'sql_selection.json')
    assert read(ROOT / 'baseline_1000/verified.json')['pass']
    folder = ROOT / 'matched_1000'
    path, manifest = setup(folder, read_cache=selection['apply_page_cache'])
    plan = manifest['selection'][:1000]
    packets = {item['key']: historical_packet(item['key']) for item in plan}
    with connection_mode(False), FileLease(folder / 'owner.lock'):
        recover_owner(path)
        controller = Supervisor(path)
        queue = Queue(controller, folder, plan)
        replay = [(item, packets[item['key']]) for item in plan]
        try:
            queue.reconstruct(packets)
            ready = controller.start()
            for i, (item, packet) in enumerate(replay, 1):
                key = item['key']
                result, _ = queue.process(item, packet=packet)
                expected = read(ROOT / 'baseline_1000/decisions' / (safe_key(key) + '.json'))
                assert digest(chemical_decision(result)) == digest(chemical_decision(expected)), key
                if i % 25 == 0:
                    print('E1_MATCHED', i, flush=True)
            # Mirrors are deliberately nonauthoritative. Use the verified
            # in-memory/receipt view even if a reader blocked a projection.
            compare(folder, queue.results, plan)
            print('E1_MATCHED_VERIFIED', finish(folder, controller, queue.results, replay, start, [ready])['counts'],
                  flush=True)
        finally:
            controller.stop()


if __name__ == '__main__':
    main()
