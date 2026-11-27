"""Freeze the existing CosIng population and produce planning bounds in read-only mode."""
from collections import Counter
from contextlib import closing
from pathlib import Path

from canonical_registry.cosing_pilot.stage_b_handoff import INDEX, REGISTRY
from canonical_registry.providers import DEFAULT_JAR
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.reader import ARTIFACT, INDEX as CHEBI_INDEX
from canonical_registry.stage_d.sustained_scalability_10000.execution import DEFAULTS

from .baseline import BASE, INCI, ROOT, STAGE_D, atomic, read, sha

POPULATION = 30360
CHECKPOINT_INTERVAL = 2500
MIB = 1024 ** 2
GIB = 1024 ** 3


def inventory():
    before = {str(path): sha(path) for path in (REGISTRY, INDEX)}
    with closing(fixture.reader(REGISTRY)) as registry, closing(fixture.reader(INDEX)) as handoff:
        for db in (registry, handoff):
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
        eligibility = {key: (referent, revision, version, outlined)
                       for key, referent, revision, version, outlined in handoff.execute(
            'SELECT concept_id,source_reference,source_revision,stage_b_version,eligibility FROM stage_c_eligibility')}
        rows = []
        for key, referent, registered, observed, present, hold, status in registry.execute(
            'SELECT d.concept_id,d.source_reference,d.registered_revision,h.observed_revision,h.present,'
            'h.continuity_hold,d.canonical_status FROM domain_concept d JOIN source_head h USING(concept_id) '
            'ORDER BY d.concept_id'
        ):
            assert key.startswith('CIC_') and key in eligibility
            e_ref, e_revision, e_version, e_status = eligibility[key]
            assert e_ref == referent
            rows.append({'concept_id': key, 'source_reference': referent, 'registered_revision': registered,
                         'observed_revision': observed, 'stage_b_version': e_version, 'eligibility': e_status,
                         'canonical_status': status,
                         'source_review_required': not present or bool(hold) or observed != registered or e_revision != registered})
    assert len(rows) == len({r['concept_id'] for r in rows}) == len(eligibility) == POPULATION
    assert {str(path): sha(path) for path in (REGISTRY, INDEX)} == before
    return rows, before


def bounds(starting_bytes, historical, *, scale_low=1., scale_high=1.):
    result = {}
    checkpoints = [*range(CHECKPOINT_INTERVAL, POPULATION, CHECKPOINT_INTERVAL), POPULATION]
    for tag, scale in (('lower', scale_low), ('upper', scale_high)):
        h = historical['scenarios'][tag]
        growth = h['growth_bytes_per_record_assumption']
        mean_mib = (starting_bytes + growth * POPULATION / 2) / MIB
        guard = h['guard_seconds_per_mib'] * mean_mib * scale
        process_hours = POPULATION * (guard + h['non_guard_seconds_per_record'] +
                         h['translation_seconds_per_record']) * h['uncertainty_multiplier'] / 3600
        # Scale the already measured separate planning overhead to the longer queue.
        overhead = h['checkpoint_replay_and_initialization_hours'] * POPULATION / historical['remaining_unexercised_cosing_records']
        storage = (2 * starting_bytes + POPULATION * (growth + historical['mean_record_artifact_bytes'])
                   + sum(starting_bytes + growth * i for i in checkpoints))
        result[tag] = {'total_hours': process_hours + overhead, 'processing_hours': process_hours,
                       'checkpoint_replay_initialization_hours': overhead,
                       'final_registry_gib': (starting_bytes + growth * POPULATION) / GIB,
                       'working_and_retained_storage_gib_before_headroom': storage / GIB}
    return result


def main():
    rows, source_digests = inventory()
    plan = ROOT / 'e2_registered_inventory.json'
    atomic(plan, rows)
    pins = read(STAGE_D / 'cohort/manifest.json')['initial_pins']
    permit, _, _ = fixture.open_fixture(ROOT / 'benchmark_starting_fixture')
    historical = read(STAGE_D / 'analysis/full_inci_planning_scenarios.json')
    ontology = (BASE.parent.parent.parent / '13. Materials Ontology/Ontology/substance_ontology.ttl').resolve()
    if not ontology.is_file():
        paths = read(STAGE_D / 'baseline_seal.json')['protected']
        ontology, = (Path(p) for p in paths
                     if Path(p).name == 'substance_ontology.ttl' and '13. Materials Ontology' in p)
    assert '0.8.0' in ontology.read_text(encoding='utf8')
    candidate = ROOT / 'recovery/transaction_probes/verified.json'
    planning_profiles = {'retained_guard_cost': bounds(permit.path.stat().st_size, historical)}
    if candidate.is_file() and read(ROOT / 'sql_selection.json')['apply_page_cache']:
        scan = read(ROOT / 'sql_selection.json')['fresh_connection_candidate_over_default']
        arms = read(candidate)['arms']
        ratios, current_guard_density = [], []
        for n in ('5000', '10000'):
            reference, tuned = (arms[n][arm] for arm in ('default', 'page_cache'))
            a, b = reference['statistics'], tuned['statistics']
            guards = lambda measures: sum(measures[key]['total'] for key in ('integrity_seconds', 'foreign_key_seconds'))
            ratios.extend((scan[n]['total_seconds'], guards(b) / guards(a)))
            for row in tuned['warm_records']:
                if row['outcome'] == 'CREATION_WITHHELD':
                    seconds = sum(row['stages'].get(stage, {}).get('exclusive', 0)
                                  for stage in ('sql_integrity_check', 'sql_foreign_key_check'))
                    current_guard_density.append(seconds / (tuned['checkpoint']['database_bytes'] / MIB))
        p90 = historical['scenarios']['upper']['guard_seconds_per_mib']
        planning_profiles['current_host_sensitivity'] = bounds(
            permit.path.stat().st_size, historical, scale_low=min(1., max(.7, min(ratios))),
            scale_high=max(1., max(current_guard_density, default=p90) / p90))
    source_digests.update({str(path): sha(path) for path in (ontology, DEFAULT_JAR, CHEBI_INDEX, ARTIFACT,
                            INCI / 'implementation_freeze.json', INCI / 'search_index_manifest.json')})
    retained_config = read(STAGE_D / 'run/config.json')
    plan_doc = {'prepared_records': len(rows), 'processed_records': 0,
                'population_manifest_sha256': sha(plan), 'canonical_status': Counter(r['canonical_status'] for r in rows),
                'source_holds': sum(r['source_review_required'] for r in rows),
                'source_digests': source_digests, 'starting_registry': pins, 'starting_substances': 562,
                'authorized_historical_fixture_promotion': False,
                'fresh_dispositions_required': POPULATION, 'stronger_later_evidence_enrichment_is_optional': True,
                'minimum_mapping_rate': None, 'deadlines_seconds': DEFAULTS, 'proposed_writer_count': 1,
                'proposed_writer_page_cache': read(ROOT / 'sql_selection.json')['apply_page_cache'],
                'source_evidence_configuration': {
                    'order': 'Stable concept ID with frozen source revision and payload digest per queued request',
                    'registered_population': str(REGISTRY), 'eligibility_and_stage_b': str(INDEX),
                    'prior_frozen_evidence_version': retained_config['evidence_version'],
                    'resolution_path': 'Existing CosIng adapter and Stage C qualification before Stage D matching',
                    'direct_lookup': 'Existing pinned local ChEBI index and applicable saved authority receipts',
                    'optional_acquisition': 'Latest INCI documentary and local ChEBI path for qualified revision-bound scope',
                    'reuse_requirement': 'Revalidate source revision and evidence, exact qualifier, current canonical target and complete matching',
                    'invalid_source_revision': 'Preserve registration and record a source review hold',
                },
                'planned_checkpoints': [1000, *range(CHECKPOINT_INTERVAL, POPULATION, CHECKPOINT_INTERVAL), POPULATION],
                'available_application_ram_gib': [4, 8], 'free_disk_headroom_gib': 20,
                'timing_basis_cosing_records': historical['basis_cosing_records'], 'planning_scenarios': planning_profiles,
                'planning_limits': ['Mixed historical page growth is a proxy for CosIng-only growth.',
                                    'Checkpoint snapshots and mirrors are retained locally.',
                                    'Host contention, input staging and the final audit footprint can move the envelope.',
                                    'Candidate retrieval and exact admission require the approved policy per source revision.']}
    atomic(ROOT / 'e2_preparation.json', plan_doc)
    print('E2_INVENTORY_FROZEN', len(rows), dict(plan_doc['canonical_status']), flush=True)


if __name__ == '__main__':
    main()
