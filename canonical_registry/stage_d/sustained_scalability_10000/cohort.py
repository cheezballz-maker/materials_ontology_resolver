"""Deterministic sampling without conditioning on structures or predictions."""
from collections import Counter
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.cosing_pilot.stage_b_handoff import INDEX as CI,REGISTRY,_inventory,StagedRegistry
from canonical_registry.stage_d.chebi_full.reader import Reader,INDEX as CHEBI_INDEX
from canonical_registry.stage_d.chebi_full.adapter import VERSION as ADAPTER_VERSION
from canonical_registry.stage_d.ontology_conformance_v1.controls import documents
from canonical_registry.stage_c import fixture
from .baseline import ROOT,BASE,OP,PRIOR,read,atomic,sha,implementation
from .execution import DEFAULTS

SEED='stage-d-sustained-10000-v1-2026-11-27'
FOLDER=ROOT/'cohort'
CHECKPOINTS=(1000,2500,5000,7500,10000)

def freeze():
    assert read(ROOT/'recovery/results.json')['all_pass'],'GATE_A_RECOVERY_NOT_PASSED'
    for phase in ('before','after'):assert read(ROOT/'regressions'/phase/'summary.json')['all_pass']
    if (FOLDER/'manifest.json').exists():raise FileExistsError('COHORT_ALREADY_FROZEN')
    FOLDER.mkdir(exist_ok=True)
    baseline=read(ROOT/'baseline_seal.json')
    assert implementation()==baseline['implementation']
    ref=read(PRIOR/'evaluation/matched_1000/manifest.json')
    original=[{**s,'population':'original_1000'} for s in ref['selection']]
    assert [s['key'] for s in original]==read(OP/'runs/optimized_full_1000/manifest.json')['keys']
    excluded={s['key'] for s in original}
    with closing(sqlite3.connect(CI.as_uri()+'?mode=ro',uri=True)) as db:
        population=db.execute('SELECT concept_id,source_reference,source_revision,stage_b_version,eligibility,evidence_json FROM stage_c_eligibility ORDER BY concept_id').fetchall()
    assert len(population)==30360,'REGISTERED_COSING_POPULATION_SHORTFALL'
    byid={r[0]:r for r in population}
    cosing_ids=sorted((r[0] for r in population if r[0] not in excluded),key=lambda k:digest([SEED,'CosIng',k]))[:5850]
    with closing(sqlite3.connect(CHEBI_INDEX.as_uri()+'?mode=ro',uri=True)) as db:
        chebi_population=[r[0] for r in db.execute('SELECT accession FROM record ORDER BY accession')]
    chebi_ids=sorted((k for k in chebi_population if k not in excluded),key=lambda k:digest([SEED,'ChEBI',k]))[:3150]
    if len(cosing_ids)!=5850 or len(chebi_ids)!=3150:raise ValueError('COHORT_POPULATION_SHORTFALL_BEFORE_EXECUTION')
    parents,aliases,_=_inventory();additional=[]
    with StagedRegistry(REGISTRY).reader() as db:
        for key in cosing_ids:
            _,reference,revision,version,status,payload=byid[key]
            parent=parents[reference.rsplit(':',1)[-1]]
            a=db.execute('SELECT attributes_json,summary_json,trace_json FROM assessment WHERE concept_id=? AND revision=? AND pipeline_version=?',
                (key,revision,version)).fetchone()
            attributes,summary,trace=[json.loads(v) for v in a] if a else ([],{},{})
            frame={'concept_id':key,'source_reference':reference,'revision':revision,'stage_b_version':version,
                'old_status':status,'old_evidence':json.loads(payload),'parent':parent,'aliases':aliases[parent['inci_id']],
                'attributes':attributes,'summary':summary,'trace':trace,'group':'additional','stratum':'UNBIASED_REGISTERED_POPULATION'}
            atomic(FOLDER/'cosing_frames'/(key+'.json'),frame)
            additional.append({'key':key,'domain':'CosIng','revision':revision,'frame_digest':digest(frame),
                'stratum':'UNBIASED_REGISTERED_POPULATION','population':'additional_9000'})
    lifecycle=Counter()
    adapter_sha=sha(BASE/'stage_d/chebi_full/adapter.py')
    with Reader() as reader:
        for key in chebi_ids:
            packet=reader.lookup(key);lifecycle[packet['lifecycle']]+=1
            atomic(FOLDER/'chebi_native'/(key.replace(':','_')+'.json'),packet)
            additional.append({'key':key,'domain':'ChEBI','native_revision':packet['revision'],
                'revision':digest([ADAPTER_VERSION,adapter_sha,packet]),
                'native_digest':digest(packet),'population':'additional_9000','stratum':'UNBIASED_PRIMARY_RELEASE_POPULATION'})
    additional.sort(key=lambda s:digest([SEED,'mixed-order',s['key']]))
    selection=original+additional
    assert len(selection)==10000 and len({s['key'] for s in selection})==10000
    assert Counter(s['domain'] for s in selection)=={'CosIng':6500,'ChEBI':3500}
    manifest={'seed':SEED,'selection':selection,'checkpoints':CHECKPOINTS,
        'source_populations':{'CosIng':len(population),'ChEBI_primary':len(chebi_population)},
        'sampling':'Order each complete primary/registered population by SHA256(seed,source,key), exclude original 1000 keys, take 5850/3150. Hash-mix the additional records after the unchanged 1000 prefix. No structure, label, outcome, lifecycle or parser-success filtering.',
        'exclusions':{'original_CosIng':650,'original_ChEBI':350,'other_exclusions':0},
        'chebi_sample_lifecycle':dict(lifecycle),'source_indexes':baseline['source_indexes'],
        'initial_pins':baseline['initial_pins'],'implementation':baseline['implementation'],
        'chemical_policy':baseline['chemical_policy'],'parser':baseline['parser'],
        'original_reference_manifest':baseline['reference_manifest'],'original_reference_decisions':baseline['reference_decisions'],
        'documentary_specifications':documents(),'deadlines':DEFAULTS,
        'runtime_source_acquisition':'Existing local registered CosIng evidence, source-native assertions and saved approved authority receipts; ChEBI FULL256 local faithful adapter. No live warehouse or new runtime providers.',
        'harness':{p.name:sha(p) for p in ROOT.glob('*.py')}}
    # All records are frozen before any canonical source decision is processed.
    atomic(FOLDER/'manifest.json',manifest);atomic(FOLDER/'seal.json',{'sha256':sha(FOLDER/'manifest.json'),'records':10000})
    run=ROOT/'run';run.mkdir(exist_ok=True)
    permit,concepts,metadata=fixture.initialize(run/'fixture',baseline['initial_pins'],compact=True)
    assert metadata['baseline_counts']['Substance']==562
    config={'mode':'experiment','permit':json.loads(json.dumps(asdict(permit),default=str)),
        'concept_registry':str(concepts.path),'cohort_folder':str(FOLDER),
        'cache':str(BASE/'canonical_registry_matching/evaluation/sustained_scalability_10000/progressive_10000.sqlite'),
        'evidence_version':digest(manifest),'implementation':implementation(),'source_indexes':baseline['source_indexes'],
        'execution_harness':{name:sha(ROOT/name) for name in ('worker.py','execution.py','inputs.py')},
        'deadlines':DEFAULTS,'manifest_sha256':sha(FOLDER/'manifest.json')}
    assert not Path(config['cache']).exists(),'FRESH_EXPERIMENT_CACHE_REQUIRED'
    atomic(run/'config.json',config)
    atomic(FOLDER/'sampling_report.json',{'populations':manifest['source_populations'],'selected':{'original':1000,'new_CosIng':5850,'new_ChEBI':3150},
        'method':manifest['sampling'],'lifecycle':dict(lifecycle),'selection_frozen_before_outcomes':True,'manifest_sha256':sha(FOLDER/'manifest.json')})
    print('COHORT_FROZEN',Counter(s['domain'] for s in selection),flush=True)

if __name__=='__main__':freeze()
