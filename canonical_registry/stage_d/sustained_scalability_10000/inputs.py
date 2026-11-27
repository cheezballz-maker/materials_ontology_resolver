"""Reuse source adapters and frozen documentary receipts; no warehouse queries."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import tempfile
from canonical_registry.identity_sufficiency.contract import Evaluator,digest
from canonical_registry.stage_c.workflow import StageC
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_d.integration import CrossDomainIntegration
from canonical_registry.stage_d.adapters import cosing
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode,documents
from canonical_registry.stage_d.operational_optimization.run import source as original_source
from canonical_registry.stage_d.chebi_full.evaluate import engines
from canonical_registry.stage_d.evaluate import sealed_inputs
from canonical_registry.stage_c.evaluation.positive_recovery import evidence_group
from canonical_registry.stage_c.evaluation.v5 import phase_path
from canonical_registry.stage_c.evaluation.generalized_qualification import native_chebi
from .baseline import ROOT,BASE,read
import providers


class Runtime:
    def __init__(self,stack,config,permit):
        self.engines={};self.config=config
        if config.get('mode')=='recovery':
            folder=Path(config['build_root']);folder.mkdir(parents=True,exist_ok=True)
            kwargs={'jar':folder/'unavailable.jar'} if config.get('missing_tool') else {}
            self.bridge=providers.Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=folder)),**kwargs)
            stack.callback(self.bridge.close)
            evaluator=Evaluator(self.bridge.official)
            self.engines['recovery']=CrossDomainIntegration(StageC(permit,None,evaluator,{},
                lookup_adapter=lambda lookup:SourceIdentitySafety(lookup,evaluator,{},form_gate=True,
                    name_parser=self.bridge.opsin,scope_documents=[])),evidence_version=config['evidence_version'])
            return
        _,rows,warehouse,self.cyst=sealed_inputs();self.docs=documents()
        from canonical_registry.chemical_concept_registry.registry import Registry
        concepts=Registry(config['concept_registry'])
        self.native,self.adapter,self.jobs=engines(stack,permit,concepts,rows,warehouse,config['evidence_version'])
        self.bridge=self.adapter.name_parser.__self__
        self.engines['native']=self.native
        tags={id(self.native):'native'}
        for engine,_,_,_ in self.jobs.values():
            if id(engine) not in tags:
                tag='baseline_'+str(len(tags));tags[id(engine)]=tag;self.engines[tag]=engine
        self.tags=tags
        for engine in self.engines.values():
            engine.stage_c.lookup.scope_documents=list(engine.stage_c.lookup.scope_documents or ())+list(self.docs.values())
        # Existing phase-3 authority/qualification composition, using saved
        # receipts only. No new provider or live GSRS/warehouse dependency.
        evaluator,authorities,gate,_=evidence_group(phase_path(3),(),{},self.bridge,review_refs={},generalized=True)
        stage=StageC(permit,concepts,evaluator,authorities,lookup_adapter=lambda lookup:gate(lookup,improved=True))
        self.engines['additional_cosing']=CrossDomainIntegration(stage,evidence_version=config['evidence_version']+':additional-cosing')
        lookup=self.engines['additional_cosing'].stage_c.lookup
        lookup.scope_documents=list(lookup.scope_documents or ())+list(self.docs.values())

    def engine(self,tag):return self.engines[tag]

    def prepare(self,item):
        if self.config.get('mode')=='recovery':
            return decode(item['source']),self.engines['recovery'],[],0,'recovery'
        if item['population']=='original_1000':
            record,engine,total,found=original_source(item,self.native,self.adapter,self.jobs,self.cyst,self.docs)
            return record,engine,found,total,self.tags[id(engine)]
        if item['domain']=='ChEBI':
            translated=self.adapter.translate(item['key']);record=translated.source
            assert record.revision.source_revision==item['revision'],'CHEBI_SOURCE_REVISION_CHANGED'
            assert record.revision.payload['native_source']['revision']==item['native_revision']
            return record,self.native,[],0,'native'
        frame=read(Path(self.config['cohort_folder'])/'cosing_frames'/(item['key']+'.json'))
        assert digest(frame)==item['frame_digest'],'COSING_FROZEN_FRAME_CHANGED'
        return cosing(frame),self.engines['additional_cosing'],[],0,'additional_cosing'
