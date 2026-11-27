"""Retained resolver regressions, excluding immutable baselines and unrelated UI/domain suites."""
from pathlib import Path
import subprocess
import sys
import argparse
import shutil
import xml.etree.ElementTree as ET
from .freeze import ROOT, write

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--retry-failed',action='store_true');args=parser.parse_args()
    base=ROOT.parents[1]
    historical={'baseline','baseline_code','baseline_implementation','implementation_snapshot','opsin_fork','work','poc_bundle'}
    unrelated={'substance_explorer','ingredient_equivalence','nomenclature_interpretation','cosing_pilot'}
    core=set()
    # These suites run separately as the pre-transaction core gate.
    for p in (base/'stage_c/evaluation').glob('test_*.py'):core.add(p.resolve())
    for p in (base/'stage_d/tests').glob('test_*.py'):core.add(p.resolve())
    core.update((base/p).resolve() for p in ['authoritative_lookup/test_lookup.py','identity_sufficiency/test_contract.py',
            'canonical_registry_matching/test_indexing.py','charge_dimension_evidence/test_charge_evidence.py',
            'stage_d/ontology_conformance_v1/test_conformance.py'])
    included=[];excluded=[]
    for p in sorted(base.rglob('*.py')):
        if not (p.name.startswith('test_') or p.name.endswith('_tests.py')):continue
        rel=p.relative_to(base)
        reason=('immutable historical implementation' if historical.intersection(rel.parts) else
                'unrelated UI/ingredient interpretation or equivalence suite' if unrelated.intersection(rel.parts) else
                'separate core gate' if p.resolve() in core else None)
        if reason:excluded.append({'path':str(rel),'reason':reason})
        else:included.append(p)
    write(ROOT/'evaluation/retained_suite_selection.json',{'included':[str(p.relative_to(base)) for p in included],
            'excluded':excluded,'note':'Architecture A/B, NSC001/002 and operation semantics retained; no historical baseline test file edited.'})
    print('RETAINED_TEST_FILES',len(included),flush=True)
    # Historical flat modules use names such as "evaluate" and "registry".
    # Separate interpreters preserve each suite's original import context.
    output=ROOT/'evaluation/retained_suites';output.mkdir(exist_ok=True)
    combined=ET.Element('testsuites');results=[]
    prior={x['path']:x for x in __import__('json').loads((ROOT/'evaluation/retained_suite_results.json').read_text())} if args.retry_failed else {}
    program='''import runpy,sys,pathlib,os
test=pathlib.Path(sys.argv[1]).resolve()
bootstrap=pathlib.Path(sys.argv[3]).resolve()
runpy.run_path(str(bootstrap))
sys.path.insert(0,str(test.parent))
if test.parent==bootstrap.parent.parent: os.chdir(test.parent)
import pytest
raise SystemExit(pytest.main(['-q','-p','no:cacheprovider',str(test),'--junitxml='+sys.argv[2]]))
'''
    for i,p in enumerate(included):
        xml=output/f'{i:03}.xml';log=output/f'{i:03}.log'
        key=str(p.relative_to(base));previous=prior.get(key)
        if previous and previous['exit_code']==0:
            exit_code=0
        else:
            if previous:
                shutil.copyfile(log,log.with_suffix('.first.log'))
                shutil.copyfile(xml,xml.with_suffix('.first.xml'))
            with log.open('w',encoding='utf8') as f:
                proc=subprocess.run([sys.executable,'-B','-X','utf8','-c',program,str(p.resolve()),str(xml.resolve()),
                                     str((base/'canonical_substance_creation/bootstrap.py').resolve())],stdout=f,stderr=subprocess.STDOUT)
            exit_code=proc.returncode
        if xml.exists():
            for suite in ET.parse(xml).getroot().iter('testsuite'):combined.append(suite)
        results.append({'path':key,'exit_code':exit_code,'xml':str(xml),'log':str(log)})
        print(i,p.relative_to(base),exit_code,flush=True)
    ET.ElementTree(combined).write(ROOT/'evaluation/retained_regressions.xml',encoding='utf8',xml_declaration=True)
    write(ROOT/'evaluation/retained_suite_results.json',results)
    raise SystemExit(int(any(r['exit_code'] for r in results)))

if __name__=='__main__':main()
