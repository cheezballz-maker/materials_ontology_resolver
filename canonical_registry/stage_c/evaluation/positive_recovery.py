"""Run frozen same-evidence Stage C qualification comparisons and fixture controls."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import json
import re
from time import perf_counter

from rdkit import rdBase
from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.cosing_pilot.benchmark_readiness import peak_rss
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator, digest
from ..captures import inputs, references
from ..cohort import DATA
from ..fixture import initialize, open_fixture, reader
from ..run import _source_guards_match
from ..source_identity_safety import SourceIdentitySafety
from ..v3_authority import MultiAuthority, retained_source_input
from ..workflow import StageC
from .live_records import live_records
from .referent_safety import ROOT as SAFETY, HISTORICAL, frozen_documents, historical, verify_protected
from .restricted_expansion import stats
from .stereo_binding import SPECIES_BINDING, StereoSpeciesBinding, specified_source_name
from .v4 import POSITIVE, UNRESOLVED, records
from .v5 import phase_path

ROOT = DATA / "positive_recovery"
HOLDOUT_CAP = 110


def plan():
    if (ROOT / "plan.json").exists():
        raise FileExistsError("Positive recovery evaluation plan is already frozen")
    cohort = read(ROOT / "fresh.json")
    available = {r["concept_id"]: r for r in cohort}
    if set(available).intersection(read(ROOT / "exclusions.json")):
        raise ValueError("Validation cohort overlaps prior development")
    ref_queue = {}
    source_review = {}
    for row in cohort:
        parent = row["parent"]
        name, definition = parent["inci"], parent["description"] or ""
        key = row["concept_id"]
        codes = row["queries"]["CAS"]
        explicit = re.search(
            r"\b(?:extract|filtrate|lysate|ferment|powder|polymer|copolymer|mixture|reaction product|aqueous solution)"
            r"\s+(?:of|from|obtained|containing|derived|prepared|resulting)\b", definition, re.I
        )
        source_review[key] = {"designation": name, "revision": row["revision"], "definition": definition,
                              "cas": codes, "ec": row["queries"]["EC"], "scope_text": explicit[0] if explicit else None}
        if len(codes) == 1 and re.fullmatch(r"\d{2,7}-\d{2}-\d", codes[0]):
            rank = (not bool(specified_source_name(name)), row["stratum"] in {"broad", "conflict"},
                    digest(["stage-c-positive-recovery-reference", key]))
            proposed = {"cas": codes[0], "referent": key, "rank": rank}
            if codes[0] not in ref_queue or ref_queue[codes[0]]["rank"] > rank:
                ref_queue[codes[0]] = proposed
    write(ROOT / "reference_queue.json", sorted(ref_queue.values(), key=lambda r: r["rank"])[:HOLDOUT_CAP])
    write(ROOT / "source_review_packets.json", source_review)
    write(ROOT / "plan.json", {"scope": "same frozen inputs, reference source review separate from comparison",
                               "target": 100, "requires_review_of_every_positive": True,
                               "sha256": {name: file_digest(ROOT / name) for name in (
                                   "fresh.json", "freeze.json", "exclusions.json", "reference_queue.json",
                                   "source_review_packets.json")}})


def evidence_group(directory, rows, warehouse, bridge, *, review_refs=(), generalized=False):
    authority, *_ = references()
    capture = read(directory / "gsrs_capture.json")
    relevant = {candidate["source_id"] for r in rows for candidate in warehouse.get(r["concept_id"], (0, ()))[1]}
    selected = {k: v for k, v in capture["records"].items() if v.get("data", {}).get("approvalID") in relevant}
    native, *_ = live_records({"records": selected})
    authority.update(native)
    refs = read(directory / "identifier_reference.json")
    refs.update(review_refs)
    docs, _ = frozen_documents()
    evaluator = Evaluator(bridge.official)

    def gate(lookup, *, improved):
        lookup = MultiAuthority(lookup, bridge.opsin, evidence_root=directory)
        lookup = StereoSpeciesBinding(lookup, evaluator, refs, bridge.opsin, specified_names=improved)
        if generalized:
            from ..nomenclature_binding import QualifiedNomenclature

            lookup = QualifiedNomenclature(lookup, evaluator, refs, bridge.opsin)
        return SourceIdentitySafety(lookup, evaluator, refs, form_gate=True, name_parser=bridge.opsin,
                                    scope_documents=docs)

    return evaluator, authority, gate, refs


def compare_group(rows, warehouse, bridge, directory, *, review_refs=()):
    evaluator, authority, make_gate, refs = evidence_group(directory, rows, warehouse, bridge, review_refs=review_refs)
    base = make_gate(IdentityLookup(evaluator, authority), improved=False)
    new = make_gate(IdentityLookup(evaluator, authority), improved=True)
    output = []
    for row in rows:
        tick = perf_counter()
        key = row["concept_id"]
        source = retained_source_input(row, cosing_input(row))
        total, found = warehouse.get(key, (0, []))
        construction = perf_counter() - tick
        before, old_receipt, old = base.evaluate(source, found, total)
        tick = perf_counter()
        after, receipt, diagnostics = new.evaluate(source, found, total)
        output.append({"referent": key, "revision": row["revision"], "designation": source.evidence.designation,
                       "stratum": row["stratum"], "definition": source.definition, "source_identifiers": source.identifiers,
                       "stage_b": row["old_evidence"], "warehouse_total": total, "baseline": before,
                       "baseline_receipt": old_receipt, "baseline_candidates": old, "corrected": after, "receipt": receipt,
                       "candidate_diagnostics": diagnostics, "source_construction_seconds": construction,
                       "qualification_seconds": perf_counter() - tick})
    return output


def exact(decision):
    return decision["resolution_pathway"] == "SUBSTANCE" and decision["eligibility"] == "CANDIDATE_READY"


def historical_cause(row):
    verification = row["prior_reassessment"]["verification"]
    recovered = exact(row["corrected"])
    if recovered:
        cause = "EXPLICIT_SUBSTITUENT_SPECIES_BINDING_PREVIOUSLY_UNRECOGNIZED"
        evidence = "Existing source designation, original CAS and captured NIST form suffice under corrected qualification."
    elif any(d["assessment"] == ["STEREO_SPECIES_REFERENCE_UNAVAILABLE"] for d in row["candidate_diagnostics"]):
        cause = "SPECIES_STRUCTURE_NOT_AVAILABLE_IN_FROZEN_CAPTURE"
        evidence = "Obtain an applicable species record or a revision-bound source specification."
    elif verification["incomplete_definition_claims"]:
        cause = "INCOMPLETE_ORIGINAL_SOURCE_DEFINITION"
        evidence = "Acquire the omitted explicit specification or an applicable whole-material definition."
    else:
        cause = "AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING"
        evidence = "Obtain original whole-material evidence or a qualified explicit-designation-to-species relationship."
    return {"root_cause": cause, "required_evidence": evidence, "new_qualification": recovered,
            "demonstrated_scope_ambiguity": bool(verification.get("variable_definition_claims")),
            "original_candidate_structure": verification["candidate_structure"],
            "prior_whole_referent_grant": verification["candidate_binding"], "old_scope_reason": verification["reason"]}


def compare():
    tick = perf_counter()
    if (ROOT / "validation_fixture/execution.json").exists():
        raise FileExistsError("The validation fixture pins the comparison outputs. Reproduce in an isolated copy.")
    protected = verify_protected()
    plan = read(ROOT / "plan.json")
    if any(file_digest(ROOT / n) != sha for n, sha in plan["sha256"].items()):
        raise ValueError("Frozen validation plan changed")
    evidence = {n: file_digest(ROOT / n) for n in (
        "reference_capture.json", *(f"lookup_{i:02}{suffix}" for i in range(3) for suffix in (".json", "_executed.sql"))
    )}
    policy = {n: file_digest(DATA.parent / n) for n in ("referent_verification.py", "source_identity_safety.py",
                                                       "evaluation/stereo_binding.py")}
    manifest = {"policy": policy, "evidence": evidence, "plan": file_digest(ROOT / "plan.json"),
                "scope": frozen_documents()[1]}
    if (ROOT / "execution_seal.json").exists() and read(ROOT / "execution_seal.json") != manifest:
        raise ValueError("Execution input seal differs")
    write(ROOT / "execution_seal.json", manifest)
    cohort = read(ROOT / "fresh.json")
    _, warehouse, queries = inputs(ROOT)
    reference = read(ROOT / "reference_capture.json")
    previous = {r["referent"]: r for r in read(SAFETY / "mapping_reassessment.json") if r["disposition"] == "FURTHER_EVIDENCE"}
    prior_review = read(SAFETY / "supplemental_review_comparison.json")["cases"]
    missed = {k for k, r in prior_review.items() if r["outcome"] == "MISSED_EXACT_ALSO_WITH_V5_BASELINE"}
    prior_refs = read(SAFETY / "nist_review_capture.json")
    _, dev_warehouse, _ = inputs(SAFETY)
    work = []
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        controls = historical(frozen_documents()[0], bridge.opsin, publish=False)
        fresh = compare_group(cohort, warehouse, bridge, phase_path(3), review_refs=reference)
        dev = compare_group([r for r in read(SAFETY / "fresh.json") if r["concept_id"] in missed],
                            dev_warehouse, bridge, phase_path(3), review_refs=prior_refs)
        for number, (start, end) in enumerate(((0, 200), (200, 800)), start=1):
            _, candidates, _ = inputs(DATA / "v5", fresh_limit=end)
            rows = [r for r in read(DATA / "v5/fresh.json")[start:end] if r["concept_id"] in previous]
            work.extend(compare_group(rows, candidates, bridge, phase_path(number)))
    for row in work:
        row["prior_reassessment"] = previous[row["referent"]]
        row["causal_review"] = historical_cause(row)
    historical_notes = {key: prior_review[key] for key in missed}
    for row in dev:
        row["provisional_reference"] = historical_notes[row["referent"]]["reference"]
    if len(work) != 92 or len(dev) != 5 or not _source_guards_match(read(ROOT / "freeze.json"), v4=True):
        raise ValueError("Incomplete comparison or protected state changed")
    write(ROOT / "reassessment_92.json", work)
    write(ROOT / "development_cases.json", dev)
    write(ROOT / "fresh_decisions.json", fresh)
    metrics = {}
    for name, group in (("prior_92", work), ("five_misses", dev), ("fresh", fresh)):
        metrics[name] = {"records": len(group), "baseline": sum(exact(r["baseline"]) for r in group),
                         "corrected": sum(exact(r["corrected"]) for r in group),
                         "gained": sum(exact(r["corrected"]) and not exact(r["baseline"]) for r in group),
                         "lost": sum(exact(r["baseline"]) and not exact(r["corrected"]) for r in group),
                         "new_binding": sum((r["receipt"] or {}).get("assertion_type") == SPECIES_BINDING for r in group),
                         "qualification_seconds": stats([r["qualification_seconds"] for r in group]),
                         "source_construction_seconds": stats([r["source_construction_seconds"] for r in group])}
    metrics.update(elapsed_seconds=perf_counter() - tick, peak_working_set_bytes=peak_rss(), controls=controls,
                   historical_protection=protected, warehouse_queries=queries[-3:])
    write(ROOT / "comparison_metrics.json", metrics)
    print({k: v for k, v in metrics.items() if k not in {"historical_protection", "warehouse_queries"}})


def validate_fixture(*, replay=False):
    """Use the regular Stage C transaction and checkpoint functions for validation."""
    from canonical_registry.chemistry import describe
    from canonical_registry.identity_sufficiency.contract import structure_signature
    from ..run import LOCAL_CACHE
    import derived_index

    start = perf_counter()
    protected = verify_protected()
    manifest = read(ROOT / "execution_seal.json")
    if (file_digest(ROOT / "plan.json") != manifest["plan"] or any(
            file_digest(ROOT / n) != sha for n, sha in read(ROOT / "plan.json")["sha256"].items())):
        raise ValueError("Frozen validation plan or cohort changed")
    for group, root in (("policy", DATA.parent), ("evidence", ROOT)):
        if any(file_digest(root / n) != sha for n, sha in manifest[group].items()):
            raise ValueError("Frozen validation input changed")
    fresh = read(ROOT / "fresh_decisions.json")
    dev = read(ROOT / "development_cases.json")
    manual = read(ROOT / "positive_review.json")
    exact_fresh = {r["referent"]: r for r in fresh if exact(r["corrected"])}
    if (not exact_fresh or set(manual) != set(exact_fresh) or any(
            m["assessment"] != "SUPPORTED" or m["inchikey"] != exact_fresh[key]["corrected"]["specificity"]["inchikey"]
            or m["revision"] != exact_fresh[key]["revision"] or not m["references"] for key, m in manual.items())):
        raise ValueError("Review must support every fresh exact qualification before fixture transactions")
    expected = {r["referent"]: r for r in fresh + dev if exact(r["corrected"])}
    freeze = read(ROOT / "freeze.json")
    directory = ROOT / "validation_fixture"
    cache = LOCAL_CACHE.with_name("stage_c_positive_recovery_validation.sqlite")
    proof_file = directory / "execution.json"
    checkpoint_file = directory / "checkpoint_seal.json"
    request = {"inputs": manifest, "comparison": {n: file_digest(ROOT / n)
               for n in ("positive_review.json", "fresh_decisions.json", "development_cases.json")}, "pins": freeze["pins"]}
    resume = not replay and proof_file.exists() and not checkpoint_file.exists()
    if replay or resume:
        permit, concepts, metadata = open_fixture(directory)
        if read(proof_file) != request:
            raise ValueError("Fixture validation manifest changed")
        if replay:
            sealed = read(checkpoint_file)
            if sealed["files"] != [file_digest(permit.path), file_digest(concepts.path), file_digest(cache)]:
                raise ValueError("Fixture or derived index changed")
    else:
        if cache.exists():
            raise FileExistsError("Validation fixture index already exists")
        permit, concepts, metadata = initialize(directory, freeze["pins"], compact=True)
        write(proof_file, request)
    setup_seconds = perf_counter() - start
    _, fresh_candidates, _ = inputs(ROOT)
    _, dev_candidates, _ = inputs(SAFETY)
    fresh_rows = read(ROOT / "fresh.json")
    ids = {r["referent"] for r in dev}
    dev_rows = [r for r in read(SAFETY / "fresh.json") if r["concept_id"] in ids]
    groups = ((dev_rows, dev_candidates, read(SAFETY / "nist_review_capture.json")),
              (fresh_rows, fresh_candidates, read(ROOT / "reference_capture.json")))
    old_cache = derived_index.CACHE
    derived_index.CACHE = cache
    checkpoint_results = []
    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            bridge = _bridge(stack)
            for rows, candidates, refs in groups:
                evaluator, authority, gate, _ = evidence_group(phase_path(3), rows, candidates, bridge, review_refs=refs)
                engine = StageC(permit, concepts, evaluator, authority, lookup_adapter=lambda lookup: gate(lookup, improved=True),
                                authority_digest=digest(request) + ":" + str(len(rows)))
                for row in rows:
                    key = row["concept_id"]
                    source = retained_source_input(row, cosing_input(row))
                    total, found = candidates.get(key, (0, []))
                    if not replay:
                        qualification, _, _ = engine.lookup.evaluate(source, found, total)
                        verified = expected.get(key)
                        if exact(qualification) != bool(verified) or (verified and
                                qualification["specificity"]["inchikey"] !=
                                verified["corrected"]["specificity"]["inchikey"]):
                            raise ValueError("Qualification diverged from frozen reviewed evidence")
                    result = engine.process(source, found, total)
                    if not resume and bool(result.get("checkpoint_replay")) != replay:
                        raise ValueError("Unexpected checkpoint state")
                    if result["status"] == "RESOLVED_SUBSTANCE":
                        if (key not in expected or result["eligibility"]["specificity"]["inchikey"] !=
                                expected[key]["corrected"]["specificity"]["inchikey"]):
                            raise ValueError("Unreviewed or changed qualification")
                    checkpoint_results.append(result)
    finally:
        derived_index.CACHE = old_cache
    substance, concept, decisions, aliases, snapshot = records(directory)
    with closing(reader(substance)) as db, closing(reader(concept)) as cc:
        for connection in (db, cc):
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",) or connection.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("Validation fixture SQLite integrity failed")
        from ..compact_history import verify_history as verify_archive
        verify_archive(db, metadata["compaction"])
        identities = {key: structure_signature(describe(smiles)) for key, smiles in db.execute(
            "SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
        compressed = db.execute("SELECT sum(length(compressed)) FROM resolution_audit_payload").fetchone()[0]
    mappings = [r for r in decisions if r["status"] == "RESOLVED_SUBSTANCE"]
    created = {r["target"] for r in mappings if r["outcome"] == "NEW_SUBSTANCE_CREATED"}
    for r in mappings:
        cert = r["eligibility"]["source_identity_safety"]["source_referent_verification"]
        if (cert["assessment"] != "EXACT" or cert["source_revision"] != r["revision"]
                or identities[r["target"]] != structure_signature(describe(r["eligibility"]["specificity"]["smiles"]))
                or (r["source"] in aliases and not cert["designation_scope_verified"])):
            raise ValueError("Validation mapping, structure or alias lacks an exact proof")
    counts = Counter(identities.values())
    if (any(counts[identities[key]] > 1 for key in created) or len(decisions) != len(checkpoint_results)
            or verify_protected() != protected):
        raise ValueError("Validation fixture uniqueness, checkpoint or source integrity failed")
    checkpoint = {"files": [file_digest(substance), file_digest(concept), file_digest(cache)],
                  "canonical_digest": snapshot, "decisions": digest(decisions), "aliases": digest(aliases)}
    if replay and checkpoint != read(checkpoint_file):
        raise ValueError("Replay changed decisions, mappings, cache or canonical content")
    if not replay:
        write(checkpoint_file, checkpoint)
        write(directory / "mappings.json", [{"referent": r["referent"], "revision": r["revision"],
               "target": r["target"], "outcome": r["outcome"], "alias": aliases.get(r["source"]),
               "verified_explanation": r["eligibility"]["source_identity_safety"]["source_referent_verification"]}
              for r in mappings])
    result = {"checkpoints": len(decisions), "fresh_exact_mappings": sum(r["referent"] in exact_fresh for r in mappings),
              "mappings": len(mappings), "created_identities": len(created), "distinct_targets": len({r["target"] for r in mappings}),
              "aliases": len(aliases), "reuse": sum(r["outcome"] == "EXISTING_SUBSTANCE_REUSED" for r in mappings),
              "duplicate_created": 0, "fixture_bytes": substance.stat().st_size, "audit_compressed_bytes": compressed,
              "setup_seconds": setup_seconds, "elapsed_seconds": perf_counter() - start, "peak_working_set_bytes": peak_rss(),
              "transactions_seconds": stats([r["timings"]["canonical_transaction_seconds"] for r in decisions
                                              if "canonical_transaction_seconds" in r["timings"]])}
    write(directory / ("replay.json" if replay else "metrics.json"), result)
    print(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("plan", "compare", "fixture", "replay"))
    choice = parser.parse_args().operation
    if choice in {"fixture", "replay"}:
        validate_fixture(replay=choice == "replay")
    else:
        {"plan": plan, "compare": compare}[choice]()


if __name__ == "__main__":
    main()
