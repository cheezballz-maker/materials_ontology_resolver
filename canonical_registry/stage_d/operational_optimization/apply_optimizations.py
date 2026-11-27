"""Apply only the four reviewed performance modules after original controls."""
import difflib
import json
import shutil
from .baseline import ROOT,BASE,implementation,sha,verify
from .run import atomic

MODULES=('registry_identity_adapter.py','derived_index.py','constitution_index.py','registry_candidate_retriever.py')

def main():
    sealed=json.loads((ROOT/'baseline_seal.json').read_text())
    assert implementation()==sealed['implementation'],'ORIGINAL_IMPLEMENTATION_DRIFT'
    for required in ('runs/original_full_1000/replay.json','anomalies/original/results.json','growth/roster_manifest.json'):
        assert (ROOT/required).exists(),required
    verify()
    records=[]
    for filename in MODULES:
        relative='canonical_registry_matching/'+filename
        source=ROOT/'proposed_code'/relative;target=BASE/relative
        old=target.read_text(encoding='utf8');new=source.read_text(encoding='utf8')
        assert old!=new,filename
        delta=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile='original/'+relative,tofile='optimized/'+relative))
        patch=ROOT/'implementation_diffs'/(filename+'.diff');patch.parent.mkdir(exist_ok=True);patch.write_text(delta,encoding='utf8')
        records.append({'path':relative,'before':sha(target),'after':sha(source),'diff':str(patch)})
        shutil.copyfile(source,target)
    allowed=tuple(x['path'] for x in records)
    atomic(ROOT/'applied_optimizations.json',{'modified_modules':records,'no_chemical_policy_changes':True,
        'all_transaction_integrity_and_fk_checks_retained':True,'cross_transaction_canonical_inventory_cache':False})
    plan=json.loads((ROOT/'optimization_plan.json').read_text());plan['status']='APPLIED_PENDING_VALIDATION';atomic(ROOT/'optimization_plan.json',plan)
    print(verify(allowed=allowed),flush=True)

if __name__=='__main__':main()
