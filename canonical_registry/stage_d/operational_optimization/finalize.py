"""Final code, protected-data and deliverable checks; never repairs registry data."""
import ast
import re
from pathlib import Path
from .baseline import ROOT,BASE,sha,implementation,verify
from .compare import load
from .run import atomic


def main():
    applied=load(ROOT/'applied_optimizations.json')['modified_modules']
    seal=load(ROOT/'baseline_seal.json');current=implementation()
    changes={name for name in current if current[name]!=seal['implementation'][name]}
    assert changes=={r['path'] for r in applied},changes
    for row in applied:assert current[row['path']]==row['after']
    assert all(r['exit_code']==0 for r in load(ROOT/'execution_phases.json'))
    allowed=tuple(sorted(changes))+('maintenance/IMPLEMENTATION_INDEX.md',)
    protected=verify(allowed=allowed)
    protected['approved_implementation_changes']=applied
    protected['unchanged_implementation_modules']=len(current)-len(changes)
    index=BASE/'maintenance/IMPLEMENTATION_INDEX.md'
    protected['approved_living_documentation_update']={'path':str(index),'sha256':sha(index),
        'purpose':'Add the current operational benchmark/report row; historical reports remain unchanged.'}
    atomic(ROOT/'integrity_verification.json',protected)
    plan=load(ROOT/'optimization_plan.json')
    plan.update(status='VALIDATED_CHEMICAL_EQUIVALENCE_AND_ENGINEERING_BENCHMARKS',
        readiness='CONDITIONAL — OPERATIONAL_ISSUES_REMAIN',
        measured_basis='Controlled original/optimized full 1000-record runs and three 24-record repeats per arm; four verified registry sizes.',
        decision_changes=0,highest_starting_registry_size=10000)
    atomic(ROOT/'optimization_plan.json',plan)
    from .implementation_records import main as records
    from .write_report import main as report
    records();report()
    document=BASE/'STAGE_D_OPERATIONAL_SCALABILITY_OPTIMIZATION_REPORT.md'
    body=document.read_text(encoding='utf8')
    assert len(re.findall(r'^## ',body,re.M))==5
    assert len(body.split())<=1600
    checked=[]
    for target in re.findall(r'\[[^\]]+\]\(([^)]+)\)',body):
        if '://' in target:continue
        path=(document.parent/target).resolve()
        assert path.exists(),path
        checked.append(str(path))
    for file in [*(ROOT.glob('*.py')),*(BASE/'canonical_registry_matching'/Path(p).name for p in changes)]:
        ast.parse(file.read_text(encoding='utf8'),filename=str(file))
    comparison=load(ROOT/'record_level_comparison.json')
    assert len(comparison['records'])==1000 and comparison['changed_chemical_decisions']==0
    expected_aliases=21
    for arm in ('original','optimized'):
        result=load(ROOT/'runs'/f'{arm}_full_1000/summary.json')
        assert (result['new_identities'],result['reuse_operations'],result['cross_domain_reuse'],result['aliases'])==(194,10,9,expected_aliases)
    atomic(ROOT/'deliverable_verification.json',{'pass':True,'report':str(document),'report_words':len(body.split()),
        'report_sections':5,'linked_targets_verified':checked,'active_modified_modules':sorted(changes),
        'other_implementation_modules_unchanged':len(current)-len(changes),
        'production_changes':0,'chemical_decision_changes':0,'highest_initial_engineering_registry_size':10000,
        'readiness':'CONDITIONAL — OPERATIONAL_ISSUES_REMAIN'})
    print('FINAL_DELIVERABLES_AND_INTEGRITY_PASS',flush=True)

if __name__=='__main__':main()
