"""Explicit planning scenarios for the unexercised registered CosIng population."""
from math import ceil
from statistics import median
from .baseline import ROOT, read, atomic
from .run import CHECKPOINTS, keyfile


def quantile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * (len(ordered) - 1)))]


def main():
    assert read(ROOT / 'resume_status.json')['pass']
    aggregate = read(ROOT / 'analysis/aggregate_results.json')
    points = [(n, aggregate['checkpoints'][str(n)]['registry_bytes']) for n in CHECKPOINTS]
    manifest = read(ROOT / 'cohort/manifest.json')
    density, nonguard, preparation, artifact_sizes = [], [], [], []
    for item in manifest['selection']:
        if item['domain'] != 'CosIng' or item['population'] != 'additional_9000':
            continue
        m = read(ROOT / 'run/timings' / keyfile(item['key']))
        ordinal = m['ordinal']
        for (a, ba), (b, bb) in zip(points, points[1:]):
            if a < ordinal <= b:
                estimated_bytes = ba + (bb - ba) * (ordinal - a) / (b - a)
                break
        guard = sum(m['stages'].get(label, {}).get('exclusive', 0.)
                    for label in ('sql_integrity_check', 'sql_foreign_key_check'))
        density.append(guard / (estimated_bytes / 2**20))
        nonguard.append(max(0., m['process_seconds'] - guard))
        preparation.append(m['translation_seconds'])
        packet = ROOT / 'run/packets' / keyfile(item['key'])
        artifacts = 2 * packet.stat().st_size  # packet + immutable request history
        for directory in ('decisions', 'timings'):
            artifacts += (ROOT / 'run' / directory / keyfile(item['key'])).stat().st_size
        frame = ROOT / 'cohort/cosing_frames' / keyfile(item['key'])
        if frame.exists():
            artifacts += frame.stat().st_size
        artifact_sizes.append(artifacts)
    observed_growth = [(bb - ba) / (b - a) for (a, ba), (b, bb) in zip(points, points[1:])]
    growth = median(observed_growth)
    remaining = 30360 - 6500
    mean_other = sum(nonguard) / len(nonguard)
    mean_prep = sum(preparation) / len(preparation)
    mean_artifacts = sum(artifact_sizes) / len(artifact_sizes)
    last = aggregate['checkpoints']['10000']
    init_times = []
    for m in aggregate['checkpoints'].values():
        init_times.extend(i['supervised_initialization_seconds'] for i in m['initializations'])
    replay_per_record = last['replay_seconds'] / 10000
    endpoints = [10000 + min(2500 * i, remaining) for i in range(1, ceil(remaining / 2500) + 1)]
    scenarios = {}
    for label, growth_factor, density_fraction, contingency in (
            ('lower', .75, .10, 1.), ('upper', 1.25, .90, 1.25)):
        per_record_growth = growth * growth_factor
        final_bytes = last['registry_bytes'] + remaining * per_record_growth
        average_bytes = (last['registry_bytes'] + final_bytes) / 2
        guard_per_mib = quantile(density, density_fraction)
        seconds_per_record = mean_other + mean_prep + guard_per_mib * average_bytes / 2**20
        processing = remaining * seconds_per_record * contingency
        checkpoint_factor = 1. if label == 'lower' else endpoints[-1] / 10000
        audits = len(endpoints) * last['checkpoint_seconds'] * checkpoint_factor
        replay = sum(endpoints) * replay_per_record * (1. if label == 'lower' else 1.5)
        initialization = (len(endpoints) + 1) * (median(init_times) if label == 'lower' else max(init_times))
        backups = sum(last['registry_bytes'] + (n - 10000) * per_record_growth for n in endpoints)
        extra_artifacts = remaining * mean_artifacts * (1. if label == 'lower' else 1.25)
        scenarios[label] = {
            'growth_bytes_per_record_assumption': per_record_growth,
            'guard_seconds_per_mib': guard_per_mib,
            'non_guard_seconds_per_record': mean_other,
            'translation_seconds_per_record': mean_prep,
            'projected_final_registry_bytes': final_bytes,
            'projected_average_registry_bytes': average_bytes,
            'processing_hours': processing / 3600,
            'checkpoint_replay_and_initialization_hours': (audits + replay + initialization) / 3600,
            'total_hours': (processing + audits + replay + initialization) / 3600,
            'additional_storage_bytes_with_all_future_checkpoints':
                final_bytes - last['registry_bytes'] + backups + extra_artifacts,
            'uncertainty_multiplier': contingency}
    atomic(ROOT / 'analysis/full_inci_planning_scenarios.json', {
        'remaining_unexercised_cosing_records': remaining,
        'authoritative_full_registration_or_admission_performed': False,
        'basis_cosing_records': len(density),
        'observed_mixed_cohort_growth_bytes_per_record': observed_growth,
        'median_mixed_growth_bytes_per_record': growth,
        'guard_density_quantiles': {str(q): quantile(density, q) for q in (.1, .5, .9)},
        'mean_record_artifact_bytes': mean_artifacts,
        'scenarios': scenarios,
        'assumptions': [
            'Continue the same disposable inventory with only the remaining registered CosIng records.',
            'Unchanged evidence sources, authority cache and chemical policy; no new-provider acquisition.',
            'Physical growth is a scenario at 0.75–1.25 times observed mixed-cohort growth, not a measured CosIng page-allocation rate.',
            'Guard cost uses observed CosIng p10/p90 seconds per MiB and a growing database; total time is not extrapolated with constant records/minute.',
            'Checkpoint every 2500 records, retain all backups and replay the complete prefix; upper guard/runtime contingency is 25 percent.',
            'Initialization, checkpoint and replay extrapolations are separate from source processing.',
            'The range is a planning envelope, not a confidence interval or guaranteed completion deadline.',
            'No full-INCI mapping count is projected. A substantially different qualified-structure inventory or payload mix invalidates these scenarios.'],
        'memory': {'measured_worker_tree_peak_bytes': last['peak_rss']['tree'],
            'host_physical_gib': 16,
            'suggested_available_application_ram_gib': [4, 8],
            'status': 'Planning allowance, not a measured full-INCI peak. Parent/controller and checkpoint-process RAM were not separately profiled.'}})
    print({label: {'hours': s['total_hours'],
                   'extra_storage_gib': s['additional_storage_bytes_with_all_future_checkpoints'] / 2**30}
           for label, s in scenarios.items()})


if __name__ == '__main__':
    main()
