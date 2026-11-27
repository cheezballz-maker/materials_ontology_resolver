"""Cold/warm isolated replays of the correctly identified historical anomalies."""
from contextlib import ExitStack,closing
import argparse
import json
from time import perf_counter
from rdkit import rdBase
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import engines
from canonical_registry.stage_d.evaluate import sealed_inputs,integrity
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.authoritative_lookup.sources import read
from creation_transaction import CreationTransactionFailure
from .baseline import ROOT,BASE,PRIOR,sha,implementation
from .run import source,atomic
from .instrumentation import Profile,Resources
from canonical_registry.stage_d.ontology_conformance_v1.controls import documents
import derived_index

class ProbeRollback(Exception):pass

def tables(permit):
    with closing(fixture.reader(permit.path)) as db:
        return {name:db.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall() for name in
            ['substance_identity','substance_structure','substance_identifier','substance_alias',
             'canonical_id_sequence','source_concept','source_concept_revision','concept_substance_association',
             'concept_resolution_event','creation_request','stage_c_request','stage_c_exact_alias']}

def run(version):
    folder=ROOT/'anomalies'/version;folder.mkdir(parents=True,exist_ok=False)
    ref=read(PRIOR/'evaluation/matched_1000/manifest.json');selection={x['key']:x for x in ref['selection']}
    permit,concepts,meta=fixture.initialize(folder/'fixture',ref['initial_pins'],compact=True)
    cache=BASE/'canonical_registry_matching/evaluation/operational_optimization'/f'anomaly_{version}.sqlite'
    if cache.exists():raise FileExistsError('FRESH_ANOMALY_CACHE_REQUIRED')
    original_cache=derived_index.CACHE;derived_index.CACHE=cache;observations=[];committed=[]
    try:
        with Resources() as resources,Profile() as clock,ExitStack() as stack,rdBase.BlockLogs():
            _,rows,warehouse,cyst=sealed_inputs();docs=documents()
            native,adapter,jobs=engines(stack,permit,concepts,rows,warehouse,'anomaly:'+version)
            configured=set()
            for engine,_,_,_ in jobs.values():
                if id(engine) not in configured:
                    engine.stage_c.lookup.scope_documents=list(engine.stage_c.lookup.scope_documents or ())+list(docs.values());configured.add(id(engine))
            native.stage_c.lookup.scope_documents=list(docs.values())
            # Correct atomic accession: CHEBI:49474. CHEBI:32598 is calcium diphosphate.
            for i in range(3):
                key='CHEBI:49474';record,engine,total,found=source(selection[key],native,adapter,jobs,cyst,docs)
                engine.evidence_version=f'anomaly:{version}:argon:{i}'
                before=resources.snapshot();t=perf_counter()
                with clock.record() as stages:r=engine.process(record,found,total)
                elapsed=perf_counter()-t;after=resources.snapshot()
                assert r['status']=='UNRESOLVED' and r['outcome']=='CREATION_WITHHELD'
                committed.append(r);observations.append({'case':'argon(0)','key':key,'cold':i==0,'committed':True,
                    'status':r['status'],'seconds':elapsed,'process_cpu_seconds':after['process_cpu']-before['process_cpu'],
                    'stages':stages,'qualification':r['qualification']})
                print('ANOMALY',version,key,i,round(elapsed,4),flush=True)
            key='CIC_00029493';record,engine,total,found=source(selection[key],native,adapter,jobs,cyst,docs)
            original_tables=tables(permit)
            # Repeated NEW-identity work against identical canonical content.
            # Deliberate rollback probes are never reported as committed assignments.
            for i in range(3):
                engine.evidence_version=f'anomaly:{version}:docosane:rollback:{i}'
                def stop(phase):
                    if phase=='BEFORE_COMMIT':raise ProbeRollback('measurement rollback, not chemical abstention')
                before=resources.snapshot();t=perf_counter()
                try:
                    with clock.record() as stages:engine.process(record,found,total,failure_injector=stop)
                    raise AssertionError('PROBE_DID_NOT_ROLL_BACK')
                except CreationTransactionFailure as e:
                    assert isinstance(e.__cause__,ProbeRollback)
                elapsed=perf_counter()-t;after=resources.snapshot();assert tables(permit)==original_tables
                observations.append({'case':'docosane','key':key,'kind':'full_creation_path_rolled_back_before_commit',
                    'committed':False,'assigned_substance_id':None,'seconds':elapsed,
                    'process_cpu_seconds':after['process_cpu']-before['process_cpu'],'stages':stages})
                print('ANOMALY_ROLLBACK',version,key,i,round(elapsed,4),flush=True)
            engine.evidence_version=f'anomaly:{version}:docosane:commit';t=perf_counter()
            with clock.record() as stages:r=engine.process(record,found,total)
            elapsed=perf_counter()-t
            assert r['status']=='RESOLVED_SUBSTANCE' and r['outcome']=='NEW_SUBSTANCE_CREATED'
            committed.append(r);observations.append({'case':'docosane','key':key,'kind':'committed_creation',
                'committed':True,'status':r['status'],'seconds':elapsed,'stages':stages})
            checks,_,_=integrity(permit,concepts,meta,committed)
        atomic(folder/'results.json',{'version':version,'observations':observations,'resources':resources.result(),
            'integrity':checks,'implementation':implementation(),
            'historical':{'docosane_seconds':884.6566856999416,'docosane_unattributed':880.2294873002684,
                          'argon_comparison_seconds':44.925721399951726},
            'root_cause_policy':'No host scheduling, filesystem, lock or runtime-interruption explanation is asserted without positive evidence.',
            'initial_control_label_correction':'The 24-record representatives contain calcium diphosphate, not argon. These runs and ordinal398 of the full matched cohort use actual argon CHEBI:49474.',
            'rollback_probe_scope':'Three repeated creation paths with before-commit interruption; commit latency is measured separately in the final committed creation.'})
    finally:derived_index.CACHE=original_cache

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',choices=['original','optimized'],required=True);a=p.parse_args();run(a.version)
