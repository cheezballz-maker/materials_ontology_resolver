"""Post-experiment aggregation; never opens a registry for writing."""
from collections import Counter, defaultdict
from pathlib import Path
import json
from .baseline import ROOT, read, atomic
from .run import CHECKPOINTS, keyfile
from canonical_registry.stage_d.operational_optimization.instrumentation import percentiles


def rates(rows):
    statuses = Counter(r['status'] for r in rows)
    n = len(rows)
    return {'completed': n, 'statuses': dict(statuses),
            'exact': statuses['RESOLVED_SUBSTANCE'],
            'exact_rate': statuses['RESOLVED_SUBSTANCE'] / n if n else None,
            'created': sum(r['outcome'] == 'NEW_SUBSTANCE_CREATED' for r in rows),
            'reused': sum(r['outcome'] == 'EXISTING_SUBSTANCE_REUSED' for r in rows),
            'exact_alias_operations': sum(bool(r['exact_alias']) for r in rows)}


def main():
    manifest = read(ROOT / 'cohort/manifest.json')
    checkpoints = {}
    for n in CHECKPOINTS:
        folder = ROOT / 'checkpoints' / str(n)
        if (folder / 'verified.json').exists():
            checkpoints[str(n)] = read(folder / 'metrics.json')
    verified = max([0, *map(int, checkpoints)])
    groups = defaultdict(list)
    reason_codes = defaultdict(Counter)
    reason_examples = defaultdict(dict)
    segments = defaultdict(list)
    expensive = []
    completed = 0
    for ordinal, item in enumerate(manifest['selection'], 1):
        path = ROOT / 'run/decisions' / keyfile(item['key'])
        if not path.exists():
            continue
        row = read(path)
        completed += 1
        domain, population = item['domain'], item['population']
        keys = [domain, domain + '/' + population,
                'VERIFIED/' + domain if ordinal <= verified else 'UNVERIFIED/' + domain]
        for key in keys:
            groups[key].append(row)
        if row['status'] == 'UNRESOLVED':
            reasons = set(row['qualification'].get('reasons', []))
            for key in (domain, domain + '/' + population):
                reason_codes[key].update(reasons)
                for reason in reasons:
                    reason_examples[key].setdefault(reason, {
                        'key': item['key'], 'designation': row['designation'],
                        'qualification': row['qualification']['eligibility'],
                        'matching_status': row['matching_status'], 'admission': row['admission']})
        timing_path = ROOT / 'run/timings' / keyfile(item['key'])
        if not timing_path.exists():
            continue
        m = read(timing_path)
        endpoint = next(n for n in CHECKPOINTS if ordinal <= n)
        for key in (str(endpoint), str(endpoint) + '/' + domain):
            segments[key].append((row, m))
        expensive.append({'ordinal': ordinal, 'key': item['key'], 'designation': row['designation'],
                          'domain': domain, 'status': row['status'],
                          'process_seconds': m.get('process_seconds'),
                          'translation_seconds': m.get('translation_seconds'),
                          'record_seconds': m.get('record_seconds'),
                          'stages': m.get('stages', {})})
    segment_stats = {}
    for key, entries in segments.items():
        process = sum(m.get('process_seconds', 0) for _, m in entries)
        translation = sum(m.get('translation_seconds', 0) for _, m in entries)
        measured_wall = sum(m.get('supervised_seconds', 0) for _, m in entries)
        stage_totals = defaultdict(lambda: {'inclusive': 0., 'exclusive': 0., 'calls': 0})
        for _, m in entries:
            for label, stage in m.get('stages', {}).items():
                for field in ('inclusive', 'exclusive', 'calls'):
                    stage_totals[label][field] += stage.get(field, 0)
        transaction = {}
        for status in ('RESOLVED_SUBSTANCE', 'UNRESOLVED'):
            values = [m['stages']['creation_or_reuse_transaction']['inclusive'] for r, m in entries
                      if r['status'] == status and 'creation_or_reuse_transaction' in m.get('stages', {})]
            transaction[status] = percentiles(values)
        segment_stats[key] = {
            **rates([r for r, _ in entries]), 'processing_seconds': process,
            'source_translation_seconds': translation, 'supervised_record_seconds': measured_wall,
            'records_per_processing_minute': 60 * len(entries) / process if process else None,
            'transaction_latency': transaction, 'stages': dict(stage_totals),
            'record_latency': percentiles([m['record_seconds'] for _, m in entries if 'record_seconds' in m]),
            'cpu_seconds': sum(m.get('process_cpu_seconds', 0) for _, m in entries),
            'python_io': {field: sum(m.get('io_delta', {}).get(field, 0) for _, m in entries)
                          for field in ('read_bytes', 'read_count', 'write_bytes', 'write_count')},
            'rss_peak': {field: max([0, *[m.get('worker_peaks', {}).get(field, 0) for _, m in entries]])
                         for field in ('python', 'java', 'tree')}}
    audit_totals = {}
    if verified:
        folder = ROOT / 'checkpoints' / str(verified)
        documentary = read(folder / 'documentary_audit.json')
        selection = read(folder / 'audit_selection.json')
        assessments = documentary['assessments']
        audit_totals = {
            'automated_all_accepted_checked': documentary['all_accepted_automatically_checked'],
            'ordinary_samples': documentary['ordinary_sample_counts'],
            'selected_documentary_assessments': len(assessments),
            'all_flagged_accepted': len(selection['all_flagged']),
            'cross_domain_members': len(selection['all_cross_domain_members']),
            'risk_counts': dict(Counter(flag for flags in selection['all_flagged'].values() for flag in flags)),
            'confirmed_defects_detected': documentary['confirmed_defects'],
            'independently_adjudicated_accuracy': False}
    atomic(ROOT / 'analysis/aggregate_results.json', {
        'highest_verified_checkpoint': verified, 'completed_decisions': completed,
        'checkpoints': checkpoints, 'source_populations': {k: rates(v) for k, v in groups.items()},
        'unresolved_reason_codes_nonexclusive': {k: dict(v.most_common()) for k, v in reason_codes.items()},
        'reason_examples': dict(reason_examples), 'incremental_segments': segment_stats,
        'most_expensive_records': sorted(expensive, key=lambda r: r['record_seconds'] or 0, reverse=True)[:30],
        'final_verified_documentary_audit': audit_totals,
        'method': 'Measured results only; original deliberate controls kept separate from seeded population sample. '
                  'Nested inclusive stage times overlap. No independent precision/recall inferred.'})
    print(json.dumps({'highest_verified': verified, 'completed': completed,
                      'source_populations': {k: rates(v) for k, v in groups.items()}}, sort_keys=True))


if __name__ == '__main__':
    main()
