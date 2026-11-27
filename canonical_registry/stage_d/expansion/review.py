"""Review artifact selection and abstention diagnostics for a sealed phase."""

import argparse
from collections import Counter
from dataclasses import asdict
import re

from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_d.expansion.cohort import ROOT
from canonical_registry.stage_d.expansion.run import EXACT, load
from canonical_registry.stage_d.evaluate import COSING_TARGETS


def abstention_reason(result, spec):
    decision = result["qualification"]
    codes = list(decision["reasons"])
    proof = decision.get("source_identity_safety", {}).get("source_referent_verification", {})
    codes.extend([proof.get("reason") or "", *result["association"].get("reasons", [])])
    combined = " ".join(codes)
    if re.search(r"DISAGREE|CONFLICT|CONTRADICT", combined):
        return "conflicting_reported_evidence"
    if (decision["eligibility"] == "NOT_APPLICABLE_TO_EXACT_MOLECULAR_RESOLUTION" or
            spec["stratum"] in {"broad", "hash_sample:broad"} or
            spec["stratum"] == "accession_control" and not spec["raw"].get("default_structure")):
        return "broad_or_variable_material"
    if re.search(r"STEREO.*(UNSPECIFIED|UNDEFINED)|AMBIGU|UNDERDETERMIN", combined):
        return "identity_ambiguity"
    if re.search(r"COMPOSITION|COMPONENT|WHOLE_FORM|TAUTOMER", combined):
        return "unsupported_or_unconfirmed_form"
    if re.search(r"TIMEOUT|INCOMPLETE.*SEARCH|RETRIEVAL_TRUNCATED", combined):
        return "acquisition_or_search_limit"
    if re.search(r"NOMENCLATURE|OPSIN", combined):
        return "unsupported_or_unverified_nomenclature"
    return "missing_qualified_identity_evidence"


def review(size):
    specs, rows, _, cyst, _ = load(size)
    by_key = {r["concept_id"]: r for r in rows}
    decisions_path = ROOT / f"phase_{size}_decisions.json"
    results = read(decisions_path)
    summary = read(ROOT / f"phase_{size}_summary.json")
    if digest(results) != summary["decisions"]:
        raise ValueError("Reviewed decisions differ from the sealed experiment")
    exact_keys = {key for key, r in results.items() if r["status"] == EXACT}
    controls = set(COSING_TARGETS) | set(COSING_TARGETS.values())
    controls.update(r["key"] for r in specs if r["stratum"] in {
        "previous_form_or_overlap_control", "documented_ambiguous", "historical_control", "accession_control"})
    unresolved = Counter()
    sampled = Counter()
    packets = []
    for spec in sorted(specs, key=lambda x: digest(["stage-d-review", x["key"]])):
        key = spec["key"]
        result = results[key]
        issue = ("accepted_exact" if key in exact_keys else abstention_reason(result, spec))
        if key not in exact_keys:
            unresolved[issue] += 1
        group = (spec["domain"], issue)
        structure = result["qualification"].get("specificity") or {}
        unusual = bool(structure.get("isotopes") or structure.get("stereo") or structure.get("charge")
                       or (structure.get("components") or 0) > 1)
        if not (key in controls or sampled[group] < 5 or unusual and key in exact_keys):
            continue
        sampled[group] += 1
        if spec["domain"] == "ChEBI":
            source = spec["raw"]
            reference = spec["source"]
        elif key in by_key:
            c = by_key[key]
            source = {"parent": c["parent"], "aliases": c["aliases"], "stage_b_assessment": c["old_evidence"]}
            reference = c["source_reference"]
        else:
            source = cyst
            reference = cyst["registration"][0]["source_reference"]
        packets.append({"source_key": key, "domain": spec["domain"], "original_source": source,
                        "source_reference": reference, "source_revision": result["source_revision"],
                        "decision": result, "working_review_category": issue,
                        "independent_review": "NOT_ADJUDICATED"})
    write(ROOT / f"phase_{size}_review_packets.json", {"decisions_sha256": file_digest(decisions_path),
          "selection": "All captured controls and accepted unusual forms, then five per deterministic domain/reason stratum",
          "abstention_diagnostics": dict(unresolved), "n_packets": len(packets), "cases": packets})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int)
    review(parser.parse_args().size)

