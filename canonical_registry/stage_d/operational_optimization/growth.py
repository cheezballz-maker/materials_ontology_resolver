"""Synthetic engineering registry-size controls, never authoritative admissions."""
import argparse
from collections import Counter
from contextlib import ExitStack,closing
from dataclasses import asdict,replace
import gc
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter
from rdkit import rdBase
from canonical_registry.authoritative_lookup.sources import read,write
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Evaluator,digest,structure_signature
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.enrichment.workflow import ChemicalInput
from canonical_registry.providers import Bridge
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.workflow import StageC
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_d.integration import CrossDomainIntegration
from canonical_registry.stage_d.ontology_conformance_v1.controls import saved
from canonical_registry.stage_c.compact_history import verify_history
from creation_authorization import connect_creation
from creation_transaction import CreationService
from creation_eligibility import assess
from substance_record_builder import build,insert,insert_representations
from fixture_registry import registry_digest
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from .baseline import ROOT,BASE,PRIOR,sha,implementation
from .instrumentation import Profile,Resources,aggregate
from .run import atomic
import derived_index

SIZES=(562,1000,5000,10000)
FOLDER=ROOT/'growth'
POLICY=RetrievalPolicy(max_candidates=750)

def graph(number):
    # Fixed finite molecules, not variable polymers. Seven C-C-X slots have
    # X in C/O/N/S, with a unique terminal F fixing orientation. No unspecified
    # stereocentres, repeated-unit distributions or real-source claims.
    symbols='CONS';digits=[]
    for _ in range(7):digits.append(symbols[number%4]);number//=4
    if number:raise ValueError('SYNTHETIC_TEMPLATE_RANGE')
    return 'F'+''.join('CC'+x for x in digits)+'C'

def normalized(smiles,bridge,identifier):
    item=ChemicalInput('',smiles=smiles,source_system='SyntheticEngineeringFixture',source_record_id=identifier)
    return MolecularInputAdapter().interpret(item,None,bridge)[1]

def prepare():
    if not (ROOT/'runs/original_full_1000/summary.json').exists():raise ValueError('CONTROLLED_ORIGINAL_RUN_REQUIRED_FIRST')
    if implementation()!=read(ROOT/'baseline_seal.json')['implementation']:raise ValueError('PREPARE_WITH_FROZEN_ORIGINAL_IMPLEMENTATION')
    FOLDER.mkdir(exist_ok=True)
    output=FOLDER/'validated_roster.jsonl'
    if output.exists():raise FileExistsError('ROSTER_ALREADY_FROZEN')
    ref=read(PRIOR/'evaluation/matched_1000/manifest.json');source_db=Path(ref['initial_pins']['Substance']['path'])
    with closing(fixture.reader(source_db)) as db,rdBase.BlockLogs():
        seen={structure_signature(describe(s)) for s, in db.execute("SELECT structure_value FROM substance_structure WHERE structure_type='SMILES'")}
    original_cache=derived_index.CACHE
    derived_index.CACHE=BASE/'canonical_registry_matching/evaluation/operational_optimization/roster_validation.sqlite'
    rejected=Counter();accepted=0;t=perf_counter()
    try:
        with ExitStack() as stack,rdBase.BlockLogs(),output.open('x',encoding='utf8') as stream:
            bridge=Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=FOLDER)));stack.callback(bridge.close)
            db=stack.enter_context(closing(sqlite3.connect(':memory:')))
            db.executescript((BASE/'schema.sql').read_text());db.execute('BEGIN')
            empty=RegistrySnapshot.from_connection(db);empty.use_derived_cache=False
            matcher=RegistryMatcher(empty,official_validator=bridge.official)
            for ordinal in range(16384):
                s=graph(ordinal);incoming=normalized(s,bridge,f'roster:{ordinal}').incoming
                result=matcher.match(incoming,RetrievalPolicy(max_candidates=None))
                eligibility=assess(incoming,result)
                if not eligibility['eligible']:
                    rejected.update(eligibility['reasons']);continue
                record=build(incoming,eligibility);key=structure_signature(record['descriptor'])
                if key in seen:rejected['EXACT_DUPLICATE_OF_SEED_OR_SYNTHETIC_GRAPH']+=1;continue
                seen.add(key);accepted+=1
                row={'ordinal':ordinal,'fixture_substance_id':f'SUB_{11000000+accepted:08d}',
                    'record':record,'official_validation':result['admission']['official_validation'],
                    'source_input':{'source_system':'SyntheticEngineeringFixture','source_record_id':f'roster:{ordinal}','explicit_smiles':s},
                    'admission':'EXISTING_POLICY_AUTO_ACCEPT','unique_against_seed_and_previous_graphs':True,
                    'scope':'SYNTHETIC_ENGINEERING_FIXTURE_ONLY_NOT_REAL_WORLD_ACCURACY_OR_PRODUCTION_ADMISSION'}
                stream.write(json.dumps(row,ensure_ascii=False)+'\n')
                if accepted%250==0:stream.flush();print('VALIDATED_SYNTHETIC_GRAPHS',accepted,flush=True)
                if accepted==10000-562:break
            assert accepted==10000-562,accepted
        probes=[]
        for ordinal in range(15000,16384):
            proposed=graph(ordinal)
            if structure_signature(describe(proposed)) not in seen:
                probes.append(proposed)
            if len(probes)==3:break
        assert len(probes)==3
        atomic(FOLDER/'roster_manifest.json',{'accepted':accepted,'sha256':sha(output),'rejected':dict(rejected),
            'new_admission_probes':probes,
            'seconds':perf_counter()-t,'source_baseline':ref['initial_pins'],'policy':read(ROOT/'baseline_seal.json')['chemical_policy'],
            'method':'Each synthetic explicit structure passes MolecularInputAdapter, official InChI, the real empty-registry matcher/admission and record builder. Whole exact signatures are checked against seed and prior generated graphs before bulk fixture construction. No real-source identity or accuracy claim.'})
    finally:derived_index.CACHE=original_cache

def make_fixture(folder,size):
    manifest=read(FOLDER/'roster_manifest.json');assert sha(FOLDER/'validated_roster.jsonl')==manifest['sha256']
    ref=read(PRIOR/'evaluation/matched_1000/manifest.json')
    permit,concepts,meta=fixture.initialize(folder/'fixture',ref['initial_pins'],compact=True)
    target=size-562
    with closing(connect_creation(permit)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        with (FOLDER/'validated_roster.jsonl').open(encoding='utf8') as f:
            for index,line in enumerate(f):
                if index>=target:break
                row=json.loads(line);insert(db,row['fixture_substance_id'],row['record']);insert_representations(db,row['fixture_substance_id'],row['record'])
        maximum=db.execute("SELECT max(cast(substr(substance_id,5) AS INTEGER)) FROM substance_identity").fetchone()[0]
        db.execute('UPDATE canonical_id_sequence SET high_water=? WHERE singleton=1',(maximum,))
        assert db.execute('SELECT count(*) FROM substance_identity').fetchone()==(size,)
        assert db.execute('PRAGMA integrity_check').fetchall()==[('ok',)] and not db.execute('PRAGMA foreign_key_check').fetchall()
        meta['baseline_digest']=registry_digest(db)
    meta['baseline_counts']['Substance']=size
    meta['synthetic_engineering_roster']={'source_sha256':manifest['sha256'],'added':target,'source_validated_policy':manifest['policy']}
    atomic(folder/'fixture/fixture.json',meta)
    return fixture.open_fixture(folder/'fixture')

def verify(permit,meta):
    with closing(fixture.reader(permit.path)) as db,rdBase.BlockLogs():
        assert db.execute('PRAGMA integrity_check').fetchall()==[('ok',)]
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        verify_history(db,meta['compaction'])
        graphs=[structure_signature(describe(s)) for s, in db.execute("SELECT structure_value FROM substance_structure WHERE structure_type='SMILES'")]
        assert len(graphs)==len(set(graphs))
        active_duplicates=db.execute("SELECT count(*) FROM (SELECT concept_id FROM concept_substance_association WHERE association_status='ACTIVE' GROUP BY concept_id HAVING count(*)>1)").fetchone()[0]
        assert active_duplicates==0
        return {'pass':True,'canonical_records':len(graphs),'duplicate_graphs':0,'duplicate_active_associations':0,
                'foreign_key_violations':0,'sqlite_integrity':'ok','history':'verified'}

def measure(version,size):
    if size not in SIZES:raise ValueError('UNDECLARED_SIZE')
    folder=FOLDER/f'{version}_{size}'
    if folder.exists():raise FileExistsError('FRESH_GROWTH_FIXTURE_REQUIRED')
    folder.mkdir(parents=True)
    tick=perf_counter();permit,concepts,meta=make_fixture(folder,size);clone_seconds=perf_counter()-tick
    old_cache=derived_index.CACHE;cache=BASE/'canonical_registry_matching/evaluation/operational_optimization'/f'growth_{version}_{size}.sqlite'
    if cache.exists():raise FileExistsError('FRESH_GROWTH_CACHE_REQUIRED')
    derived_index.CACHE=cache
    # Source-only validation/bulk preparation is excluded from runtime timings.
    gc.collect();rows=[];snapshots=[]
    try:
        with Resources() as resource,Profile() as profile,ExitStack() as stack,rdBase.BlockLogs():
            tick=perf_counter();bridge=Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=folder)));stack.callback(bridge.close)
            water=normalized('O',bridge,f'{size}:water-probe').incoming
            initialization=perf_counter()-tick
            for i in range(4):
                t=perf_counter()
                with profile.record() as stages,closing(connect_creation(permit)) as db:
                    db.execute('BEGIN IMMEDIATE');snapshot=RegistrySnapshot.for_locked_writer(db)
                    view=snapshot.inventory();assert len(view['entries'])==size
                    result=RegistryMatcher(snapshot,official_validator=bridge.official).match(water,POLICY)
                    assert result['status']=='UNIQUE_CANONICAL_MATCH' and result['retrieval']['search_complete']
                    db.rollback()
                snapshots.append({'cold':i==0,'seconds':perf_counter()-t,'stages':stages,
                                  'descriptor_cache':snapshot.descriptor_cache,'registry_records':len(snapshot.entries)})
                print('GROWTH_INVENTORY',version,size,i,round(snapshots[-1]['seconds'],4),flush=True)
            service=CreationService(permit,bridge.official)
            probes=read(FOLDER/'roster_manifest.json')['new_admission_probes']
            for kind in ('creation','reuse','unresolved'):
                for i in range(3):
                    if kind!='unresolved':
                        incoming=normalized(probes[i] if kind=='creation' else 'O',bridge,f'{size}:{kind}:{i}')
                    else:
                        evaluator=Evaluator(bridge.official)
                        engine=CrossDomainIntegration(StageC(permit,concepts,evaluator,{},lookup_adapter=lambda lookup:SourceIdentitySafety(
                            lookup,evaluator,{},form_gate=True,name_parser=bridge.opsin,scope_documents=[])),evidence_version=f'growth:{size}:{i}')
                    t=perf_counter()
                    with profile.record() as stages:
                        result=service.execute(incoming,f'growth:{size}:{kind}:{i}',retrieval_policy=POLICY) if kind!='unresolved' else engine.process(saved('CHEBI:17522'),(),0)
                    expected={'creation':'NEW_SUBSTANCE_CREATED','reuse':'EXISTING_SUBSTANCE_REUSED','unresolved':'CREATION_WITHHELD'}[kind]
                    assert result['outcome']==expected,(kind,result['outcome'])
                    rows.append({'key':f'{kind}:{i}','kind':kind,'status':'UNRESOLVED' if kind=='unresolved' else 'RESOLVED_SUBSTANCE',
                                 'outcome':result['outcome'],'process_seconds':perf_counter()-t,'translation_seconds':0.,'stages':stages})
                    print('GROWTH_OPERATION',version,size,kind,i,round(rows[-1]['process_seconds'],4),flush=True)
        checked=verify(permit,meta)
        assert checked['canonical_records']==size+3
        atomic(folder/'results.json',{'version':version,'initial_size':size,'final_size':size+3,'clone_seconds':clone_seconds,
            'initialization_seconds':initialization,'snapshots':snapshots,'transactions':rows,'latency':aggregate(rows),
            'resource':resource.result(),'integrity':checked,'registry_bytes':permit.path.stat().st_size,'derived_index_bytes':cache.stat().st_size,
            'scope':'Synthetic engineering registry-size benchmark; not a 10k-source resolution experiment.',
            'roster_sha256':sha(FOLDER/'validated_roster.jsonl'),'implementation':implementation()})
    finally:derived_index.CACHE=old_cache

def suite(version):
    for size in SIZES:
        subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.growth','measure','--version',version,'--size',str(size)],check=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['prepare','measure','suite']);p.add_argument('--version',choices=['original','optimized']);p.add_argument('--size',type=int);a=p.parse_args()
    if a.operation=='prepare':prepare()
    elif a.operation=='suite':suite(a.version)
    else:measure(a.version,a.size)
