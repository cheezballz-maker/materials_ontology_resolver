"""Source-only audit observations, with append-only cached deterministic tool calls."""
from collections import Counter
import json
from pathlib import Path
import sys
from time import perf_counter

from rdkit import rdBase
from .chemistry_checks import mol, features, plain, molecular_counts, formula_counts, relation

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT.parents[1]
sys.path.insert(0, str(REGISTRY))
from providers import Bridge  # deterministic adapters only; no external provider is instantiated


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_new(path, value):
    with Path(path).open('x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write('\n')


def observations(source):
    o = source['original']
    out = {'source_key': source['source_key'], 'domain': source['domain'], 'name': source['name'],
           'source_revision': source['source_revision'], 'definitions': [], 'formulas': [], 'charges': [],
           'names': [{'value': source['name'], 'role': 'PREFERRED_DESIGNATION', 'whole_binding': True}],
           'structures': [], 'inchikeys': [], 'identifiers': [], 'relationships': {}, 'annotation_evidence': []}
    if source['domain'] == 'ChEBI':
        out['definitions'] = [a['value'] for a in o['record']['assertions'] if a['predicate'].endswith('IAO_0000115')]
        for i, a in enumerate(o['record']['assertions']):
            p, v = a['predicate'], a['value']
            ref = f"source:{source['source_key']}@{source['source_revision']}#/original/record/assertions/{i}"
            if p.endswith('/smiles_string'):
                out['structures'].append({'kind': 'SMILES', 'value': v, 'origin': 'ChEBI FULL native', 'ref': ref})
            elif p.endswith('/inchi_string'):
                out['structures'].append({'kind': 'InChI', 'value': v, 'origin': 'ChEBI FULL native', 'ref': ref})
            elif p.endswith('/inchi_key_string'):
                out['inchikeys'].append({'value': v, 'ref': ref})
            elif p.endswith('/generalized_empirical_formula'):
                out['formulas'].append({'value': v, 'ref': ref})
            elif p.endswith('/charge'):
                out['charges'].append({'value': v, 'ref': ref})
            elif p.endswith('#hasDbXref'):
                out['identifiers'].append({'value': v, 'ref': ref})
            elif p.endswith(('#hasExactSynonym', '#hasRelatedSynonym', '#hasBroadSynonym', '#hasNarrowSynonym')):
                annotations = [ax for ax in o['record'].get('annotated_axioms', []) if any(
                    c['predicate'].endswith('#annotatedTarget') and c['value'] == v for c in ax.get('children', []))]
                iupac = any(any(c['value'].endswith('/IUPAC_NAME') for c in ax.get('children', [])) for ax in annotations)
                role = p.split('#')[-1] + ('/IUPAC_NAME' if iupac else '')
                out['names'].append({'value': v, 'role': role, 'whole_binding': p.endswith('#hasExactSynonym'), 'ref': ref})
        out['relationships'] = o.get('relationships', {})
    else:
        native = o['source']
        if native.get('description'):
            out['definitions'] = [native['description']]
        for i, a in enumerate(o['aliases']):
            kind, value = a.get('alias_type'), a['alias']
            ref = f"source:{source['source_key']}@{source['source_revision']}#/original/aliases/{i}"
            if kind in {'SMILES', 'INCHI'}:
                out['structures'].append({'kind': 'InChI' if kind == 'INCHI' else 'SMILES', 'value': value,
                                          'origin': 'CosIng imported metadata/' + str(a.get('source')), 'ref': ref})
            elif kind == 'INCHI_KEY':
                out['inchikeys'].append({'value': value, 'ref': ref})
            elif kind == 'MOLECULAR_FORMULA':
                out['formulas'].append({'value': value, 'ref': ref})
            elif kind in {'CAS_NO', 'EC_NO'}:
                out['identifiers'].append({'value': kind + ':' + value, 'ref': ref})
            elif kind in {'IUPAC', 'INCI'}:
                out['names'].append({'value': value, 'role': kind + '/' + str(a.get('source')),
                                     'whole_binding': kind == 'INCI', 'ref': ref})
    # Keep preferred input query exactly; no salt/stereo/punctuation removal.
    out['names'][0]['ref'] = f"source:{source['source_key']}@{source['source_revision']}#/name"
    return out


def collect(group):
    sources = read(ROOT / 'work/source_only.json')
    accepted = set(read(ROOT / 'work/accepted_keys.json'))
    keys = sorted(accepted if group == 'accepted' else set(sources) - accepted)
    if group == 'unresolved' and not (ROOT / 'blind/accepted.freeze.json').exists():
        raise ValueError('Accepted assessment must be frozen before unresolved audit')
    destination = ROOT / 'work' / (group + '_checks.json')
    if destination.exists():
        raise FileExistsError(destination)
    build = ROOT / 'work/java'
    build.mkdir(exist_ok=True)
    cache_path = ROOT / 'work/name_checks.jsonl'
    name_cache = {}
    if cache_path.exists():
        for line in cache_path.read_text(encoding='utf-8').splitlines():
            item = json.loads(line); name_cache[item['query']] = item
    bridge = Bridge(timeout=6, build_directory=build)
    checks = {}
    started = perf_counter()
    try:
        for ordinal, key in enumerate(keys, 1):
            row = observations(sources[key])
            row['graph_checks'] = []
            for structure in row['structures']:
                result = dict(structure)
                try:
                    m = mol(structure['value'], structure['kind'])
                    result.update(valid=True, graph=features(m), elemental_counts=molecular_counts(m))
                    if structure['kind'] == 'SMILES':
                        result['official'] = bridge.official(result['graph'])
                except Exception as exc:
                    result.update(valid=False, error=str(exc))
                row['graph_checks'].append(result)
            row['name_checks'] = []
            seen = set()
            # Preferred + exact typed synonyms; related names remain context, never independent whole bindings.
            for name in row['names']:
                if not (name['whole_binding'] or 'IUPAC' in name['role']) or name['value'] in seen:
                    continue
                seen.add(name['value'])
                query = plain(name['value'])
                if query not in name_cache:
                    result = bridge.opsin(query)
                    if result.get('smiles'):
                        try:
                            result['graph'] = features(mol(result['smiles']))
                        except Exception as exc:
                            result['parse_error'] = str(exc)
                    with cache_path.open('a', encoding='utf-8') as f:
                        f.write(json.dumps(result, ensure_ascii=False) + '\n')
                    name_cache[query] = result
                row['name_checks'].append({**name, 'opsin': name_cache[query]})
            row['elapsed_seconds'] = perf_counter() - started
            checks[key] = row
            if ordinal % 25 == 0:
                print(group, ordinal, '/', len(keys), round(perf_counter() - started, 2), 's', flush=True)
        write_new(destination, {'rdkit': rdBase.rdkitVersion, 'bridge_jar_sha256': bridge.digest,
                                'records': checks, 'seconds': perf_counter() - started})
        print('SOURCE_CHECKS_COMPLETE', group, len(checks), flush=True)
    finally:
        bridge.close()


if __name__ == '__main__':
    collect(sys.argv[1])
