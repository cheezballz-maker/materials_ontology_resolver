"""Checkpoint integrity and outcome-aware documentary checks, never policy changes."""
from collections import Counter,defaultdict
from contextlib import ExitStack,closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from time import perf_counter
from unittest.mock import patch
from rdkit import rdBase
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import digest,structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.workflow import _adapt
from canonical_registry.stage_c.form_assertion import qualified_form
from canonical_registry.stage_d.integration import VERSION
from canonical_registry.stage_d.reliability_1000.run import reuses,forms
from canonical_registry.stage_d.evaluate import integrity
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode,saved as original_source
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from fixture_registry import registry_digest
from .baseline import ROOT,OP,read,atomic,sha
from .execution import permit_from
from .inputs import Runtime
import derived_index

AUDIT_SEED='sustained-documentary-audit-v1'

def measurements(db):
    names=['substance_identity','source_concept','source_concept_revision','concept_substance_association',
        'concept_resolution_event','creation_request','stage_c_request','stage_c_exact_alias']
    counts={t:db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in names}
    try:
        storage=dict(db.execute('SELECT name,sum(pgsize) FROM dbstat GROUP BY name'))
        audit=sum(v for k,v in storage.items() if any(s in k.lower() for s in ('audit','event','revision','request','creation_record')))
        method='SQLite dbstat allocated pages for audit/event/revision/request/creation_record tables and indexes'
    except sqlite3.OperationalError:
        storage={};audit=None;method='dbstat unavailable; no fabricated allocated-byte estimate'
    return {'table_counts':counts,'allocated_bytes_by_object':storage,'audit_history_bytes':audit,'audit_storage_method':method}

def baseline_compare(results,db):
    reference=read(OP/'runs/optimized_full_1000/decisions.json');differences=[]
    for key,row in reference.items():
        if key not in results:continue
        if digest(chemical_decision(row))!=digest(chemical_decision(results[key])):differences.append(key)
    assert not differences,('ORIGINAL_1000_CHEMICAL_REGRESSION',differences)
    return {'records_checked':len(set(reference)&set(results)),'changed':len(differences),'reference_sha256':sha(OP/'runs/optimized_full_1000/decisions.json')}

def checkpoint(number):
    folder=ROOT/'checkpoints'/str(number);folder.mkdir(parents=True,exist_ok=True)
    started=perf_counter();manifest=read(ROOT/'cohort/manifest.json');config=read(ROOT/'run/config.json')
    spec=manifest['selection'][:number];results={};packets={};failures=[]
    for item in spec:
        key=item['key'];safe=key.replace(':','_')
        result=ROOT/'run/decisions'/(safe+'.json')
        if not result.exists():failures.append(key);continue
        results[key]=read(result);packets[key]=read(ROOT/'run/packets'/(safe+'.json'))
    permit,concepts,meta=fixture.open_fixture(ROOT/'run/fixture')
    checks,logical,_=integrity(permit,concepts,meta,list(results.values()))
    if number==1000:
        assert len(results)==1000 and not failures,'FIRST_CHECKPOINT_INCOMPLETE'
        assert Counter(r['status'] for r in results.values())=={'RESOLVED_SUBSTANCE':204,'UNRESOLVED':796}
    with closing(fixture.reader(permit.path)) as db:
        growth=measurements(db)
        prefix=baseline_compare(results,db)
        if number==1000:
            assert growth['table_counts']['substance_identity']==756
            assert sum(r['outcome']=='NEW_SUBSTANCE_CREATED' for r in results.values())==194
            assert sum(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for r in results.values())==10
            assert sum(bool(r['exact_alias']) for r in results.values())==21
        for item in spec:
            key=item['key']
            if key not in results:continue
            packet=packets[key];record=decode(packet['source']);result=results[key]
            record.validate()
            assert record.revision.source_revision==result['source_revision']
            if item['population']=='original_1000':
                assert record.revision==original_source(key).revision,'ORIGINAL_PAYLOAD_OR_REVISION_CHANGED'
            else:assert record.revision.source_revision==item['revision']
            row=db.execute('SELECT source_payload_hash,evidence_hash,evidence_json FROM source_concept_revision WHERE revision_id=? AND concept_id=?',
                (result['source_revision_id'],result['source_concept_id'])).fetchone()
            assert row and row[0]==digest(record.revision.payload)
            evidence=json.loads(row[2])
            assert digest(evidence['incoming'])==row[1] and digest(evidence['revision']['payload'])==row[0]
            assert db.execute('SELECT concept_id,source_revision_id FROM concept_resolution_event WHERE event_id=?',(result['event_id'],)).fetchone()==(result['source_concept_id'],result['source_revision_id'])
            if result['status']=='RESOLVED_SUBSTANCE':
                assert db.execute('SELECT substance_id,validated_revision_id FROM current_exact_association WHERE concept_id=?',
                    (result['source_concept_id'],)).fetchall()==[(result['substance_id'],result['source_revision_id'])]
            else:assert not result['current_mapping'] and not result['exact_alias']
        if number==1000:
            expected=read(OP/'runs/optimized_full_1000/summary.json')['canonical_digest']
            assert logical==expected,'FIRST_CHECKPOINT_CANONICAL_TABLES_CHANGED'
    reuse=reuses(results,{'selection':spec},permit)
    if number==1000:assert sum(len(g['members'])-1 for g in reuse if g['cross_domain'])==9
    crosskeys={m['key'] for g in reuse if g['cross_domain'] for m in g['members']}
    risk={};ordinary=defaultdict(list)
    for item in spec:
        key=item['key']
        if key not in results:continue
        row=results[key];d=row['qualification'].get('specificity') or {};flags=[]
        if row['status']=='RESOLVED_SUBSTANCE':
            for check,label in [(d.get('components',1)>1,'MULTICOMPONENT'),(bool(d.get('stereo')),'STEREOCHEMISTRY'),
                (bool(d.get('isotopes')),'ISOTOPE'),(bool(d.get('charge')),'CHARGED'),(len(d.get('smiles',''))>90,'COMPLEX_GRAPH')]:
                if check:flags.append(label)
            proof=row['qualification'].get('source_identity_safety',{}).get('source_referent_verification',{})
            if proof.get('canonical_alias_eligible') is False:flags.append('DOMAIN_AND_SYSTEMATIC_DESIGNATION_DIFFER')
            if key in crosskeys:flags.append('CROSS_DOMAIN_REUSE')
        if flags:risk[key]=flags
        else:ordinary[(item['domain'],row['status'])].append(key)
    selected=set(risk);samples={}
    for (source,status),keys in ordinary.items():
        chosen=sorted(keys,key=lambda k:digest([AUDIT_SEED,source,status,k]))[:100]
        selected.update(chosen);samples[source+'/'+status]={'population':len(keys),'sample':chosen,'n':len(chosen)}
    atomic(folder/'audit_selection.json',{'seed':AUDIT_SEED,'ordinary_samples':samples,'all_flagged':risk,
        'all_cross_domain_members':sorted(crosskeys),'selected':sorted(selected),'outcome_aware_not_blinded':True})
    # Every exact mapping is source-requalified and fully matched to the current
    # target. Additional sampled unresolved cases receive the same fresh source
    # assessment. No graph-only proof or independent-accuracy claim is made.
    derived_index.CACHE=Path(config['cache']);audits={};accepted_checked=0
    with ExitStack() as stack,rdBase.BlockLogs():
        import providers
        from .worker import OperationalStop
        original_request=providers.Bridge.request
        def guarded_request(self,*args,**kwargs):
            response=original_request(self,*args,**kwargs)
            if response[0]=='ERROR' and len(response)<4:raise OperationalStop('AUDIT_TOOL_EXECUTION_FAILURE:'+str(response[2]))
            return response
        stack.enter_context(patch.object(providers.Bridge,'request',guarded_request))
        runtime=Runtime(stack,config,permit)
        audit_reader=stack.enter_context(closing(fixture.reader(permit.path)))
        audit_reader.execute('PRAGMA query_only=ON');audit_reader.execute('BEGIN')
        snapshot=RegistrySnapshot.from_connection(audit_reader)
        matcher=RegistryMatcher(snapshot,official_validator=runtime.bridge.official)
        targets={sid:entry['descriptor'] for sid,entry in snapshot.entries.items()}
        for key,row in results.items():
            exact=row['status']=='RESOLVED_SUBSTANCE'
            if not exact and key not in selected:continue
            atomic(folder/'audit_in_progress.json',{'key':key,'status':row['status']})
            packet=packets[key];record=decode(packet['source']);engine=runtime.engine(packet['engine'])
            decision,receipt,diagnostics=engine.stage_c.lookup.evaluate(record.referent,packet['candidates'],packet['total'])
            decision.pop('source_identity_safety_seconds',None)
            assert decision['eligibility']==row['qualification']['eligibility'],('FRESH_QUALIFICATION_CHANGED',key)
            assert decision['reasons']==row['qualification']['reasons'],('FRESH_REASONS_CHANGED',key)
            assessment={'key':key,'designation':row['designation'],'status':row['status'],
                'source_revision':record.revision.source_revision,'original_definition':record.referent.definition,
                'source_claims':[{'id':c.claim_id,'kind':c.kind,'scope':c.scope,'authority':c.authority,'locator':c.locator,
                    'document':c.document,'grants':c.grants} for c in record.referent.evidence.claims],
                'risk':risk.get(key,[]),'fresh_eligibility':decision['eligibility'],'fresh_reasons':decision['reasons'],
                'source_correspondence':decision.get('source_identity_safety',{}).get('source_referent_verification',{}),
                'assessment':'EVIDENCE_SUPPORTED_AUTOMATED_DOCUMENTARY_CHECK' if exact else 'ABSTENTION_SUPPORTED_OR_EVIDENCE_INSUFFICIENT',
                'independent_ground_truth':False}
            if exact:
                accepted_checked+=1
                assert decision['eligibility']=='CANDIDATE_READY' and decision['resolution_pathway']=='SUBSTANCE'
                assert structure_signature(decision['specificity'])==structure_signature(row['qualification']['specificity'])==structure_signature(targets[row['substance_id']]),key
                assertion=qualified_form(record.referent,decision,receipt)
                assert digest(assertion)==digest(row['qualified_form_assertion'])
                adapted=_adapt(record.referent,decision,receipt,form_assertion=assertion).incoming
                provenance={'referent_key':record.key.referent_key,'source_revision':record.revision.source_revision,'workflow':VERSION}
                incoming=replace(adapted,concept=replace(adapted.concept,source_concept_id=record.key.concept_id,provenance=provenance))
                match=matcher.match(incoming,RetrievalPolicy(max_candidates=750))
                assert match['status']=='UNIQUE_CANONICAL_MATCH' and match['unique_matched_substance_id']==row['substance_id'],key
                assert match['retrieval']['search_complete'] and match['admission']['admission_eligible'],key
                proof=assessment['source_correspondence']
                if row['exact_alias']:
                    assert proof.get('designation_scope_verified') and proof.get('canonical_alias_eligible',True)
                    assert receipt and receipt['supporting_source_evidence']['binding_value']==row['designation']
                    with closing(fixture.reader(permit.path)) as db:
                        assert db.execute('SELECT 1 FROM substance_alias WHERE substance_id=? AND alias=?',(row['substance_id'],row['exact_alias'])).fetchone()
                assessment.update(target=row['substance_id'],full_graph_fixed_h_charge_isotope_stereo_components_verified=True,
                    complete_unique_matching_verified=True,alias_verified=bool(row['exact_alias']),admission=match['admission'])
            if key in selected:audits[key]=assessment
    for group in reuse:
        group['population_classification']='NATURALLY_SAMPLED_MEMBER_PRESENT' if any(next(s for s in spec if s['key']==m['key'])['population']=='additional_9000' for m in group['members']) else 'ORIGINAL_CONTROL_COHORT'
    atomic(folder/'documentary_audit.json',{'assessments':audits,'all_accepted_automatically_checked':accepted_checked,
        'confirmed_defects':0,'unconfirmed_cases':'Automated documentary consistency is not independent expert adjudication.',
        'ordinary_sample_counts':{k:v['n'] for k,v in samples.items()},'precision_or_recall_measured':False})
    atomic(folder/'cross_domain_reuse.json',reuse)
    atomic(folder/'source_integrity.json',{'pass':True,'checks':checks,'original_prefix':prefix,'chemical_forms':forms(results),
        'source_revisions_verified':len(results),'accepted_graphs_and_correspondence_checked':accepted_checked,
        'no_confirmed_defects_detected':True,'operationally_incomplete_records':failures,'growth':growth,
        'seconds':perf_counter()-started,'logical_digest':logical})
    # Read-only consistent snapshots are recovery artifacts, not independent runs.
    with closing(fixture.reader(permit.path)) as origin,closing(sqlite3.connect(folder/'substance_recovery.sqlite')) as backup:
        origin.backup(backup)
        assert registry_digest(backup)==logical
    with closing(fixture.reader(concepts.path)) as origin,closing(sqlite3.connect(folder/'concept_recovery.sqlite')) as backup:origin.backup(backup)
    atomic(folder/'recovery_fingerprints.json',{'manifest_sha256':sha(ROOT/'cohort/manifest.json'),
        'queue_position':number,'working_registry_sha256':sha(permit.path),'concept_registry_sha256':sha(concepts.path),
        'backup_registry_sha256':sha(folder/'substance_recovery.sqlite'),'backup_concept_sha256':sha(folder/'concept_recovery.sqlite'),
        'canonical_digest':logical,'result_digest':digest({k:chemical_decision(r) for k,r in results.items()})})
    print('CHECKPOINT_DOCUMENTARY_AND_INTEGRITY_PASS',number,len(results),accepted_checked,flush=True)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('number',type=int);checkpoint(p.parse_args().number)
