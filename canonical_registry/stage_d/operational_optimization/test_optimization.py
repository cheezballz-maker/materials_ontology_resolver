"""Chemical equivalence and invalidation controls for operational changes only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from unittest.mock import patch
import pytest
from canonical_registry.providers import Bridge
from canonical_registry.chemistry import describe
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.enrichment.workflow import ChemicalInput
from canonical_registry.substance_explorer.tests.test_explorer import make_snapshot
from canonical_registry.identity_sufficiency.contract import digest
from creation_authorization import create_creation_fixture,connect_creation
from creation_transaction import CreationService,CreationTransactionFailure
from fixture_registry import registry_digest
from registry_identity_adapter import RegistrySnapshot
from registry_candidate_retriever import RegistryRetriever
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from .baseline import ROOT,BASE
import derived_index

@pytest.fixture(scope='module')
def bridge():
    folder=ROOT/'tests'/('java_'+uuid.uuid4().hex);folder.mkdir(parents=True)
    b=Bridge(build_directory=folder)
    yield b
    b.close()

@pytest.fixture
def local(monkeypatch):
    folder=BASE/'canonical_registry_matching/evaluation'/('operational_test_'+uuid.uuid4().hex)
    folder.mkdir(parents=True)
    monkeypatch.setattr(derived_index,'CACHE',folder/'derived.sqlite')
    yield folder

def incoming(bridge,smiles,identifier):
    return MolecularInputAdapter().interpret(ChemicalInput('',smiles=smiles,source_system='OptimizationControl',source_record_id=identifier),None,bridge)[1]

def snapshot(local,name,graphs):
    path=local/(name+'.sqlite');make_snapshot(path,graphs);return RegistrySnapshot(path)

def fixture(local):
    source=local/'source.sqlite';make_snapshot(source,['CCO','CBr'])
    return create_creation_fixture(source,compact_audit=True)

def rows(path):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        return {t:db.execute('SELECT * FROM '+t+' ORDER BY rowid').fetchall() for t in
            ['substance_identity','substance_structure','substance_identifier','canonical_id_sequence',
             'concept_substance_association','source_concept_revision','concept_resolution_event','creation_request']}

def test_immutable_memory_tier_and_version_namespace(local):
    with derived_index.DerivedIndex() as c:
        value=c.get('test',{'graph':'CCO'},lambda:{'nested':[1]});value['nested'].append(99)
    with derived_index.DerivedIndex() as c:
        assert c.get('test',{'graph':'CCO'},lambda:pytest.fail('valid deterministic derivation recomputed'))=={'nested':[1]}
        assert c.memory_hits==1
    with patch.object(derived_index,'VERSION',derived_index.VERSION+'-next'):
        with derived_index.DerivedIndex() as c:
            assert c.get('test',{'graph':'CCO'},lambda:{'nested':[2]})=={'nested':[2]}
            assert c.misses==1 and c.memory_hits==0

def test_memory_eviction_and_corrupt_payload_are_performance_only(local):
    with patch.object(derived_index,'MEMORY_LIMIT',2):
        with derived_index._MEMORY_LOCK:derived_index._MEMORY.clear()
        with derived_index.DerivedIndex() as c:
            for i in range(4):assert c.get('bounded',i,lambda i=i:{'value':i})=={'value':i}
        assert len(derived_index._MEMORY)<=2
        with derived_index._MEMORY_LOCK:
            key=next(iter(derived_index._MEMORY));derived_index._MEMORY[key]=('bad-json','bad-checksum')
        with derived_index.DerivedIndex() as c:
            assert c.get('bounded',0,lambda:pytest.fail('disk derivation lost'))=={'value':0}

def test_code_and_parser_artifact_fingerprint_invalidation(local,monkeypatch):
    code=local/'code';code.mkdir();source=code/'dependency.py';source.write_text('value=1\n')
    artifact=local/'parser.jar';artifact.write_bytes(b'controlled-artifact-1')
    import providers
    monkeypatch.setattr(derived_index,'ROOT',code);monkeypatch.setattr(providers,'DEFAULT_JAR',artifact)
    first=derived_index.engine_version();assert derived_index.engine_version()==first
    source.write_text('value=2\n# changed dependency\n');second=derived_index.engine_version();assert second!=first
    artifact.write_bytes(b'controlled-artifact-2-longer');assert derived_index.engine_version()!=second

def test_direct_structure_does_not_require_configured_name_parser(local,bridge,monkeypatch):
    import providers
    record=incoming(bridge,'CCO','direct')
    monkeypatch.setattr(providers,'DEFAULT_JAR',local/'not-installed.jar')
    s=snapshot(local,'direct',['CCO','CBr'])
    result=RegistryMatcher(s,official_validator=bridge.official).match(record.incoming)
    assert result['status']=='UNIQUE_CANONICAL_MATCH'

def test_live_rows_read_once_but_integrity_and_digest_are_unchanged(local):
    permit=fixture(local)
    with closing(connect_creation(permit)) as db:
        queries=[];db.set_trace_callback(queries.append);db.execute('BEGIN IMMEDIATE')
        snap=RegistrySnapshot.for_locked_writer(db)
        assert snap.row_reuse['canonical_rows_from_this_construction']
        assert snap.sha256==registry_digest(db)
        captured=[' '.join(x.upper().split()) for x in queries]
        assert 'PRAGMA INTEGRITY_CHECK' in captured and 'PRAGMA FOREIGN_KEY_CHECK' in captured
        # registry_digest above intentionally adds the second independent read.
        assert sum(x.startswith('SELECT * FROM SUBSTANCE_IDENTITY ORDER') for x in captured)==2
        assert snap._construction_rows is None
        db.rollback()
        with pytest.raises(RuntimeError,match='TRANSACTION_ENDED'):snap.assert_unchanged()

def test_rollback_cannot_leave_a_cached_identity(local,bridge):
    permit=fixture(local);service=CreationService(permit,bridge.official);record=incoming(bridge,'[13CH3]CCO','rollback')
    before=rows(permit.path)
    def interrupt(phase):
        if phase=='BEFORE_COMMIT':raise TimeoutError('controlled deadline')
    with pytest.raises(CreationTransactionFailure):service.execute(record,'deadline',failure_injector=interrupt)
    assert rows(permit.path)==before
    accepted=service.execute(record,'deadline')
    assert accepted['outcome']=='NEW_SUBSTANCE_CREATED'
    again=service.execute(incoming(bridge,'[13CH3]CCO','new-source'),'new-source')
    assert again['outcome']=='EXISTING_SUBSTANCE_REUSED' and again['substance_id']==accepted['substance_id']

def test_concurrent_duplicate_admission_and_restart(local,bridge):
    permit=fixture(local);lock=threading.Lock();barrier=threading.Barrier(2)
    records=[incoming(bridge,'CCCCO',f'concurrent:{i}') for i in range(2)]
    def official(g):
        with lock:return bridge.official(g)
    def worker(i):
        barrier.wait();return CreationService(permit,official).execute(records[i],f'concurrent:{i}')
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(worker,range(2)))
    assert sorted(r['outcome'] for r in results)==['EXISTING_SUBSTANCE_REUSED','NEW_SUBSTANCE_CREATED']
    assert len({r['substance_id'] for r in results})==1
    restarted=CreationService(permit,bridge.official).execute(records[0],'concurrent:0')
    assert restarted['outcome']=='EXISTING_SUBSTANCE_REUSED'
    with closing(sqlite3.connect(permit.path.as_uri()+'?mode=ro',uri=True)) as db:
        assert db.execute('SELECT count(*) FROM substance_identity').fetchone()==(3,)
        assert not db.execute('PRAGMA foreign_key_check').fetchall()

def test_roster_pruning_does_not_hide_older_live_snapshot(local,bridge):
    first=None
    for i,graphs in enumerate([['CCO','CBr'],['CCO','CCC'],['CCO','CCN']]):
        s=snapshot(local,str(i),graphs);r=RegistryMatcher(s,official_validator=bridge.official).match(incoming(bridge,'CCO',str(i)).incoming)
        assert r['status']=='UNIQUE_CANONICAL_MATCH'
        if first is None:first=s
    with closing(sqlite3.connect(derived_index.CACHE)) as db:
        assert db.execute('SELECT count(DISTINCT snapshot) FROM chemical_candidate_key').fetchone()[0]<=2
    # Its file did not change. Missing old sidecar rows must use its own live
    # candidate partition, not infer chemical absence.
    result=RegistryMatcher(first,official_validator=bridge.official).match(incoming(bridge,'CCO','older-reader').incoming)
    assert result['status']=='UNIQUE_CANONICAL_MATCH' and result['retrieval']['search_complete']

def test_lazy_routes_preserve_unresolved_and_exhaustive_fallback(local,bridge):
    s=snapshot(local,'lazy',['CCO','COC'])
    retriever=RegistryRetriever(s);assert not retriever._chemical_routes_ready
    from evidence_adapter_contract import EvidencePackage
    from correspondence_models import IncomingConcept
    from registry_matching_models import MatchingInput
    empty=IncomingConcept('unresolved',EvidencePackage('Unqualified','record','id',{}),{},'UNESTABLISHED',{})
    unqualified=MatchingInput(empty,'unbound designation')
    result=RegistryMatcher(s,official_validator=bridge.official).match(unqualified,RetrievalPolicy(exhaustive=False))
    assert result['status']=='MATCH_UNRESOLVED' and not result['retrieval']['search_complete']
    assert not s._candidate_retriever._chemical_routes_ready
    exact=RegistryMatcher(s,official_validator=bridge.official).match(incoming(bridge,'OCC','exact').incoming)
    assert exact['status']=='UNIQUE_CANONICAL_MATCH' and s._candidate_retriever._chemical_routes_ready

@pytest.mark.parametrize('graphs,query',[
    (['CCO','COC'],'OCC'),(['N[C@H](C)C(=O)O','N[C@@H](C)C(=O)O'],'N[C@H](C)C(=O)O'),
    (['[13CH3]CO','CCO'],'[13CH3]CO'),(['CN','C[NH3+]'],'CN'),
    (['O=c1cccc[nH]1','Oc1ccccn1'],'O=c1cccc[nH]1'),
    (['CCO','CCO.O'],'CCO'),(['CC(=O)[O-].[Na+]','CC(=O)O'],'CC(=O)O')])
def test_necessary_condition_filter_matches_complete_comparator(local,bridge,graphs,query):
    s=snapshot(local,'forms',graphs);record=incoming(bridge,query,'control').incoming
    matcher=RegistryMatcher(s,official_validator=bridge.official)
    full=matcher.match(record,RetrievalPolicy(strategy='exhaustive',max_candidates=None))
    fast=matcher.match(record,RetrievalPolicy(strategy='indexed',max_candidates=None))
    for key in ('status','unique_matched_substance_id','supported_candidate_ids','unresolved_possible_candidate_ids'):
        assert fast[key]==full[key]
    assert fast['admission']==full['admission']

def test_fresh_locked_snapshot_sees_external_writer_and_schema_changes(local):
    permit=fixture(local)
    with closing(connect_creation(permit)) as db:
        db.execute('BEGIN IMMEDIATE');before=RegistrySnapshot.for_locked_writer(db);db.rollback()
    # External fixture construction stands in for another committed writer.
    with closing(sqlite3.connect(permit.path)) as writer,writer:
        writer.execute("INSERT INTO substance_identity VALUES('SUB_00000003','new graph','ACCEPTED')")
        writer.execute("INSERT INTO substance_structure VALUES('SUB_00000003','SMILES','CCCO')")
    with closing(connect_creation(permit)) as db:
        db.execute('BEGIN IMMEDIATE');fresh=RegistrySnapshot.for_locked_writer(db)
        assert len(fresh.entries)==3 and fresh.sha256!=before.sha256
        db.rollback()


def test_changed_graph_and_rollback_require_live_inventory(local,bridge):
    permit=fixture(local)
    # Test-only external mutation of the newly issued fixture, not a change
    # to the deployed creation authorizer (which correctly forbids updates).
    with closing(sqlite3.connect(permit.path)) as db:
        db.execute('BEGIN IMMEDIATE');old=RegistrySnapshot.for_locked_writer(db)
        db.execute("UPDATE substance_structure SET structure_value='COC' WHERE substance_id='SUB_00000001'")
        with pytest.raises(RuntimeError,match='SNAPSHOT_CHANGED'):old.assert_unchanged()
        db.rollback()
        db.execute('BEGIN IMMEDIATE');restored=RegistrySnapshot.for_locked_writer(db)
        assert restored.sha256==old.sha256
        assert RegistryMatcher(restored,official_validator=bridge.official).match(incoming(bridge,'CCO','restored').incoming)['status']=='UNIQUE_CANONICAL_MATCH'
        db.rollback()
    with closing(sqlite3.connect(permit.path)) as writer,writer:
        writer.execute("UPDATE substance_structure SET structure_value='COC' WHERE substance_id='SUB_00000001'")
    with closing(connect_creation(permit)) as db:
        db.execute('BEGIN IMMEDIATE');current=RegistrySnapshot.for_locked_writer(db)
        assert current.sha256!=old.sha256
        assert RegistryMatcher(current,official_validator=bridge.official).match(incoming(bridge,'COC','changed').incoming)['status']=='UNIQUE_CANONICAL_MATCH'
        assert RegistryMatcher(current,official_validator=bridge.official).match(incoming(bridge,'CCO','old-graph').incoming)['status']=='NO_MATCH_IN_SEARCHED_REGISTRY'
        db.rollback()


def test_incomplete_advisory_roster_cannot_hide_an_exact_match(local,bridge):
    current=snapshot(local,'damaged-roster',['CCO','CBr'])
    matcher=RegistryMatcher(current,official_validator=bridge.official)
    record=incoming(bridge,'CCO','roster').incoming
    assert matcher.match(record)['status']=='UNIQUE_CANONICAL_MATCH'
    with closing(sqlite3.connect(derived_index.CACHE)) as cache,cache:
        cache.execute("DELETE FROM chemical_candidate_key WHERE substance_id='SUB_00000001'")
    result=matcher.match(record)
    assert result['status']=='UNIQUE_CANONICAL_MATCH' and result['retrieval']['search_complete']
