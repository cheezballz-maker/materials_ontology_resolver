from contextlib import ExitStack
from dataclasses import replace

import pytest

from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.authoritative_lookup.sources import cosing_input
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Evaluator, structure_signature
from ..captures import inputs
from ..source_identity_safety import SourceIdentitySafety
from ..v3_authority import retained_source_input
from .referent_safety import ROOT, frozen_documents, read
from .stereo_binding import SPECIES_BINDING, StereoSpeciesBinding, specified_source_name


@pytest.fixture(scope="module")
def packet():
    _, warehouse, _ = inputs(ROOT)
    cases = read(ROOT / "supplemental_review_comparison.json")["cases"]
    work = [r for r in read(ROOT / "fresh.json") if cases[r["concept_id"]]["outcome"].startswith("MISSED_EXACT")]
    with ExitStack() as stack:
        bridge = _bridge(stack)
        yield bridge, warehouse, work, cases, read(ROOT / "nist_review_capture.json")


def qualify(bridge, source, candidates, count, references, *, improved=True):
    evaluator = Evaluator(bridge.official)
    lookup = IdentityLookup(evaluator, {})
    lookup.rejected = []
    binding = StereoSpeciesBinding(lookup, evaluator, references, bridge.opsin, specified_names=improved)
    gate = SourceIdentitySafety(binding, evaluator, references, form_gate=True, name_parser=bridge.opsin,
                                scope_documents=frozen_documents()[0])
    return gate.evaluate(source, candidates, count)


def test_saved_five_recover_from_the_same_species_evidence(packet):
    bridge, warehouse, work, review, references = packet
    assert len(work) == 5
    for row in work:
        key = row["concept_id"]
        source = retained_source_input(row, cosing_input(row))
        count, candidates = warehouse[key]
        baseline, _, _ = qualify(bridge, source, candidates, count, references, improved=False)
        assert baseline["eligibility"] == "NEEDS_MORE_EVIDENCE"
        corrected, receipt, _ = qualify(bridge, source, candidates, count, references)
        assert corrected["eligibility"] == "CANDIDATE_READY"
        assert corrected["specificity"]["inchikey"] == review[key]["reference"]["species_reference"]["inchikey"]
        assert receipt["assertion_type"] == SPECIES_BINDING
        assert corrected["source_identity_safety"]["source_referent_verification"]["designation_scope_verified"]


def test_wrong_form_missing_reference_and_ambiguous_candidate_wait(packet):
    bridge, warehouse, work, _, references = packet
    row = next(r for r in work if r["parent"]["inci"] == "TRANS-3-HEXENAL")
    source = retained_source_input(row, cosing_input(row))
    count, candidates = warehouse[row["concept_id"]]
    wrong = source.evidence.designation.replace("TRANS", "CIS")
    claims = tuple(replace(c, value=wrong) if c.claim_id == "designation" else c for c in source.evidence.claims)
    cis = replace(source, evidence=replace(source.evidence, designation=wrong, claims=claims))
    assert qualify(bridge, cis, candidates, count, references)[1] is None
    assert qualify(bridge, source, candidates, count, {})[1] is None
    assert qualify(bridge, source, candidates, count + 1, references)[1] is None
    stale = tuple(replace(c, revision="old") if c.claim_id == "cas_nos:0" else c for c in source.evidence.claims)
    assert qualify(bridge, replace(source, evidence=replace(source.evidence, claims=stale)),
                   candidates, count, references)[1] is None


def test_only_unqualified_stereo_omission_can_be_reconciled(packet):
    bridge, warehouse, work, _, references = packet
    row = next(r for r in work if r["parent"]["inci"] == "TRANS-3-HEXENAL")
    source = retained_source_input(row, cosing_input(row))
    count, candidates = warehouse[row["concept_id"]]
    _, receipt, _ = qualify(bridge, source, candidates, count, references)
    omitted, = receipt["supporting_source_evidence"]["stereo_omission_claims"]
    trusted = tuple(replace(c, scope="WHOLE_REFERENT") if c.claim_id == omitted else c
                    for c in source.evidence.claims)
    assert qualify(bridge, replace(source, evidence=replace(source.evidence, claims=trusted)),
                   candidates, count, references)[1] is None

    opposite = describe("CC/C=C\\CC=O")
    claims = tuple(replace(c, value=opposite["smiles"]) if c.claim_id == omitted else c
                   for c in source.evidence.claims)
    evidence = replace(source.evidence, claims=claims)
    graph_signatures = tuple(source.graph_signatures) + (structure_signature(opposite),)
    contradiction = replace(source, evidence=evidence, graph_signatures=graph_signatures)
    assert qualify(bridge, contradiction, candidates, count, references)[1] is None


@pytest.mark.parametrize("name", ["Benzylhemiformal", "Pyridoxine salicylate", "tridecyl isononanoate",
                                  "3-phenyl alcohol mixture", "2-trans-hexenoic acid hydrate",
                                  "cis-5-hexenal", "alkyl propionate", "ethyl / methyl ketone"])
def test_underspecified_or_unqualified_names(name):
    assert specified_source_name(name) is None


def test_functional_class_and_stereo_examples_beyond_development():
    assert specified_source_name("ETHYL METHYL KETONE")[1] == "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS"
    assert specified_source_name("ethyl butyrate")[1] == "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS"
    assert specified_source_name("cis-4-heptenal")[0] == "(4Z)-hept-4-enal"


@pytest.mark.parametrize("name, rule", [
    ("nonan-3-one", "EXPLICIT_ACYCLIC_KETONE_LOCANT"),
    ("hexan-2-one", "EXPLICIT_ACYCLIC_KETONE_LOCANT"),
    ("dodecanenitrile", "EXPLICIT_UNBRANCHED_ALKANENITRILE"),
    ("hexanenitrile", "EXPLICIT_UNBRANCHED_ALKANENITRILE"),
    ("dibutyl sulphide", "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS"),
    ("ethyl propyl sulfide", "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS"),
])
def test_explicit_species_grammar(name, rule):
    assert specified_source_name(name) == (name, rule)


@pytest.mark.parametrize("name", ["tetradecane", "docosane", "heptane"])
def test_unsubstituted_saturated_chain_name(name):
    assert specified_source_name(name) == (name, "EXPLICIT_UNBRANCHED_ALKANE")


@pytest.mark.parametrize("definition, error, disposition", [
    ("Ethyl benzoate is the ester of ethyl alcohol and benzoic acid. It conforms to the formula:",
     None, "CONCORDANT_MONOESTER_SPECIFICATION"),
    ("Ethyl benzoate is the organic compound that conforms to the formula:", None, "NO_ADDITIONAL_FORM_ASSERTION"),
    ("Ethyl benzoate", None, "REPEATS_EXPLICIT_DESIGNATION"),
    ("benzoic acid ethyl ester", None, "CONCORDANT_EXACT_MOLECULAR_DEFINITION"),
    ("methyl benzoate", "SOURCE_DEFINITION_GRAPH_DISAGREES", None),
    ("Ethyl benzoate is the ester of methyl alcohol and benzoic acid.", "SOURCE_DEFINITION_SCOPE_UNESTABLISHED", None),
    ("Ethyl benzoate is the organic compound that conforms to the formula: hydrate",
     "SOURCE_DEFINITION_SCOPE_UNESTABLISHED", None),
    ("Ethyl benzoate is the organic compound. It is a mixture of esters.",
     "SOURCE_DEFINITION_SCOPE_UNESTABLISHED", None),
    ("Ethyl benzoate is the organic compound that conforms to the formula: C8H8O2",
     "SOURCE_DEFINITION_SCOPE_UNESTABLISHED", None),
])
def test_definition_must_support_or_add_no_form_assertion(definition, error, disposition):
    from canonical_registry.authoritative_lookup.lookup import SourceReferent
    from canonical_registry.identity_sufficiency.contract import Claim, Evidence
    from .stereo_binding import source_definition_check

    claim = Claim("definition", "DEFINITION", definition, "SCOPE_UNESTABLISHED", "entity", "example source",
                  ("SOURCE_RECORD",), "source:record", "definition", "rev")
    evidence = Evidence("entity", "source:record", "rev", "Ethyl benzoate", (claim,))
    source = SourceReferent(evidence=evidence, record_type="chemical", names=("Ethyl benzoate",),
                            identifiers={}, definition=definition, graph_signatures=())
    graph = describe("CCOC(=O)c1ccccc1")

    def parser(name):
        answers = {"benzoic acid ethyl ester": graph["smiles"], "methyl benzoate": "COC(=O)c1ccccc1"}
        return {"status": "SUCCESS", "smiles": answers[name]} if name in answers else {"status": "FAILURE"}

    if error:
        with pytest.raises(ValueError, match=error):
            source_definition_check(source, graph, "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS", parser)
    else:
        assert source_definition_check(source, graph, "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS", parser) == [
            {"claim": "definition", "assessment": disposition}]
    stale = replace(source, evidence=replace(evidence, claims=(replace(claim, revision="old"),)))
    with pytest.raises(ValueError, match="SOURCE_DEFINITION_CLAIM_UNVERIFIED"):
        source_definition_check(stale, graph, "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS", parser)


@pytest.mark.parametrize("name", ["nonanone", "nonan-1-one", "hexan-7-one", "nonan-3-ol",
                                  "alkyl nitrile", "butyl sulfide mixture", "cysteine", "DL-Cysteine"])
def test_species_grammar_preserves_unestablished_forms(name):
    assert specified_source_name(name) is None


def test_cysteine_source_designations_preserve_stereo_and_racemate():
    from canonical_registry.identity_sufficiency.contract import Claim, Evidence, WHOLE
    from identity_comparator import compare

    first, opposite = "N[C@@H](CS)C(=O)O", "N[C@H](CS)C(=O)O"
    undefined = "NC(CS)C(=O)O"
    racemate = first + "." + opposite
    assert compare(describe(first), describe(opposite))["assessment"] == "DISTINCT"
    assert compare(describe(first), describe(undefined))["assessment"] != "EXACT"
    assert compare(describe(first), describe(racemate))["assessment"] == "DISTINCT"

    def official(graph):
        return {"status": "SUCCESS", "agrees": True, "inchi": graph["inchi"], "inchikey": graph["inchikey"]}

    evaluator = Evaluator(official)
    claim = Claim("graph", "SMILES", first, WHOLE, "referent", "source", ("STRUCTURE", "REFERENT"),
                  "source record", "whole graph", "rev")
    evidence = Evidence("referent", "source:record", "rev", "Cysteine", (claim,))
    assert evaluator.evaluate(evidence)["resolution_pathway"] == "SUBSTANCE"
    assert evaluator.evaluate(replace(evidence, claims=(replace(claim, value=undefined),)))["eligibility"] == "NEEDS_MORE_EVIDENCE"
    mixture = replace(evidence, designation="DL-Cysteine", material_scope="MIXTURE", scope_evidence=("stated racemate",),
                      claims=(replace(claim, scope="CONSTITUENT"),))
    assert evaluator.evaluate(mixture)["eligibility"] == "NOT_APPLICABLE_TO_EXACT_MOLECULAR_RESOLUTION"
