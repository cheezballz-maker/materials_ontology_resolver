"""Actual fixture crash/recovery and bounded lock-failure controls."""
import argparse
from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch
from canonical_registry.authoritative_lookup.sources import read,write
from canonical_registry.providers import Bridge
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.enrichment.workflow import ChemicalInput
from canonical_registry.substance_explorer.tests.test_explorer import make_snapshot
from creation_authorization import create_creation_fixture,connect_creation,CreationPermit
from fixture_registry import FixturePermit
from creation_transaction import CreationService,CreationTransactionFailure
import creation_transaction
from .baseline import ROOT,BASE
import derived_index

FOLDER=ROOT/'failures'
derived_index.CACHE=BASE/'canonical_registry_matching/evaluation/operational_optimization/failure_controls.sqlite'

def state(permit):
    with closing(connect_creation(permit)) as db:
        assert db.execute('PRAGMA integrity_check').fetchall()==[('ok',)]
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        return {table:db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall() for table in
            ['substance_identity','substance_structure','substance_identifier','canonical_id_sequence',
             'source_concept','source_concept_revision','concept_substance_association','concept_resolution_event','creation_request']}

def incoming(bridge,label):
    return MolecularInputAdapter().interpret(ChemicalInput('',smiles='OCCF',source_system='FailureControl',source_record_id=label),None,bridge)[1]

def child(spec_path):
    spec=read(Path(spec_path));p=spec['permit'];a=p['association'];permit=CreationPermit(FixturePermit(Path(a['path']),a['fixture_id'],a['token']),p['creation_token'])
    b=Bridge(build_directory=Path(spec['java_build']))
    original=creation_transaction.connect_creation
    def spilling(p):
        db=original(p)
        # Test-only small page cache forces uncommitted dirty pages through
        # SQLite's rollback journal, making disk crash recovery observable.
        db.execute('PRAGMA cache_size=1');db.execute('PRAGMA cache_spill=ON')
        return db
    def crash(phase):
        if phase=='DURING_ASSOCIATION':
            journal=Path(str(permit.path)+'-journal')
            header=journal.read_bytes()[:8] if journal.exists() else b''
            write(Path(spec['crash_marker']),{'phase':phase,'committed':False,'operation_outcome':'PROCESS_INTERRUPTED_BEFORE_COMMIT','java_pid':b.p.pid if b.p else None,
                'journal_bytes':journal.stat().st_size if journal.exists() else 0,'journal_magic':header.hex(),
                'test_only_page_cache_pages':1})
            os._exit(97)
    with patch.object(creation_transaction,'connect_creation',spilling):
        CreationService(permit,b.official).execute(incoming(b,'crash'),'crash',failure_injector=crash)
    raise RuntimeError('INJECTED_CRASH_DID_NOT_EXECUTE')

def run():
    FOLDER.mkdir(exist_ok=False)
    # Cold fixtures are small, valid explicit-graph controls, never a production path.
    source=FOLDER/'source.sqlite';make_snapshot(source,['CCO','CBr'])
    permit=create_creation_fixture(source,compact_audit=True);before=state(permit)
    child_java=FOLDER/'child_java';child_java.mkdir()
    spec={'permit':json.loads(json.dumps(asdict(permit),default=str)),'java_build':str(child_java.resolve()),
          'crash_marker':str((FOLDER/'crash_marker.json').resolve())}
    spec_path=FOLDER/'child_spec.json';write(spec_path,spec)
    process=subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.failures','child','--spec',str(spec_path.resolve())],
                           capture_output=True,text=True,encoding='utf8',timeout=90)
    (FOLDER/'child.log').write_text(process.stdout+process.stderr,encoding='utf8')
    marker=read(FOLDER/'crash_marker.json')
    assert process.returncode==97 and marker['committed'] is False
    assert marker['journal_bytes']>512 and marker['journal_magic']=='d9d505f920a163d7','REAL_HOT_JOURNAL_REQUIRED'
    # Opening through the existing authorized RW fixture interface permits SQLite
    # hot-journal recovery. No data is reset manually and no success receipt is fabricated.
    after=state(permit);assert after==before
    java=FOLDER/'java';java.mkdir();bridge=Bridge(build_directory=java)
    try:
        recovered=CreationService(permit,bridge.official).execute(incoming(bridge,'crash'),'crash')
        assert recovered['outcome']=='NEW_SUBSTANCE_CREATED'
        before_timeout=state(permit)
        extra=incoming(bridge,'lock')
        blocker=connect_creation(permit);blocker.execute('BEGIN IMMEDIATE')
        original=creation_transaction.connect_creation
        def bounded(p):
            db=original(p);db.execute('PRAGMA busy_timeout=200');return db
        t=perf_counter()
        try:
            with patch.object(creation_transaction,'connect_creation',bounded):
                CreationService(permit,bridge.official).execute(extra,'lock')
            raise AssertionError('LOCK_TIMEOUT_NOT_EXERCISED')
        except CreationTransactionFailure as error:
            lock_elapsed=perf_counter()-t
            failure={'type':type(error.__cause__).__name__,'message':str(error),'phase':error.phase,
                     'elapsed_seconds':lock_elapsed,'classification':'OPERATIONAL_FAILURE_NOT_CHEMICAL_ABSTENTION',
                     'committed':False,'new_substance_id_reported':False}
            assert isinstance(error.__cause__,sqlite3.OperationalError)
        finally:blocker.rollback();blocker.close()
        assert state(permit)==before_timeout
        retry=CreationService(permit,bridge.official).execute(extra,'lock')
        assert retry['outcome']=='EXISTING_SUBSTANCE_REUSED'
        result={'pass':True,'crash_exit':97,'crash_after_canonical_insert_before_commit':True,
           'hot_rollback_journal_observed_before_exit':marker,
           'automatic_sqlite_recovery_restored_all_tables':True,'retry_after_crash':recovered['outcome'],
           'bounded_lock_timeout':failure,'retry_after_lock_failure':retry['outcome'],
           'rollback_canonical_sequence_source_revisions_events_and_associations_preserved':True,
           'runtime_timeout_policy_changed':False,
           'existing_timeouts':'Bridge requests bounded at 10 seconds; fixture SQLite lock timeout 60 seconds. Test override is 200ms, not a deployed policy change.',
           'remaining_limit':'No new preemptive whole-record chemical-comparison deadline; process supervision must distinguish interruption from abstention.'}
        write(FOLDER/'results.json',result);print('FAILURE_CONTROLS_PASS',failure,flush=True)
    finally:bridge.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('operation',choices=['run','child']);p.add_argument('--spec');a=p.parse_args()
    child(a.spec) if a.operation=='child' else run()
