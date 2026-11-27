"""Evaluation-only nested clocks, DBAPI diagnostics and process-tree resources."""
from contextlib import contextmanager
import os
import sqlite3
import threading
from time import perf_counter, process_time
from unittest.mock import patch
import psutil
from canonical_registry.stage_d.reliability_1000.timing import StageTimings
import registry_identity_adapter
import registry_candidate_retriever
import derived_index
import providers
import fixture_registry
import creation_transaction

class Profile(StageTimings):
    def __enter__(self):
        super().__enter__()
        self._wrap(providers.Bridge,'opsin','opsin_candidate_generation')
        self._wrap(derived_index,'engine_version','derivation_version_fingerprint')
        self._wrap(derived_index.DerivedIndex,'__init__','derived_cache_open')
        self._wrap(derived_index.DerivedIndex,'get','derived_cache_lookup')
        self._wrap(registry_identity_adapter.RegistrySnapshot,'inventory','inventory_export')
        self._wrap(registry_candidate_retriever.RegistryRetriever,'__init__','candidate_index_construction')
        self._wrap(fixture_registry,'registry_digest','association_canonical_digest')
        original=sqlite3.connect
        owner=self
        class MeasuredConnection(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                normalized=' '.join(sql.upper().split())
                if normalized.startswith('BEGIN IMMEDIATE'):label='sql_lock_acquisition'
                elif normalized.startswith('PRAGMA INTEGRITY_CHECK'):label='sql_integrity_check'
                elif normalized.startswith('PRAGMA FOREIGN_KEY_CHECK'):label='sql_foreign_key_check'
                elif normalized.startswith(('INSERT','UPDATE','DELETE','REPLACE')):label='sql_mutation'
                else:label='sql_read_or_control_execute'
                return owner._call(label,super().execute,sql,*args,**kwargs)
            def executemany(self,*args,**kwargs):return owner._call('sql_bulk_mutation',super().executemany,*args,**kwargs)
            def commit(self):return owner._call('sql_commit',super().commit)
            def rollback(self):return owner._call('sql_rollback',super().rollback)
        def connect(*args,**kwargs):
            if 'factory' not in kwargs and len(args)<6:kwargs['factory']=MeasuredConnection
            return owner._call('sql_connection_open',original,*args,**kwargs)
        self.patches.enter_context(patch.object(sqlite3,'connect',connect))
        return self

class Resources:
    def __init__(self):
        self.process=psutil.Process();self.samples=[];self.stop=threading.Event()
    def snapshot(self):
        root=self.process;java=0;tree=0
        for p in [root,*root.children(recursive=True)]:
            try:
                mem=p.memory_info().rss;tree+=mem
                if 'java' in p.name().lower():java+=mem
            except (psutil.Error,OSError):pass
        io=root.io_counters();cpu=root.cpu_times();ctx=root.num_ctx_switches()
        return {'python_rss':root.memory_info().rss,'java_rss':java,'tree_rss':tree,
                'io':io._asdict(),'cpu_user':cpu.user,'cpu_system':cpu.system,
                'context_switches':ctx._asdict(),'wall':perf_counter(),'process_cpu':process_time()}
    def __enter__(self):
        self.initial=self.snapshot()
        def sample():
            while not self.stop.wait(.25):
                try:self.samples.append(self.snapshot())
                except (psutil.Error,OSError):pass
        self.thread=threading.Thread(target=sample,daemon=True);self.thread.start();return self
    def __exit__(self,*args):
        self.stop.set();self.thread.join(timeout=2);self.final=self.snapshot();self.samples.append(self.final)
    def result(self):
        samples=[self.initial,*self.samples]
        return {'peak_python_rss':max(x['python_rss'] for x in samples),'peak_java_rss':max(x['java_rss'] for x in samples),
                'peak_process_tree_rss':max(x['tree_rss'] for x in samples),'sample_interval_seconds':.25,
                'io_delta':{k:self.final['io'][k]-v for k,v in self.initial['io'].items()},
                'process_cpu_seconds':self.final['process_cpu']-self.initial['process_cpu'],
                'wall_seconds':self.final['wall']-self.initial['wall'],'sample_count':len(samples),
                'io_caveat':'Per-process OS I/O counters include cached I/O; not physical disk throughput.'}

def percentiles(values):
    if not values:return {'n':0,'median':None,'p95':None,'p99':None}
    import statistics
    a=sorted(values)
    # Nearest-rank tails are reported only with at least 20/100 observations.
    import math
    return {'n':len(a),'median':statistics.median(a),
            'p95':a[max(0,math.ceil(.95*len(a))-1)] if len(a)>=20 else None,
            'p99':a[max(0,math.ceil(.99*len(a))-1)] if len(a)>=100 else None,'max':max(a)}

def aggregate(rows):
    output={}
    for status in ('ALL','RESOLVED_SUBSTANCE','UNRESOLVED'):
        group=rows if status=='ALL' else [r for r in rows if r['status']==status]
        labels={k for r in group for k in r['stages']}
        output[status]={'records':len(group),'transaction':percentiles([r['process_seconds'] for r in group]),
            'source_preparation':percentiles([r['translation_seconds'] for r in group]),'stages':{}}
        for label in sorted(labels):
            items=[r['stages'][label] for r in group if label in r['stages']]
            output[status]['stages'][label]={'calls':sum(x['calls'] for x in items),
                'inclusive_total':sum(x['inclusive'] for x in items),'exclusive_total':sum(x.get('exclusive',0) for x in items),
                'per_record_inclusive':percentiles([x['inclusive'] for x in items]),
                'overlaps_parent':any(x.get('reported_by_existing_operation') for x in items)}
    return output
