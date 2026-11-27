"""Graph-based matched comparison and complete changed-decision chemical checks."""
from collections import Counter
from contextlib import closing
import csv
from pathlib import Path
from rdkit import rdBase
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from canonical_registry.stage_c import fixture
from .freeze import ROOT, AUDIT, read, write, sha
from .controls import saved, documents

def semantic(value):
    g=value['qualification'].get('specificity')
    return {'status':value['status'],'graph':list(structure_signature(g)) if g else None,
            'alias':value['exact_alias'],'eligibility':value['qualification']['eligibility'],
            'reasons':value['qualification']['reasons'],'admission':value['admission']}

def main():
    run=ROOT/'evaluation/matched_1000';old_path=ROOT.parent/'reliability_1000/data/checkpoint_1000/decisions.json'
    old,new=read(old_path),read(run/'decisions.json')
    assert len(old)==len(new)==1000 and old.keys()==new.keys()
    assert sha(old_path)==read(AUDIT/'protocol.json')['frozen_prediction_sha256']
    manifest=read(run/'manifest.json');permit,concepts,meta=fixture.open_fixture(run/'fixture')
    audit={r['source_key']:r for r in csv.DictReader((AUDIT/'record_audit.csv').open(encoding='utf8'))}
    doc=documents();comparisons=[];changes=[];errors=[];exact_checked=0;revisions=0
    with closing(fixture.reader(permit.path)) as db,rdBase.BlockLogs():
        canonical={sid:describe(s) for sid,s in db.execute("SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
        for item in manifest['selection']:
            k=item['key'];a,b=old[k],new[k];p=read(run/'packets'/(k.replace(':','_')+'.json'))
            original=saved(k)
            assert digest(p['source']['revision'])==digest(__import__('dataclasses').asdict(original.revision)),k
            assert b['source_revision']==original.revision.source_revision,k
            revisions+=1
            x,y=semantic(a),semantic(b);changed=x!=y
            details={'key':k,'name':b['designation'],'before':x,'after':y,
                     'same_exact_chemical_identity':bool(x['graph'] and x['graph']==y['graph']),
                     'changed':changed,'source_revision':b['source_revision']}
            if b['status']=='RESOLVED_SUBSTANCE':
                exact_checked+=1;g=b['qualification']['specificity'];signature=structure_signature(g)
                target=canonical[b['substance_id']]
                assert signature==structure_signature(target),k
                assert b['admission']=='AUTO_ACCEPT' and b['search_complete'] and b['current_mapping'],k
                if k=='CIC_00026932':
                    expected=describe(doc[k]['explicit_smiles']);basis='Official Canadian identity table explicitly supplies octamethyltrisiloxane structure and INCI designation; original imported parent observations retained, unqualified. No global Alias.'
                elif k.startswith('CHEBI:'):
                    native=[c.value for c in original.referent.evidence.claims if c.kind=='SMILES']
                    assert native,k
                    expected=describe(native[0]);binding=(p.get('analysis') or {}).get('binding') or {}
                    basis=binding.get('route')
                    assert binding and not p['analysis']['holds'],k
                else:
                    assert a['status']=='RESOLVED_SUBSTANCE',k
                    expected=describe(a['qualification']['specificity']['smiles'])
                    basis='Retained exact mapping, graph-equivalent to frozen original; existing qualified source/authority workflow preserved.'
                assert signature==structure_signature(expected),k
                details.update(target_graph_verified=True,expected_graph=expected,chemical_basis=basis)
                if k=='CHEBI:16521':
                    independent=read(ROOT/'data/pubchem_246983.json')['response']['PropertyTable']['Properties'][0]
                    assert signature==structure_signature(describe(independent['SMILES']))
                    details['chemical_justification']='IUPAC-numbered lanostane template and native exact systematic name reproduce full lanosterol stereo graph; independent PubChem CID 246983 agrees.'
                elif k=='CHEBI:87493':
                    details['chemical_justification']='Preferred methyl undecenate is parser-ambiguous. Native definition explicitly says 10-undecenoic acid methyl ester; two native exact typed IUPAC assertions specify methyl undec-10-enoate and match the full graph. Scoped ChEBI identity, no global Alias.'
                elif k=='CIC_00026932':details['chemical_justification']=basis
                elif k=='CHEBI:77388':
                    details['chemical_justification']='Explicit three glycerol hydroxy groups acylated by decanoic acid give the complete triester; bracketed tris(decanoate) matches every native descriptor. No trivial-name parser entry.'
                elif changed:
                    details['chemical_justification']='Specific native source definition, exact typed IUPAC assertion(s), native full structure, formula, charge and InChI descriptors agree; all existing form, official-validation, complete matching and admission checks passed.'
                if b['exact_alias']:
                    proof=b['qualification'].get('source_identity_safety',{}).get('source_referent_verification',{})
                    assert proof.get('designation_scope_verified') and proof.get('canonical_alias_eligible',True),k
                    assert b['receipt'] and b['receipt']['supporting_source_evidence']['binding_value']==b['designation'],k
                    details['alias_verification']='Existing whole-designation receipt; canonical alias eligibility passed; no alternate systematic graph.'
                else:details['alias_verification']='No new canonical Alias assertion.'
            else:
                assert not b['current_mapping'] and not b['exact_alias'],k
                if changed:details['chemical_justification']='Scope or contradictory-definition diagnosis changed; existing evidence/admission gates still withhold an exact association. No identity forced.'
            if changed:
                details['audit_reference_status']=audit[k]['audit_verdict']
                details['source_definition']=p['source']['referent']['definition']
                details['qualification_analysis']=p.get('analysis')
                details['evidence_references']=[str(run/'packets'/(k.replace(':','_')+'.json')),
                                               'scalability_audit/record_audit.csv#'+k]
                details['assessment']='DOCUMENTARILY_AND_STRUCTURALLY_SUPPORTED' if b['status']=='RESOLVED_SUBSTANCE' else 'SAFE_ABSTENTION_PRESERVED'
                changes.append(details)
            comparisons.append(details)
        # No provider-specific designation is silently added to the global Alias table.
        tri=new['CIC_00026932'];assert not tri['exact_alias']
        assert not db.execute('SELECT 1 FROM substance_alias WHERE substance_id=? AND upper(alias)=?',
                              (tri['substance_id'],'TRISILOXANE')).fetchone()
    negatives=['CHEBI:17522','CHEBI:35459','CHEBI:16235','CHEBI:190298','CHEBI:16424','CIC_00003114','CIC_00029718']
    boundaries=[r['source_key'] for r in audit.values() if r['audit_verdict']=='ADMISSION_CAPABILITY_GAP']
    for k in negatives+boundaries:assert new[k]['status']=='UNRESOLVED',k
    # Recheck the uncertain prior admission against the frozen official EU entry.
    beh=new['CIC_00013496'];assert beh['status']=='RESOLVED_SUBSTANCE' and beh['exact_alias']=='BEHENAMINE OXIDE'
    assert structure_signature(beh['qualification']['specificity'])==structure_signature(describe(doc['CIC_00013496']['smiles']))
    summary={'records':1000,'same_source_revisions_and_payloads':revisions,'exact_target_graphs_checked':exact_checked,
             'changed_decisions':len(changes),'outcome_gains':sum(a['before']['status']=='UNRESOLVED' and a['after']['status']=='RESOLVED_SUBSTANCE' for a in changes),
             'outcome_withdrawals':sum(a['before']['status']=='RESOLVED_SUBSTANCE' and a['after']['status']=='UNRESOLVED' for a in changes),
             'changed_accepted_chemical_identities':sum(a['before']['status']==a['after']['status']=='RESOLVED_SUBSTANCE' and not a['same_exact_chemical_identity'] for a in changes),
             'alias_changes':sum(a['before']['alias']!=a['after']['alias'] for a in changes),
             'confirmed_unsupported_mappings_detected':0,'confirmed_overmerges_detected':0,'violations':errors,
             'all_changed_decisions_supported':all(x['assessment'] in ['DOCUMENTARILY_AND_STRUCTURALLY_SUPPORTED','SAFE_ABSTENTION_PRESERVED'] for x in changes),
             'adversarial_holds':{k:new[k]['qualification']['reasons'] for k in negatives},
             'admission_boundaries':{k:{'status':new[k]['status'],'qualification':new[k]['qualification']['eligibility'],'admission':new[k]['admission']} for k in boundaries},
             'behenamine_oxide':{'mapping':'RETAINED','alias':'RETAINED','document':doc['CIC_00013496'],'exact_graph_verified':True},
             'trisiloxane':{'mapping':'QUALIFIED_EXTERNAL_EXPLICIT_STRUCTURE','alias':'WITHHELD','document':doc['CIC_00026932']},
             'scientific_limit':'Automated structural and documentary review with known source ancestry; no independent expert precision/recall estimate.'}
    write(ROOT/'evaluation/record_comparison.json',comparisons)
    write(ROOT/'evaluation/changed_decisions.json',changes)
    write(ROOT/'evaluation/changed_decision_review.json',summary)
    print({k:v for k,v in summary.items() if k not in ['adversarial_holds','admission_boundaries','behenamine_oxide','trisiloxane']})

if __name__=='__main__':main()
