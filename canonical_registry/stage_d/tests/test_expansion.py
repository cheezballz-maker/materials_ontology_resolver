from dataclasses import replace

import pytest

from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.stage_d.expansion.acquire import acquire
from canonical_registry.stage_d.expansion.cohort import CAPTURE_ROOT, formula_composition, native


def row(accession):
    return read(CAPTURE_ROOT / "chebi_accession_capture" / f"CHEBI_{accession}.json")["data"]


def test_full_native_fields_and_stable_content_revision():
    water = row(15377)
    record = native(water)
    record.validate()
    assert record.revision.payload == water
    assert record.revision.source_timestamp == water["modified_on"]
    assert record == native(dict(reversed(list(water.items()))))
    revised = native({**water, "definition": "Revised source language"})
    assert revised.key == record.key and revised.revision != record.revision


def test_native_without_defined_structure_is_retained():
    family = row(24431)
    record = native(family)
    record.validate()
    assert record.revision.payload["ontology_relations"] == family["ontology_relations"]
    assert [c.kind for c in record.referent.evidence.claims] == ["NAME"]


def test_inconsistent_native_fields_and_r_groups_do_not_establish_graph():
    water = row(15377)
    conflicting = native({**water, "chemical_data": {**water["chemical_data"], "charge": 1}})
    assert conflicting.referent.evidence.holds == ("NATIVE_CHEBI_NATIVE_FIELDS_DISAGREE",)
    assert not any(c.kind == "SMILES" for c in conflicting.referent.evidence.claims)
    group = native({**water, "default_structure": {**water["default_structure"], "is_r_group": True}})
    assert not any(c.kind == "SMILES" for c in group.referent.evidence.claims)


def test_unreviewed_multicomponent_remains_unqualified():
    record = native(row(32123))
    assert not any(c.kind == "SMILES" for c in record.referent.evidence.claims)


def test_capture_resumes_and_preserves_transport_attempts(tmp_path, monkeypatch):
    outcomes = iter(["DNS_FAILURE", "JSON_CAPTURED", "JSON_CAPTURED"])
    calls = []

    def capture(url):
        calls.append(url)
        status = next(outcomes)
        return {"url": url, "status": status, "attempts": 1}

    monkeypatch.setattr("canonical_registry.stage_d.expansion.acquire.capture", capture)
    monkeypatch.setattr("canonical_registry.stage_d.expansion.acquire.sleep", lambda _: None)
    keys = ["CHEBI:15377", "CHEBI:24431"]
    acquire(keys, tmp_path)
    assert len(calls) == 1
    acquire(keys, tmp_path, retry=True)
    acquire(keys, tmp_path, retry=True)
    assert len(calls) == 3
    older, = read(tmp_path / "CHEBI_15377.json")["earlier_attempts"]
    assert older["status"] == "DNS_FAILURE"
    with pytest.raises(ValueError):
        acquire([keys[0], keys[0]], tmp_path)



def test_generic_class_with_individually_valid_default_graph_abstains():
    from canonical_registry.stage_d.expansion.cohort import captured_native

    alditol = captured_native()[0]["CHEBI:17522"][0]
    record = native(alditol)
    assert record.revision.payload == alditol
    assert record.referent.evidence.holds == ("NATIVE_CHEBI_SOURCE_HAS_SUBCLASSES_OR_INSTANCES",)
    assert not any(c.kind == "SMILES" for c in record.referent.evidence.claims)


def test_formula_gate_cannot_authorize_unreviewed_legacy_packet():
    assert formula_composition("H4N") == {"H": 4, "N": 1}
    assert formula_composition("(CH2O)n.C2H6O2") is None
    assert formula_composition("C2H5OH") is None
    water = row(15377)
    leaf = {**water, "ontology_relations": {"incoming_relations": []}}
    # The legacy API translator now requires an immutable reviewed packet.
    # Native graph and formula checks cannot create that authority grant.
    with pytest.raises(ValueError, match="REVIEWED_CHEBI_FIXTURE_REQUIRED"):
        native(leaf)
    wrong = native({**leaf, "chemical_data": {**water["chemical_data"], "formula": "H2O2"}})
    assert wrong.referent.evidence.holds == ("NATIVE_CHEBI_FIXED_FORMULA_AND_GRAPH_AGREEMENT_UNESTABLISHED",)


def test_scientific_quarantine_blocks_resume_before_fixture_access(tmp_path, monkeypatch):
    from canonical_registry.stage_d.expansion import run

    monkeypatch.setattr(run, "ROOT", tmp_path)
    (tmp_path / "phase_1000_quarantine.json").touch()
    with pytest.raises(PermissionError, match="DISPOSABLE_FIXTURE_QUARANTINED"):
        run.run(1000, batch_size=25)
