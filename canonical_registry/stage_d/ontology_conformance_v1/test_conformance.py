"""Real chemical controls for the bounded adapter and nomenclature changes."""
from contextlib import ExitStack
from dataclasses import replace
import tempfile
import pytest
from rdkit import rdBase
from canonical_registry.providers import Bridge, DEFAULT_JAR
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Evaluator, structure_signature
from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_d.adapters import with_documented_structure
from canonical_registry.stage_d.chebi_full.adapter import class_definition, triacyl_definition_name
from .freeze import ROOT, read, sha
from .controls import saved, documents

def test_frozen_envelope_round_trip_preserves_all_source_fields():
    from dataclasses import asdict
    from canonical_registry.identity_sufficiency.contract import digest
    from .controls import OLD
    for path in (OLD/'packets').glob('*.json'):
        packet=read(path)
        key=packet['source']['referent']['evidence']['referent']
        # File naming is the stable public source key, including CHEBI: prefix.
        key=path.stem.replace('CHEBI_','CHEBI:')
        assert digest(asdict(saved(key)))==digest(packet['source']),key

@pytest.fixture(scope='module')
def bridge():
    with ExitStack() as stack,rdBase.BlockLogs():
        b=Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT/'data')))
        stack.callback(b.close)
        yield b

def test_frozen_chemical_and_upstream_controls_precede_code():
    assert sha(ROOT/'data/frozen_controls.json')==read(ROOT/'data/controls_freeze.json')['sha256']
    r=read(ROOT/'evaluation/parser_validation.json')
    assert r['all_pass'] and sha(DEFAULT_JAR)==r['updated_jar_sha256']
    assert r['upstream_suite']['failures']==r['upstream_suite']['errors']==0
    assert len(read(ROOT/'evaluation/opsin_coverage_assessment.json'))==478

@pytest.mark.parametrize('text,expected',[
    ('A member of the class of butanals that consists of propane bearing a formyl substituent.',False),
    ('The parent of the class of butanals.',False),
    ('A class of aldehydes.',True),('A family of polymers.',True),
    ('Any member of the class of alcohols.',True),('Alcohols with general formula R-OH.',True)])
def test_member_is_not_class(text,expected):
    assert class_definition(text)==expected

def test_complete_triacyl_definition_is_bounded(bridge):
    n=triacyl_definition_name('A triglyceride obtained by formal acylation of the three hydroxy groups of glycerol by capric (decanoic) acid.')
    assert n=='propane-1,2,3-triyl tris(decanoate)'
    assert describe(bridge.opsin(n)['smiles'])['formula']=='C33H62O6'
    for text in ('A triglyceride of glycerol and fatty acids.',
                 'A triglyceride obtained by formal acylation of two hydroxy groups of glycerol by decanoic acid.',
                 'A mixture obtained by formal acylation of the three hydroxy groups of glycerol by decanoic acid.'):
        assert triacyl_definition_name(text) is None

def test_systematic_names_are_source_independent(bridge):
    assert describe(bridge.opsin('TRISILOXANE')['smiles'])['formula']=='H8O2Si3'
    assert describe(bridge.opsin('octamethyltrisiloxane')['smiles'])['formula']=='C8H24O2Si3'

def test_documented_domain_correspondence_does_not_publish_systematic_alias(bridge):
    original=saved('CIC_00026932');docs=documents()
    amended=with_documented_structure(original,docs['CIC_00026932'],bridge.opsin)
    assert amended.revision==original.revision
    assert amended.referent.evidence.claims[:-1]==original.referent.evidence.claims
    evaluator=Evaluator(bridge.official)
    gate=SourceIdentitySafety(IdentityLookup(evaluator,{}),evaluator,{},form_gate=True,
                             name_parser=bridge.opsin,scope_documents=list(docs.values()))
    d,_,_=gate.evaluate(amended.referent,(),0)
    assert d['eligibility']=='CANDIDATE_READY'
    proof=d['source_identity_safety']['source_referent_verification']
    assert proof['assessment']=='EXACT' and proof['designation_scope_verified']
    assert proof['systematic_designation_comparison']=='DISTINCT'
    assert proof['canonical_alias_eligible'] is False
    assert describe(d['specificity']['smiles'])['formula']=='C8H24O2Si3'

@pytest.mark.parametrize('field,value', [('source_revision','wrong'),('designation','SILOXANE'),
    ('source_reference','CosIng:other'),('explicit_smiles',''),('identifiers',{'CAS':'wrong'})])
def test_documented_structure_cannot_use_unbound_or_name_only_evidence(bridge,field,value):
    doc={**documents()['CIC_00026932'],field:value}
    with pytest.raises(ValueError):with_documented_structure(saved('CIC_00026932'),doc,bridge.opsin)

def test_document_cannot_clear_hold_or_substitute_a_different_graph(bridge):
    original=saved('CIC_00026932');doc=documents()['CIC_00026932']
    held=replace(original,referent=replace(original.referent,evidence=replace(original.referent.evidence,holds=('SOURCE_CONFLICT',))))
    with pytest.raises(ValueError):with_documented_structure(held,doc,bridge.opsin)
    with pytest.raises(ValueError):with_documented_structure(original,{**doc,'explicit_smiles':'O'},bridge.opsin)

def test_warning_stereo_and_source_form_recovery_is_not_a_blanket_exemption():
    controls=read(ROOT/'evaluation/source_controls.json')['cases']
    for k in ['CHEBI:25812','CHEBI:76261','CHEBI:76394','CHEBI:136921','CIC_00005654','CIC_00026584','CIC_00029936']:
        assert not controls[k]['qualified_exact']
    for k in ['CHEBI:17522','CHEBI:35459','CHEBI:16235','CHEBI:190298','CHEBI:16424','CIC_00003114','CIC_00029718']:
        assert not controls[k]['qualified_exact']

def test_official_validation_still_required(bridge):
    original=saved('CIC_00026932')
    amended=with_documented_structure(original,documents()['CIC_00026932'],bridge.opsin)
    e=Evaluator(lambda graph:{'status':'ERROR','agrees':False})
    d=e.evaluate(amended.referent.evidence)
    assert d['eligibility']=='REVIEW_HOLD' and 'OFFICIAL_INCHI_UNCONFIRMED' in d['reasons']
