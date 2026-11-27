"""Local single-worker supervision; cancellation always crosses a process boundary."""
from contextlib import closing
from dataclasses import asdict
import json
import multiprocessing as mp
import os
from pathlib import Path
import time
import threading
from types import SimpleNamespace
import psutil
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_d.integration import VERSION,CrossDomainIntegration
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from creation_authorization import CreationPermit,connect_creation
from fixture_registry import FixturePermit
from .baseline import ROOT,read,atomic

DEFAULTS={'initialization_seconds':600.,'record_seconds':240.,'active_seconds':120.,
          'lock_seconds':70.,'max_attempts':2,'consecutive_failure_stop':3,'rolling_failure_stop':10}

def recover_orphan(config_path):
    """Call only after acquiring the queue lease, before opening recovery state."""
    path=Path(config_path).resolve();status=path.parent/'worker_identity.json'
    if not status.exists():return {'orphan_found':False}
    identity=read(status)
    if identity['config_sha256']!=__import__('hashlib').sha256(path.read_bytes()).hexdigest():
        raise RuntimeError('WORKER_CONFIGURATION_IDENTITY_MISMATCH')
    try:process=psutil.Process(identity['pid'])
    except psutil.NoSuchProcess:return {'orphan_found':False,'previous_worker_exited':True}
    if abs(process.create_time()-identity['create_time'])>.001:return {'orphan_found':False,'pid_reused':True}
    children=process.children(recursive=True)
    for child in reversed(children):
        try:child.kill()
        except psutil.Error:pass
    process.kill();_,alive=psutil.wait_procs([process,*children],timeout=10)
    if alive:raise RuntimeError('ORPHAN_WORKER_TERMINATION_NOT_CONFIRMED')
    result={'orphan_found':True,'terminated':True,'pid':identity['pid'],'children':len(children)}
    atomic(path.parent/'orphan_recovery.json',result);return result

def permit_from(data):
    a=data['association']
    return CreationPermit(FixturePermit(Path(a['path']),a['fixture_id'],a['token']),data['creation_token'])

def request_key(packet):
    return 'stage-d:'+digest([VERSION,packet['evidence_version'],packet['source'],packet['candidates'],packet['total'],False])

def saved(config,packet,*,recover=False):
    permit=permit_from(config['permit']);record=decode(packet['source'])
    assert request_key(packet)==packet['request'],'REQUEST_IDENTITY_CHANGED'
    # Authorized open performs SQLite crash recovery before the read-only
    # checkpoint lookup. There is no manually fabricated commit receipt.
    if recover:
        with closing(connect_creation(permit)) as db:
            if db.execute('PRAGMA quick_check').fetchone()!=('ok',):raise RuntimeError('RECOVERY_INTEGRITY_FAILURE')
    engine=CrossDomainIntegration(SimpleNamespace(permit=permit),evidence_version=packet['evidence_version'])
    result=engine._saved(packet['request'],record)
    if result:
        assert result['source_concept_id']==record.key.concept_id
        assert result['source_revision']==record.revision.source_revision
    return result

class Supervisor:
    def __init__(self,config_path,journal=None):
        self.path=Path(config_path).resolve()
        if not self.path.is_relative_to(ROOT.resolve()):raise PermissionError('CONFIG_OUTSIDE_EXPERIMENT')
        self.config=read(self.path);self.limits={**DEFAULTS,**self.config.get('deadlines',{})}
        with closing(connect_creation(permit_from(self.config['permit']))):pass
        self.journal=Path(journal or self.path.parent/'execution.jsonl');self.process=None;self.pipe=None
        self.initializations=[];self.restarts=0
        self._submission_lock=threading.Lock()

    def event(self,kind,**values):
        row={'event':kind,'wall_time':time.time(),**values}
        self.journal.parent.mkdir(parents=True,exist_ok=True)
        with self.journal.open('a',encoding='utf8') as f:
            f.write(json.dumps(row,ensure_ascii=False)+'\n');f.flush();os.fsync(f.fileno())

    def receive(self,timeout):
        try:
            return self.pipe.recv() if self.pipe.poll(timeout) else None
        except (EOFError,OSError):return {'kind':'PIPE_CLOSED'}

    def start(self):
        from .worker import worker
        self.stop();parent,child=mp.get_context('spawn').Pipe()
        self.process=mp.get_context('spawn').Process(target=worker,args=(str(self.path),child),daemon=False)
        t=time.monotonic();self.process.start();child.close();self.pipe=parent
        atomic(self.path.parent/'worker_identity.json',{'pid':self.process.pid,
            'create_time':psutil.Process(self.process.pid).create_time(),
            'config_sha256':__import__('hashlib').sha256(self.path.read_bytes()).hexdigest()})
        self.event('INITIALIZATION_STARTED',pid=self.process.pid)
        while True:
            if (message:=self.receive(.1)) is not None:
                self.event(message['kind'],payload=message)
                if message['kind']=='READY':
                    message['supervised_initialization_seconds']=time.monotonic()-t
                    self.initializations.append(message);return message
                if message['kind']=='INITIALIZATION_FAILED':self.stop();raise RuntimeError(message)
                if message['kind']=='PIPE_CLOSED':self.stop();raise RuntimeError('INITIALIZATION_PIPE_CLOSED')
            if not self.process.is_alive():self.stop();raise RuntimeError('INITIALIZATION_WORKER_EXITED')
            if time.monotonic()-t>self.limits['initialization_seconds']:
                self.event('INITIALIZATION_TIMEOUT');self.stop();raise TimeoutError('INITIALIZATION_DEADLINE')

    def stop(self):
        if self.process is not None:
            if self.process.is_alive():
                try:
                    root=psutil.Process(self.process.pid)
                    descendants=root.children(recursive=True)
                    for child in reversed(descendants):
                        try:child.kill()
                        except psutil.Error:pass
                    root.kill();psutil.wait_procs([root,*descendants],timeout=10)
                except psutil.Error:pass
            self.process.join(timeout=10)
            if self.process.is_alive():raise RuntimeError('WORKER_TERMINATION_NOT_CONFIRMED')
            self.process.close();self.process=None
        if self.pipe is not None:self.pipe.close();self.pipe=None

    def submit(self,item,*,packet=None,fault=None,limits=None):
        with self._submission_lock:
            return self._submit(item,packet=packet,fault=fault,limits=limits)

    def _submit(self,item,*,packet=None,fault=None,limits=None):
        budget={**self.limits,**(limits or {})};failures=[]
        if packet and 'source' in item and digest(item['source'])!=digest(packet['source']):
            raise ValueError('SUPPLIED_RECORD_DIFFERS_FROM_FROZEN_RETRY')
        for attempt in range(1,int(budget['max_attempts'])+1):
            if self.process is None or not self.process.is_alive():self.start()
            # A previously committed request is reconciled before any retry.
            if packet and (committed:=saved(self.config,packet)) is not None:
                self.event('COMMIT_RECONCILED',request=packet['request'],attempt=attempt)
                return committed,{'reconciled':True,'attempts':attempt,'failures':failures},packet
            start=time.monotonic();lock_start=None;lock_total=0.;phase='SOURCE_PREPARATION';error=None
            self.pipe.send({'command':'RECORD','item':item,'packet':packet,'fault':fault if attempt==1 else None})
            self.event('REQUEST_STARTED',key=item['key'],attempt=attempt)
            while True:
                now=time.monotonic()
                if (message:=self.receive(.05)) is not None:
                    kind=message['kind']
                    if kind=='PIPE_CLOSED':error={'reason':'WORKER_PIPE_CLOSED','phase':phase};break
                    if kind=='PREPARED':
                        prepared=message['packet'];assert request_key(prepared)==prepared['request']
                        if packet and digest(packet)!=digest(prepared):raise RuntimeError('RETRY_EVIDENCE_CHANGED')
                        packet=prepared
                        capture=self.path.parent/'packets'/(item['key'].replace(':','_')+'.json')
                        history=self.path.parent/'packet_history'/(packet['request'].split(':')[-1]+'.json')
                        if history.exists():assert digest(read(history))==digest(packet)
                        else:atomic(history,packet)
                        # A concept's subsequent revision never overwrites its
                        # first packet. Every request retains its own history.
                        if not capture.exists():atomic(capture,packet)
                        self.event('REQUEST_EVIDENCE_FROZEN',key=item['key'],request=packet['request'],packet_sha256=digest(packet))
                        self.pipe.send({'command':'EXECUTE','request':packet['request']});phase='RECORD_PROCESSING'
                    elif kind=='LOCK_WAIT':lock_start=now;phase=kind
                    elif kind=='LOCK_ACQUIRED':
                        if lock_start is not None:lock_total+=now-lock_start
                        lock_start=None;phase='RECORD_PROCESSING'
                    elif kind=='COMPLETE':
                        assert packet and saved(self.config,packet) is not None,'MISSING_COMMITTED_CHECKPOINT'
                        self.event('REQUEST_COMPLETED',key=item['key'],request=packet['request'],attempt=attempt)
                        return message['result'],{**message['measurement'],'attempts':attempt,'failures':failures,
                            'supervised_seconds':time.monotonic()-start,'lock_wait_supervised_seconds':lock_total},packet
                    elif kind=='OPERATIONAL_FAILURE':error=message;break
                    elif kind=='FAULT_POINT':self.event(kind,key=item['key'],payload=message)
                if not self.process.is_alive():error={'reason':'WORKER_EXITED','phase':phase};break
                elapsed=now-start;waiting=now-lock_start if lock_start is not None else 0.
                if elapsed>budget['record_seconds'] or elapsed-lock_total-waiting>budget['active_seconds'] or waiting>budget['lock_seconds']:
                    error={'reason':'WHOLE_RECORD_TIMEOUT','phase':phase,'elapsed_seconds':elapsed,'lock_seconds':lock_total+waiting};break
            error.setdefault('elapsed_seconds',time.monotonic()-start)
            failures.append(error);self.event('OPERATIONAL_FAILURE',key=item['key'],attempt=attempt,details=error)
            self.stop();self.restarts+=1
            if packet and (committed:=saved(self.config,packet,recover=True)) is not None:
                self.event('COMMIT_RECONCILED_AFTER_TERMINATION',key=item['key'],request=packet['request'])
                return committed,{'reconciled':True,'attempts':attempt,'failures':failures},packet
            if attempt<int(budget['max_attempts']):self.event('REQUEST_RETRY',key=item['key'])
        return None,{'operational_status':'FAILED_NOT_CHEMICALLY_ADJUDICATED','attempts':int(budget['max_attempts']),'failures':failures},packet
