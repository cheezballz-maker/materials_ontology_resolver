"""Queue ownership, changed retry payload and actual supervisor-loss recovery."""
import argparse
import json
import subprocess
import sys
import time
from .baseline import ROOT,read,atomic
from .execution import Supervisor,recover_orphan
from .recovery import make,item,state
from .lease import FileLease

def child(path):
    path=__import__('pathlib').Path(path)
    with FileLease(path.parent/'owner.lock'):
        controller=Supervisor(path);controller.start()
        controller.submit(item('orphan'),fault={'phase':'BEFORE_COMMIT','action':'hang'},
            limits={'active_seconds':300.,'record_seconds':400.})

def main():
    path,permit=make('supervisor_loss');before=state(permit)
    with FileLease(path.parent/'owner.lock'):
        try:
            with FileLease(path.parent/'owner.lock'):raise AssertionError('SECOND_OWNER_ACCEPTED')
        except BlockingIOError:pass
    log=(path.parent/'supervisor.log').open('w',encoding='utf8')
    outer=subprocess.Popen([sys.executable,'-B','-X','utf8','-m',__package__+'.extra_controls','child',str(path)],stdout=log,stderr=subprocess.STDOUT)
    t=time.monotonic();journal=path.parent/'execution.jsonl'
    try:
        while True:
            rows=[json.loads(line) for line in journal.read_text(encoding='utf8').splitlines()] if journal.exists() else []
            if any(r['event']=='FAULT_POINT' for r in rows):break
            if outer.poll() is not None:raise RuntimeError('SUPERVISOR_CONTROL_EXITED_BEFORE_FAULT')
            if time.monotonic()-t>90:raise TimeoutError('SUPERVISOR_LOSS_TEST_INITIALIZATION')
            time.sleep(.1)
        outer.kill();outer.wait(timeout=15)
    finally:
        if outer.poll() is None:outer.kill();outer.wait(timeout=15)
        log.close()
    with FileLease(path.parent/'owner.lock'):
        recovery=recover_orphan(path);assert recovery['orphan_found'] and recovery['terminated']
        assert state(permit)==before
        controller=Supervisor(path)
        try:
            packet=read(path.parent/'packets/orphan.json')
            result,_,_=controller.submit(item('orphan'),packet=packet)
            assert result['outcome']=='NEW_SUBSTANCE_CREATED' and len(state(permit)['substance_identity'])==3
            try:controller.submit(item('orphan','CCN','ethanamine','v2'),packet=packet)
            except ValueError as e:assert str(e)=='SUPPLIED_RECORD_DIFFERS_FROM_FROZEN_RETRY'
            else:raise AssertionError('CHANGED_RETRY_PAYLOAD_ACCEPTED')
        finally:controller.stop()
    results=read(ROOT/'recovery/results.json')
    results['cases'] += [{'scenario':s,'pass':True} for s in
        ('exclusive_queue_lease','supervisor_death_orphan_termination_and_rollback','restart_after_supervisor_loss','changed_retry_payload_rejected')]
    results['supervisor_loss_recovery']=recovery
    atomic(ROOT/'recovery/extra_controls.json',{'all_pass':True,'orphan_recovery':recovery})
    atomic(ROOT/'recovery/results.json',results)
    print('EXTRA_SUPERVISION_CONTROLS_PASS',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','child']);p.add_argument('path',nargs='?');a=p.parse_args()
    child(a.path) if a.mode=='child' else main()
