"""Real supervised-process controls against marked disposable SQLite fixtures."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from time import perf_counter
from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.identity_sufficiency.contract import Claim,Evidence,WHOLE,digest
from canonical_registry.stage_d.adapters import envelope
from canonical_registry.stage_c.fixture import SCHEMA
from creation_authorization import create_creation_fixture,connect_creation
from fixture_registry import validate_path
from .baseline import ROOT,BASE,read,atomic,implementation
from .execution import Supervisor,permit_from

FOLDER=ROOT/'recovery/attempt_3'

def item(key,graph='CCCO',name='propan-1-ol',revision='v1'):
    reference='SustainedRecovery:'+key
    c=Claim('explicit','SMILES',graph,WHOLE,reference,'Synthetic recovery fixture',
        ('STRUCTURE','REFERENT','COMPLETE_COMPOSITION'),'synthetic://sustained-recovery','typed structure',revision)
    e=Evidence(key,reference,revision,name,(c,))
    source=envelope(SourceReferent(e,'Synthetic molecular record',(name,),'',{}),{'graph':graph,'revision':revision,'engineering_control':True})
    return {'key':key,'source':asdict(source)}

def state(permit):
    with closing(connect_creation(permit)) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()==('ok',)
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        tables=('substance_identity','substance_structure','substance_identifier','substance_alias',
            'source_concept','source_concept_revision','concept_substance_association','source_concept_head',
            'concept_resolution_event','creation_request','stage_c_request','stage_c_exact_alias','canonical_id_sequence')
        rows={t:db.execute('SELECT * FROM '+t+' ORDER BY rowid').fetchall() for t in tables}
        assert not db.execute("SELECT concept_id FROM concept_substance_association WHERE association_status='ACTIVE' GROUP BY concept_id HAVING count(*)>1").fetchall()
        return rows

def make(name,**options):
    folder=FOLDER/name;folder.mkdir(parents=True,exist_ok=False)
    source=folder/'seed.sqlite'
    with closing(sqlite3.connect(source)) as db,db:
        db.executescript((BASE/'schema.sql').read_text())
        for sid,label,graph in [('SUB_00000001','Water','O'),('SUB_00000002','Bromomethane','CBr')]:
            db.execute("INSERT INTO substance_identity VALUES(?,?,'ACCEPTED')",(sid,label))
            db.execute("INSERT INTO substance_structure VALUES(?,'SMILES',?)",(sid,graph))
    permit=create_creation_fixture(source,compact_audit=True)
    path=validate_path(permit.path)
    with closing(sqlite3.connect(path)) as db,db:
        db.executescript(SCHEMA)
        db.execute('CREATE TABLE sustained_recovery_fixture(marker TEXT PRIMARY KEY)')
        db.execute("INSERT INTO sustained_recovery_fixture VALUES('RECOVERY_ONLY')")
    config={'mode':'recovery','permit':json.loads(json.dumps(asdict(permit),default=str)),
        'cache':str(BASE/'canonical_registry_matching/evaluation/sustained_scalability_10000'/('recovery_'+FOLDER.name+'_'+name+'.sqlite')),
        'build_root':str(folder/'build'),'implementation':implementation(),
        'evidence_version':'sustained-recovery-v1','force_page_spill':True,**options}
    path=folder/'config.json';atomic(path,config)
    return path,permit

def main():
    FOLDER.mkdir(parents=True,exist_ok=True);results=[];started=perf_counter()
    def passed(name,**data):
        results.append({'scenario':name,'pass':True,**data});atomic(FOLDER/'results.partial.json',results)
        print('RECOVERY_PASS',name,flush=True)
    path,permit=make('normal');controller=Supervisor(path)
    try:
        ready=controller.start();assert ready['registry_records']==2
        passed('cold_initialization_and_locked_readiness',initialization=ready)
        first,measurement,packet=controller.submit(item('normal'))
        assert first['outcome']=='NEW_SUBSTANCE_CREATED' and first['status']=='RESOLVED_SUBSTANCE'
        before=state(permit)
        again,meta,_=controller.submit(item('normal'),packet=packet)
        assert meta['reconciled'] and state(permit)==before and again['substance_id']==first['substance_id']
        passed('identical_revision_idempotency_no_duplicate_history')
        other,_,_=controller.submit(item('other'))
        assert other['outcome']=='EXISTING_SUBSTANCE_REUSED' and other['substance_id']==first['substance_id']
        passed('different_source_concepts_reuse_same_identity')
        controller.stop();config=read(path);config['cache']=config['cache'].replace('.sqlite','_rebuilt.sqlite');atomic(path,config)
        controller=Supervisor(path);controller.start()
        replay,meta,_=controller.submit(item('normal'),packet=packet)
        assert replay['substance_id']==first['substance_id'] and meta['reconciled']
        fresh,_,_=controller.submit(item('after-rebuild'))
        assert fresh['outcome']=='EXISTING_SUBSTANCE_REUSED' and fresh['substance_id']==first['substance_id']
        passed('restart_checkpoint_and_empty_cache_reconstruction')
        changed,_,_=controller.submit(item('normal','CCN','ethanamine','v2'))
        assert changed['status']=='UNRESOLVED' and changed['substance_id'] is None
        assert len(state(permit)['substance_identity'])==3
        passed('source_revision_conflict_prevents_automatic_reassignment')
    finally:controller.stop()
    for label,phase,action in [('uncommitted_process_death','DURING_ASSOCIATION','exit'),
                               ('uncommitted_whole_record_timeout','BEFORE_COMMIT','hang'),
                               ('after_commit_before_receipt','AFTER_COMMIT','hang'),
                               ('after_processing_worker_exit','AFTER_PROCESSING','exit')]:
        path,permit=make(label);controller=Supervisor(path)
        try:
            controller.start()
            result,meta,packet=controller.submit(item(label),fault={'phase':phase,'action':action},
                limits={'active_seconds':3.,'record_seconds':15.,'max_attempts':2})
            assert result and result['status']=='RESOLVED_SUBSTANCE' and meta['failures']
            current=state(permit)
            assert len(current['substance_identity'])==3 and len(current['stage_c_request'])==1
            assert len(current['concept_substance_association'])==1
            journal=[json.loads(line) for line in controller.journal.read_text().splitlines()]
            faults=[r['payload'] for r in journal if r['event']=='FAULT_POINT']
            assert faults and faults[0]['phase']==phase
            if phase in ('DURING_ASSOCIATION','BEFORE_COMMIT'):
                assert faults[0]['journal_magic']=='d9d505f920a163d7' and faults[0]['journal_bytes']>512
            if phase=='AFTER_COMMIT':assert meta['reconciled'] and meta['attempts']==1
            passed(label,metadata=meta,observed_fault=faults[0])
        finally:controller.stop()
    path,permit=make('lock_timeout');controller=Supervisor(path)
    try:
        controller.start();before=state(permit);blocker=connect_creation(permit);blocker.execute('BEGIN IMMEDIATE')
        try:
            result,meta,packet=controller.submit(item('lock'),limits={'lock_seconds':.3,'active_seconds':30.,'record_seconds':35.,'max_attempts':1})
            assert result is None and meta['operational_status']=='FAILED_NOT_CHEMICALLY_ADJUDICATED'
        finally:blocker.rollback();blocker.close()
        assert state(permit)==before
        retry,_,_=controller.submit(item('lock'),packet=packet)
        assert retry['status']=='RESOLVED_SUBSTANCE' and len(state(permit)['substance_identity'])==3
        passed('lock_timeout_is_operational_failure_and_safe_retry',failure=meta)
    finally:controller.stop()
    for label,options in [('initialization_timeout',{'deadlines':{'initialization_seconds':.01}}),
                          ('unavailable_tool',{'missing_tool':True})]:
        path,permit=make(label,**options);controller=Supervisor(path);before=state(permit)
        try:
            try:controller.start()
            except (RuntimeError,TimeoutError):pass
            else:raise AssertionError('INITIALIZATION_FAILURE_NOT_DETECTED')
            assert state(permit)==before
            passed(label,source_decisions_created=0)
        finally:controller.stop()
    final={'all_pass':True,'cases':results,'seconds':perf_counter()-started,
        'scope':'Supervised synthetic engineering recovery fixtures, not real-world chemical accuracy.',
        'chemical_policy_changed':False,'production_changes':0,'execution_folder':str(FOLDER)}
    atomic(FOLDER/'results.json',final);atomic(ROOT/'recovery/results.json',final)

if __name__=='__main__':main()
