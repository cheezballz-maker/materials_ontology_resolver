"""Check append-only input evidence and review independent public reference claims."""

import argparse
from contextlib import closing
import json

from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from .cohort import ROOT
from .run import EXACT
from audit_payload import decode

# These references check specific claims in the native ChEBI pathway, which
# does not use these documents. They are selected controls with known outcomes.
REFERENCES = {
    "CHEBI:52342": ("ethyl formate", "WBJINCZRORDGAQ-UHFFFAOYSA-N",
                    "https://webbook.nist.gov/cgi/cbook.cgi?ID=C109944"),
    "CHEBI:41237": ("benzyl benzoate", "SESFRYSPDFLNCH-UHFFFAOYSA-N",
                    "https://webbook.nist.gov/cgi/cbook.cgi?ID=C120514&Mask=FFF"),
    "CHEBI:15366": ("acetic acid", "QTBSBXVTEAMEQO-UHFFFAOYSA-N",
                    "https://webbook.nist.gov/cgi/cbook.cgi?ID=C64197&Mask=C"),
    "CHEBI:89718": ("isopropyl butyrate", "FFOPEPMHKILNIT-UHFFFAOYSA-N",
                    "https://webbook.nist.gov/cgi/cbook.cgi?ID=638-11-9"),
}
HYDRATION = "https://www.fao.org/fileadmin/user_upload/jecfa_additives/docs/monograph16/additive-135-m16.pdf"


def verify(size):
    path = ROOT / f"phase_{size}_decisions.json"
    rows = read(path)
    seal = read(ROOT / f"phase_{size}_summary.json")
    if digest(rows) != seal["decisions"]:
        raise ValueError("Decision artifacts do not match phase seal")
    permit, _, _ = fixture.open_fixture(ROOT / "fixture")
    if file_digest(permit.path) != seal["files"][0]:
        raise ValueError("Phase registry differs before audit")
    counts = {"source_payloads": 0, "audit_events_decoded": 0, "alias_receipts_verified": 0}
    with closing(fixture.reader(permit.path)) as db:
        for key, result in rows.items():
            cid, rid = result["source_concept_id"], result["source_revision_id"]
            saved = db.execute("SELECT source_payload_hash,evidence_hash,evidence_json "
                               "FROM source_concept_revision WHERE concept_id=? AND revision_id=?",
                               (cid, rid)).fetchone()
            original = json.loads(saved[2])
            if (saved[0] != digest(original["revision"]["payload"])
                    or saved[1] != digest(original["incoming"])):
                raise ValueError(f"Source revision evidence does not match its fingerprint for {key}")
            counts["source_payloads"] += 1
            event = db.execute("SELECT source_revision_id,decision_json FROM concept_resolution_event WHERE event_id=?",
                               (result["event_id"],)).fetchone()
            if event[0] != rid:
                raise ValueError(f"Event revision mismatch for {key}")
            audit = json.loads(decode(db, event[1]))
            if audit["association_receipt"] != result["association"]:
                raise ValueError(f"Event audit does not reproduce the source association for {key}")
            counts["audit_events_decoded"] += 1
            if result["exact_alias"]:
                support = result["receipt"]["supporting_source_evidence"]["binding_value"]
                matches = db.execute("SELECT count(*) FROM stage_c_exact_alias a JOIN stage_c_request r "
                                     "ON a.source_key=r.source_key WHERE r.event_id=? AND a.substance_id=? "
                                     "AND a.alias=? AND a.evidence_digest=?",
                                     (result["event_id"], result["substance_id"], result["exact_alias"],
                                      result["receipt"]["receipt_sha256"])).fetchone()[0]
                if support != result["designation"] or matches != 1:
                    raise ValueError(f"Alias lacks a qualified exact designation receipt for {key}")
                counts["alias_receipts_verified"] += 1
    checks = {}
    for key, (species, inchikey, url) in REFERENCES.items():
        if key not in rows:
            continue
        row = rows[key]
        actual = (row["qualification"].get("specificity") or {}).get("inchikey")
        if row["status"] != EXACT:
            outcome = "SOURCE_SPECIES_SUPPORTED_AFTER_ABSTENTION"
        elif actual == inchikey:
            outcome = "DOCUMENTARY_GRAPH_SUPPORT"
        else:
            outcome = "DOCUMENTARY_DISAGREEMENT_REVIEW"
        checks[key] = {"species": species, "external_inchikey": inchikey, "resolved_inchikey": actual, "source": url,
                       "result": outcome}
    for key, count in (("CHEBI:30769", 1), ("CHEBI:31404", 2)):
        if key in rows:
            row = rows[key]
            graph = row["qualification"].get("specificity") or {}
            supported = (row["status"] == EXACT and graph.get("components") == count
                         and (count == 1 or row["qualified_form_assertion"]["component_stoichiometry"].get("O") == 1))
            checks[key] = {"source": HYDRATION, "expected_components": count,
                           "result": "DOCUMENTARY_FORM_SUPPORT" if supported else "DOCUMENTARY_DISAGREEMENT_REVIEW"}
    write(ROOT / f"phase_{size}_audit_reference_checks.json", {
          "counts": counts, "named_documentary_checks": checks, "independent_reference_judgments": 0,
          "method": "Known-result documentary claim review on native ChEBI records using NIST and FAO. "
                    "Source lineage can overlap. No blinded or qualified external adjudication is represented."})
    if any(r["result"] == "DOCUMENTARY_DISAGREEMENT_REVIEW" for r in checks.values()):
        raise ValueError("Documentary reference disagrees with the accepted result")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int)
    verify(parser.parse_args().size)
