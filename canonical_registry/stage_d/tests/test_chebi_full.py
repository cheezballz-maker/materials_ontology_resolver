"""Actual release controls for source fidelity, scope, lifecycle and evidence boundaries."""

import pytest

from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.identity_sufficiency.contract import Evaluator, WHOLE, digest, structure_signature
from canonical_registry.stage_c.evaluation.test_stage_c import official, setup
from canonical_registry.stage_d.chebi_full.adapter import Adapter, fixed_formula
from canonical_registry.stage_d.chebi_full.reader import ARTIFACT, SHA256, INDEX, FIELDS, OIO, OWL, RDFS
from canonical_registry.stage_d.chebi_full.reader import Reader, build, hash_file, values
from canonical_registry.stage_d.chebi_full.controls import CASES, DATA
from canonical_registry.stage_d.adapters import chebi
from canonical_registry.stage_d.evaluate import CAPTURE
from canonical_registry.stage_c.evaluation.generalized_qualification import native_chebi


@pytest.fixture
def reader():
    with Reader() as value:
        yield value


def test_pinned_release_and_readonly_index(reader):
    assert hash_file(ARTIFACT) == SHA256
    assert reader.meta["records"] == 238150
    assert reader.meta["release"] == "256"
    assert reader.db.execute("PRAGMA query_only").fetchone() == (1,)
    with pytest.raises(Exception, match="readonly"):
        reader.db.execute("DELETE FROM record")
    assert values(reader.meta["ontology"]["assertions"], OWL + "versionInfo") == ["256"]


def test_wrong_release_blocked_before_index_creation(tmp_path):
    invalid = tmp_path / "wrong.gz"
    invalid.write_bytes(b"wrong release")
    destination = tmp_path / "new.sqlite"
    with pytest.raises(ValueError, match="CHECKSUM_MISMATCH"):
        build(invalid, destination)
    assert not destination.exists()


def test_native_assertions_and_synonym_provenance_match_existing_source_audit(reader):
    captured = read(ARTIFACT.parent / "official_sample.json")
    for key, source in captured["records"].items():
        row = reader._row("CHEBI:" + key)
        assert row["assertions"] == source["assertions"], key
        assert row["annotated_axioms"] == source.get("annotated_axioms", []), key


def test_bounded_relationships_have_explicit_direction_and_omission_counts(reader):
    packet = reader.lookup("CHEBI:15377", relationship_limit=3)
    rel = packet["relationships"]["incoming"]
    assert rel["truncated"] and rel["total"] > 3
    assert len(rel["assertions"]) == 3
    assert all(r["object"] == packet["record"]["iri"] for r in rel["assertions"])
    hydrate = reader.lookup("CHEBI:131395")["relationships"]["outgoing"]["assertions"]
    assert any(r["pattern"] == "SUBCLASS_SOME_VALUES_FROM" for r in hydrate)


def test_secondary_redirect_and_deprecated_lifecycle_are_separate(reader):
    redirected = reader.lookup("CHEBI:13754")
    direct = reader.lookup("CHEBI:17522")
    assert redirected["lifecycle"] == "VERIFIED_SECONDARY_REDIRECT"
    assert redirected["requested_accession"] == "CHEBI:13754"
    assert redirected["record"] == direct["record"]
    assert redirected["requested_record"]["accession"] == "CHEBI:13754"
    assert values(redirected["requested_record"]["assertions"], FIELDS["deprecated"]) == ["true"]
    obsolete = reader.lookup("CHEBI:27189")
    assert obsolete["lifecycle"] == "DEPRECATED_RECORD"
    assert obsolete["resolved_accession"] == "CHEBI:27189"
    assert not values(obsolete["record"]["assertions"], FIELDS["replacement"])
    assert reader.lookup("CHEBI:999999999")["lifecycle"] == "NOT_FOUND"
    with pytest.raises(ValueError):
        reader.lookup("CHEBI:01")
    with pytest.raises(ValueError):
        reader.lookup("CHEBI:15377", relationship_limit=99999)


def cached_parser():
    packets = read(DATA / "controlled_cases.json")["cases"]
    parsed = {}
    for packet in packets.values():
        for result in packet["analysis"]["name_checks"]:
            parsed[result["query"]] = result["result"]
    return lambda query: parsed.get(query, {"status": "FAILURE", "diagnostic": "not part of frozen controls"})


def test_all_chemical_controls_and_official_receipts():
    data = read(DATA / "controlled_cases.json")
    assert set(data["cases"]) == set(CASES)
    assert data["all_pass"]
    assert not data["independent_expert_adjudication"]
    for key, (_, exact) in CASES.items():
        case = data["cases"][key]
        assert case["qualified_exact"] is exact, key
        assert case["pass"]
        if exact:
            proof = case["decision"]["official_validation"]
            assert proof["agrees"] and proof["status"] in {"SUCCESS", "WARNING"}
        assert not case["receipt"]  # ChEBI native names do not generate exact aliases.


def test_alditol_and_glycerol_same_graph_preserve_different_source_scope(reader):
    adapter = Adapter(reader, cached_parser())
    a, b = (adapter.translate(key) for key in ("CHEBI:17522", "CHEBI:17754"))
    assert a.source.key != b.source.key
    assert a.analysis["candidate_graphs"][0]["validated_graph"]["smiles"] == b.analysis["candidate_graphs"][0]["validated_graph"]["smiles"]
    assert a.source.referent.evidence.material_scope == "VARIABLE"
    assert not any(c.scope == WHOLE and c.kind in {"SMILES", "INCHI"} for c in a.source.referent.evidence.claims)
    assert any(c.scope == WHOLE and c.kind == "SMILES" for c in b.source.referent.evidence.claims)
    assert "(CH2O)n.C2H6O2" in values(a.source.revision.payload["native_source"]["record"]["assertions"], FIELDS["formula"])


def test_graph_only_candidate_cannot_qualify_even_with_successful_name_parser(reader, monkeypatch):
    original = reader.lookup("CHEBI:17754")
    row = original["record"]
    assertions = [r for r in row["assertions"] if r["predicate"] in {
        FIELDS["name"], FIELDS["smiles"], FIELDS["inchi"], FIELDS["inchikey"], FIELDS["formula"], FIELDS["charge"]}]
    altered = {**original, "record": {**row, "assertions": assertions, "annotated_axioms": []}}
    monkeypatch.setattr(reader, "lookup", lambda key: altered)
    translated = Adapter(reader, cached_parser()).translate("CHEBI:17754")
    assert translated.analysis["candidate_graphs"]
    assert translated.analysis["binding"] is None
    decision = Evaluator(official).evaluate(translated.source.referent.evidence)
    assert decision["eligibility"] == "NEEDS_MORE_EVIDENCE"


def test_dinp_uses_original_branch_obligation_without_other_provider_screening(reader):
    result = Adapter(reader, cached_parser()).translate("CHEBI:35459")
    assert result.analysis["candidate_graphs"]
    assert result.source.referent.identifiers["CAS"] == ("28553-12-0",)
    assert result.analysis["holds"] == ["SOURCE_WHOLE_BRANCH_SPECIFICATION_MISSING"]
    assert result.analysis["binding"] is None
    assert all(c.scope != WHOLE for c in result.source.referent.evidence.claims)


def test_content_revision_and_original_definition_preserved(reader):
    a = Adapter(reader, cached_parser()).translate("CHEBI:17754")
    b = Adapter(reader, cached_parser()).translate("CHEBI:17754")
    assert a == b
    original = a.source.revision.payload["native_source"]
    assert original["revision"] == digest({k: v for k, v in original.items() if k != "revision"})
    assert a.source.referent.definition == values(original["record"]["assertions"], FIELDS["definition"])[0]
    assert a.source.revision.source_revision == a.source.referent.evidence.source_revision
    assert all(c.revision == a.source.revision.source_revision for c in a.source.referent.evidence.claims)


def test_native_charge_and_repeat_formula_are_not_toolkit_replacements():
    assert fixed_formula("Cl2Mn.2H2O") == {"Cl": 2, "Mn": 1, "H": 4, "O": 2}
    assert fixed_formula("(CH2O)n.C2H6O2") is None
    assert fixed_formula("R2C2H2") == {"R": 2, "C": 2, "H": 2}
    # Formula parsing is a comparison helper. Molecular validation rejects
    # dummy atoms before it can become identity evidence.


def test_historical_default_whole_path_cannot_accept_arbitrary_records():
    packet = read(CAPTURE)
    raw = next(r for r in packet["records"] if r["id"] == "CHEBI:41237")
    assert chebi(packet, raw) == chebi({**packet, "retrieved_at": "changed transport date"}, raw)
    with pytest.raises(ValueError, match="REVIEWED_CHEBI_FIXTURE_REQUIRED"):
        native_chebi(packet, {**raw, "id": "CHEBI:17754"})
    with pytest.raises(ValueError, match="REVIEWED_CHEBI_FIXTURE_REQUIRED"):
        native_chebi({"retrieved_at": packet["retrieved_at"], "records": [raw]}, raw)
    with pytest.raises(ValueError, match="REVIEWED_CHEBI_FIXTURE_REQUIRED"):
        native_chebi(packet, {**raw, "definition": "changed source meaning"})


def test_unqualified_full_graph_cannot_enter_canonical_admission(reader, setup):
    from contextlib import closing
    from canonical_registry.stage_c.fixture import reader as registry_reader
    from canonical_registry.stage_c.workflow import StageC
    from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
    from canonical_registry.stage_d.integration import CrossDomainIntegration

    _, permit, concepts = setup

    def no_structure_validation(graph):
        raise AssertionError("Unqualified candidate crossed the correspondence boundary")

    evaluator = Evaluator(no_structure_validation)
    stage = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda lookup: SourceIdentitySafety(
        lookup, evaluator, {}, form_gate=True, scope_documents=[]))
    engine = CrossDomainIntegration(stage, evidence_version="chebi-full-candidate-boundary-test")
    adapter = Adapter(reader, cached_parser())
    with closing(registry_reader(permit.path)) as db:
        before = db.execute("SELECT count(*) FROM substance_identity").fetchone()[0]
        aliases = db.execute("SELECT count(*) FROM substance_alias").fetchone()[0]
    for key in ("CHEBI:17522", "CHEBI:35459", "CHEBI:27189"):
        record = adapter.translate(key).source
        result = engine.process(record)
        assert result["status"] == "UNRESOLVED"
        assert not result["substance_id"] and not result["current_mapping"] and not result["exact_alias"]
        assert engine.process(record)["checkpoint_replay"]
    with closing(registry_reader(permit.path)) as db:
        assert db.execute("SELECT count(*) FROM substance_identity").fetchone()[0] == before
        assert db.execute("SELECT count(*) FROM substance_alias").fetchone()[0] == aliases
