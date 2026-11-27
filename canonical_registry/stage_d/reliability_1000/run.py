"""Resume a single isolated growing registry; require a review gate per checkpoint."""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from dataclasses import asdict
import json
from pathlib import Path
import shutil
from time import perf_counter

import psutil
from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import read, write, file_digest
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import engines, DATA as PREVIOUS
from canonical_registry.stage_d.evaluate import sealed_inputs, integrity, FORM_CONTROLS, COSING_TARGETS
from .baseline import DATA, verify
from .experiment import atomic, prepare_manifest, source_job, clone, use_cache, CHECKPOINTS, semantic
from .timing import StageTimings
import derived_index


def freeze_packet(path, value):
    if path.exists():
        if read(path) != json.loads(json.dumps(value)):
            raise ValueError('FROZEN_SOURCE_PACKET_CHANGED: ' + str(path))
    else:
        atomic(path, value)


def forms(results):
    checks = {}
    for a, b in FORM_CONTROLS:
        if a in results and b in results:
            x, y = results[a], results[b]
            if x['status'] == y['status'] == 'RESOLVED_SUBSTANCE':
                if x['substance_id'] == y['substance_id']:
                    raise ValueError('CHEMICAL_FORM_OVERMERGE: ' + a + '/' + b)
                checks[a+'/'+b] = 'DISTINCT_EXACT_IDENTITIES'
            else:
                checks[a+'/'+b] = 'AT_LEAST_ONE_UNRESOLVED'
    return checks


def reuses(results, manifest, permit):
    groups = defaultdict(list)
    strata = {r['key']: r['stratum'] for r in manifest['selection']}
    for key, row in results.items():
        if row['substance_id']:
            groups[row['substance_id']].append((key, row))
    evidence = []
    for sid, members in groups.items():
        if len(members) < 2 and not any(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for _,r in members):
            continue
        signatures = {structure_signature(r['qualification']['specificity']) for _, r in members}
        if len(signatures) != 1:
            raise ValueError('SOURCE_ASSOCIATIONS_HAVE_DIFFERENT_CHEMICAL_IDENTITIES: ' + sid)
        domains = {'ChEBI' if key.startswith('CHEBI:') else 'CosIng' for key, _ in members}
        with closing(fixture.reader(permit.path)) as db:
            canonical_target = {table: db.execute('SELECT * FROM '+table+' WHERE substance_id=?',(sid,)).fetchall()
                                for table in ('substance_identity','substance_structure','substance_identifier')}
        evidence.append({'substance_id': sid, 'cross_domain': len(domains)>1,
                         'canonical_target': canonical_target,
                         'target_created_in_this_run': any(r['outcome']=='NEW_SUBSTANCE_CREATED' for _,r in members),
                         'members': [{'key': k, 'name': r['designation'], 'stratum': strata[k],
                                      'qualification': r['qualification'], 'receipt': r['receipt'],
                                      'outcome': r['outcome'],
                                      'source_revision_id': r['source_revision_id'],
                                      'deliberate_overlap_control': COSING_TARGETS.get(k) in dict(members)
                                          or k in COSING_TARGETS.values()} for k, r in members]})
    return evidence


def review_packets(folder, results, manifest):
    prior = read(PREVIOUS / 'decisions.json')
    packets = {}
    strata = {r['key']: r['stratum'] for r in manifest['selection']}
    for key, row in results.items():
        packet = read(DATA/'packets'/(key.replace(':','_')+'.json'))
        graphs = (packet.get('analysis') or {}).get('candidate_graphs', [])
        specificity = row['qualification'].get('specificity') or {}
        risk = []
        exact = row['status'] == 'RESOLVED_SUBSTANCE'
        native = (packet.get('analysis') or {})
        if native.get('holds') or native.get('scope_evidence'):
            risk.append('NATIVE_SCOPE_OR_REPRESENTATION_WARNING')
        d = next((g['validated_graph'] for g in graphs if g.get('validated_graph')), {})
        # CosIng specificity stores the admitted graph with source qualification.
        if not d and specificity.get('smiles'):
            from canonical_registry.chemistry import describe
            d = describe(specificity['smiles'])
        if d.get('components', 1)>1: risk.append('MULTICOMPONENT')
        if d.get('stereo'): risk.append('STEREOCHEMISTRY')
        if d.get('isotopes'): risk.append('ISOTOPE')
        if d.get('charge'): risk.append('CHARGED_FORM')
        if len(d.get('smiles', ''))>90: risk.append('COMPLEX_GRAPH')
        old = prior.get(key)
        changed = (old is not None and (old['status'] != row['status'] or
                   exact and structure_signature(old['qualification']['specificity']) !=
                   structure_signature(specificity)))
        packets[key] = {'key': key, 'name': row['designation'], 'status': row['status'],
            'stratum': strata[key], 'changed_from_successful_100': changed,
            'newly_evaluated_exact': exact and old is None, 'risk': risk,
            'source_packet': str(DATA/'packets'/(key.replace(':','_')+'.json')),
            'decision': row, 'documentary_review_required': exact or bool(risk)}
    atomic(folder/'review_packets.json', packets)
    # Deterministic accepted/unresolved samples within every domain/stratum.
    groups = defaultdict(list)
    for key, p in packets.items():
        groups[(strata[key], p['status'], 'ChEBI' if key.startswith('CHEBI:') else 'CosIng')].append(key)
    sample = sorted({k for group in groups.values() for k in sorted(group, key=lambda k:digest(['review-v1', k]))[:3]})
    atomic(folder/'stratified_review_sample.json', sample)
    return packets


def checkpoint(number, permit, concepts, meta, results, measurements, manifest, initialization, peak):
    folder = DATA/f'checkpoint_{number}'
    folder.mkdir(exist_ok=True)
    checks, canonical, graph = integrity(permit, concepts, meta, list(results.values()))
    comparison = {}
    previous = read(PREVIOUS/'decisions.json')
    for key, row in results.items():
        if key not in previous: continue
        old = previous[key]
        a, b = semantic(old), semantic(row)
        if a != b:
            comparison[key] = {'previous': a, 'current': b}
    if number == 100 and comparison:
        raise ValueError('FIRST_100_CHEMICAL_BEHAVIOR_CHANGED')
    reuse = reuses(results, manifest, permit)
    form_checks = forms(results)
    bydomain = {d: dict(Counter(r['status'] for k,r in results.items()
                    if k.startswith('CHEBI:') == (d=='ChEBI'))) for d in ('CosIng','ChEBI')}
    with closing(fixture.reader(permit.path)) as db:
        substance_count = db.execute('SELECT count(*) FROM substance_identity').fetchone()[0]
        source_requests = db.execute('SELECT count(*) FROM stage_c_request').fetchone()[0]
        if source_requests != number: raise ValueError('SOURCE_CHECKPOINT_COUNT_MISMATCH')
    summary = {'records': number, 'counts': dict(Counter(r['status'] for r in results.values())),
        'domain_status': bydomain, 'domains': dict(Counter('ChEBI' if k.startswith('CHEBI:') else 'CosIng' for k in results)),
        'outcomes': dict(Counter(r['outcome'] for r in results.values())), 'canonical_count': substance_count,
        'new_identities': substance_count-meta['baseline_counts']['Substance'],
        'existing_identities_reused': sum(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for r in results.values()),
        'cross_domain_groups': sum(r['cross_domain'] for r in reuse),
        'cross_domain_reuse_events': sum(len(r['members'])-1 for r in reuse if r['cross_domain']),
        'aliases': sum(bool(r['exact_alias']) for r in results.values()),
        'review_holds': sum(r['qualification']['eligibility']=='REVIEW_HOLD' for r in results.values()),
        'checks': checks, 'forms': form_checks, 'processing_seconds': sum(r['process_seconds'] or 0 for r in measurements),
        'translation_seconds': sum(r['translation_seconds'] or 0 for r in measurements),
        'missing_original_timings':sum(r.get('recovered_after_interruption_without_original_clock',False) for r in measurements),
        'initialization_seconds': initialization, 'peak_sampled_python_rss': peak,
        'registry_bytes': permit.path.stat().st_size,
        'decisions_digest': digest(results), 'canonical_digest': canonical,
        'rdf_digest': digest(sorted(tuple(str(v) for v in t) for t in graph)),
        'files': [file_digest(p) for p in (permit.path, concepts.path, derived_index.CACHE)],
        'chemical_precision_measured': False, 'gate': 'ENGINEERING_VERIFIED_AWAITING_DOCUMENTARY_REVIEW'}
    atomic(folder/'decisions.json', results)
    atomic(folder/'measurements.json', measurements)
    atomic(folder/'reuse_evidence.json', reuse)
    atomic(folder/'first_100_comparison.json', comparison)
    review_packets(folder, results, manifest)
    graph.serialize(destination=folder/'mappings.ttl', format='turtle')
    # Preserve the last verified checkpoint independently of the growing fixture.
    for path, name in ((permit.path, 'substances.sqlite'),(concepts.path,'concepts.sqlite')):
        destination = folder/name
        if not destination.exists():
            with closing(fixture.reader(path)) as origin, closing(__import__('sqlite3').connect(destination)) as target:
                origin.backup(target)
    summary['backups'] = {p.name:file_digest(p) for p in (folder/'substances.sqlite',folder/'concepts.sqlite')}
    verify()
    atomic(folder/'summary.json', summary)
    print('CHECKPOINT_ENGINEERING_VERIFIED', number, summary['counts'], flush=True)
    return summary


def run(until, *, replay=False):
    manifest = prepare_manifest()
    if not read(DATA/'gate_b.json')['pass']:
        raise ValueError('PERFORMANCE_GATE_NOT_PASSED')
    if (DATA/'quarantine.json').exists():
        raise PermissionError('DISPOSABLE_EXPERIMENT_QUARANTINED')
    spec = manifest['selection'][:until]
    for previous in CHECKPOINTS:
        if previous < until:
            if not read(DATA/f'checkpoint_{previous}'/'review_gate.json')['pass']:
                raise ValueError('PREVIOUS_CHECKPOINT_NOT_REVIEWED')
            if not read(DATA/f'checkpoint_{previous}'/'replay.json')['identical']:
                raise ValueError('PREVIOUS_CHECKPOINT_REPLAY_NOT_VERIFIED')
    name = 'growing'
    root = DATA/name
    t = perf_counter()
    if (root/'fixture'/'fixture.json').exists():
        permit, concepts, meta = fixture.open_fixture(root/'fixture')
        initialization = perf_counter()-t
    elif replay:
        raise ValueError('REPLAY_REQUIRES_EXECUTION')
    else:
        root.mkdir(exist_ok=True)
        permit, concepts, meta = clone(name)
        initialization = perf_counter()-t
        atomic(root/'initialization.json', {'clone_seconds': initialization})
    _, rows, warehouse, cyst = sealed_inputs()
    cache = derived_index.CACHE
    derived_index.CACHE = use_cache(name)
    previous_files = [file_digest(p) for p in (permit.path, concepts.path, derived_index.CACHE)]
    results, measurements = {}, []
    peak = psutil.Process().memory_info().rss
    elapsed_start = perf_counter()
    try:
        with ExitStack() as stack, rdBase.BlockLogs(), StageTimings() as clock:
            t = perf_counter()
            native, adapter, jobs = engines(stack, permit, concepts, rows, warehouse, digest(manifest))
            initialization += perf_counter()-t
            for i, item in enumerate(spec, 1):
                key = item['key']
                t = perf_counter()
                with clock.record() as stages:
                    source, engine, total, found, analysis = source_job(item, native, adapter, jobs, cyst)
                    packet = {'source': asdict(source), 'analysis': analysis, 'candidates': found, 'total': total}
                    freeze_packet(DATA/'packets'/(key.replace(':','_')+'.json'), packet)
                    translated = perf_counter()
                    row = engine.process(source, found, total)
                is_replay = bool(row.pop('checkpoint_replay', False))
                if replay and not is_replay:
                    raise ValueError('REPLAY_CREATED_NEW_SOURCE_REVISION')
                if row['status']=='RESOLVED_SUBSTANCE' and (not row['current_mapping'] or
                        not row['search_complete'] or row['admission']!='AUTO_ACCEPT'):
                    raise ValueError('UNSUPPORTED_OR_UNCOMMITTED_EXACT_RESULT')
                results[key] = row
                peak = max(peak, psutil.Process().memory_info().rss)
                measurement = {'key': key, 'domain':item['domain'], 'status':row['status'], 'outcome':row['outcome'],
                    'translation_seconds':translated-t, 'process_seconds':perf_counter()-translated,
                    'transaction_seconds':row['transaction_seconds'], 'stages':stages,
                    'python_rss':psutil.Process().memory_info().rss}
                if not replay:
                    path = DATA/'timings'/f'{i:04}.json'
                    if is_replay and not path.exists():
                        measurement['recovered_after_interruption_without_original_clock'] = True
                        measurement['translation_seconds'] = None
                        measurement['process_seconds'] = None
                        measurement['stages'] = {}
                    if not path.exists(): atomic(path, measurement)
                    measurements.append(read(path))
                if i==1 or i%20==0:
                    print(i, key, row['status'], row['outcome'], round(perf_counter()-elapsed_start,2), flush=True)
            if replay:
                expected = read(DATA/f'checkpoint_{until}'/'summary.json')
                checks, canonical, graph = integrity(permit, concepts, meta, list(results.values()))
                after = [file_digest(p) for p in (permit.path, concepts.path, derived_index.CACHE)]
                if (after!=previous_files or digest(results)!=expected['decisions_digest'] or
                    canonical!=expected['canonical_digest'] or
                    digest(sorted(tuple(str(v) for v in t) for t in graph))!=expected['rdf_digest']):
                    raise ValueError('REPLAY_NOT_IDENTICAL')
                verify()
                atomic(DATA/f'checkpoint_{until}'/'replay.json', {'records':until,
                    'seconds':perf_counter()-elapsed_start,'identical':True,'files_unchanged':True,'checks':checks})
            else:
                checkpoint(until, permit, concepts, meta, results, measurements, manifest, initialization, peak)
    except BaseException as exc:
        atomic(DATA/'interruption.json', {'records_read':len(results), 'requested_checkpoint':until,
            'exception':type(exc).__name__, 'diagnostic':str(exc), 'last_verified_checkpoint':
            max((n for n in CHECKPOINTS if (DATA/f'checkpoint_{n}'/'review_gate.json').exists()),default=0)})
        raise
    finally:
        derived_index.CACHE = cache


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('execute','replay'))
    parser.add_argument('--until',type=int,choices=CHECKPOINTS,required=True)
    args=parser.parse_args()
    run(args.until,replay=args.operation=='replay')
