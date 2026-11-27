"""Produce complete audit rows and attention-only exceptions from frozen work."""
from collections import Counter, defaultdict
import csv
import hashlib
import json

from .collect_checks import ROOT, REGISTRY, read, write_new


def produce():
    final=read(ROOT/'work/final_comparison_v2.json')
    sources=read(ROOT/'work/source_only.json')
    blind={**read(ROOT/'blind/accepted_assessments.json'),**read(ROOT/'blind/unresolved_assessments.json')}
    checks={**read(ROOT/'work/accepted_checks.json')['records'],**read(ROOT/'work/unresolved_checks.json')['records']}
    adversarial=read(ROOT/'work/adversarial_review_v2.json')
    assert len(final)==len(sources)==len(blind)==1000 and set(final)==set(sources)==set(blind)
    columns=['source_system','source_id','source_key','domain','preferred_name','source_revision',
             'original_resolver_status','original_resolver_outcome','original_substance_id','audit_verdict',
             'blind_assessment','blind_reason_code','blind_assessment_sha256','blind_scientific_justification',
             'blind_proposed_exact_identity','proposed_exact_smiles','proposed_exact_inchi','proposed_exact_inchikey',
             'proposed_exact_form_dimensions','evidence_references','scientific_justification','root_cause_category',
             'confidence_or_uncertainty','recommended_next_action','original_qualification_reasons',
             'post_reveal_adversarial_review','audit_provenance']
    with (ROOT/'record_audit.csv').open('x',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=columns,lineterminator='\n');writer.writeheader()
        for key,row in sorted(final.items()):
            b=blind[key];s=sources[key]
            proposed=row['candidate_exact_identity'] if row['audit_verdict'] in {'SUPPORTED','POTENTIAL_FALSE_REJECT','ADMISSION_CAPABILITY_GAP'} else None
            refs=list(row['evidence_references'])
            refs += ['work/post_reveal_alias_checks.json#/'+key] if row.get('post_reveal_additional_evidence') and key in read(ROOT/'work/post_reveal_alias_checks.json') else []
            if row.get('saved_admission_boundary'):
                refs.append('../reliability_1000/data/source_qualification_admission_boundary.json#'+key)
            record=dict(zip(columns,[s['source_identity']['source_system'],s['source_identity']['source_record_id'],key,
                row['domain'],row['name'],row['source_revision'],row['original_resolver_status'],row['original_resolver_outcome'],
                row['original_substance_id'] or '',row['audit_verdict'],b['assessment'],b['reason_code'],row['blind_assessment_sha256'],
                b['scientific_justification'],json.dumps(b['candidate_exact_identity'],ensure_ascii=False),
                proposed['smiles'] if proposed else '',proposed['inchi'] if proposed else '',proposed['inchikey'] if proposed else '',
                json.dumps(proposed,ensure_ascii=False) if proposed else '',json.dumps(refs,ensure_ascii=False),
                row.get('comparison_justification') or row['scientific_justification'],row['root_cause'],row['confidence'],
                row['next_action'],json.dumps(row['original_qualification_reasons']),
                bool(row.get('pre_adversarial_comparison_verdict')),b['assessment_provenance']]))
            writer.writerow(record)
    exceptions=[]
    for key,row in sorted(final.items()):
        b=blind[key]
        native_conflict=b['assessment']=='CONFLICTING_SOURCE_EVIDENCE' or row['root_cause']=='SOURCE_DEFINITION_CONTRADICTS_SUBSTITUENT_IDENTITY'
        secondary_alias=bool(b['other_name_graphs']) and key=='CHEBI:17418'
        if row['audit_verdict'] not in {'POTENTIAL_FALSE_ACCEPT','POTENTIAL_FALSE_REJECT','ADMISSION_CAPABILITY_GAP','UNCERTAIN'} and not native_conflict and not secondary_alias:
            continue
        entry={'source_key':key,'attention_kind':('SECONDARY_EXACT_SYNONYM_FORM_MISMATCH_NOT_PROMOTED' if secondary_alias else
                   'NATIVE_SOURCE_CONTRADICTION_WITH_CORRECT_ABSTENTION' if native_conflict else row['audit_verdict']),
               'final_comparison':row,'initial_frozen_source_assessment':b,'original_source':sources[key],
               'original_source_sha256':hashlib.sha256(json.dumps(sources[key],sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
               'reproduction_checks':{'graph_checks':checks[key]['graph_checks'],'name_checks':checks[key]['name_checks'],
                                      'stereo_diagnostic':b.get('stereo_diagnostic')},
               'reproduction_paths':{'source_snapshot':'work/source_only.json#'+key,
                                     'original_packet':'../reliability_1000/data/packets/'+key.replace(':','_')+'.json',
                                     'source_checks':'work/'+('accepted' if row['original_resolver_status']=='RESOLVED_SUBSTANCE' else 'unresolved')+'_checks.json#records/'+key}}
        exceptions.append(entry)
    counts={domain:dict(Counter((r['audit_verdict']) for r in final.values() if r['domain']==domain)) for domain in ('CosIng','ChEBI')}
    class_members=[]
    for key,row in final.items():
        if row['audit_verdict']=='POTENTIAL_FALSE_REJECT' and row['domain']=='ChEBI':
            packet=read(REGISTRY/'stage_d/reliability_1000/data/packets'/(key.replace(':','_')+'.json'))
            if 'CHEBI_DEFINITION_CLASS_SCOPE' in packet['analysis'].get('scope_evidence',[]):
                class_members.append(key)
    patterns=[{'pattern':'POTENTIAL_SOURCE_CORRESPONDENCE_COVERAGE','count':sum(r['root_cause'] in {'SOURCE_CORRESPONDENCE','SOURCE_DEFINITION_NOMENCLATURE_INTERPRETATION'} for r in final.values()),
               'note':'Candidate software coverage limitations, not independently confirmed false negatives'},
              {'pattern':'SPECIFIC_CLASS_MEMBERS_BLOCKED_BY_CLASS_OF_PHRASE','count':len(class_members),'source_keys':class_members,
               'component':'stage_d.chebi_full.adapter.Adapter._qualify/is_class','negative_counterexample':'CHEBI:16424 has an independent source definition contradiction and is not in this defect count'},
              {'pattern':'MISSING_SOURCE_IDENTITY_BINDING_OR_GRAPH','count':sum(r['audit_verdict']=='ADDITIONAL_EVIDENCE_REQUIRED' for r in final.values()),
               'note':'No confirmed software defect asserted; more scoped evidence or further source review is needed'}]
    output={'audit_type':'Automated source-first second pass with post-reveal adversarial checks; not independent expert ground truth',
            'preserved_initial_assessments':['blind/accepted_assessments.json','blind/unresolved_assessments.json'],
            'method_refinements':'work/audit_method_refinements.json','counts':counts,'exception_records':len(exceptions),
            'recurring_patterns':patterns,'exceptions':exceptions}
    write_new(ROOT/'exceptions.json',output)
    summary={'records':len(final),'by_domain':counts,'exception_records':len(exceptions),'class_member_cases':class_members,
             'accepted_exact_graph_checks':adversarial['all_176_native_graphs_match_committed_targets'],
             'cross_domain_groups':len(adversarial['cross_domain_groups']),
             'observed_cross_domain_false_merge_groups':adversarial['potential_false_merge_groups_observed'],
             'complex_accepted_checks':len(adversarial['complex_accepted_sources']),
             'canonical_alias_assertions':len(adversarial['alias_assertions']),
             'alias_correspondence_counts':dict(Counter(a['source_correspondence_audit'] for a in adversarial['alias_assertions'])),
             'source_native_contradictions_with_abstention':sum(e['attention_kind']=='NATIVE_SOURCE_CONTRADICTION_WITH_CORRECT_ABSTENTION' for e in exceptions),
             'initial_assessments_changed':0,'canonical_or_resolver_modifications':0,
             'internal_database_queries':0,'precision_recall_measured':False,
             'scalability_decision':'CONDITIONAL — FIX_SPECIFIC_ISSUES_FIRST'}
    write_new(ROOT/'audit_summary.json',summary)
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    produce()
