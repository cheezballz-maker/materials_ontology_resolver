from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from canonical_registry.identity_sufficiency.contract import Claim, Evaluator
from canonical_registry.stage_c.evaluation.test_stage_c import form_source, official, setup, source
from canonical_registry.stage_c.fixture import reader
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_c.workflow import StageC
from creation_transaction import CreationTransactionFailure
from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.stage_d.adapters import chebi, envelope
from canonical_registry.stage_d.export import ONTOLOGY, export, source_iri
from canonical_registry.stage_d.integration import CrossDomainIntegration


def engine(setup):
    _, permit, concepts = setup
    evaluator = Evaluator(official)
    stage_c = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda lookup: SourceIdentitySafety(
        lookup, evaluator, {}, form_gate=True, scope_documents=[]))
    return CrossDomainIntegration(stage_c, evidence_version="stage-d-synthetic-v1")


def test_secondary_accessions_and_recapture_preserve_native_record_semantics():
    capture = read(Path(__file__).parents[1] / "data" / "chebi_capture.json")
    row = next(r for r in capture["records"] if r["id"] == "CHEBI:41237")
    original = chebi(capture, row)
    again = chebi({**capture, "retrieved_at": "different transport date"}, row)
    assert original == again
    assert original.revision.payload["identifiers"]["secondary_chEBI"] == ["CHEBI:31267", "CHEBI:41230"]
    assert original.referent.identifiers == {"CAS": ("120-51-4",)}


def record(system, identifier, name, smiles, revision="v1", *, adapter_document="original field"):
    referent = source(identifier, name, smiles)
    evidence = referent.evidence
    ref = f"{system}:{identifier}"
    claims = tuple(replace(c, entity=ref, revision=revision, document=adapter_document) for c in evidence.claims)
    evidence = replace(evidence, source_reference=ref, source_revision=revision, claims=claims)
    return envelope(replace(referent, evidence=evidence), {"name": name, "SMILES": smiles, "aliases": ["source only"]})


def test_cross_domain_reuse_revisions_and_adapter_idempotency(setup):
    stage = engine(setup)
    first = record("domain-a", "shared-id", "Domain A referent", "[13CH3]CCCO")
    other = record("domain-b", "shared-id", "Domain B terminology", "OCCC[13CH3]")
    a, b = stage.process(first), stage.process(other)
    assert a["outcome"] == "NEW_SUBSTANCE_CREATED"
    assert b["outcome"] == "EXISTING_SUBSTANCE_REUSED"
    assert a["substance_id"] == b["substance_id"]
    assert a["source_concept_id"] != b["source_concept_id"]
    assert not a["exact_alias"] and not b["exact_alias"]
    nodes = (a["source_concept_id"], b["source_concept_id"])
    path = stage.stage_c.permit.path
    with closing(reader(path)) as db:
        before = db.execute("SELECT count(*) FROM concept_resolution_event").fetchone()
        graph = export(db, nodes)
        assert len(set(graph.objects(None, ONTOLOGY.mapsToSubstance))) == 1
        assert len(list(graph.subjects(ONTOLOGY.mapsToSubstance))) == 2
    assert stage.process(first)["checkpoint_replay"]
    with closing(reader(path)) as db:
        assert db.execute("SELECT count(*) FROM concept_resolution_event").fetchone() == before
    renamed = record("domain-a", "shared-id", "Renamed referent", "[13CH3]CCCO", "v2")
    revised = stage.process(renamed)
    assert revised["current_mapping"]["substance_id"] == a["substance_id"]
    assert revised["association"]["association_id"] == a["association"]["association_id"]
    assert stage.process(first)["current_mapping"] is None
    reread = record("domain-a", "shared-id", "Renamed referent", "[13CH3]CCCO", "v2",
                    adapter_document="alternate verified source field")
    verified = stage.process(reread)
    assert verified["current_mapping"] and verified["source_revision_id"] != revised["source_revision_id"]
    assert stage.process(renamed)["current_mapping"] is None
    with closing(reader(path)) as db:
        revisions = db.execute("SELECT source_payload_hash,evidence_json FROM source_concept_revision "
                               "WHERE concept_id=? AND source_revision='v2'", (a["source_concept_id"],)).fetchall()
        assert len(revisions) == 2 and len({r[0] for r in revisions}) == 1
        assert all("source only" in r[1] for r in revisions)

    invalidated = record("domain-a", "shared-id", "Changed chemical referent", "[13CH3]OC", "v3")
    changed = stage.process(invalidated)
    assert changed["status"] == "UNRESOLVED" and changed["current_mapping"] is None
    assert changed["association"]["association_id"] == a["association"]["association_id"]
    assert stage.process(reread)["current_mapping"] is None
    with closing(reader(path)) as db:
        graph = export(db, nodes)
        assert not list(graph.objects(source_iri(nodes[0]), ONTOLOGY.mapsToSubstance))
        assert list(graph.objects(source_iri(nodes[1]), ONTOLOGY.mapsToSubstance))
        held = db.execute("SELECT association_status,substance_id FROM concept_substance_association "
                          "WHERE concept_id=?", (nodes[0],)).fetchall()
        assert held == [("REVIEW_REQUIRED", a["substance_id"])]


def test_source_rollback_covers_revision_audit_target_and_checkpoint(setup):
    stage = engine(setup)
    row = record("rollback-source", "rollback", "Explicit distinct evidence", "[13CH3]COC")
    path = stage.stage_c.permit.path

    def counters():
        with closing(reader(path)) as db:
            return [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
                "source_concept", "source_concept_revision", "concept_resolution_event", "substance_identity",
                "concept_substance_association", "stage_c_request", "stage_c_exact_alias")]

    before = counters()

    def interrupt(phase):
        if phase == "BEFORE_COMMIT":
            raise RuntimeError("AFTER_SOURCE_CHECKPOINT")

    with pytest.raises(CreationTransactionFailure, match="AFTER_SOURCE_CHECKPOINT"):
        stage.process(row, failure_injector=interrupt)
    assert counters() == before


def test_unresolved_sources_are_registered_without_promoting_candidates(setup):
    stage = engine(setup)
    samples = [
        source("unassigned", "Cysteine", "NC(CS)C(=O)O"),
        source("racemic", "DL-Cysteine", "N[C@H](CS)C(=O)O", material="MIXTURE"),
        source("constituent", "Mixed preparation", "CCO", material="MIXTURE"),
        source("conflict", "Conflicting native fields", "CCO"),
    ]
    e = samples[2].evidence
    samples[2] = replace(samples[2], evidence=replace(e, claims=(replace(e.claims[0], scope="CONSTITUENT"),)))
    e = samples[3].evidence
    samples[3] = replace(samples[3], evidence=replace(e, claims=(*e.claims, Claim(
        "contrary", "SMILES", "COC", "WHOLE_REFERENT", e.source_reference, "source",
        ("STRUCTURE", "REFERENT"), "fixture", "contradicting structural field", "v1"))))
    for row in samples:
        record = envelope(row, {"name": row.evidence.designation, "aliases": ["source synonym"]})
        result = stage.process(record)
        assert result["status"] == "UNRESOLVED" and result["current_mapping"] is None
        assert not result["exact_alias"]
        with closing(reader(stage.stage_c.permit.path)) as db:
            assert db.execute("SELECT state FROM source_concept_head WHERE concept_id=?",
                              (record.key.concept_id,)).fetchone() == ("UNRESOLVED",)
            assert not list(export(db, [record.key.concept_id]).objects(None, ONTOLOGY.mapsToSubstance))


def test_form_distinctions_survive_source_associations(setup):
    stage = engine(setup)
    samples = [
        form_source("ds-cl", "propylamine hydrochloride", "CCC[NH3+].[Cl-]", "salt",
                    [("CCC[NH3+]", 1, 1, "cation"), ("[Cl-]", 1, -1, "anion")]),
        form_source("ds-br", "propylamine hydrobromide", "CCC[NH3+].[Br-]", "salt",
                    [("CCC[NH3+]", 1, 1, "cation"), ("[Br-]", 1, -1, "anion")]),
        form_source("ds-h1", "1,3-propanediol monohydrate", "OCCCO.O", "hydrate",
                    [("OCCCO", 1, 0, "core"), ("O", 1, 0, "water")]),
        form_source("ds-h2", "1,3-propanediol dihydrate", "OCCCO.O.O", "hydrate",
                    [("OCCCO", 1, 0, "core"), ("O", 2, 0, "water")]),
        source("ds-keto", "2-pyridone", "O=c1cccc[nH]1"),
        source("ds-enol", "2-hydroxypyridine", "Oc1ccccn1"),
    ]
    results = [stage.process(envelope(row, {"name": row.evidence.designation})) for row in samples]
    assert all(row["current_mapping"] and row["search_complete"] for row in results)
    assert len({row["substance_id"] for row in results}) == 6
    assert results[4]["qualification"]["specificity"]["inchikey"] == results[5]["qualification"]["specificity"]["inchikey"]
