"""One execution worker; chemistry and persistence remain existing services."""
from contextlib import ExitStack,closing
from dataclasses import asdict
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import traceback
from unittest.mock import patch
from collections import deque
from rdkit import rdBase
from .baseline import ROOT,BASE,read,implementation
from .execution import permit_from,request_key
from canonical_registry.stage_d.operational_optimization.instrumentation import Profile,Resources
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.enrichment.workflow import ChemicalInput
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from creation_authorization import connect_creation
import providers
import derived_index

class OperationalStop(BaseException):pass

class SustainedResources(Resources):
    def __init__(self):
        super().__init__();self.samples=deque(maxlen=240);self.peaks={'python':0,'java':0,'tree':0}
    def snapshot(self):
        row=super().snapshot()
        for key in self.peaks:self.peaks[key]=max(self.peaks[key],row[key+'_rss'])
        return row

def worker(config_path,pipe):
    config=read(config_path);permit=permit_from(config['permit']);current={'request':None,'fault':None}
    fault_authorized=False
    if config.get('mode')=='recovery' and Path(config_path).resolve().is_relative_to((ROOT/'recovery').resolve()):
        with closing(connect_creation(permit)) as check:
            fault_authorized=check.execute('SELECT marker FROM sustained_recovery_fixture').fetchone()==('RECOVERY_ONLY',)
    def send(kind,**values):pipe.send({'kind':kind,**values})
    def inject(label):
        fault=current['fault']
        if not fault or fault['phase']!=label:return
        if not fault_authorized:
            raise PermissionError('FAULT_INJECTION_OUTSIDE_RECOVERY_FIXTURE')
        journal=Path(str(permit.path)+'-journal')
        send('FAULT_POINT',phase=label,request=current['request'],journal_bytes=journal.stat().st_size if journal.exists() else 0,
            journal_magic=journal.read_bytes()[:8].hex() if journal.exists() else '')
        if fault['action']=='exit':os._exit(97)
        while True:time.sleep(1)
    try:
        if config.get('implementation') and implementation()!=config['implementation']:raise RuntimeError('IMPLEMENTATION_PIN_CHANGED')
        from .baseline import sha
        for name,expected in config.get('execution_harness',{}).items():
            if sha(ROOT/name)!=expected:raise RuntimeError('EXECUTION_HARNESS_CHANGED:'+name)
        for path,expected in config.get('source_indexes',{}).items():
            if sha(path)!=expected:raise RuntimeError('SOURCE_VERSION_CHANGED:'+path)
        with closing(connect_creation(permit)):pass
        derived_index.CACHE=Path(config['cache'])
        with SustainedResources() as resources,Profile() as profile,ExitStack() as stack,rdBase.BlockLogs():
            original_request=providers.Bridge.request
            def guarded_request(self,*args,**kwargs):
                result=original_request(self,*args,**kwargs)
                # Ordinary OPSIN FAILURE and full InChI validation diagnostics
                # retain chemical meaning. Transport/uncaught Java errors do not.
                if result[0]=='ERROR' and len(result)<4:raise OperationalStop('CHEMISTRY_TOOL_EXECUTION_FAILURE:'+str(result[2]))
                return result
            stack.enter_context(patch.object(providers.Bridge,'request',guarded_request))
            measured_connect=sqlite3.connect
            with closing(measured_connect(':memory:')) as probe:parent_class=type(probe)
            class WatchedConnection(parent_class):
                def __init__(self,*a,**kw):
                    super().__init__(*a,**kw)
                    name=super().execute('PRAGMA database_list').fetchone()[2]
                    self.is_registry=bool(name) and Path(name).resolve()==permit.path.resolve()
                    if self.is_registry and fault_authorized and config.get('force_page_spill'):
                        super().execute('PRAGMA cache_size=1');super().execute('PRAGMA cache_spill=ON')
                def execute(self,sql,*a,**kw):
                    watch=self.is_registry and current['request'] and sql.strip().upper()=='BEGIN IMMEDIATE'
                    if watch:send('LOCK_WAIT',request=current['request'])
                    value=super().execute(sql,*a,**kw)
                    if watch:send('LOCK_ACQUIRED',request=current['request'])
                    return value
                def commit(self):
                    value=super().commit()
                    if self.is_registry and current['request']:inject('AFTER_COMMIT')
                    return value
            def connect(*a,**kw):
                if 'factory' not in kw:kw['factory']=WatchedConnection
                return measured_connect(*a,**kw)
            stack.enter_context(patch.object(sqlite3,'connect',connect))
            send('INITIALIZATION_PROGRESS',phase='SOURCE_AND_TOOLS')
            started=time.perf_counter()
            with profile.record() as init_stages:
                from .inputs import Runtime
                runtime=Runtime(stack,config,permit)
            tool_seconds=time.perf_counter()-started
            send('INITIALIZATION_PROGRESS',phase='LOCKED_REGISTRY_WARMUP')
            started=time.perf_counter()
            with profile.record() as warm_stages,closing(connect_creation(permit)) as db:
                db.execute('BEGIN IMMEDIATE')
                snap=RegistrySnapshot.for_locked_writer(db)
                if snap.sqlite_integrity!=[('ok',)] or snap.foreign_key_errors:raise RuntimeError('WARMUP_REGISTRY_INVALID')
                water=MolecularInputAdapter().interpret(ChemicalInput('',smiles='O',source_system='Warmup',source_record_id='readiness'),None,runtime.bridge)[1]
                match=RegistryMatcher(snap,official_validator=runtime.bridge.official).match(water.incoming,RetrievalPolicy(max_candidates=None))
                assert match['retrieval']['search_complete'],'WARMUP_MATCHING_INCOMPLETE'
                db.rollback()
            send('READY',tool_seconds=tool_seconds,warmup_seconds=time.perf_counter()-started,
                registry_records=len(snap.entries),registry_digest=snap.sha256,initialization_stages=init_stages,
                warmup_stages=warm_stages,resources=resources.snapshot())
            while True:
                try:command=pipe.recv()
                except EOFError:break
                if command['command']=='STOP':break
                current['fault']=command.get('fault');current['request']=None
                start=time.perf_counter();before=resources.snapshot()
                try:
                    with profile.record() as stages:
                        if command.get('packet'):
                            packet=command['packet'];record=decode(packet['source']);engine=runtime.engine(packet['engine'])
                            assert engine.evidence_version==packet['evidence_version']
                        else:
                            record,engine,candidates,total,tag=runtime.prepare(command['item'])
                            packet={'source':asdict(record),'engine':tag,'evidence_version':engine.evidence_version,
                                    'candidates':candidates,'total':total}
                            packet['request']=request_key(packet)
                        assert request_key(packet)==packet['request']
                        send('PREPARED',packet=packet)
                        permission=pipe.recv()
                        assert permission=={'command':'EXECUTE','request':packet['request']}
                        prepared=time.perf_counter();current['request']=packet['request']
                        inject('BEFORE_PROCESSING')
                        result=engine.process(record,packet['candidates'],packet['total'],failure_injector=inject)
                        inject('AFTER_PROCESSING')
                    after=resources.snapshot()
                    send('COMPLETE',result=result,measurement={'translation_seconds':prepared-start,
                        'process_seconds':time.perf_counter()-prepared,'record_seconds':time.perf_counter()-start,
                        'process_cpu_seconds':after['process_cpu']-before['process_cpu'],
                        'io_delta':{key:after['io'][key]-value for key,value in before['io'].items()},
                        'memory':{key:after[key] for key in ('python_rss','java_rss','tree_rss')},
                        'worker_peaks':dict(resources.peaks),
                        'stages':stages})
                except BaseException as exc:
                    send('OPERATIONAL_FAILURE',reason=type(exc).__name__,message=str(exc),traceback=traceback.format_exc())
                finally:current['request']=None;current['fault']=None
    except BaseException as exc:
        try:send('INITIALIZATION_FAILED',reason=type(exc).__name__,message=str(exc),traceback=traceback.format_exc())
        except (EOFError,BrokenPipeError):pass
    finally:pipe.close()
