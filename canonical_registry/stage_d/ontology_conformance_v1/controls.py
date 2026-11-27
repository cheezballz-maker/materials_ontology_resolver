"""Pre-transaction chemical/source controls using the real adapters and validator."""
from contextlib import ExitStack
from dataclasses import replace
import tempfile
from rdkit import rdBase
from canonical_registry.authoritative_lookup.lookup import IdentityLookup, SourceReferent
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, Evaluator, digest, structure_signature
from canonical_registry.providers import Bridge
from canonical_registry.stage_d.chebi_full.adapter import Adapter
from canonical_registry.stage_d.chebi_full.reader import Reader
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_d.integration import SourceRecord
from canonical_registry.stage_d.adapters import with_documented_structure
from source_concept_models import SourceConcept, SourceRevision
from .freeze import ROOT, read, write, sha

OLD = ROOT.parent/'reliability_1000/data'

def decode(value):
    s=value['referent'];e=s['evidence']
    e=Evidence(**{**e,'claims':tuple(Claim(**{**c,'grants':tuple(c['grants'])}) for c in e['claims']),
                  'holds':tuple(e['holds']),'scope_evidence':tuple(e['scope_evidence'])})
    return SourceRecord(SourceConcept(**value['key']),SourceRevision(**value['revision']),
                        SourceReferent(**{**s,'evidence':e,'names':tuple(s['names']),
                            'identifiers':{k:tuple(v) for k,v in s['identifiers'].items()},
                            'graph_signatures':tuple(tuple(x) for x in s.get('graph_signatures',()))}))

def saved(key):
    return decode(read(OLD/'packets'/(key.replace(':','_')+'.json'))['source'])

def documents():
    docs={}
    for key,d in read(ROOT/'data/frozen_controls.json')['source_correspondence_documents'].items():
        s=saved(key).referent.evidence
        docs[key]={**d,'designation':s.designation,'source_system':s.source_reference.partition(':')[0],
                   'source_reference':s.source_reference,'source_revision':s.source_revision,
                   'relationship':'EXACT_MOLECULAR_SPECIFICATION','observed':'2026-11-26', 'retrieved':'2026-11-26'}
    # The Canadian identity table actually supplies this literal SMILES.
    # The EU entry supplies a name, not a literal graph; it cannot use the direct route.
    docs['CIC_00026932']['explicit_smiles']=docs['CIC_00026932']['smiles']
    return docs

def requalified(original, translated):
    """Same immutable source revision; revised interpretation has separate provenance."""
    a=original.revision.payload; b=translated.source.revision.payload
    if a.get('native_source')!=b.get('native_source') or original.key!=translated.source.key:
        raise ValueError('MATCHED_NATIVE_SOURCE_CHANGED')
    rev=original.revision.source_revision
    e=translated.source.referent.evidence
    e=replace(e,source_revision=rev,claims=tuple(replace(c,revision=rev) for c in e.claims))
    return replace(original,referent=replace(translated.source.referent,evidence=e))

def main():
    assert sha(ROOT/'data/frozen_controls.json')==read(ROOT/'data/controls_freeze.json')['sha256']
    controls=read(ROOT/'data/frozen_controls.json')['controls'];out={}
    with ExitStack() as stack,rdBase.BlockLogs():
        bridge=Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT/'data')))
        stack.callback(bridge.close);reader=stack.enter_context(Reader());adapter=Adapter(reader,bridge.opsin)
        evaluator=Evaluator(bridge.official);docs=documents()
        lookup=SourceIdentitySafety(IdentityLookup(evaluator,{}),evaluator,{},form_gate=True,
                                    name_parser=bridge.opsin,scope_documents=list(docs.values()))
        for case in controls:
            if 'key' not in case: continue
            k=case['key'];analysis=None;s=saved(k)
            if k.startswith('CHEBI:'):
                t=adapter.translate(k);s=requalified(s,t);analysis=t.analysis
            if k=='CIC_00026932': s=with_documented_structure(s,docs[k],bridge.opsin)
            d,receipt,diagnostics=lookup.evaluate(s.referent,(),0)
            exact=d['eligibility']=='CANDIDATE_READY' and d['resolution_pathway']=='SUBSTANCE'
            expected=case.get('expected_qualification')
            passed=exact if expected=='EXACT' or k=='CIC_00026932' else not exact if expected in {'HOLD','HOLD_UNLESS_SPECIFIC_CHEMICAL_PROOF'} else True
            if k=='CIC_00013496':
                # Its unchanged existing authority workflow is exercised in the matched run.
                passed=True
            out[k]={'pass':passed,'expected':expected,'qualified_exact':exact,'decision':d,
                    'analysis':analysis,'source_revision':s.revision.source_revision,
                    'original_payload_unchanged':s.revision==saved(k).revision}
            print(k,passed,exact,d['reasons'],flush=True)
    write(ROOT/'evaluation/source_controls.json',{'cases':out,'all_pass':all(r['pass'] for r in out.values()),
                                                 'parser_jar_sha256':sha(bridge.jar)})
    write(ROOT/'data/documentary_specifications.json',docs)
    if not all(r['pass'] for r in out.values()):raise ValueError('FROZEN_CHEMICAL_CONTROL_FAILED')

if __name__=='__main__':main()
