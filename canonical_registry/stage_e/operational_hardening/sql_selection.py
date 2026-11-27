"""Choose a bounded candidate only after measured benefit and integrity equivalence."""
from .baseline import ROOT, atomic, read


def main():
    profile = read(ROOT / 'sql_guard_profile.json')
    pilot = read(ROOT / 'recovery/sql_pilot/verified.json')
    controls = read(ROOT / 'recovery/sql_integrity_controls/verified.json')
    assert pilot['pass'] and controls['pass']
    ratios = {}
    for n in (0, 1000, 5000, 10000):
        reference, candidate = (profile['medians'][f'{n}/{mode}/fresh_connection']
                                for mode in ('default', 'page_cache'))
        ratios[str(n)] = {field: candidate[field] / reference[field]
                          for field in ('total_seconds', 'read_bytes')}
    # Read-scan data are repeated, paired, and measured at the workload's
    # expensive accumulated-history states. The pilot supplies real matching
    # and persistence equivalence. End-to-end benefit is validated separately.
    use = all(ratios[str(n)]['total_seconds'] < 1 and ratios[str(n)]['read_bytes'] < 1
              for n in (5000, 10000))
    atomic(ROOT / 'sql_selection.json', {
        'apply_page_cache': use, 'fresh_connection_candidate_over_default': ratios,
        'transaction_pilot_equivalent': True, 'invalid_state_controls_passed': True,
        'assessment': ('Scoped page cache selected for integration validation. No integrity scan or protection changes.'
                       if use else 'No consistent accumulated-history scan improvement. Retain the existing settings.')})
    print('SQL_PROFILE_SELECTED', use, flush=True)


if __name__ == '__main__':
    main()
