"""Sequential gates and the real cumulative experiment; no source substitutions."""
import subprocess
import sys
from .baseline import ROOT,read,atomic,verify

def main():
    for phase in ('before','after'):assert read(ROOT/'regressions'/phase/'summary.json')['all_pass']
    assert read(ROOT/'recovery/results.json')['all_pass']
    assert read(ROOT/'recovery/extra_controls.json')['all_pass']
    phases=[('known_controls','known_controls',[]),('cohort_freeze','cohort',[]),('sustained_execution','run',['--until','10000'])]
    results=[]
    for label,module,args in phases:
        print('PHASE_STARTED',label,flush=True)
        with (ROOT/(label+'.log')).open('x',encoding='utf8') as out:
            result=subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.'+module,*args],stdout=out,stderr=subprocess.STDOUT)
        results.append({'phase':label,'exit_code':result.returncode});atomic(ROOT/'phases.json',results)
        if result.returncode:raise RuntimeError('STOPPED_AT:'+label)
        print('PHASE_PASSED',label,flush=True)
    verify()
    print('SUSTAINED_EXPERIMENT_AND_PROTECTED_INTEGRITY_PASSED',flush=True)

if __name__=='__main__':main()
