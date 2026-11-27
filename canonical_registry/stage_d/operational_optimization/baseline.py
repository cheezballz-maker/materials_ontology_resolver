"""Seal the actual current implementation, policies and historical evidence."""
import hashlib
import json
from pathlib import Path
import shutil
from canonical_registry.stage_d.ontology_conformance_v1.freeze import read,write

ROOT=Path(__file__).parent
BASE=ROOT.parents[1]
PRIOR=ROOT.parent/'ontology_conformance_v1'

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def implementation():
    dirs=('', 'canonical_registry_matching','canonical_substance_creation','controlled_identity_reuse')
    return {p.relative_to(BASE).as_posix():sha(p) for d in dirs for p in sorted((BASE/d).glob('*.py'))}

def freeze():
    seal=ROOT/'baseline_seal.json'
    if seal.exists():raise FileExistsError('Operational baseline already sealed')
    from canonical_registry.identity_sufficiency.evaluate import _guards
    from canonical_registry.providers import DEFAULT_JAR
    assert sha(DEFAULT_JAR)=='fbe6341085833b161bc21a038d98c4b81fdfe6500de98e6442dee831adefcb0a'
    paths=set(read(PRIOR/'data/prechange_integrity.json')) | set(_guards())
    paths.update(str(p.resolve()) for p in PRIOR.rglob('*') if p.is_file() and 'opsin_fork' not in p.parts)
    # Fixture metadata points to capability-limited files outside the report folder.
    for p in (PRIOR/'evaluation').rglob('fixture.json'):
        d=read(p);paths.add(d['capability']['path']);paths.add(d['concept'])
    code=implementation()
    for name,expected in code.items():
        target=ROOT/'baseline_code'/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(BASE/name,target);assert sha(target)==expected
    immutable_dirs=('identity_sufficiency','authoritative_lookup','identity_reconciliation',
          'source_evidence_adapters','source_candidate_correspondence','chemical_correspondence_hardening',
          'charge_dimension_evidence','nsc_architecture_experiment','nsc002_experiment')
    policy={p.relative_to(BASE).as_posix():sha(p) for d in immutable_dirs for p in (BASE/d).rglob('*.py') if '__pycache__' not in p.parts}
    for name in ('chemistry.py','policy.py','form_characterizer.py','identity_comparator.py','providers.py',
                 'stage_d/adapters.py','stage_d/integration.py','stage_d/chebi_full/adapter.py',
                 'stage_c/referent_verification.py','stage_c/source_identity_safety.py'):
        policy[name]=sha(BASE/name)
    write(seal,{'protected':{p:sha(p) if Path(p).exists() else None for p in sorted(paths)},
        'implementation':code,'chemical_policy':policy,'parser':{'path':str(DEFAULT_JAR.resolve()),'sha256':sha(DEFAULT_JAR)},
        'chemical_reference':sha(PRIOR/'evaluation/matched_1000/decisions.json'),
        'baseline_counts':read(PRIOR/'evaluation/matched_1000/summary.json'),
        'cache_condition':'Each measured run gets a fresh EMPTY cache inside the existing permitted managed cache directory; process starts cold. No historical cache seed.',
        'prior_measurement_issue':'Prior conformance harness cache path is outside DerivedIndex allowed directories, causing silent uncached fallback. Historical timings are not used as controlled performance baseline.'})
    print('SEALED',len(paths),'protected paths',len(code),'implementation modules',flush=True)

def verify(*,allowed=()):
    s=read(ROOT/'baseline_seal.json');differences={}
    for name,value in s['chemical_policy'].items():
        if sha(BASE/name)!=value:differences['policy:'+name]={'before':value,'after':sha(BASE/name)}
    for name,old in s['protected'].items():
        new=sha(name) if Path(name).exists() else None
        if new!=old:
            p=Path(name);rel=p.resolve().relative_to(BASE.resolve()).as_posix() if p.resolve().is_relative_to(BASE.resolve()) else None
            if rel not in allowed:differences[name]={'before':old,'after':new}
    assert sha(s['parser']['path'])==s['parser']['sha256']
    result={'pass':not differences,'protected_paths':len(s['protected']),'unchanged_chemical_policy_modules':len(s['chemical_policy']),
            'unexpected_changes':differences,'production_registry_changes':0 if not differences else 'INVESTIGATE',
            'ontology_and_parser_changed':False if not differences else 'INVESTIGATE'}
    write(ROOT/'integrity_verification.json',result)
    if differences:raise ValueError('FROZEN_POLICY_OR_EVIDENCE_CHANGED')
    return result

if __name__=='__main__':freeze()
