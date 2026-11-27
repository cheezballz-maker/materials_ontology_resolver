from dataclasses import replace

import pytest

from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, WHOLE
from ..referent_verification import verify_referent


GRAPH = describe("CCO")
SPECIFICITY = {k: GRAPH[k] for k in ("smiles", "inchi", "inchikey", "fixed_h_inchi")}
DECISION = {"eligibility": "CANDIDATE_READY", "reasons": [], "specificity": SPECIFICITY,
            "supporting_claim_ids": []}
SAFETY = {"reasons": [], "scope_observations": [], "whole_specification_claim": None,
          "identifier_observations": []}
DOCUMENT = {"designation": "Example solvent", "identifiers": {"CAS": "64-17-5"},
            "source_system": "source", "authority": "test", "document": "https://example.org/spec",
            "locator": "scope", "observed": "example evidence", "retrieved": "2026-11-17"}


def case(definition=""):
    claim = Claim("definition", "DEFINITION", definition, "SCOPE_UNESTABLISHED", "source-id",
                  "source", ("SOURCE_RECORD",), "https://example.org/source", "definition", "rev")
    evidence = Evidence("source-id", "source:record", "rev", "Example solvent", (claim,))
    return SourceReferent(evidence, "ingredient", ("Example solvent",), definition, {"CAS": ("64-17-5",)})


def parser(name):
    return {"status": "SUCCESS", "smiles": "CCO"} if name == "ethanol" else {"status": "FAILURE"}


@pytest.mark.parametrize("authority,binding", [
    ("NCATS GSRS native", "NATIVE_PREFERRED_NAME_AND_SOURCE_GRAPH"),
    ("PubChem", "AUTHORITY_PREFERRED_NAME_AND_SOURCE_GRAPH"),
    ("ChEBI", "AUTHORITY_PREFERRED_NAME_AND_SOURCE_GRAPH"),
    ("NIST Chemistry WebBook", "PREFERRED_NAME_AND_TYPED_IDENTIFIER"),
])
def test_candidate_agreement_never_by_itself_proves_whole_referent(authority, binding):
    receipt = {"authority": authority, "assertion_type": binding, "record_reference": "https://example.org/record",
               "supporting_source_evidence": {"matching_identifiers": {"CAS": ("64-17-5",)}}}
    proof = verify_referent(case("Example solvent conforms to the formula:"), DECISION, receipt, SAFETY)
    assert proof["assessment"] == "UNDETERMINED"
    assert proof["incomplete_definition_claims"] == ["definition"]


def test_actual_variable_definition_is_not_inferred_from_a_label():
    proof = verify_referent(case("The material has a mean repeat count of 1.5."), DECISION, None, SAFETY)
    assert proof["assessment"] == "VARIABLE"
    assert proof["variable_definition_claims"] == ["definition"]
    source = case()
    inferred = replace(source, evidence=replace(source.evidence, material_scope="BROAD",
                                                scope_evidence=("EXPLICIT_BROAD_OR_PREPARATION_DESIGNATION",)))
    assert verify_referent(inferred, DECISION, None, SAFETY)["assessment"] == "UNDETERMINED"


def test_applicable_alternative_requires_source_form_selection():
    documents = ({**DOCUMENT, "relationship": "VARIABLE"},)
    proof = verify_referent(case(), DECISION, None, SAFETY, documents=documents)
    assert proof["assessment"] == "UNDETERMINED"
    assert proof["reason"] == "APPLICABLE_ALTERNATIVE_WITHOUT_REVISION_BOUND_FORM_SELECTION"
    direct = Claim("source-graph", "SMILES", "CCO", WHOLE, "source-id", "source", ("STRUCTURE", "REFERENT"),
                   "https://example.org/source", "structure", "rev")
    source = case()
    source = replace(source, evidence=replace(source.evidence, claims=(direct,)))
    supported = {**DECISION, "evidence_pathway": "A_DIRECT_STRUCTURE", "supporting_claim_ids": [direct.claim_id]}
    proof = verify_referent(source, supported, None, SAFETY, documents=documents)
    assert proof["assessment"] == "EXACT"
    assert proof["basis"]["claim"] == direct.claim_id
    assert not proof["designation_scope_verified"]
    conflicting = ({**documents[0], "source_revision": "rev", "source_reference": "source:record"},)
    assert verify_referent(source, supported, None, SAFETY, documents=conflicting)["assessment"] == "CONFLICTING"


def test_exact_ingredient_specification_must_bind_the_source_and_graph():
    doc = {**DOCUMENT, "relationship": "EXACT_MOLECULAR_SPECIFICATION", "systematic_name": "ethanol"}
    proof = verify_referent(case(), DECISION, None, SAFETY, documents=(doc,), name_parser=parser)
    assert proof["assessment"] == "EXACT"
    for unusable in ({**doc, "identifiers": {"CAS": "67-56-1"}},
                     {**doc, "source_system": "different"},
                     {**doc, "source_revision": "old", "source_reference": "source:record"},
                     {**doc, "systematic_name": "not ethanol"}):
        assert verify_referent(case(), DECISION, None, SAFETY, documents=(unusable,),
                               name_parser=parser)["assessment"] == "UNDETERMINED"


@pytest.mark.parametrize("basis", ["direct", "identifier", "stereo", "species", "fallback"])
def test_inconsistent_exact_specification_blocks_every_basis(basis):
    source, decision, receipt = case(), DECISION, None
    if basis in {"direct", "identifier"}:
        claim = Claim("source-claim", "SMILES" if basis == "direct" else "IDENTIFIER_LINK",
                      "CCO" if basis == "direct" else "64-17-5", WHOLE, "source-id", "source",
                      ("STRUCTURE", "REFERENT") if basis == "direct" else ("IDENTIFIER", "REFERENT", "SPECIFICATION"),
                      "https://example.org/source", "original", "rev", namespace="CAS")
        source = replace(source, evidence=replace(source.evidence, claims=(claim,)))
        decision = {**DECISION, "evidence_pathway": "A_DIRECT_STRUCTURE" if basis == "direct" else "C_IDENTIFIER",
                    "supporting_claim_ids": [claim.claim_id]}
    elif basis in {"stereo", "species"}:
        receipt = {"assertion_type": "EXPLICIT_STEREO_NAME_AND_SPECIES_CAS" if basis == "stereo"
                   else "SPECIFIED_SOURCE_NAME_AND_SPECIES_CAS", "supporting_source_evidence": {}}

    def compare_parser(name):
        if name == "dimethyl ether":
            return {"status": "SUCCESS", "smiles": "COC"}
        return parser(name)

    doc = {**DOCUMENT, "relationship": "EXACT_MOLECULAR_SPECIFICATION", "systematic_name": "ethanol"}
    different = {**doc, "systematic_name": "dimethyl ether"}
    proof = verify_referent(source, decision, receipt, SAFETY, documents=(doc, different), name_parser=compare_parser)
    assert (proof["assessment"], proof["reason"]) == ("CONFLICTING", "INGREDIENT_SPECIFICATION_GRAPH_CONFLICT")
    for unrelated in ({**different, "source_system": "other"}, {**different, "identifiers": {"CAS": "115-10-6"}},
                      {**different, "source_revision": "old", "source_reference": "source:record"}):
        proof = verify_referent(source, decision, receipt, SAFETY, documents=(doc, unrelated), name_parser=compare_parser)
        assert proof["assessment"] == "EXACT"
    undecidable = {**doc, "systematic_name": "name parser cannot resolve"}
    proof = verify_referent(source, decision, receipt, SAFETY, documents=(doc, undecidable), name_parser=compare_parser)
    assert (proof["assessment"], proof["reason"]) == ("UNDETERMINED", "INGREDIENT_SPECIFICATION_GRAPH_UNCONFIRMED")


def test_original_qualified_exact_identifier_passes_both_stage_c_gates():
    from canonical_registry.authoritative_lookup.lookup import IdentityLookup
    from canonical_registry.identity_sufficiency.contract import Evaluator
    from ..source_identity_safety import SourceIdentitySafety
    from .test_source_identity_safety import official

    source = case()
    link = Claim("exact-identifier", "IDENTIFIER_LINK", "64-17-5", WHOLE, "entity", "source",
                 ("IDENTIFIER", "REFERENT", "SPECIFICATION"), "exact source specification", "identifier", "rev",
                 namespace="CAS", identity_scope="DEFINED_CHEMICAL")
    structure = Claim("authority-structure", "SMILES", "CCO", "SCOPE_UNESTABLISHED", "entity",
                      "authority", ("STRUCTURE",), "authority specification", "graph", "authority-rev")
    source = replace(source, evidence=replace(source.evidence, claims=(link, structure)))
    evaluator = Evaluator(official)
    gate = SourceIdentitySafety(IdentityLookup(evaluator, {}), evaluator, {}, form_gate=True, scope_documents=[])
    decision, receipt, _ = gate.evaluate(source, [], 0)
    proof = decision["source_identity_safety"]["source_referent_verification"]
    assert decision["eligibility"] == "CANDIDATE_READY"
    assert proof["basis"]["claim"] == link.claim_id
    assert not proof["designation_scope_verified"] and receipt is None


def test_saved_native_benzylhemiformal_cannot_issue_exact_receipt():
    from contextlib import ExitStack
    from canonical_registry.authoritative_lookup.lookup import IdentityLookup
    from canonical_registry.authoritative_lookup.sources import cosing_input, read
    from canonical_registry.cosing_pilot.staged_assessment import _bridge
    from canonical_registry.identity_sufficiency.contract import Evaluator
    from ..captures import inputs
    from ..cohort import DATA
    from ..source_identity_safety import SourceIdentitySafety
    from ..v3_authority import retained_source_input
    from .live_records import live_records
    from .referent_safety import frozen_documents
    from .v5 import phase_path

    root = DATA / "v5"
    original = next(r for r in read(root / "fresh.json") if r["concept_id"] == "CIC_00004069")
    _, candidates, _ = inputs(root, fresh_limit=800)
    total, found = candidates[original["concept_id"]]
    ids = {c["source_id"] for c in found}
    packet = read(phase_path(2) / "gsrs_capture.json")
    native, *_ = live_records({"records": {k: v for k, v in packet["records"].items()
                                         if v.get("data", {}).get("approvalID") in ids}})
    references = read(phase_path(2) / "identifier_reference.json")
    source = retained_source_input(original, cosing_input(original))
    with ExitStack() as stack:
        bridge = _bridge(stack)
        evaluator = Evaluator(bridge.official)
        old = SourceIdentitySafety(IdentityLookup(evaluator, native), evaluator, references, form_gate=True)
        decision, receipt, _ = old.evaluate(source, found, total)
        assert decision["eligibility"] == "CANDIDATE_READY"
        assert receipt["assertion_type"] == "NATIVE_PREFERRED_NAME_AND_SOURCE_GRAPH"
        for documents, reason in (
                ([], "AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING"),
                (frozen_documents()[0], "APPLICABLE_ALTERNATIVE_WITHOUT_REVISION_BOUND_FORM_SELECTION")):
            current = SourceIdentitySafety(IdentityLookup(evaluator, native), evaluator, references, form_gate=True,
                                           name_parser=bridge.opsin, scope_documents=documents)
            decision, receipt, _ = current.evaluate(source, found, total)
            assert decision["eligibility"] == "REVIEW_HOLD"
            assert reason in decision["reasons"]
            assert decision["source_identity_safety"]["source_referent_verification"]["assessment"] == "UNDETERMINED"
            assert receipt is None
