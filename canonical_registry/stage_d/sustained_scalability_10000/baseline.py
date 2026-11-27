"""Protect current chemistry, source populations and historical experiments."""
import argparse
import hashlib
import json
from pathlib import Path
from canonical_registry.stage_d.operational_optimization.baseline import sha,implementation
from canonical_registry.stage_d.operational_optimization.run import atomic

ROOT=Path(__file__).resolve().parent
BASE=ROOT.parents[1]
OP=ROOT.parent/'operational_optimization'
PRIOR=ROOT.parent/'ontology_conformance_v1'

def read(path):return json.loads(Path(path).read_text(encoding='utf8'))

def seal():
    output=ROOT/'baseline_seal.json'
    if output.exists():raise FileExistsError(output)
    old=read(OP/'baseline_seal.json')
    paths=set(old['protected'])
    paths.update(str(p.resolve()) for p in OP.rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    for file in OP.rglob('fixture.json'):
        metadata=read(file)
        if 'capability' in metadata:paths.update((metadata['capability']['path'],metadata['concept']))
    from canonical_registry.stage_d.chebi_full.reader import INDEX,ARTIFACT,SHA256
    from canonical_registry.cosing_pilot.stage_b_handoff import INDEX as CI,REGISTRY
    from canonical_registry.providers import DEFAULT_JAR
    paths.update(map(str,(INDEX,ARTIFACT,CI,REGISTRY)))
    assert sha(ARTIFACT)==SHA256
    assert sha(DEFAULT_JAR)=='fbe6341085833b161bc21a038d98c4b81fdfe6500de98e6442dee831adefcb0a'
    atomic(output,{'protected':{p:sha(p) if Path(p).exists() else None for p in sorted(paths)},
        'implementation':implementation(),'chemical_policy':{p:sha(BASE/p) for p in old['chemical_policy']},
        'parser':{'path':str(DEFAULT_JAR),'sha256':sha(DEFAULT_JAR)},
        'reference_manifest':sha(OP/'runs/optimized_full_1000/manifest.json'),
        'reference_decisions':sha(OP/'runs/optimized_full_1000/decisions.json'),
        'initial_pins':read(PRIOR/'evaluation/matched_1000/manifest.json')['initial_pins'],
        'source_indexes':{str(p):sha(p) for p in (INDEX,CI,REGISTRY)}})
    print('BASELINE_SEALED',len(paths),flush=True)

def verify():
    frozen=read(ROOT/'baseline_seal.json');changes={}
    assert implementation()==frozen['implementation'],'FROZEN_RESOLVER_IMPLEMENTATION_CHANGED'
    for path,value in frozen['protected'].items():
        current=sha(path) if Path(path).exists() else None
        if current!=value:changes[path]={'before':value,'after':current}
    for name,value in frozen['chemical_policy'].items():assert sha(BASE/name)==value,name
    result={'pass':not changes,'unexpected_changes':changes,'protected_paths':len(frozen['protected']),
        'unchanged_implementation_modules':len(frozen['implementation']),'production_changes':0 if not changes else 'INVESTIGATE'}
    atomic(ROOT/'protected_integrity.json',result)
    assert not changes,'PROTECTED_FILES_CHANGED'
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['seal','verify']);a=p.parse_args()
    print(seal() if a.operation=='seal' else verify(),flush=True)
