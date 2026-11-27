"""Read-only comparison of completed measured runs; no decision rewriting."""
from collections import Counter
import json
from pathlib import Path
from contextlib import closing
import sqlite3
from .baseline import ROOT, PRIOR
from .run import atomic, outcome
from .instrumentation import percentiles
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.identity_sufficiency.contract import structure_signature
from canonical_registry.chemistry import describe
from rdkit import rdBase


def targets(folder,decisions):
    meta=load(folder/'fixture/fixture.json');database=Path(meta['capability']['path'])
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db,rdBase.BlockLogs():
        canonical={table:db.execute('SELECT * FROM '+table+' ORDER BY 1,2').fetchall() for table in
            ('substance_identity','substance_alias','substance_identifier','substance_structure','substance_reconciliation')}
        graphs={sid:list(structure_signature(describe(graph))) for sid,graph in db.execute("SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
        aliases={}
        for sid,alias in db.execute('SELECT substance_id,alias FROM substance_alias'):aliases.setdefault(sid,[]).append(alias)
        views={}
        for key,row in decisions.items():
            if row['status']!='RESOLVED_SUBSTANCE':
                assert not row['current_mapping'];views[key]=None;continue
            sid=row['substance_id'];assert row['current_mapping']['substance_id']==sid
            active=db.execute('SELECT substance_id,validated_revision_id FROM current_exact_association WHERE concept_id=?',(row['source_concept_id'],)).fetchall()
            assert active==[(sid,row['source_revision_id'])],(key,active)
            if row['exact_alias']:assert row['exact_alias'] in aliases.get(sid,[])
            views[key]={'target_id':sid,'target_graph_signature':graphs[sid],'target_aliases':sorted(aliases.get(sid,[]))}
        return views,digest(canonical)


def load(path):return json.loads(Path(path).read_text(encoding='utf8'))


def chemical_decision(row):
    view=outcome(row)
    association=row.get('association') or {}
    view.update(designation=row['designation'],qualification_route=row['qualification_route'],
        candidate_diagnostics=row['candidate_diagnostics'],
        association={k:association.get(k) for k in
            ('admission_status','association_created','candidate_substance_id','committed','concept_id',
             'exact_current','matching_status','outcome','reasons','revision_id','substance_id')})
    return view


def metrics(folder):
    s=load(folder/'summary.json');rows=load(folder/'measurements.json')
    stages=s['latency']['ALL']['stages']
    value=lambda key:stages.get(key,{}).get('inclusive_total',0.)
    tx={status:percentiles([r['stages']['creation_or_reuse_transaction']['inclusive']
        for r in rows if r['status']==status and 'creation_or_reuse_transaction' in r['stages']])
        for status in ['RESOLVED_SUBSTANCE','UNRESOLVED']}
    return {'cold_initialization_seconds':s['cold_initialization_seconds'],
        'processing_seconds':s['processing_seconds'],'records_per_minute':60*len(rows)/s['processing_seconds'],
        'translation_seconds':s['translation_seconds'],'wall_after_clone_seconds':s['measured_wall_seconds'],
        'checkpoint_verification_seconds':s['checkpoint_verification_seconds'],'transactions':tx,
        'inventory_seconds':value('registry_chemical_inventory'),
        'complete_matching_seconds':value('complete_matching'),
        'chemical_comparison_seconds':value('matching_chemical_comparison'),
        'integrity_snapshot_excluding_inventory_seconds':value('registry_snapshot_and_integrity')-value('registry_chemical_inventory'),
        'resources':s['resource'],'registry_bytes':s['registry_bytes'],'derived_index_bytes':s['derived_index_bytes'],
        'stages':stages,'counts':s['counts'],'new_identities':s['new_identities'],'reuse_operations':s['reuse_operations'],
        'cross_domain_reuse':s.get('cross_domain_reuse'),'aliases':s['aliases'],'integrity':s['integrity'],
        'latency_note':'Transactions use the inclusive creation_or_reuse_transaction clock, not the aggregate legacy transaction field (whole engine.process). Snapshot cost subtracts nested inventory. Comparison/SQL/characterization labels overlap parent clocks; do not add all columns.'}


def main():
    original=ROOT/'runs/original_full_1000';optimized=ROOT/'runs/optimized_full_1000'
    sources={'latest_204':load(PRIOR/'evaluation/matched_1000/decisions.json'),
             'controlled_original':load(original/'decisions.json'),'optimized':load(optimized/'decisions.json')}
    assert all(len(s)==1000 for s in sources.values())
    target_results={name:targets(folder,sources[name]) for name,folder in
        [('latest_204',PRIOR/'evaluation/matched_1000'),('controlled_original',original),('optimized',optimized)]}
    assert len({result[1] for result in target_results.values()})==1,'CANONICAL_TABLE_CONTENT_CHANGED'
    comparison=[]
    for key in sources['latest_204']:
        views={name:chemical_decision(rows[key]) for name,rows in sources.items()}
        for name in views:views[name]['committed_target']=target_results[name][0][key]
        same=len({digest(v) for v in views.values()})==1
        comparison.append({'key':key,'equivalent':same,'outcome_digests':{name:digest(v) for name,v in views.items()},
            **({'disagreement':views} if not same else {})})
    atomic(ROOT/'record_level_comparison.json',{'records':comparison,'compared_dimensions':
        ['qualification','canonical full structure signature including fixed H','admission','canonical target and association',
         'alias decision','chemical form','abstention reasons','source concept and revision'],
        'changed_chemical_decisions':sum(not x['equivalent'] for x in comparison)})
    assert all(x['equivalent'] for x in comparison),'CHEMICAL_DECISION_REGRESSION'
    reps={v:[metrics(ROOT/'runs'/f'{v}_representative_{i}') for i in range(1,4)] for v in ['original','optimized']}
    atomic(ROOT/'performance_comparison.json',{'original':metrics(original),'optimized':metrics(optimized),
        'repeated_24_record_experiments':reps,'repeat_processing_seconds':{v:percentiles([r['processing_seconds'] for r in reps[v]]) for v in reps},
        'equivalent_cache_conditions':'Fresh Python process, fresh cloned identical 562-ID registry and EMPTY valid managed derived cache each run. No OS disk-cache flush; synchronized workspace and ambient scheduling not controlled.',
        'historical_timings_excluded':True,'resource_units':'bytes, seconds; process RSS sampled every 250 ms; OS I/O includes cached operations'})
    print('EQUIVALENT_1000',flush=True)

if __name__=='__main__':main()
