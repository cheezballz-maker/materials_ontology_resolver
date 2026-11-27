"""Compact engineering size results with honest small-sample statistics."""
from .baseline import ROOT
from .run import atomic
from .compare import load
from .instrumentation import percentiles

def main():
    rows=[]
    for size in (562,1000,5000,10000):
        result=load(ROOT/'growth'/f'optimized_{size}'/'results.json')
        snapshots=result['snapshots'];transactions=result['transactions']
        stages=lambda label:percentiles([s['stages'].get(label,{}).get('inclusive',0.) for s in snapshots[1:]])
        rows.append({'initial_canonical_ids':size,'final_canonical_ids':result['final_size'],
            'initialization_seconds':result['initialization_seconds'],'fixture_clone_and_bulk_preparation_seconds':result['clone_seconds'],
            'cold_inventory_seconds':snapshots[0]['stages']['registry_chemical_inventory']['inclusive'],
            'cold_inventory_plus_match_seconds':snapshots[0]['seconds'],
            'warm_inventory_plus_match':percentiles([s['seconds'] for s in snapshots[1:]]),
            'warm_inventory_construction':stages('registry_chemical_inventory'),
            'warm_candidate_retrieval':stages('matching_candidate_retrieval'),
            'warm_complete_chemical_comparison':stages('matching_chemical_comparison'),
            'operations':{kind:percentiles([r['process_seconds'] for r in transactions if r['kind']==kind]) for kind in ('creation','reuse','unresolved')},
            'transaction_stages':result['latency'],'resource':result['resource'],
            'registry_bytes':result['registry_bytes'],'derived_index_bytes':result['derived_index_bytes'],'integrity':result['integrity']})
    atomic(ROOT/'registry_size_results.json',{'rows':rows,'highest_initial_registry_size':10000,'all_pass':all(r['integrity']['pass'] for r in rows),
        'tail_percentiles':'Not reported: three warm observations/category are insufficient. Median and maximum retained.',
        'original_growth_arm_run':False,'scope':'Valid synthetic engineering fixtures with 562 real seed identities. Not independent source accuracy or a 10000-source canonicalization experiment.',
        'layout':'Fresh process, fixture and empty permitted cache per size; four locked read+inventory+matching observations, then three real creation, reuse and unresolved operations per size.'})

if __name__=='__main__':main()
