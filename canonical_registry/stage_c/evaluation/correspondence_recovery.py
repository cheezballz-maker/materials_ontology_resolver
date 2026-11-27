"""Review sealed Stage C holds and run the existing admission path in isolation."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from ..cohort import DATA
from ..fixture import open_fixture, reader
from ..run import LOCAL_CACHE
from ..v3_authority import retained_source_input
from . import evidence_expansion as expansion
from .cumulative import ROOT as CUMULATIVE, frozen
from .positive_recovery import ROOT as RECOVERY
from .referent_safety import frozen_documents, historical, verify_protected
from .restricted_expansion import stats
from .stereo_binding import specified_source_name
from .v4 import records


ROOT = DATA / "correspondence_recovery"


def classify(row, packet, history, after, diagnostics, refs):
    graph = row["candidate"]
    safety = history["eligibility"]["source_identity_safety"]
    proof = safety["source_referent_verification"]
    form = safety["chemical_form"]["positive_form_basis"]
    route = specified_source_name(row["designation"])
    source_cas = packet["queries"].get("CAS", [])
    reference = refs.get(source_cas[0], {}) if len(source_cas) == 1 else {}
    exact_reference = reference.get("status") == "STRUCTURAL_REFERENCE" and reference.get("inchikey") == graph["inchikey"]
    withheld = next((d.get("reason") for d in diagnostics
                     if "STEREO_SPECIES_BINDING_WITHHELD" in d["assessment"]), None)
    if after["exact"]:
        classification = "QUALIFICATION_RESTRICTION_CORRECTED"
    elif row["scope_observations"] or len(source_cas) > 1:
        classification = "OPEN_SOURCE_SCOPE_OR_IDENTIFIER_AMBIGUITY"
    elif withheld:
        classification = "FORM_OR_DEFINITION_CHECK_WITHHELD"
    elif route and not exact_reference:
        classification = "SPECIFIC_NAME_WITHOUT_QUALIFIED_SPECIES_REFERENCE"
    elif packet["definition"]:
        classification = "SOURCE_DESCRIPTION_DOES_NOT_ESTABLISH_EXACT_FORM"
    elif exact_reference:
        classification = "EXACT_REFERENCE_WITHOUT_WHOLE_SOURCE_LINK"
    else:
        classification = "CANDIDATE_FORM_WITHOUT_WHOLE_SOURCE_LINK"
    obligation = {
        "QUALIFICATION_RESTRICTION_CORRECTED": "Completed by current revision-bound nomenclature and species evidence.",
        "OPEN_SOURCE_SCOPE_OR_IDENTIFIER_AMBIGUITY": "Obtain a source-bound specification selecting one whole form.",
        "FORM_OR_DEFINITION_CHECK_WITHHELD": "Resolve the recorded binding failure before trying exact correspondence.",
        "SPECIFIC_NAME_WITHOUT_QUALIFIED_SPECIES_REFERENCE": "Establish the typed reference graph and its source-bound role.",
        "SOURCE_DESCRIPTION_DOES_NOT_ESTABLISH_EXACT_FORM": "Obtain the complete source specification or a separately sufficient source link.",
        "EXACT_REFERENCE_WITHOUT_WHOLE_SOURCE_LINK": "Show that the reference species denotes the whole source referent.",
        "CANDIDATE_FORM_WITHOUT_WHOLE_SOURCE_LINK": "Establish the source-to-species relationship using qualified evidence.",
    }
    return {
        "referent": row["referent"], "revision": row["revision"], "designation": row["designation"],
        "original_definition": packet["definition"], "typed_source_queries": packet["queries"],
        "original_source_claims": [c for c in history["source_evidence"]["claims"]
                                   if "SOURCE_RECORD" in c["grants"]],
        "proposed": {k: graph[k] for k in ("smiles", "inchi", "inchikey", "fixed_h_inchi")},
        "form_evidence": form, "scope_observations": row["scope_observations"],
        "candidate_authority": proof["candidate_authority"], "candidate_document": proof["candidate_document"],
        "historical_binding": proof["candidate_binding"],
        "historical_scope_reason": row["scope_reason"], "updated_scope_reason": after["scope_reason"],
        "nomenclature_rule": route and route[1], "species_reference": reference or None,
        "updated_binding_hold": withheld, "classification": classification, "remaining_obligation": obligation[classification],
        "qualified_with_saved_evidence": after["exact"],
    }


def compare():
    start = perf_counter()
    ROOT.mkdir(exist_ok=True)
    if (ROOT / "fixture").exists():
        raise FileExistsError("Preserve the executed comparison and its fixture seal")
    protected = verify_protected()
    manifest, rows, warehouse = frozen()
    manifest["boundaries"] = list(manifest["boundaries"])
    historical_rows, _, historical_hashes = expansion.baseline()
    journals = {r["referent"]: r for r in historical_rows}
    previous = {r["referent"]: r for r in read(expansion.ROOT / "comparison.json")}
    diagnoses = read(expansion.ROOT / "baseline_diagnosis.json")
    holds = {r["referent"]: r for r in diagnoses if r["primary"] == "EXACT_FORM_WITHOUT_WHOLE_REFERENT"}
    packets = read(CUMULATIVE / "source_packets.json")
    if len(holds) != 189 or len(previous) != 2031:
        raise ValueError("Frozen cohort incomplete")
    compared, cases, counters = [], [], {}
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        controls = historical(frozen_documents()[0], bridge.opsin, publish=False)
        if any(not all(controls[k].values()) for k in ("positive_controls", "negative_controls")):
            raise ValueError("Historical chemical controls failed")
        for group, subset, candidates, phase, extra_refs in expansion.groups(rows, warehouse):
            evaluator, authorities, gate, refs = expansion.evidence_group(
                phase, subset, candidates, bridge, review_refs=extra_refs)
            engine = gate(IdentityLookup(evaluator, authorities), improved=True)
            counts = Counter()
            for row in subset:
                key = row["concept_id"]
                source = retained_source_input(row, cosing_input(row))
                prior = previous[key]
                if prior["revision"] != row["revision"] or prior["group"] != group:
                    raise ValueError("Source revision or cohort membership changed")
                total, found = candidates.get(key, (0, []))
                decision, receipt, diagnostics = engine.evaluate(source, found, total)
                before, after = prior["after"], expansion.decision_view(decision, receipt)
                delta = ("RETAINED" if before["exact"] else "GAINED") if after["exact"] else (
                    "WITHDRAWN" if before["exact"] else "WITHHELD")
                if delta == "RETAINED" and (structure_signature(before["graph"]) != structure_signature(after["graph"])
                                            or before["alias_eligible"] != after["alias_eligible"]):
                    raise ValueError(f"Exact graph or alias eligibility changed for {key}")
                counts[delta] += 1
                result = {"group": group, "referent": key, "designation": source.evidence.designation,
                          "revision": row["revision"], "before": before, "after": after, "delta": delta}
                if before != after or delta != "WITHHELD" or group == "prior_likely_misses":
                    result.update(diagnostics=diagnostics, receipt=receipt)
                compared.append(result)
                if key in holds:
                    cases.append(classify(holds[key], packets[key], journals[key], after, diagnostics, refs))
            counters[group] = dict(counts)
            print(group, dict(counts), flush=True)
    if len(cases) != 189 or {r["referent"] for r in compared} != previous.keys():
        raise ValueError("Comparison incomplete")
    if verify_protected() != protected or expansion.baseline()[2] != historical_hashes:
        raise ValueError("Protected source state changed")
    write(ROOT / "baseline_diagnosis.json", diagnoses)
    write(ROOT / "case_review.json", cases)
    write(ROOT / "comparison.json", compared)
    write(ROOT / "comparison_metrics.json", {"status_changes": counters, "historical_controls": controls,
          "hold_classification": dict(Counter(r["classification"] for r in cases)),
          "seconds": perf_counter() - start})
    write(ROOT / "execution_seal.json", {"inputs": manifest, "protected": protected, "history": historical_hashes,
          "code": file_digest(Path(expansion.__file__)), "comparison": file_digest(ROOT / "comparison.json"),
          "recovery_reference": file_digest(RECOVERY / "reference_capture.json"),
          "case_review": file_digest(ROOT / "case_review.json"),
          "previous_comparison": file_digest(expansion.ROOT / "comparison.json")})


def execute(*, replay):
    # Set only the isolated CLI runner's artifact destinations. Keep its sealed
    # implementation and the previous fixture's paths and logic intact on disk.
    artifact_root, fixture, cache = expansion.ROOT, expansion.FIXTURE, expansion.CACHE
    if ROOT.resolve() == artifact_root.resolve():
        raise ValueError("Historical fixture cannot be used as the working fixture")
    seal = read(ROOT / "execution_seal.json")
    if (file_digest(ROOT / "case_review.json") != seal["case_review"]
            or file_digest(artifact_root / "comparison.json") != seal["previous_comparison"]):
        raise ValueError("Case review or frozen comparison changed")
    try:
        expansion.ROOT, expansion.FIXTURE = ROOT, ROOT / "fixture"
        expansion.CACHE = LOCAL_CACHE.with_name("stage_c_correspondence_recovery.sqlite")
        expansion.execute(replay=replay)
    finally:
        expansion.ROOT, expansion.FIXTURE, expansion.CACHE = artifact_root, fixture, cache


def verify():
    substance, _, outcomes, aliases, _ = records(ROOT / "fixture")
    changed = read(ROOT / "new_positive_review.json")
    mapped = {r["referent"]: r for r in outcomes if r["status"] == "RESOLVED_SUBSTANCE"}
    for key, review in changed.items():
        result = mapped[key]
        if (result["receipt"]["receipt_sha256"] != review["receipt_digest"]
                or aliases.get(result["source"]) != result["designation"].strip()):
            raise ValueError("Committed gain lacks the reviewed source-bound receipt and designation")
    queries = {
        "duplicate_substance_ids":
            "SELECT substance_id FROM substance_identity GROUP BY substance_id HAVING count(*) > 1",
        "duplicate_source_checkpoints":
            "SELECT source_key FROM stage_c_request GROUP BY source_key HAVING count(*) > 1",
        "duplicate_active_associations":
            "SELECT concept_id FROM concept_substance_association WHERE association_status='ACTIVE' "
            "GROUP BY concept_id HAVING count(*) > 1",
        "orphan_substance_mappings":
            "SELECT r.source_key FROM stage_c_request r LEFT JOIN substance_identity s USING(substance_id) "
            "WHERE r.status='RESOLVED_SUBSTANCE' AND s.substance_id IS NULL",
        "missing_mapping_audit_event":
            "SELECT r.source_key FROM stage_c_request r LEFT JOIN concept_resolution_event e USING(event_id) "
            "WHERE r.status='RESOLVED_SUBSTANCE' AND e.event_id IS NULL",
        "orphan_exact_aliases":
            "SELECT e.source_key FROM stage_c_exact_alias e LEFT JOIN substance_alias a USING(substance_id,alias) "
            "WHERE a.alias IS NULL",
        "alias_without_exact_source_checkpoint":
            "SELECT a.source_key FROM stage_c_exact_alias a LEFT JOIN stage_c_request r USING(source_key) "
            "WHERE r.source_key IS NULL OR r.status!='RESOLVED_SUBSTANCE' OR r.substance_id!=a.substance_id",
    }
    with closing(reader(substance)) as db:
        checks = {key: db.execute(f"SELECT count(*) FROM ({query})").fetchone()[0] for key, query in queries.items()}
        n_substances = db.execute("SELECT count(*) FROM substance_identity").fetchone()[0]
    seal = read(ROOT / "execution_seal.json")
    prior_substances, prior_concepts, _ = open_fixture(expansion.FIXTURE)
    prior_paths = (prior_substances.path, prior_concepts.path, expansion.CACHE)
    prior_seal = read(expansion.ROOT / "checkpoint.json")["files"]
    if (any(checks.values()) or verify_protected() != seal["protected"]
            or expansion.baseline()[2] != seal["history"]
            or [file_digest(p) for p in prior_paths] != prior_seal):
        raise ValueError("Registry integrity or protected artifact verification failed")
    result = {"checks": checks, "fixture_substances": n_substances, "gain_receipts_verified": len(changed),
              "protected_artifacts_unchanged": True,
              "transaction_seconds": stats([r["timings"]["canonical_transaction_seconds"] for r in mapped.values()
                                            if "canonical_transaction_seconds" in r["timings"]])}
    write(ROOT / "integrity_assertions.json", result)
    print(result, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("compare", "execute", "replay", "verify"))
    operation = parser.parse_args().operation
    if operation == "compare":
        compare()
    elif operation == "verify":
        verify()
    else:
        execute(replay=operation == "replay")


if __name__ == "__main__":
    main()
