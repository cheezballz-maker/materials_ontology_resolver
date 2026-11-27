from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
from uuid import uuid4

import pytest
from rdkit import rdBase

from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, Evaluator, WHOLE, digest
from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.cosing_pilot.mapping_preview import development_targets
from ..fixture import initialize, open_fixture, reader
from ..workflow import StageC
from creation_authorization import connect_creation
from creation_transaction import CreationTransactionFailure
import derived_index


def source(label, name, smiles, *, partial=False, material="UNESTABLISHED"):
    ref = "synthetic:" + label
    claims = [Claim("structure", "SMILES", smiles, WHOLE, ref, "test source",
                    ("STRUCTURE", "REFERENT"), "synthetic fixture", "typed graph", "v1")]
    if partial:
        claims.append(Claim("stereo", "STEREO_SCOPE", "EXPLICITLY_UNSPECIFIED", WHOLE, ref,
                            "test source", ("SPECIFICATION", "REFERENT"), "synthetic fixture", "stereo scope", "v1"))
    e = Evidence(label, ref, "v1", name, tuple(claims), material, ("source scope",) if material != "UNESTABLISHED" else ())
    return SourceReferent(e, "synthetic fixture", (name,), "", {})


def official(graph):
    return {"status": "SUCCESS", "agrees": True, "inchi": graph["inchi"], "inchikey": graph["inchikey"]}


def state(path):
    with closing(reader(path)) as db:
        tables = ("substance_identity", "substance_alias", "substance_identifier", "substance_structure",
                  "concept_substance_association", "stage_c_request", "substance_creation_record",
                  "concept_resolution_event", "canonical_id_sequence")
        return {t: db.execute("SELECT * FROM " + t + " ORDER BY rowid").fetchall() for t in tables}


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    from canonical_registry.authoritative_lookup.sources import file_digest
    pins = {k: {"path": str(p), "sha256": file_digest(p)} for k, p in development_targets().items()}
    path = tmp_path_factory.mktemp("stage_c") / "run"
    original = derived_index.CACHE
    test_cache = Path(original).with_name(f"stage_c_test_index_{uuid4().hex}.sqlite")
    derived_index.CACHE = test_cache
    try:
        with rdBase.BlockLogs():
            permit, concepts, metadata = initialize(path, pins)
            try:
                yield path, permit, concepts
            finally:
                # initialize places these two test clones outside pytest's tmp_path.
                name = f"stage_c_{metadata['run_id']}.sqlite"
                assert permit.path.name == concepts.path.name == name
                for clone in (permit.path, concepts.path):
                    for suffix in ("", "-wal", "-shm", "-journal"):
                        clone.with_name(name + suffix).unlink(missing_ok=True)
    finally:
        derived_index.CACHE = original
        for suffix in ("", "-wal", "-shm", "-journal"):
            test_cache.with_name(test_cache.name + suffix).unlink(missing_ok=True)


def engine(setup, validator=official):
    _, permit, concepts = setup
    return StageC(permit, concepts, Evaluator(validator), {})


def test_stage_c_reuse_water(setup):
    c = engine(setup)
    r = c.process(source("water", "Water", "O"), [], 0)
    assert r["outcome"] == "EXISTING_SUBSTANCE_REUSED"
    assert r["target"] == "SUB_00000562"


def form_source(label, name, smiles, kind, components, *, revision="v1", scope=WHOLE):
    row = source(label, name, smiles)
    original, = row.evidence.claims
    structure = replace(original, grants=(*original.grants, "COMPLETE_COMPOSITION"))
    form = Claim("form", "FORM_SPECIFICATION", json.dumps({"form_kind": kind, "components": [
        dict(smiles=s, count=n, charge=q, role=r) for s, n, q, r in components
    ]}), scope, structure.entity, "test source", ("FORM", "REFERENT"), "synthetic fixture",
                 "whole form with typed components", revision)
    return replace(row, evidence=replace(row.evidence, claims=(structure, form)))


def test_verified_forms_reach_matching_transaction_and_replay(setup):
    from .referent_safety import frozen_documents
    from ..source_identity_safety import SourceIdentitySafety

    _, permit, concepts = setup
    evaluator = Evaluator(official)
    c = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda lookup: SourceIdentitySafety(
        lookup, evaluator, {}, form_gate=True, scope_documents=frozen_documents()[0]))
    results = []
    for label, name, graph, kind, components in (
        ("chloride", "propylamine hydrochloride", "CCC[NH3+].[Cl-]", "salt",
         [("CCC[NH3+]", 1, 1, "cation"), ("[Cl-]", 1, -1, "anion")]),
        ("bromide", "propylamine hydrobromide", "CCC[NH3+].[Br-]", "salt",
         [("CCC[NH3+]", 1, 1, "cation"), ("[Br-]", 1, -1, "anion")]),
        ("one-water", "1,3-propanediol monohydrate", "OCCCO.O", "hydrate",
         [("OCCCO", 1, 0, "core"), ("O", 1, 0, "water")]),
        ("two-waters", "1,3-propanediol dihydrate", "OCCCO.O.O", "hydrate",
         [("OCCCO", 1, 0, "core"), ("O", 2, 0, "water")]),
    ):
        row = form_source(label, name, graph, kind, components)
        result = c.process(row, [], 0)
        assert result["status"] == "RESOLVED_SUBSTANCE", (name, result["eligibility"]["reasons"],
                                                          (result.get("admission") or {}).get("reasons"))
        assert result["match"]["uniqueness"]["all_registry_records_examined"]
        assert result["qualified_form_assertion"]["component_stoichiometry"] == {r[0]: r[1] for r in components}
        assert result["association"]["exact_current"]
        replay = c.process(row, [], 0)
        assert replay["checkpoint_replay"] and replay["target"] == result["target"]
        assert digest(replay["qualified_form_assertion"]) == digest(result["qualified_form_assertion"])
        results.append(result["target"])
    assert len(set(results)) == 4
    with closing(reader(permit.path)) as db:
        assert db.execute("SELECT count(*) FROM stage_c_exact_alias WHERE substance_id IN (?,?,?,?)",
                          results).fetchone() == (0,)


@pytest.mark.parametrize("kind,graph,components,revision,scope,reason", [
    ("salt", "CN", [("C[NH3+]", 1, 1, "cation"), ("[Cl-]", 1, -1, "anion")], "v1", WHOLE,
     "WHOLE_FORM_COMPONENTS_DISAGREE"),
    ("salt", "C[NH3+].[Cl-]", [("C[NH3+]", 1, 1, "cation"), ("[Br-]", 1, -1, "anion")], "v1", WHOLE,
     "WHOLE_FORM_COMPONENTS_DISAGREE"),
    ("salt", "C[NH3+].[Cl-]", [("C[NH3+]", 2, 1, "cation"), ("[Cl-]", 1, -1, "anion")], "v1", WHOLE,
     "WHOLE_FORM_COMPONENTS_DISAGREE"),
    ("salt", "CN.Cl", [("CN", 1, 0, "cation"), ("Cl", 1, 0, "anion")], "v1", WHOLE,
     "WHOLE_FORM_ION_ROLES_DISAGREE"),
    ("salt", "C[NH3+].[Cl-]", [("C[NH3+]", 1, 1, "cation"), ("[Cl-]", 1, -1, "anion")], "v0", WHOLE,
     "WHOLE_FORM_SPECIFICATION_UNBOUND"),
    ("salt", "C[NH3+].[Cl-]", [("C[NH3+]", 1, 1, "cation"), ("[Cl-]", 1, -1, "anion")], "v1", "CONSTITUENT",
     "WHOLE_FORM_SPECIFICATION_UNBOUND"),
    ("hydrate", "CCO.O", [("CCO", 1, 0, "core"), ("O", 2, 0, "water")], "v1", WHOLE,
     "WHOLE_FORM_COMPONENTS_DISAGREE"),
    ("hydrate", "CCO.CO", [("CCO", 1, 0, "core"), ("CO", 1, 0, "water")], "v1", WHOLE,
     "WHOLE_FORM_WATER_ROLE_DISAGREES"),
])
def test_wrong_whole_form_claims_are_withheld(kind, graph, components, revision, scope, reason):
    from ..form_assertion import FormQualificationError, qualified_form

    row = form_source("wrong", "Source nomenclature", graph, kind, components, revision=revision, scope=scope)
    decision = Evaluator(official).evaluate(row.evidence)
    assert decision["eligibility"] == "CANDIDATE_READY"
    with pytest.raises(FormQualificationError, match=reason):
        qualified_form(row, decision, None)


def test_graph_completeness_does_not_grant_a_form_role():
    from ..form_assertion import FormQualificationError, qualified_form

    for label, smiles in (("methylamine hydrochloride", "C[NH3+].[Cl-]"), ("ethanol methanol", "CCO.CO")):
        row = source("not-qualified", label, smiles)
        original, = row.evidence.claims
        e = replace(row.evidence, claims=(replace(original, grants=(*original.grants, "COMPLETE_COMPOSITION")),))
        row = replace(row, evidence=e)
        decision = Evaluator(official).evaluate(e)
        assert decision["eligibility"] == "CANDIDATE_READY"
        with pytest.raises(FormQualificationError, match="WHOLE_FORM_SPECIFICATION_MISSING"):
            qualified_form(row, decision, None)


def test_whole_referent_verification_gates_registry_transaction(setup):
    from canonical_registry.authoritative_lookup.lookup import AuthorityRecord
    from canonical_registry.identity_sufficiency.contract import structure_signature
    from ..source_identity_safety import SourceIdentitySafety

    _, permit, concepts = setup
    evaluator = Evaluator(official)
    graph = describe("O")
    accession, cas = "TEST-UNII", "7732-18-5"
    authority = AuthorityRecord("UNII:" + accession, "test native authority", "SMILES", "O", graph["inchikey"],
                                ("Water candidate",), {"UNII": (accession,), "CAS": (cas,)},
                                "native test receipt", "structure", {"sha256": "test", "stage_c_live_native": True},
                                complete_composition=True)
    c = StageC(permit, concepts, evaluator, {accession: [authority]},
               lookup_adapter=lambda lookup: SourceIdentitySafety(
                   lookup, evaluator, {}, form_gate=True, scope_documents=[]))
    positive = c.process(source("verified-water", "Water", "O"), [], 0)
    assert positive["outcome"] == "EXISTING_SUBSTANCE_REUSED"
    assert positive["eligibility"]["source_identity_safety"]["source_referent_verification"]["assessment"] == "EXACT"
    negative = source("candidate-only-water", "Water candidate", "O")
    structure = replace(negative.evidence.claims[0], grants=(), scope="SCOPE_UNESTABLISHED")
    negative = replace(negative, evidence=replace(negative.evidence, claims=(structure,)),
                       identifiers={"CAS": (cas,)}, graph_signatures=(structure_signature(graph),))
    candidates = [{"chemical_id": "test-chemical-id", "source_id": accession, "chemical_name": "Water candidate",
                   "substance_type": "chemical", "ingredient_type": "INGREDIENT SUBSTANCE", "smiles": "O",
                   "inchikey": graph["inchikey"], "routes": ["REPORTED_IDENTIFIER:CAS:" + cas]}]
    before = state(permit.path)
    withheld = c.process(negative, candidates, 1)
    after = state(permit.path)
    assert withheld["status"] == "UNRESOLVED" and withheld["receipt"] is None
    assert "AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING" in withheld["eligibility"]["reasons"]
    assert before["substance_identity"] == after["substance_identity"]
    assert before["substance_alias"] == after["substance_alias"]
    assert before["concept_substance_association"] == after["concept_substance_association"]
    assert len(after["stage_c_request"]) == len(before["stage_c_request"]) + 1
    assert c.process(negative, candidates, 1)["checkpoint_replay"]


def test_stage_c_rollback_after_creation_and_checkpoint(setup):
    c = engine(setup)
    before = state(c.permit.path)

    def interrupt(phase):
        if phase == "BEFORE_COMMIT":
            raise RuntimeError("TEST_ROLLBACK_AFTER_STAGE_C_CHECKPOINT")

    with pytest.raises(CreationTransactionFailure, match="TEST_ROLLBACK"):
        c.process(source("rollback", "Distinct control", "[13CH3]CO"), [], 0, failure_injector=interrupt)
    assert state(c.permit.path) == before


def test_distinct_isotope_and_concurrent_same_identity(setup):
    baseline = state(setup[1].path)
    natural = engine(setup).process(source("natural", "Pentane", "CCCCC"), [], 0)
    labelled = "[13CH3]CCCC"

    def process(ref):
        return engine(setup).process(source(ref, "13C pentane", labelled), [], 0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(process, ["isotope_1", "isotope_2"]))
    assert {first["outcome"], second["outcome"]} == {"NEW_SUBSTANCE_CREATED", "EXISTING_SUBSTANCE_REUSED"}
    assert first["target"] == second["target"] != natural["target"]
    after = state(setup[1].path)
    assert len(after["substance_creation_record"]) - len(baseline["substance_creation_record"]) in (1, 2)
    permit, concepts, _ = open_fixture(setup[0])
    restarted = StageC(permit, concepts, Evaluator(official), {})
    replay = restarted.process(source("isotope_1", "13C pentane", labelled), [], 0)
    assert replay["checkpoint_replay"] and replay["target"] == first["target"]
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        restarted.process(source("isotope_1", "Pentane", "CCCCC"), [], 0)
    assert after == state(setup[1].path)


def test_later_batch_reuses_a_previously_committed_identity(setup):
    first = engine(setup).process(source("first-batch", "13C-propanol control", "OCC[13CH3]"), [], 0)
    assert first["outcome"] == "NEW_SUBSTANCE_CREATED"
    permit, concepts, _ = open_fixture(setup[0])
    after_restart = StageC(permit, concepts, Evaluator(official), {})
    incoming = source("second-batch", "13C-propanol control", "[13CH3]CCO")
    second = after_restart.process(incoming, [], 0)
    assert second["outcome"] == "EXISTING_SUBSTANCE_REUSED"
    assert second["target"] == first["target"]
    assert second["match"]["uniqueness"]["all_registry_records_examined"]
    assert after_restart.process(incoming, [], 0)["checkpoint_replay"]


def test_broad_or_unvalidated_cannot_write_identity(setup):
    c = engine(setup, lambda g: {**official(g), "agrees": False})
    for ref, scope in (("broad", "PREPARATION"), ("failed_official", "UNESTABLISHED")):
        actual = c.process(source(ref, "Unresolved control", "CCO", material=scope), [], 0)
        assert actual["status"] == "UNRESOLVED"
        assert "target" not in actual


def test_partial_policy_uses_existing_concept_transaction(setup):
    c = engine(setup)
    graph = "CC(O)CCC"
    result = c.process(source("partial", graph, graph, partial=True), [], 0)
    assert result["status"] == "RESOLVED_CHEMICAL_CONCEPT"
    assert c.concepts.get(result["target"])["definition"]["smiles"] == describe(graph)["smiles"]


def test_source_registry_cannot_be_opened_as_stage_c_fixture(setup):
    permit = setup[1]
    target = development_targets()["Substance"]
    forged = replace(permit, association=replace(permit.association, path=target))
    with pytest.raises(PermissionError):
        connect_creation(forged)
