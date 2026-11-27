"""Sequential, instrumented original/optimized runs against sealed source records."""
import argparse
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from time import perf_counter
from rdkit import rdBase
from canonical_registry.identity_sufficiency.contract import digest,structure_signature
from canonical_registry.authoritative_lookup.sources import write,read,file_digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import engines
from canonical_registry.stage_d.evaluate import sealed_inputs,integrity
from canonical_registry.stage_d.reliability_1000.experiment import source_job
from canonical_registry.stage_d.reliability_1000.run import forms,reuses
from canonical_registry.stage_d.adapters import with_documented_structure
from canonical_registry.stage_d.ontology_conformance_v1.controls import saved,documents,requalified
from canonical_registry.stage_d.chebi_full.adapter import Translation
from .baseline import ROOT,BASE,PRIOR,sha,implementation
from .instrumentation import Profile,Resources,aggregate
import derived_index

BENCHMARK=['CIC_00018580','CIC_00016716','CIC_00019456','CHEBI:52342','CHEBI:41237','CHEBI:30764',
 'CHEBI:17522','CHEBI:35459','CHEBI:16235','CHEBI:16424','CHEBI:17561','CHEBI:16375',
 'CHEBI:15366','CHEBI:30089','CHEBI:31404','CHEBI:15377','CHEBI:32598','CIC_00029493',
 'CIC_00026932','CHEBI:16521','CHEBI:77388','CHEBI:136921','CIC_00003114','CIC_00029718']

def atomic(path,value):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix('.pending');write(tmp,value);tmp.replace(p)

def outcome(result):
    q=result['qualification'];g=q.get('specificity')
    return {'status':result['status'],'outcome':result['outcome'],'qualification':q,
       'graph':list(structure_signature(g)) if g else None,'alias':result['exact_alias'],
       'admission':result['admission'],'matching_status':result['matching_status'],
       'form':result['qualified_form_assertion'],'search_complete':result['search_complete'],
       'source_system':result['source_system'],'source_record_id':result['source_record_id'],
       'source_concept_id':result['source_concept_id'],'source_revision':result['source_revision'],
       'source_revision_id':result['source_revision_id'],'exact_association':bool(result['current_mapping'])}

def source(item,native,adapter,jobs,cyst,docs):
    original=saved(item['key'])
    record,engine,total,found,analysis=source_job(item,native,adapter,jobs,cyst)
    if item['domain']=='ChEBI':record=requalified(original,Translation(record,analysis))
    elif digest(asdict(record))!=digest(asdict(original)):raise ValueError('FROZEN_SOURCE_ENVELOPE_CHANGED')
    if item['key']=='CIC_00026932':
        record=with_documented_structure(record,docs[item['key']],adapter.name_parser);engine,total,found=native,0,()
    assert record.revision==original.revision
    return record,engine,total,found

def run(name,version,*,keys=None,replay=False):
    if not name.replace('_','').isalnum():raise ValueError('SIMPLE_RUN_NAME_REQUIRED')
    folder=ROOT/'runs'/name;seal=read(ROOT/'baseline_seal.json');ref=read(PRIOR/'evaluation/matched_1000/manifest.json')
    spec=ref['selection']
    if keys:
        selected={s['key']:s for s in spec};spec=[selected[k] for k in keys]
    cache=BASE/'canonical_registry_matching/evaluation/operational_optimization'/f'{name}.sqlite'
    config={'name':name,'version':version,'keys':[x['key'] for x in spec],'source_selection_sha256':sha(PRIOR/'evaluation/matched_1000/manifest.json'),
      'code':implementation(),'harness':{p.name:sha(p) for p in ROOT.glob('*.py')},'cache':str(cache.resolve()),
      'cold_cache':'fresh empty managed SQLite; no seed; fresh Python process','instrumentation':'identical nested-exclusive clocks and DBAPI subclass in both arms',
      'python':sys.version,'rdkit':rdBase.rdkitVersion,'sqlite':sqlite3.sqlite_version,'platform':platform.platform(),
      'read_cache_enabled':os.environ.get('RESOLVER_POC_SQLITE_READ_CACHE')=='1'}
    if replay:
        previous=read(folder/'manifest.json')
        if config!=previous:raise ValueError('REPLAY_INPUT_OR_CODE_CHANGED')
        permit,concepts,meta=fixture.open_fixture(folder/'fixture')
    else:
        if folder.exists() or cache.exists():raise FileExistsError('FRESH_DISPOSABLE_RUN_REQUIRED')
        folder.mkdir(parents=True);cache.parent.mkdir(parents=True,exist_ok=True)
        t=perf_counter();permit,concepts,meta=fixture.initialize(folder/'fixture',ref['initial_pins'],compact=True)
        clone_seconds=perf_counter()-t
        assert meta['baseline_counts']['Substance']==562
        # A new permitted cache must actually open, rather than silently falling back.
        with derived_index.DerivedIndex(cache) as initial:
            assert initial.db.execute('SELECT count(*) FROM derived').fetchone()==(0,)
            cache_version=initial.version
        atomic(folder/'manifest.json',config)
        atomic(folder/'setup.json',{'clone_seconds':clone_seconds,'cache_version':cache_version,'initial_counts':meta['baseline_counts']})
    reference=read(PRIOR/'evaluation/matched_1000/decisions.json')
    started=perf_counter();old_cache=derived_index.CACHE;derived_index.CACHE=cache
    before={str(p):sha(p) for p in (permit.path,concepts.path,cache)}
    results={};rows=[];checkpoint_seconds=0
    try:
        with Resources() as resources,Profile() as clock,ExitStack() as stack,rdBase.BlockLogs():
            tick=perf_counter()
            with clock.record() as source_init:
                _,all_rows,warehouse,cyst=sealed_inputs();docs=documents()
            source_load_seconds=perf_counter()-tick;tick=perf_counter()
            with clock.record() as engine_init:
                native,adapter,jobs=engines(stack,permit,concepts,all_rows,warehouse,digest(config))
                configured=set()
                for engine,_,_,_ in jobs.values():
                    if id(engine) not in configured:
                        engine.stage_c.lookup.scope_documents=list(engine.stage_c.lookup.scope_documents or ())+list(docs.values());configured.add(id(engine))
                native.stage_c.lookup.scope_documents=list(docs.values())
            engine_seconds=perf_counter()-tick
            for i,item in enumerate(spec,1):
                k=item['key'];tick=perf_counter();res_before=resources.snapshot()
                with clock.record() as stages:
                    record,engine,total,found=source(item,native,adapter,jobs,cyst,docs)
                    translated=perf_counter();result=engine.process(record,found,total)
                done=perf_counter();res_after=resources.snapshot();was_replay=result.pop('checkpoint_replay',False)
                if replay and not was_replay:raise ValueError('REPLAY_STARTED_A_NEW_OPERATION:'+k)
                expected=read(folder/'decisions'/(k.replace(':','_')+'.json')) if replay else reference[k]
                # Representative experiments have different prior growing-registry
                # histories. Compare source chemistry; full runs compare every decision.
                if len(spec)==1000 and digest(outcome(result))!=digest(outcome(expected)):
                    atomic(folder/'unexpected_decision.json',{'key':k,'expected':outcome(expected),'actual':outcome(result)})
                    raise ValueError('CHEMICAL_DECISION_REGRESSION:'+k)
                if result['status']!=reference[k]['status'] or digest(result['qualification'])!=digest(reference[k]['qualification']):
                    raise ValueError('QUALIFICATION_OR_EXACT_OUTCOME_CHANGED:'+k)
                results[k]=result
                row={'key':k,'domain':item['domain'],'ordinal':i,'status':result['status'],'outcome':result['outcome'],
                    'translation_seconds':translated-tick,'process_seconds':done-translated,'record_seconds':done-tick,
                    'process_cpu_seconds':res_after['process_cpu']-res_before['process_cpu'],
                    'non_cpu_wall_seconds':max(0.,done-tick-(res_after['process_cpu']-res_before['process_cpu'])),
                    'io_delta':{a:res_after['io'][a]-b for a,b in res_before['io'].items()},'memory':{a:res_after[a] for a in ['python_rss','java_rss','tree_rss']},'stages':stages}
                rows.append(row)
                if not replay:
                    atomic(folder/'decisions'/(k.replace(':','_')+'.json'),result)
                    atomic(folder/'timings'/f'{i:04}.json',row)
                if i in (100,250,500,1000) or i==len(spec):
                    ctime=perf_counter();checked,canonical,_=integrity(permit,concepts,meta,list(results.values()))
                    checkpoint_seconds+=perf_counter()-ctime
                    if any(checked.values()):raise ValueError('CHECKPOINT_INTEGRITY_FAILED')
                    print('CHECKPOINT',name,i,dict(Counter(r['status'] for r in results.values())),checked,flush=True)
                print(name,i,k,result['status'],round(done-translated,4),flush=True)
        with __import__('contextlib').closing(fixture.reader(permit.path)) as db:
            final_count=db.execute('SELECT count(*) FROM substance_identity').fetchone()[0]
        summary={'name':name,'version':version,'records':len(results),'counts':dict(Counter(r['status'] for r in results.values())),
            'domain_status':{d:dict(Counter(r['status'] for k,r in results.items() if k.startswith('CHEBI:')==(d=='ChEBI'))) for d in ['CosIng','ChEBI']},
            'new_identities':final_count-562,'canonical_count':final_count,
            'reuse_operations':sum(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for r in results.values()),
            'aliases':sum(bool(r['exact_alias']) for r in results.values()),'forms':forms(results),
            'source_load_seconds':source_load_seconds,'resolver_initialization_seconds':engine_seconds,
            'cold_initialization_seconds':source_load_seconds+engine_seconds,'initialization_stages':{'source_load':source_init,'resolver':engine_init},
            'processing_seconds':sum(x['process_seconds'] for x in rows),'translation_seconds':sum(x['translation_seconds'] for x in rows),
            'record_seconds':sum(x['record_seconds'] for x in rows),'checkpoint_verification_seconds':checkpoint_seconds,
            'measured_wall_seconds':perf_counter()-started,'resource':resources.result(),'latency':aggregate(rows),
            'registry_bytes':permit.path.stat().st_size,'derived_index_bytes':cache.stat().st_size,
            'integrity':checked,'canonical_digest':canonical,'rows_sha256':digest(rows),
            'files':{str(p):sha(p) for p in (permit.path,concepts.path,cache)}}
        if len(spec)==1000:
            reuse=reuses(results,{'selection':spec},permit);summary['cross_domain_reuse']=sum(len(r['members'])-1 for r in reuse if r['cross_domain'])
        if replay:
            if before!=summary['files']:raise ValueError('REPLAY_MUTATED_FIXTURE_OR_INDEX')
            atomic(folder/'replay.json',{'pass':True,'records':len(results),'unchanged_files':summary['files'],'seconds':summary['measured_wall_seconds']})
        else:
            atomic(folder/'decisions.json',results);atomic(folder/'measurements.json',rows);atomic(folder/'summary.json',summary)
        print('RUN_COMPLETE',name,summary['counts'],round(summary['processing_seconds'],4),flush=True)
    finally:derived_index.CACHE=old_cache

def suite(version):
    for index in range(1,4):
        name=f'{version}_representative_{index}'
        subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.run','single','--version',version,'--name',name,'--representative'],check=True)
    subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.run','single','--version',version,'--name',version+'_full_1000'],check=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['suite','single']);p.add_argument('--version',choices=['original','optimized'],required=True)
    p.add_argument('--name');p.add_argument('--representative',action='store_true');p.add_argument('--replay',action='store_true');a=p.parse_args()
    if a.operation=='suite':suite(a.version)
    else:run(a.name,a.version,keys=BENCHMARK if a.representative else None,replay=a.replay)
