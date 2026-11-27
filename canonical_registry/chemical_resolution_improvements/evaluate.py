"""Compare nine frozen warehouse records using source qualification only."""
import csv
import hashlib
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "warehouse_admission_consolidation"))
import bootstrap  # noqa: F401,E402
from comparison_session import qualify_source, stereo_pair
from controls_runner import LockedValidator
from diagnostic_match_policy import assess_admission
from identity_comparator import compare
from rdkit import rdBase
from source_concept_models import digest
from chemistry import describe
from unified_resolver import SubstanceResolver
from warehouse_sample_adapter import TrustedWarehouseAdapter

SOURCE = BASE / "real_world_normalization/pilot_readonly_20261103"
ABSTENTION = BASE / "CHEMICAL_ABSTENTION_ANALYSIS_V1.jsonl"
SUMMARY = BASE / "chemical_abstention_analysis/summary.json"
RESULTS = BASE / "CHEMICAL_RESOLUTION_IMPROVEMENTS_V1_RESULTS.csv"
CASES = {
    "cdd1188d-4bf0-4b45-9082-f854bef6f1f9": "STEREO_SYMMETRY_BUDGET",
    "cdda6105-2bf9-4644-b19d-d77a0f09ef33": "H2_GRAPH_REPRESENTATION",
    "cdd45e7d-6eda-4950-9282-fb3bb7409317": "RESONANCE_VALIDATION",
    "cdf73c44-90e8-46a3-99b8-d5eff9a436f3": "RESONANCE_VALIDATION",
    "cddeb9cb-9130-4e95-92d1-5de365449746": "INCHI_GENERATION",
    "cdc08e0d-5c59-449d-ac86-44ada2752767": "INCHI_WARNING_DEFERRED",
    "cde56d90-c9eb-42b6-b795-be16b862800f": "INCHI_WARNING_DEFERRED",
    "cdec8365-4706-4ac4-9a4a-6174bee942a1": "INCHI_WARNING_DEFERRED",
    "cdd2a388-f9cb-416d-a951-9418ae6ea833": "INCHI_WARNING_DEFERRED",
}


def protected_hashes():
    expected = json.loads(SUMMARY.read_text(encoding="utf-8"))["verification"]["protected_sha256_after"]
    for relative_path, baseline in expected.items():
        with (BASE.parent / relative_path).open("rb") as f:
            actual = hashlib.file_digest(f, "sha256").hexdigest()
        assert actual == baseline, relative_path
    return expected


def selected(path, key):
    with path.open(encoding="utf-8") as f:
        for line in f:
            obj = json.loads(line)
            if obj[key] in CASES:
                yield obj[key], obj


def evaluate():
    manifest = json.loads((SOURCE / "sampling_manifest.json").read_text(encoding="utf-8"))
    adapter = TrustedWarehouseAdapter(
        batch_file=SOURCE / "sampled_records.json", expected_sha256=manifest["source_json_sha256"]
    )
    packets = dict(selected(SOURCE / "sampled_records.jsonl", "source_record_id"))
    prior = dict(selected(ABSTENTION, "source_substance_id"))
    assert set(packets) == set(prior) == set(CASES)
    validator = LockedValidator()
    resolver = SubstanceResolver(official_validator=validator)
    rows = []
    try:
        with rdBase.BlockLogs():
            for source_id, category in CASES.items():
                packet, baseline = packets[source_id], prior[source_id]
                assert packet["record"] == baseline["original_source_record"]
                assert digest(packet["record"]) == baseline["source_record_hash"]
                incoming = adapter.adapt(packet).incoming
                pkg = incoming.concept.evidence_package
                failures = [o for o in pkg.observations if o["kind"] == "STRUCTURE_VALIDATION_FAILURE"]
                common = {
                    "source_substance_id": source_id, "issue_category": category,
                    "original_status": baseline["final_processing_outcome"],
                    "original_reason_codes": " | ".join(baseline["legacy_reason_codes"]),
                    "original_structural_validation": (
                        "FAILED" if baseline["validation_error"] else "GRAPH_DESCRIBED"
                    ),
                    "original_validation_diagnostic": " ".join(
                        baseline["validation_error"].get("message", "").split()
                    ),
                    "original_source_identity": baseline["preflight_summary"]["source_state"],
                    "original_admission": baseline["admission_disposition"],
                    "potentially_eligible_for_matching": False,
                    "registry_search": "NOT_RUN",
                    "original_remaining_blockers": " | ".join(sorted(
                        set(baseline["unresolved_obligations"]) | set(baseline["legacy_reason_codes"])
                    )),
                }
                if category in ("RESONANCE_VALIDATION", "INCHI_GENERATION"):
                    expected_code = "RESONANCE_VALIDATION_FAILED" if category == "RESONANCE_VALIDATION" else "INCHI_GENERATION_FAILED"
                    # Invalid source claims must exit before the registry path is used.
                    result = resolver.resolve(packet, adapter, None)
                    assert result["resolution_status"] == "VALIDATION_FAILED"
                    assert result["canonical_substance_id"] is None
                    assert not result["association"]["committed"] and not result["creation"]["committed"]
                    assert result["error"]["stage"] == "SOURCE_ADAPTER"
                    assert result["error"]["chemical_validation"] == failures and failures
                    assert set(result["reason_codes"]) == {expected_code}
                    assert not any(o["kind"] == "VALIDATED_GRAPH_ATTRIBUTES" for o in pkg.observations)
                    before_error = baseline["validation_error"]["message"]
                    expected_old = (
                        "Unrecognized bond type" if category == "INCHI_GENERATION" else
                        "NoneType" if source_id.startswith("cdd45e7d") else "Can't kekulize"
                    )
                    assert expected_old in before_error
                    assert all((f["operation"] == "RESONANCE_CONTRIBUTOR" and f.get("partial_descriptor"))
                               if category == "RESONANCE_VALIDATION" else
                               (f["operation"] == "STANDARD_INCHI" and expected_old in f["message"])
                               for f in failures)
                    operations = " | ".join(sorted({f["operation"] for f in failures}))
                    rows.append({**common, "updated_status": result["resolution_status"],
                                 "updated_reason_codes": expected_code,
                                 "updated_structural_validation": operations + " FAILED",
                                 "updated_source_identity": "NOT_QUALIFIED",
                                 "original_comparator": "NOT_RUN", "updated_comparator": "NOT_RUN",
                                 "updated_admission": "INELIGIBLE_AT_VALIDATION",
                                 "issue_reproduced": True, "correction_applied": "TYPED_FAILURE",
                                 "correction_verified": True, "remaining_blockers": expected_code,
                                 "notes": " / ".join(dict.fromkeys(f["message"] for f in failures))})
                    continue

                assert not failures
                state = qualify_source(incoming.concept)
                admission = assess_admission(incoming, state, validator)
                decision = admission["existing_policy_result"]
                reasons = set(state["obligations"]) | set(decision["reason_codes"])
                item = {
                    **common, "updated_status": "PREFLIGHT_UNRESOLVED",
                    "updated_structural_validation": "GRAPH_DESCRIBED",
                    "updated_source_identity": state["state"], "updated_admission": decision["status"],
                    "updated_reason_codes": " | ".join(sorted(reasons)),
                    "remaining_blockers": " | ".join(sorted(reasons)) or "COMPLETE_REGISTRY_SEARCH_REQUIRED",
                }
                if category == "STEREO_SYMMETRY_BUDGET":
                    views = baseline["targeted_verification"]["stereo_budget_probe"]
                    graph = packet["record"]["isometric_smiles"]
                    stereo = stereo_pair(graph, state["graph_view"])
                    assert views["comparison"]["reason"] == "SYMMETRY_ENUMERATION_LIMIT"
                    assert stereo["mapping_enumeration"] == "SINGLE_EXACT_WITNESS"
                    assert state["state"] == "SUFFICIENTLY_SPECIFIED_SOURCE_IDENTITY" and not state["obligations"]
                    assert admission["official_validation"]["agrees"] is True
                    assert admission["official_validation"]["status"] == "SUCCESS"
                    assert admission["admission_eligible"] and decision["status"] == "AUTO_ACCEPT"
                    assert admission["input_classification"]["trusted_internal_structure"]
                    item.update(issue_reproduced=True, correction_applied="NO_STEREO_APPLICABILITY",
                                updated_status="PREFLIGHT_MATCH_CANDIDATE",
                                correction_verified=True, original_comparator=views["comparison"]["reason"],
                                updated_comparator=stereo["reason"], potentially_eligible_for_matching=True,
                                remaining_blockers="COMPLETE_REGISTRY_SEARCH_REQUIRED",
                                notes="Fresh reference InChI agrees. Matching and identity creation eligibility were not evaluated.")
                elif category == "H2_GRAPH_REPRESENTATION":
                    raw = packet["record"]
                    comparison = compare(describe(raw["isometric_smiles"]), describe(raw["jchem_smiles"]))
                    assert baseline["source_reconciliation"]["conflicts"] and baseline["targeted_verification"]["all_H_explicit_agreement"]
                    assert comparison["assessment"] == "EXACT" and not state["source_conflicts"]
                    assert "MULTICOMPONENT_SEMANTICS_UNKNOWN" in reasons and not admission["admission_eligible"]
                    item.update(issue_reproduced=True, correction_applied="H2_COMPARISON_VIEW",
                                correction_verified=True, original_comparator="CONSTITUTION | COMPONENTS | HYDRATION_SOLVATION_CONFLICT",
                                updated_comparator="EXACT_REPRESENTED_GRAPHS",
                                notes="The two represented graphs agree. The eight-component referent remains unqualified for admission.")
                else:
                    official = admission["official_validation"]
                    prior_official = baseline["reference_inchi"]
                    assert not admission["admission_eligible"] and decision["status"] == baseline["admission_disposition"]
                    assert set(decision["reason_codes"]) == set(baseline["reason_codes_by_stage"]["policy"])
                    assert (official["status"], official["agrees"]) == (prior_official["status"], prior_official["agrees"])
                    item.update(issue_reproduced=True, correction_applied="DEFERRED",
                                correction_verified=False, original_comparator="NO_EXACT_ADMISSION",
                                updated_comparator="NO_EXACT_ADMISSION",
                                notes=f"Reference InChI {official['status']}, agrees={official['agrees']}. Warning policy unchanged.")
                rows.append(item)
    finally:
        validator.close()
    return rows


def main():
    before = protected_hashes()
    rows = evaluate()
    assert protected_hashes() == before
    with RESULTS.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for r in rows:
        print(r["source_substance_id"], r["updated_source_identity"], r["updated_admission"],
              r["updated_reason_codes"])
    print(f"{len(rows)} cases passed. Verified {len(before)} protected SHA-256 digests.")


if __name__ == "__main__":
    main()
