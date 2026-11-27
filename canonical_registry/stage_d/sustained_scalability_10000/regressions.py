"""Run retained tests without modifying historical artifacts or default caches."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
from .baseline import ROOT, BASE, PRIOR
from .baseline import atomic


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--retry-failed',action='store_true');parser.add_argument('--phase',choices=['before','after'],required=True);args=parser.parse_args()
    folder=ROOT/'regressions'/args.phase;folder.mkdir(parents=True,exist_ok=True)
    core=list((BASE/'stage_c/evaluation').glob('test_*.py'))+list((BASE/'stage_d/tests').glob('test_*.py'))
    core.extend(BASE/p for p in ['authoritative_lookup/test_lookup.py','identity_sufficiency/test_contract.py',
        'canonical_registry_matching/test_indexing.py','charge_dimension_evidence/test_charge_evidence.py',
        'stage_d/ontology_conformance_v1/test_conformance.py'])
    retained=[BASE/p for p in json.loads((PRIOR/'evaluation/retained_suite_selection.json').read_text())['included']]
    selected=[('core',p) for p in core]+[('retained',p) for p in retained]+[('optimization',BASE/'stage_d/operational_optimization/test_optimization.py')]
    atomic(folder/'selection.json',[{'group':g,'path':str(p.relative_to(BASE))} for g,p in selected])
    previous={x['path']:x for x in json.loads((folder/'results.json').read_text())} if args.retry_failed else {}
    program='''import sys, pathlib, runpy, os
test=pathlib.Path(sys.argv[1]).resolve()
base=pathlib.Path(sys.argv[3]).resolve()
runpy.run_path(str(base/'canonical_substance_creation/bootstrap.py'))
sys.path.insert(0,str(test.parent))
if test.parent==base: os.chdir(base)
import derived_index
derived_index.CACHE=base/'canonical_registry_matching/evaluation/sustained_scalability_10000'/('regressions_'+sys.argv[4]+'.sqlite')
import pytest
class Relocate:
 def pytest_collection_modifyitems(self,items):
  for item in items:
   if 'operational_optimization.test_optimization' in item.module.__name__:
    item.module.ROOT=pathlib.Path(sys.argv[2]).parent
raise SystemExit(pytest.main(['-q','-p','no:cacheprovider',str(test),'--junitxml='+sys.argv[2]],plugins=[Relocate()]))
'''
    results=[]
    for index,(group,path) in enumerate(selected):
        key=str(path.relative_to(BASE));xml=folder/f'{index:03}.xml';log=folder/f'{index:03}.log'
        if key in previous and previous[key]['exit_code']==0:code=0
        else:
            if log.exists():
                import shutil
                shutil.copyfile(log,log.with_suffix('.previous.log'))
                if xml.exists():shutil.copyfile(xml,xml.with_suffix('.previous.xml'))
            with log.open('w',encoding='utf8') as out:
                code=subprocess.run([sys.executable,'-B','-X','utf8','-c',program,str(path),str(xml.resolve()),str(BASE),args.phase+str(index)],stdout=out,stderr=subprocess.STDOUT).returncode
        results.append({'group':group,'path':key,'exit_code':code,'xml':str(xml),'log':str(log)})
        atomic(folder/'results.json',results)
        print(group,index,key,code,flush=True)
    totals={}
    for row in results:
        total=totals.setdefault(row['group'],dict(tests=0,failures=0,errors=0,skipped=0))
        if Path(row['xml']).exists():
            for suite in ET.parse(row['xml']).getroot().iter('testsuite'):
                for name in total:total[name]+=int(suite.attrib.get(name,0))
    atomic(folder/'summary.json',{'groups':totals,'all_pass':all(x['exit_code']==0 for x in results),
        'test_files':len(results),'counts_include_pytest_subtests':True,'default_derived_cache_used':False})
    raise SystemExit(int(any(x['exit_code'] for x in results)))

if __name__=='__main__':main()
