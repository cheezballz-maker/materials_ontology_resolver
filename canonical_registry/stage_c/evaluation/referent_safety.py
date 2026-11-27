"""Frozen, read-only Stage C source-referent remediation evaluation."""

import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from time import perf_counter

from rdkit import rdBase
from canonical_registry.authoritative_lookup.lookup import IdentityLookup, SourceReferent
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.cosing_pilot.benchmark_readiness import peak_rss
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, Evaluator
from ..captures import inputs, references
from ..cohort import DATA
from ..referent_verification import verify_referent
from ..run import _source_guards_match
from ..source_identity_safety import SourceIdentitySafety
from ..v3_authority import MultiAuthority, retained_source_input
from .live_records import live_records
from .restricted_expansion import stats
from .stereo_binding import StereoSpeciesBinding
from .v4 import POSITIVE, UNRESOLVED, records, verify_history
from .v5 import phase_path

ROOT = DATA / "v5_referent_safety"
HISTORICAL = [DATA / f"pilot-v5-phase-{i}" for i in (1, 2)]
STEREO = "2-TRANS, 6-CIS-NONADIENOL"
BENZYL = "BENZYLHEMIFORMAL"


def frozen_documents():
    path = ROOT / "scope_documents.json"
    seal = read(ROOT / "scope_seal.json")
    for name, digest in seal.items():
        if file_digest(ROOT / name) != digest:
            raise ValueError("Source-scope input changed: " + name)
    return read(path), file_digest(ROOT / "scope_seal.json")


def original_referent(row):
    packet = row["source_evidence"]
    evidence = Evidence(**{**packet, "claims": tuple(Claim(**c) for c in packet["claims"])})
    definition = next((c.value for c in evidence.claims if c.claim_id == "definition"), "")
    ids = {}
    for namespace in ("CAS", "EC"):
        ids[namespace] = tuple(sorted({c.value.strip() for c in evidence.claims
                                      if c.kind == "IDENTIFIER" and c.namespace == namespace
                                      and c.revision == evidence.source_revision}))
    native = (row["receipt"] or {}).get("assertion_type") == "SOURCE_NATIVE_STRUCTURE_WHOLE"
    if native:
        ids["UNII"] = ((row["receipt"]["supporting_source_evidence"]["original_UNII"]),)
    return SourceReferent(evidence, "retained source revision", (row["designation"],), definition, ids)


def verify_protected():
    if not _source_guards_match(read(ROOT / "freeze.json"), v4=True):
        raise ValueError("Authoritative source digest changed")
    inventory = []
    for directory in HISTORICAL:
        metrics = read(directory / "metrics.json")
        substance, concepts, *_ = records(directory)
        pins = {"Substance": file_digest(substance), "ChemicalConcept": file_digest(concepts)}
        if (pins["Substance"] != metrics["fixture_database_sha256"]
                or pins["ChemicalConcept"] != metrics["chemical_concept_database_sha256"]):
            raise ValueError("A historical v5 fixture changed")
        inventory.append(pins)
    for number in (1, 2, 3):
        for name, sha in read(phase_path(number) / "seal.json").items():
            if file_digest(phase_path(number).parent / name) != sha:
                raise ValueError("A historical v5 input changed: " + name)
    return {"v5_fixtures": inventory, "previous_history_paths": verify_history(),
            "authoritative_guards": len(read(ROOT / "freeze.json")["protected"]) - 1}


def historical(documents, parser, *, publish=True):
    evaluations, controls, accepted, withheld = [], {}, [], []
    timings = []
    for directory in HISTORICAL:
        _, _, decisions, aliases, _ = records(directory)
        exported = {r["referent"] for r in read(directory / "provisional_reviewed_exports.json")["mappings"]}
        for row in decisions:
            key, name = row["referent"], row["designation"]
            control = name in POSITIVE | UNRESOLVED | {STEREO, BENZYL} or not key.startswith("CIC_")
            if key not in exported and not control:
                continue
            source = original_referent(row)
            decision = row["eligibility"]
            safety = decision["source_identity_safety"]
            tick = perf_counter()
            verification = verify_referent(source, decision, row["receipt"], safety,
                                           documents=documents, name_parser=parser)
            timings.append(perf_counter() - tick)
            alias = aliases.get(row["source"])
            verdict = verification["assessment"]
            alias_retained = bool(alias and verdict == "EXACT" and verification["designation_scope_verified"])
            audit = {"fixture": directory.name, "referent": key, "revision": row["revision"], "designation": name,
                     "original_status": row["status"], "prior_target": row.get("target"), "alias": alias,
                     "alias_retained": alias_retained, "source_definition": source.definition,
                     "authority_nomenclature": (row["receipt"] or {}).get("supporting_source_evidence", {}),
                     "authority_identifier_observations": safety["identifier_observations"],
                     "prior_reason_codes": decision["reasons"], "verification": verification}
            if control:
                controls.setdefault(name, {})[directory.name + ":" + key] = audit
            if key in exported:
                disposition = "RETAIN" if verdict == "EXACT" else (
                    "WITHHOLD" if verdict in {"VARIABLE", "CONFLICTING"}
                    or verification["reason"] == "APPLICABLE_ALTERNATIVE_WITHOUT_REVISION_BOUND_FORM_SELECTION"
                    else "FURTHER_EVIDENCE")
                audit["disposition"] = disposition
                evaluations.append(audit)
                record = {"referent": key, "revision": row["revision"], "fixture": directory.name,
                          "target": row.get("target"), "alias": alias if alias_retained else None}
                if disposition == "RETAIN":
                    accepted.append(record)
                else:
                    withheld.append({**record, "withheld_alias": alias, "disposition": disposition})
            elif name == BENZYL:
                withheld.append({"referent": key, "revision": row["revision"], "fixture": directory.name,
                                 "target": row.get("target"), "withheld_alias": alias, "disposition": "PREVIOUSLY_QUARANTINED"})
    if len(evaluations) != 105 or len({r["referent"] for r in evaluations}) != 105:
        raise ValueError("Historical reassessment membership mismatch")
    if publish:
        write(ROOT / "mapping_reassessment.json", evaluations)
        write(ROOT / "historical_controls.json", controls)
        write(ROOT / "corrected_exports.json", {"accepted_historical_fixture_references": accepted, "excluded": withheld})
    return {"mappings": dict(Counter(r["disposition"] for r in evaluations)),
            "aliases_retained": sum(r["alias_retained"] for r in evaluations),
            "negative_controls": {name: all(r["verification"]["assessment"] != "EXACT" for r in controls.get(name, {}).values())
                                  for name in sorted((UNRESOLVED - {"SODIUM CHLORIDE"}) | {BENZYL}) if name in controls},
            "positive_controls": {name: any(r["verification"]["assessment"] == "EXACT" for r in controls.get(name, {}).values())
                                  for name in sorted(POSITIVE | {STEREO})},
            "scope_seconds": stats(timings)}


def heldout(documents, bridge, *, supplemented=False):
    _, candidates, queries = inputs(ROOT)
    cohort = read(ROOT / "fresh.json")
    source_only = read(ROOT / "reference_judgments.json")
    if set(source_only) != {r["concept_id"] for r in cohort}:
        raise ValueError("Frozen reference membership mismatch")
    authority, *_ = references()
    packet = read(phase_path(3) / "gsrs_capture.json")
    ids = {c["source_id"] for r in cohort for c in candidates.get(r["concept_id"], (0, []))[1]}
    selected = {k: v for k, v in packet["records"].items() if v.get("data", {}).get("approvalID") in ids}
    if supplemented:
        extra = ROOT / "targeted_gsrs"
        seal = read(extra / "seal.json")
        if any(file_digest(extra / p) != sha for p, sha in seal.items()):
            raise ValueError("Targeted authority acquisition changed")
        selected.update(read(extra / "gsrs_capture.json")["records"])
    native, *_ = live_records({"records": selected})
    authority.update(native)
    refs = read(phase_path(3) / "identifier_reference.json")
    evaluator = Evaluator(bridge.official)
    lookup = MultiAuthority(IdentityLookup(evaluator, authority), bridge.opsin, evidence_root=phase_path(3))
    lookup = StereoSpeciesBinding(lookup, evaluator, refs, bridge.opsin)
    baseline = SourceIdentitySafety(lookup, evaluator, refs, form_gate=True, name_parser=bridge.opsin)
    gate = SourceIdentitySafety(lookup, evaluator, refs, form_gate=True, name_parser=bridge.opsin,
                                scope_documents=documents)
    output = []
    for row in cohort:
        key = row["concept_id"]
        source = retained_source_input(row, cosing_input(row))
        total, found = candidates.get(key, (0, []))
        prior, prior_receipt, _ = baseline.evaluate(source, found, total)
        tick = perf_counter()
        decision, receipt, diagnostics = gate.evaluate(source, found, total)
        output.append({"referent": key, "revision": row["revision"], "designation": source.evidence.designation,
                       "stratum": row["stratum"], "candidates": total, "decision": decision, "receipt": receipt,
                       "baseline": {"eligibility": prior["eligibility"], "route": prior["resolution_pathway"],
                                    "reasons": prior["reasons"], "binding": prior_receipt and prior_receipt["assertion_type"]},
                       "candidate_diagnostics": diagnostics, "reference": source_only[key],
                       "elapsed_seconds": perf_counter() - tick})
    write(ROOT / ("holdout_decisions_supplemented.json" if supplemented else "holdout_decisions.json"), output)
    return {"cases": len(output), "warehouse_candidates": sum(r["candidates"] > 0 for r in output),
            "warehouse_query_seconds": sum(q["seconds"] for q in queries[-len(read(ROOT / "freeze.json")["sql"]):]),
            "decisions": dict(Counter(r["decision"]["source_identity_safety"]["source_referent_verification"]["assessment"] for r in output)),
            "reference_judgments": dict(Counter(r["reference"]["judgment"] for r in output)),
            "v5_baseline_substance_candidates": sum(r["baseline"]["route"] == "SUBSTANCE" for r in output),
            "qualification_seconds": stats([r["elapsed_seconds"] for r in output]),
            "scope_seconds": stats([r["decision"]["source_identity_safety_seconds"] for r in output])}


def supplemental_review():
    for name, sha in read(ROOT / "supplemental_reference_seal.json").items():
        if file_digest(ROOT / name) != sha:
            raise ValueError("Supplemental reference input changed: " + name)
    references = read(ROOT / "supplemental_reference_judgments.json")
    results = {}
    for row in read(ROOT / "holdout_decisions_supplemented.json"):
        key = row["referent"]
        ref = references[key]
        proof = row["decision"]["source_identity_safety"]["source_referent_verification"]
        accepted = row["decision"]["resolution_pathway"] == "SUBSTANCE"
        if ref["judgment"] == "WITHHOLD_NONDISCRETE":
            outcome = "INCORRECT_EXACT" if accepted else "CORRECT_WITHHOLD"
        elif ref["judgment"] == "SUPPORTED_EXACT_SOURCE_FORM":
            graph = row["decision"]["specificity"]
            expected = ref["species_reference"]["inchikey"]
            if accepted:
                outcome = "SUPPORTED_EXACT" if graph["inchikey"] == expected else "INCORRECT_EXACT"
            else:
                outcome = ("MISSED_EXACT_AFTER_SCOPE_GATE" if row["baseline"]["route"] == "SUBSTANCE"
                           else "MISSED_EXACT_ALSO_WITH_V5_BASELINE")
        else:
            outcome = "INCONCLUSIVE"
        results[key] = {"reference": ref, "assessment": proof["assessment"], "baseline": row["baseline"],
                        "reasons": row["decision"]["reasons"], "outcome": outcome,
                        "exact_alias_asserted": False}
    counts = dict(Counter(r["outcome"] for r in results.values()))
    write(ROOT / "supplemental_review_comparison.json", {"counts": counts, "cases": results})

    acquisitions = {}
    for label, packets in (("NIST", read(ROOT / "nist_review_capture.json")),
                           ("GSRS", read(ROOT / "targeted_gsrs/gsrs_capture.json")["records"])):
        timestamps = [datetime.fromisoformat(r["retrieved_at"]) for r in packets.values()]
        acquisitions[label] = {"counts": dict(Counter(r["status"] for r in packets.values())),
                               "first_to_last_request_start_seconds": (max(timestamps) - min(timestamps)).total_seconds()}
    write(ROOT / "targeted_acquisition_metrics.json", acquisitions)
    return counts, acquisitions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-only", action="store_true")
    parser.add_argument("--supplemented", action="store_true")
    parser.add_argument("--compare-reference", action="store_true")
    args = parser.parse_args()
    if args.compare_reference:
        print(supplemental_review())
        return
    tick = perf_counter()
    before = verify_protected()
    documents, scope_seal = frozen_documents()
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        historical_results = historical(documents, bridge.opsin)
        heldout_results = None if args.historical_only else heldout(documents, bridge, supplemented=args.supplemented)
    if verify_protected() != before:
        raise ValueError("Protected inputs changed during remediation evaluation")
    results = {"historical": historical_results, "heldout": heldout_results, "protected": before,
               "scope_seal": scope_seal, "elapsed_seconds": perf_counter() - tick, "peak_working_set_bytes": peak_rss(),
               "policy_sha256": {name: file_digest(DATA.parent / name)
                                 for name in ("referent_verification.py", "source_identity_safety.py")}}
    name = "historical_metrics.json" if args.historical_only else "supplemented_metrics.json" if args.supplemented else "metrics.json"
    write(ROOT / name, results)
    print(results)


if __name__ == "__main__":
    main()
