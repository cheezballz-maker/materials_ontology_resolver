"""Fresh, resumable matched 1,000-record experiment; original inputs stay read only."""
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import asdict
import argparse
import json
import shutil
from time import perf_counter
from pathlib import Path
import xml.etree.ElementTree as ET
from rdkit import rdBase
from canonical_registry.authoritative_lookup.sources import file_digest
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import engines, CACHE as SEED_CACHE
from canonical_registry.stage_d.evaluate import sealed_inputs, protected, integrity
from canonical_registry.stage_d.reliability_1000.experiment import selection, source_job, semantic
from canonical_registry.stage_d.reliability_1000.run import forms, reuses
from canonical_registry.stage_d.adapters import with_documented_structure
from .freeze import ROOT, read, write, sha
from .controls import saved, documents, requalified
import derived_index

RUN = ROOT/'evaluation/matched_1000'
CACHE = RUN/'derived_index.sqlite'

def atomic(path,value):
    p=Path(path);tmp=p.with_suffix('.pending');write(tmp,value);tmp.replace(p)

def code():
    base=ROOT.parents[1]
    paths=['providers.py','stage_d/chebi_full/adapter.py','stage_d/adapters.py','stage_d/integration.py',
           'stage_c/referent_verification.py','stage_c/source_identity_safety.py']
    return {p:sha(base/p) for p in paths} | {'runner':sha(__file__)}

def checkpoints(permit,concepts,meta,results,timings,spec):
    checks,canonical,graph=integrity(permit,concepts,meta,list(results.values()))
    reuse=reuses(results,{'selection':spec},permit)
    with closing(fixture.reader(permit.path)) as db:
        count=db.execute('SELECT count(*) FROM substance_identity').fetchone()[0]
        requests=db.execute('SELECT count(*) FROM stage_c_request').fetchone()[0]
    assert requests==len(results)
    summary={'records':len(results),'domains':dict(Counter('ChEBI' if k.startswith('CHEBI:') else 'CosIng' for k in results)),
        'counts':dict(Counter(r['status'] for r in results.values())),
        'domain_status':{d:dict(Counter(r['status'] for k,r in results.items() if k.startswith('CHEBI:')==(d=='ChEBI'))) for d in ['CosIng','ChEBI']},
        'outcomes':dict(Counter(r['outcome'] for r in results.values())),
        'canonical_count':count,'new_identities':count-meta['baseline_counts']['Substance'],
        'existing_identities_reused':sum(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for r in results.values()),
        'cross_domain_reuse_events':sum(len(r['members'])-1 for r in reuse if r['cross_domain']),
        'cross_domain_groups':sum(r['cross_domain'] for r in reuse),
        'aliases':sum(bool(r['exact_alias']) for r in results.values()),'checks':checks,'forms':forms(results),
        'canonical_digest':canonical,'decisions_digest':digest(results),
        'processing_seconds':sum(t['process_seconds'] for t in timings),'translation_seconds':sum(t['translation_seconds'] for t in timings),
        'files':{str(p):file_digest(p) for p in (permit.path,concepts.path,CACHE)},
        'chemical_precision_measured':False}
    atomic(RUN/'summary.json',summary);atomic(RUN/'reuse_evidence.json',reuse)
    graph.serialize(destination=RUN/'mappings.ttl',format='turtle')
    print('CHECKPOINT',len(results),summary['counts'],summary['checks'],flush=True)
    return summary

def run(*,replay=False):
    for name in ['core_regressions.xml','new_controls.xml']:
        suites=list(ET.parse(ROOT/'evaluation'/name).getroot().iter('testsuite'))
        if not suites or any(int(s.get(k,0)) for s in suites for k in ['failures','errors']):
            raise ValueError('REGRESSION_GATE_FAILED:'+name)
    assert read(ROOT/'evaluation/source_controls.json')['all_pass']
    assert read(ROOT/'evaluation/parser_validation.json')['all_pass']
    spec=selection();_,rows,warehouse,cyst=sealed_inputs();docs=documents()
    current={'controls':sha(ROOT/'data/frozen_controls.json'),'code':code(),
             'selection':spec,'source_packets':{r['key']:sha(ROOT.parent/'reliability_1000/data/packets'/(r['key'].replace(':','_')+'.json')) for r in spec},
             'documentary_specifications':docs,'initial_pins':protected()[3]}
    RUN.mkdir(parents=True,exist_ok=True)
    if (RUN/'manifest.json').exists():
        if current!=read(RUN/'manifest.json'):raise ValueError('MATCHED_EXECUTION_INPUTS_CHANGED')
        permit,concepts,meta=fixture.open_fixture(RUN/'fixture')
    else:
        if replay:raise ValueError('NO_MATCHED_RUN_TO_REPLAY')
        permit,concepts,meta=fixture.initialize(RUN/'fixture',current['initial_pins'],compact=True)
        assert meta['baseline_counts']['Substance']==562
        atomic(RUN/'manifest.json',current)
        shutil.copyfile(SEED_CACHE,CACHE)
    before={str(p):file_digest(p) for p in (permit.path,concepts.path,CACHE)}
    old_cache=derived_index.CACHE;derived_index.CACHE=CACHE
    results={};timings=[];started=perf_counter()
    try:
        with ExitStack() as stack,rdBase.BlockLogs():
            native,adapter,jobs=engines(stack,permit,concepts,rows,warehouse,digest(current))
            # Existing gates receive the two reviewed documentary scope records.
            configured=set()
            for engine,_,_,_ in jobs.values():
                if id(engine) not in configured:
                    engine.stage_c.lookup.scope_documents=list(engine.stage_c.lookup.scope_documents or ())+list(docs.values())
                    configured.add(id(engine))
            native.stage_c.lookup.scope_documents=list(docs.values())
            for i,item in enumerate(spec,1):
                key=item['key'];t=perf_counter();original=saved(key)
                source,engine,total,found,analysis=source_job(item,native,adapter,jobs,cyst)
                if item['domain']=='ChEBI':
                    # Native packet is byte-for-byte the same source revision;
                    # only current evidence qualification is recomputed.
                    from canonical_registry.stage_d.chebi_full.adapter import Translation
                    source=requalified(original,Translation(source,analysis))
                else:
                    if digest(asdict(source))!=digest(asdict(original)):
                        raise ValueError('FROZEN_COSING_ENVELOPE_CHANGED:'+key)
                if key=='CIC_00026932':
                    source=with_documented_structure(source,docs[key],adapter.name_parser)
                    engine,total,found=native,0,()
                if source.revision!=original.revision:raise ValueError('SOURCE_REVISION_CHANGED:'+key)
                translated=perf_counter()
                result=engine.process(source,found,total)
                was_replay=result.pop('checkpoint_replay',False)
                if replay and not was_replay:raise ValueError('NONIDEMPOTENT_REPLAY:'+key)
                path=RUN/'decisions'/(key.replace(':','_')+'.json')
                if path.exists() and semantic(read(path))!=semantic(result):
                    raise ValueError('RESUMED_DECISION_CHANGED:'+key)
                results[key]=result
                if not replay:
                    if not path.exists():atomic(path,result)
                    packet=RUN/'packets'/(key.replace(':','_')+'.json')
                    if not packet.exists():atomic(packet,{'source':asdict(source),'analysis':analysis,'documentary':docs.get(key)})
                    timing=RUN/'timings'/f'{i:04}.json'
                    if not timing.exists():atomic(timing,{'key':key,'translation_seconds':translated-t,'process_seconds':perf_counter()-translated})
                    timings.append(read(timing))
                    if i in (100,250,500,1000):checkpoints(permit,concepts,meta,results,timings,spec)
                else:
                    expected=read(path)
                    if semantic(result)!=semantic(expected):raise ValueError('REPLAY_CHEMICAL_CHANGE:'+key)
                print(i,key,result['status'],result['outcome'],round(perf_counter()-t,3),flush=True)
            if replay:
                after={str(p):file_digest(p) for p in (permit.path,concepts.path,CACHE)}
                if before!=after:raise ValueError('REPLAY_WROTE_REGISTRY_OR_INDEX')
                atomic(RUN/'replay.json',{'pass':True,'records':len(results),'unchanged_files':after,
                                        'seconds':perf_counter()-started,'decision_digest':digest(results)})
            else:
                atomic(RUN/'decisions.json',results)
                atomic(RUN/'execution.json',{'completed':True,'records':len(results),'seconds':perf_counter()-started,
                                           'source_revisions_preserved':True,'manifest_sha256':sha(RUN/'manifest.json')})
    finally:derived_index.CACHE=old_cache

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--replay',action='store_true');a=p.parse_args();run(replay=a.replay)
