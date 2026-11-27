"""Read-only checkpoint replay using the exact stored evidence-version digest."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from time import perf_counter
from rdkit import rdBase
from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import engines
from canonical_registry.stage_d.evaluate import sealed_inputs
from canonical_registry.stage_d.integration import VERSION
from canonical_registry.stage_d.ontology_conformance_v1.controls import documents
from .baseline import ROOT,sha,implementation
from .run import source,outcome,atomic
import derived_index

def run(name):
    folder=ROOT/'runs'/name;config=read(folder/'manifest.json')
    assert implementation()==config['code'],'IMPLEMENTATION_CHANGED_SINCE_RUN'
    # Analysis/test modules may have been added after a run. Only these four
    # harness modules execute the matched source-to-transaction path.
    for filename in ('__init__.py','baseline.py','run.py','instrumentation.py'):
        assert sha(ROOT/filename)==config['harness'][filename],filename
    permit,concepts,meta=fixture.open_fixture(folder/'fixture')
    old_cache=derived_index.CACHE;derived_index.CACHE=__import__('pathlib').Path(config['cache'])
    before={str(p):sha(p) for p in (permit.path,concepts.path,derived_index.CACHE)}
    spec=read(ROOT.parent/'ontology_conformance_v1/evaluation/matched_1000/manifest.json')['selection']
    selected={x['key']:x for x in spec};expected=read(folder/'decisions.json');count=0;t=perf_counter()
    try:
        with ExitStack() as stack,rdBase.BlockLogs():
            _,rows,warehouse,cyst=sealed_inputs();docs=documents()
            native,adapter,jobs=engines(stack,permit,concepts,rows,warehouse,digest(config))
            configured=set()
            for engine,_,_,_ in jobs.values():
                if id(engine) not in configured:
                    engine.stage_c.lookup.scope_documents=list(engine.stage_c.lookup.scope_documents or ())+list(docs.values());configured.add(id(engine))
            native.stage_c.lookup.scope_documents=list(docs.values())
            for key in config['keys']:
                record,engine,total,found=source(selected[key],native,adapter,jobs,cyst,docs)
                request='stage-d:'+digest([VERSION,engine.evidence_version,asdict(record),found,total,False])
                # A missing checkpoint is rejected before invoking a write-capable
                # operation; replay cannot accidentally turn into a second run.
                if engine._saved(request,record) is None:raise ValueError('REPLAY_CHECKPOINT_MISSING:'+key)
                result=engine.process(record,found,total)
                assert result.pop('checkpoint_replay',False)
                assert digest(outcome(result))==digest(outcome(expected[key])),key
                count+=1
            after={str(p):sha(p) for p in (permit.path,concepts.path,derived_index.CACHE)}
            assert before==after,'REPLAY_MUTATED_FIXTURES_OR_INDEX'
        atomic(folder/'replay.json',{'pass':True,'records':count,'seconds':perf_counter()-t,'unchanged_files':after,
            'checkpoint_presence_checked_before_each_call':True,'evidence_version_from_original_manifest':True})
        print('REPLAY_PASS',name,count,round(perf_counter()-t,4),flush=True)
    finally:derived_index.CACHE=old_cache

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('name');run(p.parse_args().name)
