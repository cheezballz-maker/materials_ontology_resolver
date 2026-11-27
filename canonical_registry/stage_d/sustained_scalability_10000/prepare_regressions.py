from pathlib import Path
from .baseline import ROOT,OP

def main():
    s=(OP/'regressions.py').read_text(encoding='utf8')
    s=s.replace('from .run import atomic','from .baseline import atomic')
    s=s.replace("parser.add_argument('--retry-failed',action='store_true');args=parser.parse_args()",
        "parser.add_argument('--retry-failed',action='store_true');parser.add_argument('--phase',choices=['before','after'],required=True);args=parser.parse_args()")
    s=s.replace("folder=ROOT/'regressions';folder.mkdir(exist_ok=True)","folder=ROOT/'regressions'/args.phase;folder.mkdir(parents=True,exist_ok=True)")
    s=s.replace("('optimization',ROOT/'test_optimization.py')","('optimization',BASE/'stage_d/operational_optimization/test_optimization.py')")
    s=s.replace('evaluation/operational_optimization','evaluation/sustained_scalability_10000')
    s=s.replace('str(BASE),str(index)','str(BASE),args.phase+str(index)')
    s=s.replace("import pytest\nraise SystemExit(pytest.main(","""import pytest
class Relocate:
 def pytest_collection_modifyitems(self,items):
  for item in items:
   if 'operational_optimization.test_optimization' in item.module.__name__:
    item.module.ROOT=pathlib.Path(sys.argv[2]).parent
raise SystemExit(pytest.main(""")
    s=s.replace("str(test),'--junitxml='+sys.argv[2]]))","str(test),'--junitxml='+sys.argv[2]],plugins=[Relocate()]))")
    (ROOT/'regressions.py').write_text(s,encoding='utf8')

if __name__=='__main__':main()
