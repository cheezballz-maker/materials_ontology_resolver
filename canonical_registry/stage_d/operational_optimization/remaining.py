"""Sequential measured phases, launched only after the full regression gate."""
from pathlib import Path
import json
import subprocess
import sys
from .baseline import ROOT,verify
from .apply_optimizations import MODULES
from .run import atomic


def main():
    checked=json.loads((ROOT/'regressions/summary.json').read_text())
    assert checked['all_pass'],'REGRESSION_GATE_NOT_PASSED'
    phases=[('failure_controls','failures',['run']),('optimized_anomalies','anomalies',['--version','optimized']),
        ('optimized_growth','growth',['suite','--version','optimized']),
        ('optimized_suite','run',['suite','--version','optimized']),
        ('optimized_replay','replay',['optimized_full_1000']),('comparison','compare',[])]
    results=[]
    for label,module,args in phases:
        print('PHASE_STARTED',label,flush=True)
        with (ROOT/(label+'.log')).open('x',encoding='utf8') as out:
            result=subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.'+module,*args],stdout=out,stderr=subprocess.STDOUT)
        results.append({'phase':label,'exit_code':result.returncode});atomic(ROOT/'execution_phases.json',results)
        if result.returncode:raise RuntimeError('PHASE_FAILED:'+label)
        print('PHASE_PASSED',label,flush=True)
    verify(allowed=tuple('canonical_registry_matching/'+p for p in MODULES))
    print('MEASURED_PHASES_AND_PROTECTED_INTEGRITY_PASSED',flush=True)

if __name__=='__main__':main()
