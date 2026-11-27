"""Profile the historical run and freeze source-only diagnostic and holdout views."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
OLD = ROOT.parent / 'sustained_scalability_10000'
SEED = 'stage-d-inci-evidence-300-v1'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def write(path, value):
    with path.open('w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write('\n')


def sha(path):
    with path.open('rb') as stream:
        from hashlib import file_digest
        return file_digest(stream, 'sha256').hexdigest()


def rank(key, purpose):
    return sha256(f'{SEED}|{purpose}|{key}'.encode()).hexdigest()


def packet(key):
    return read(OLD / 'run/packets' / (key + '.json'))


def original_source(p):
    body = p['source']['revision']['payload']
    return body['source'], body['aliases']


def baseline(key):
    return read(OLD / 'run/decisions' / (key + '.json'))


def populated(values):
    return any(isinstance(v, str) and v.strip() for v in (values or []))


def inspect():
    manifest = read(OLD / 'cohort/manifest.json')
    counts = {}
    eligible = []
    controls = []
    operations = {}
    for item in manifest['selection']:
        if item['domain'] != 'CosIng':
            continue
        key = item['key']
        p = packet(key)
        result = baseline(key)
        native, aliases = original_source(p)
        claims = p['source']['referent']['evidence']['claims']
        timing = read(OLD / 'run/timings' / (key + '.json'))['stages']
        types = {a['alias_type'] for a in aliases if a.get('alias')}
        graphs = [c for c in claims if c['kind'] in {'SMILES', 'INCHI'}]
        indicators = {
            'original_inci': bool(native['inci']),
            'original_definition': bool((native.get('description') or '').strip()),
            'native_cas': populated(native.get('cas_nos')),
            'native_ec': populated(native.get('ec_nos')),
            'native_source_reference_and_revision': bool(p['source']['revision']['source_revision'] and native['inci_id']),
            'source_structure_field': any(native.get(k) for k in ('smiles', 'inchi', 'structure')),
            'companion_typed_iupac': 'IUPAC' in types,
            'companion_related_terminology': bool(types & {'IUPAC', 'INN_ISO_AN', 'INCI', 'INCI_USA'}),
            'companion_distinct_terminology': any(a['alias_type'] in {'IUPAC', 'INN_ISO_AN', 'INCI', 'INCI_USA'}
                and isinstance(a.get('alias'), str) and a['alias'].strip()
                and a['alias'].strip().casefold() != native['inci'].strip().casefold() for a in aliases),
            'companion_reported_structures': bool(types & {'SMILES', 'INCHI'}),
            'stage_b_retained_opsin_graph': p['source']['referent']['preferred_name_graph_retained'],
            'opsin_graph_observation': any(c['authority'] == 'OPSIN' for c in graphs),
            'prior_non_opsin_structure_observation': any(c['authority'] != 'OPSIN' for c in graphs),
            'revision_bound_documented_structure': any(c['claim_id'].startswith('documented-structure:') for c in graphs),
            'direct_structure_grant_whole_referent': any(c['scope'] == 'WHOLE_REFERENT' and
                                                         {'STRUCTURE', 'REFERENT'} <= set(c['grants']) for c in graphs),
            'saved_warehouse_candidates': bool(p['candidates']),
            'full_release_chebi_lookup': False,
            'fresh_external_network_acquisition': False,
            'saved_provider_candidate_assessed': any('authority_entity' in c
                for c in result.get('candidate_diagnostics', [])),
            'saved_chebi_candidate_assessed': any(str(c.get('authority', '')).lower() == 'chebi'
                for c in result.get('candidate_diagnostics', [])),
            'missing_definition_illustration_signal': bool(re.search(
                r'\b(?:formula|structure|diagram)(?:\s+below)?\s*[:.]?\s*$', native.get('description') or '', re.I)),
            'archived_source_definition_examined': any(c['kind'] == 'DEFINITION' and 'SOURCE_RECORD' in c['grants'] for c in claims),
            'measured_opsin_calls': 'opsin_candidate_generation' in timing,
            'measured_qualification': 'evidence_qualification' in timing,
            'measured_source_correspondence': 'source_correspondence' in timing,
            'measured_matching': 'complete_matching' in timing,
            'complete_candidate_search': result['search_complete'],
            'measured_admission': 'new_identity_admission' in timing,
        }
        pop = item['population']
        reasons = result['qualification']['reasons']
        for group in (pop, 'all'):
            count = counts.setdefault(group, Counter())
            count['records'] += 1
            count.update({k: int(bool(v)) for k, v in indicators.items()})
            count.update('companion_authority:' + a for a in {str(x.get('source')) for x in aliases})
        operations[key] = {'population': pop, 'indicators': indicators, 'engine': p['engine'],
                           'saved_candidate_total': p['total'], 'qualification': result['qualification']['eligibility'],
                           'reason_codes': reasons, 'status': result['status']}
        if pop == 'additional_9000' and result['status'] == 'UNRESOLVED':
            eligible.append(item)
        if result['status'] == 'RESOLVED_SUBSTANCE':
            controls.append({**item, 'target': result['substance_id']})
    assert len(eligible) == 5843 and len(controls) == 29
    write(ROOT / 'source_data_completeness.json', counts)
    write(ROOT / 'historical_operations.json', operations)
    write(ROOT / 'controls.json', controls)
    return eligible, operations


def freeze(eligible, operations):
    manifest_path = ROOT / 'cohort.json'
    if manifest_path.exists():
        raise FileExistsError(manifest_path)
    ordered = sorted(eligible, key=lambda i: rank(i['key'], 'representative'))
    representative = ordered[:240]
    available = {i['key']: i for i in ordered[240:]}
    categories = ('discrete', 'binding', 'scope', 'composition', 'identifiers',
                  'nomenclature', 'conflict', 'chebi_opportunity')
    quotas = (8, 8, 8, 8, 7, 7, 7, 7)
    pools = {c: [] for c in categories}
    for key, item in available.items():
        parent, aliases = original_source(packet(key))
        name, description = parent['inci'], parent.get('description') or ''
        reasons = '|'.join(operations[key]['reason_codes'])
        types = {a['alias_type'] for a in aliases}
        ids = bool(parent.get('cas_nos') or parent.get('ec_nos'))
        signals = (
            re.search(r'\b(?:ACID|ONE|ALCOHOL|ACETATE|CHLORIDE)\b', name) and len(name) < 40,
            'WHOLE_REFERENT' in reasons,
            'NONDISCRETE' in reasons and ids,
            re.search(r'\b(?:ratio|formula|stoichiometr|salt of|ester of|composed of)\b', description, re.I),
            ids and ('NO_SUFFICIENT' in reasons or 'BINDING' in reasons),
            'OPSIN' in reasons or 'IUPAC' in types,
            bool(re.search(r'CONFLICT|DISAGREE|CONTRADICT', reasons)),
            ids and 'IUPAC' in types,
        )
        for category, signal in zip(categories, signals):
            if signal:
                pools[category].append(key)
    targeted = {}
    for category, quota in zip(categories, quotas):
        ranked = sorted(pools[category], key=lambda key: rank(key, category))
        selected = [key for key in ranked if key not in targeted][:quota]
        assert len(selected) == quota, (category, len(selected))
        targeted.update((key, category) for key in selected)
    entries = []
    for group, items in (('development', representative[:160]), ('heldout', representative[160:]),
                         ('targeted', [available[k] for k in targeted])):
        source_only = []
        for i in items:
            key = i['key']
            p = packet(key)
            parent, aliases = original_source(p)
            r = p['source']['revision']['source_revision']
            assert r == i['revision']
            source_only.append({'key': key, 'revision': r, 'parent': parent, 'reported_companions': aliases})
            entries.append({'key': key, 'revision': r, 'group': group, 'target': targeted.get(key),
                            'packet_sha256': sha(OLD / 'run/packets' / (key + '.json'))})
        write(ROOT / ('source_only_' + group + '.json'), source_only)
    assert len({i['key'] for i in entries}) == 300
    write(manifest_path, {'seed': SEED, 'population': 5843, 'representative_inclusion_probability': 240 / 5843,
                          'targeted_pools': {c: len(pools[c]) for c in categories}, 'entries': entries,
                          'method': 'Uniform SHA-ranked sample of unresolved new CosIng. First 160 development, '
                                    'next 80 held out. Targeted draws use separate salted hashes within ordered '
                                    'overlapping diagnostic pools, excluding all already selected records.'})
    write(ROOT / 'cohort_seal.json', {'manifest_sha256': sha(manifest_path),
                                     'source_only_sha256': {g: sha(ROOT / ('source_only_' + g + '.json'))
                                                            for g in ('development', 'heldout', 'targeted')}})


if __name__ == '__main__':
    freeze(*inspect())
