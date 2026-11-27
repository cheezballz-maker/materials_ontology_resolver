from dataclasses import replace

import pytest

from canonical_registry.authoritative_lookup.lookup import AuthorityRecord, SourceReferent, _attach
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, Evaluator, digest, structure_signature
from ..nomenclature_binding import NAME_BINDING, QualifiedNomenclature
from ..source_identity_safety import SourceIdentitySafety
from .test_stage_c import official


class CapturedLookup:
    authorities = {}
    rejected = []

    def __init__(self, evaluator, native, graph):
        self.evaluator, self.native, self.graph = evaluator, native, graph

    def evaluate(self, source, candidates, total, **kwargs):
        if not self.native:
            return self.evaluator.evaluate(source.evidence), None, []
        authority = AuthorityRecord("UNII:example", "NCATS GSRS native", "SMILES", self.graph["smiles"],
                                    self.graph["inchikey"], (source.evidence.designation,),
                                    {"CAS": source.identifiers["CAS"]}, "native-record", "structure",
                                    {"sha256": "capture", "structure_references": ["defining field"]})
        e, receipt = _attach(source.evidence, authority, {"chemical_name": source.evidence.designation},
                             self.graph, "NATIVE_PREFERRED_NAME_AND_SOURCE_GRAPH",
                             {"binding_value": source.evidence.designation,
                              "matching_identifiers": {"CAS": source.identifiers["CAS"]}}, [])
        receipt["receipt_sha256"] = digest(receipt)
        return self.evaluator.evaluate(e), receipt, []


@pytest.mark.parametrize("native", [False, True])
def test_general_name_needs_original_claims_and_exact_species_evidence(native):
    graph = describe("COc1cc(C)cc(OC)c1" if native else "O=Cc1ccc(C=O)cc1")
    designation, cas = ("3,5-Dimethoxytoluene", "4179-19-5") if native else ("Terephthalaldehyde", "623-27-8")
    name = Claim("name", "NAME", designation, "SCOPE_UNESTABLISHED", "record", "source",
                 ("SOURCE_RECORD",), "source-document", "designation", "v1")
    identifier = replace(name, claim_id="cas", kind="IDENTIFIER", value=cas, locator="original CAS",
                         grants=(), namespace="CAS")
    evidence = Evidence("record", "system:record", "v1", designation, (name, identifier))
    source = SourceReferent(evidence, "source record", (designation,), "", {"CAS": (cas,)},
                            (structure_signature(graph),), True)
    references = {} if native else {cas: {
        "status": "STRUCTURAL_REFERENCE", "cas": cas, "title": "1,4-Benzenedicarboxaldehyde", "sha256": "capture",
        "url": "https://webbook.nist.gov/cgi/cbook.cgi?ID=C623278", "inchi": graph["inchi"],
        "inchikey": graph["inchikey"],
    }}

    def parser(label):
        assert label in {designation, "1,4-Benzenedicarboxaldehyde"}
        return {"status": "SUCCESS", "smiles": graph["smiles"]}

    evaluator = Evaluator(official)
    base = CapturedLookup(evaluator, native, graph)
    gate = SourceIdentitySafety(QualifiedNomenclature(base, evaluator, references, parser),
                                evaluator, references, form_gate=True, scope_documents=[])
    decision, receipt, _ = gate.evaluate(source, [], 0)
    assert decision["eligibility"] == "CANDIDATE_READY"
    assert receipt["assertion_type"] == NAME_BINDING
    assert receipt["authority"] == ("NCATS GSRS native" if native else "NIST Chemistry WebBook")
    assert decision["source_identity_safety"]["source_referent_verification"]["designation_scope_verified"]

    for rejected in (
        replace(source, preferred_name_graph_retained=False),
        replace(source, evidence=replace(evidence, claims=(name, replace(identifier, revision="v0")))),
        replace(source, evidence=replace(evidence, claims=(name, replace(identifier, document="other-source")))),
        replace(source, graph_signatures=(structure_signature(describe("O=Cc1ccccc1C=O")),)),
    ):
        assert gate.evaluate(rejected, [], 0)[0]["eligibility"] != "CANDIDATE_READY"
    absent = QualifiedNomenclature(CapturedLookup(evaluator, False, graph), evaluator, {}, parser)
    assert absent.evaluate(source, [], 0)[0]["eligibility"] != "CANDIDATE_READY"
