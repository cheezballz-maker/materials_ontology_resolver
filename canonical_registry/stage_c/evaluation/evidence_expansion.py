"""Compare frozen Stage C evidence and verify a targeted disposable execution."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import json
from pathlib import Path
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from ..captures import inputs
from ..cohort import DATA
from ..compact_history import verify_history
from ..fixture import initialize, open_fixture, reader
from ..run import LOCAL_CACHE
from ..v3_authority import retained_source_input
from ..workflow import StageC
from .cumulative import ROOT as CUMULATIVE, chemistry_gate, frozen, verify_checkpoint
from .positive_recovery import ROOT as RECOVERY, evidence_group, exact
from .referent_safety import frozen_documents, historical, verify_protected
from .v4 import records
from .v5 import BOUNDARIES, ROOT as V5, phase_path
import derived_index


ROOT = DATA / "evidence_coverage_expansion"
FIXTURE = ROOT / "fixture"
CACHE = LOCAL_CACHE.with_name("stage_c_evidence_coverage_expansion.sqlite")


def baseline():
    fixture = read(CUMULATIVE / "fixture/fixture.json")
    path = Path(fixture["capability"]["path"])
    expected = read(CUMULATIVE / "metrics.json")["hashes"]
    if file_digest(path) != expected["substance"] or file_digest(Path(fixture["concept"])) != expected["concept"]:
        raise ValueError("Historical fixture differs from its seal")
    with closing(reader(path)) as db:
        decisions = [json.loads(raw) for raw, in db.execute("SELECT result_json FROM stage_c_request ORDER BY rowid")]
        aliases = dict(db.execute("SELECT source_key,alias FROM stage_c_exact_alias"))
    return decisions, aliases, expected


def diagnosis(row):
    decision = row["eligibility"]
    safety = decision["source_identity_safety"]
    proof = safety["source_referent_verification"]
    form = safety["chemical_form"]["assessment"]
    scope = proof["assessment"]
    reasons = decision["reasons"]
    graphs = [c["claim_id"] for c in row["source_evidence"]["claims"] if c["kind"] in {"SMILES", "INCHI"}]
    if scope == "VARIABLE" or decision["eligibility"] == "NOT_APPLICABLE_TO_EXACT_MOLECULAR_RESOLUTION":
        primary = "NONDISCRETE_OR_SCOPE_EXCLUDED"
    elif scope == "CONFLICTING" or form in {"IDENTITY_CONFLICT", "MULTIPLE_FORMS_PLAUSIBLE"} or any(
            any(word in reason for word in ("CONFLICT", "DISAGREE", "CONTRADICT")) for reason in reasons):
        primary = "CONTRADICTORY_OR_COMPETING_EVIDENCE"
    elif form == "EXACT_FORM_ESTABLISHED" and proof["reason"] == "AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING":
        primary = "EXACT_FORM_WITHOUT_WHOLE_REFERENT"
    elif "AUTHORITY_CANDIDATE_RETRIEVAL_TRUNCATED" in reasons:
        primary = "INCOMPLETE_CANDIDATE_RETRIEVAL"
    elif any(reason in {"UNSUPPORTED_MOLECULAR_SCOPE", "STRUCTURAL_SCOPE_UNSUPPORTED",
                         "PARTIAL_MOLECULAR_DEFINITION_UNSUPPORTED"} for reason in reasons):
        primary = "UNSUPPORTED_MOLECULAR_SCOPE"
    elif graphs or row["candidate_total"] or proof["candidate_structure"]:
        primary = "CANDIDATE_OR_PROJECTED_GRAPH_NOT_SUFFICIENT"
    else:
        primary = "NO_GRAPH_OR_WAREHOUSE_CANDIDATE_IN_TRACE"
    return {"referent": row["referent"], "revision": row["revision"], "designation": row["designation"],
            "primary": primary, "reasons": reasons, "scope_reason": proof["reason"], "form": form,
            "candidate": proof["candidate_structure"], "reported_graph_claims": graphs,
            "warehouse_candidate_count": row["candidate_total"], "scope_observations": safety["scope_observations"],
            "identifier_observations": safety["identifier_observations"],
            "candidate_diagnostics": [d["assessment"] for d in row["candidates"]]}


def groups(rows, warehouse):
    for number, (left, right) in enumerate(zip(BOUNDARIES, BOUNDARIES[1:]), 1):
        yield f"phase_{number}", rows[left:right], warehouse, phase_path(number), {}
    _, recovery_warehouse, _ = inputs(RECOVERY)
    judgments = read(RECOVERY / "reference_review.json")
    recovery_rows = [r for r in read(RECOVERY / "fresh.json")
                     if judgments[r["concept_id"]]["judgment"] == "PROVISIONAL_EXACT_MISSED"]
    yield "prior_likely_misses", recovery_rows, recovery_warehouse, phase_path(3), read(RECOVERY / "reference_capture.json")


def decision_view(decision, receipt):
    proof = decision["source_identity_safety"]["source_referent_verification"]
    return {"eligibility": decision["eligibility"], "reasons": decision["reasons"], "exact": exact(decision),
            "scope": proof["assessment"], "scope_reason": proof["reason"], "basis": proof["basis"],
            "graph": proof["candidate_structure"], "binding": proof["candidate_binding"],
            "designation_verified": proof["designation_scope_verified"],
            "alias_eligible": bool(receipt and receipt["supporting_source_evidence"].get("binding_value")) and exact(decision)}


def compare_all():
    ROOT.mkdir(exist_ok=True)
    start = perf_counter()
    protected = verify_protected()
    manifest, rows, warehouse = frozen()
    manifest["boundaries"] = list(BOUNDARIES)
    old, aliases, historical_hashes = baseline()
    by_key = {r["referent"]: r for r in old}
    diagnoses = [diagnosis(r) for r in old if r["status"] == "UNRESOLVED"]
    prior = {r["referent"]: r for r in read(RECOVERY / "fresh_decisions.json")}
    compared, counters = [], {}
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        controls = historical(frozen_documents()[0], bridge.opsin, publish=False)
        if not all(controls["positive_controls"].values()) or not all(controls["negative_controls"].values()):
            raise ValueError("Historical chemical controls failed")
        for group, subset, candidates, phase, extra_refs in groups(rows, warehouse):
            evaluator, authorities, gate, _ = evidence_group(phase, subset, candidates, bridge, review_refs=extra_refs)
            engine = gate(IdentityLookup(evaluator, authorities), improved=True)
            counts = Counter()
            for row in subset:
                key = row["concept_id"]
                source = retained_source_input(row, cosing_input(row))
                total, found = candidates.get(key, (0, []))
                decision, receipt, diagnostics = engine.evaluate(source, found, total)
                after = decision_view(decision, receipt)
                if key in by_key:
                    prev = by_key[key]
                    if prev["revision"] != row["revision"]:
                        raise ValueError("Baseline source revision mismatch")
                    before = decision_view(prev["eligibility"], prev["receipt"])
                    before["alias_eligible"] = prev["source"] in aliases
                else:
                    prev = prior[key]
                    if prev["revision"] != row["revision"]:
                        raise ValueError("Prior holdout revision mismatch")
                    before = decision_view(prev["corrected"], prev["receipt"])
                delta = ("RETAINED" if before["exact"] else "GAINED") if after["exact"] else (
                    "WITHDRAWN" if before["exact"] else "WITHHELD")
                if delta == "RETAINED" and structure_signature(before["graph"]) != structure_signature(after["graph"]):
                    raise ValueError("An exact assignment changed chemical identity")
                counts[delta] += 1
                compared.append({"group": group, "referent": key, "designation": source.evidence.designation,
                                 "revision": row["revision"], "before": before, "after": after, "delta": delta,
                                 "diagnostics": diagnostics if group == "prior_likely_misses" or delta != "WITHHELD" else []})
            counters[group] = dict(counts)
            print(group, dict(counts), flush=True)
    if verify_protected() != protected or baseline()[2] != historical_hashes:
        raise ValueError("Protected inputs or historical fixtures changed")
    write(ROOT / "baseline_diagnosis.json", diagnoses)
    write(ROOT / "comparison.json", compared)
    write(ROOT / "comparison_metrics.json", {"status_changes": counters, "historical_controls": controls,
          "diagnosis": dict(Counter(r["primary"] for r in diagnoses)), "elapsed_seconds": perf_counter() - start,
          "previous_aliases": sum(r["before"]["alias_eligible"] for r in compared),
          "updated_aliases": sum(r["after"]["alias_eligible"] for r in compared)})
    write(ROOT / "execution_seal.json", {"inputs": manifest, "protected": protected, "history": historical_hashes,
          "code": file_digest(Path(__file__)), "comparison": file_digest(ROOT / "comparison.json"),
          "recovery_reference": file_digest(RECOVERY / "reference_capture.json")})


def execute(*, replay):
    start = perf_counter()
    inputs_manifest, rows, warehouse = frozen()
    inputs_manifest["boundaries"] = list(BOUNDARIES)
    seal = read(ROOT / "execution_seal.json")
    if (inputs_manifest != seal["inputs"] or file_digest(Path(__file__)) != seal["code"]
            or file_digest(ROOT / "comparison.json") != seal["comparison"]
            or file_digest(RECOVERY / "reference_capture.json") != seal["recovery_reference"]):
        raise ValueError("Execution inputs changed")
    comparisons = read(ROOT / "comparison.json")
    expected = {r["referent"]: r for r in comparisons}
    previous_exact = {r["referent"] for r in comparisons if r["before"]["exact"]}
    gained = {r["referent"] for r in comparisons if r["delta"] == "GAINED"}
    review = read(ROOT / "new_positive_review.json")
    if set(review) != gained or any(review[key]["inchikey"] != expected[key]["after"]["graph"]["inchikey"]
                                   or review[key]["revision"] != expected[key]["revision"]
                                   or review[key]["judgment"] != "PROVISIONALLY_SUPPORTED" for key in gained):
        raise ValueError("Every additional qualification requires matching source and graph review")
    selection = previous_exact | gained | {r["referent"] for r in comparisons if r["group"] == "prior_likely_misses"}
    strata = Counter()
    for row in read(ROOT / "baseline_diagnosis.json"):
        if strata[row["primary"]] < 3 or row["designation"] in {"APOCYNIN", "BENZYLHEMIFORMAL", "PYRIDOXINE SALICYLATE"}:
            selection.add(row["referent"])
            strata[row["primary"]] += 1
    request = {"comparison_seal": file_digest(ROOT / "execution_seal.json"),
               "review": file_digest(ROOT / "new_positive_review.json"), "selection": sorted(selection)}
    checkpoint = ROOT / "checkpoint.json"
    if replay or FIXTURE.exists():
        permit, concepts, meta = open_fixture(FIXTURE)
        if read(ROOT / "fixture_inputs.json") != request:
            raise ValueError("Fixture selection or evidence changed")
        if replay and not checkpoint.exists():
            raise ValueError("The fixture needs a completed execution before replay")
        if not replay and checkpoint.exists():
            raise ValueError("The sealed fixture is available for replay")
    else:
        if CACHE.exists():
            raise FileExistsError("The dedicated index exists without its fixture")
        if verify_protected() != seal["protected"] or baseline()[2] != seal["history"]:
            raise ValueError("Protected inputs changed before execution")
        permit, concepts, meta = initialize(FIXTURE, inputs_manifest["pins"], compact=True)
        write(ROOT / "fixture_inputs.json", request)
    if replay and read(checkpoint)["files"] != [file_digest(path) for path in (permit.path, concepts.path, CACHE)]:
        raise ValueError("The sealed fixture or cache changed")
    cold_setup = perf_counter() - start
    cache_before = derived_index.CACHE
    derived_index.CACHE = CACHE
    sources = set()
    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            bridge = _bridge(stack)
            for group, subset, candidates, phase, extra_refs in groups(rows, warehouse):
                evaluator, authorities, gate, _ = evidence_group(phase, subset, candidates, bridge, review_refs=extra_refs)
                engine = StageC(permit, concepts, evaluator, authorities,
                                lookup_adapter=lambda lookup: gate(lookup, improved=True),
                                authority_digest=digest([request, group]))
                for row in subset:
                    key = row["concept_id"]
                    if key not in selection:
                        continue
                    source = retained_source_input(row, cosing_input(row))
                    sources.add(source.evidence.source_reference)
                    total, found = candidates.get(key, (0, []))
                    if not replay:
                        decision, receipt, _ = engine.lookup.evaluate(source, found, total)
                        if digest(decision_view(decision, receipt)) != digest(expected[key]["after"]):
                            raise ValueError("Live qualification diverged from the comparison")
                    result = engine.process(source, found, total)
                    if replay and not result.get("checkpoint_replay"):
                        raise ValueError("Replay unexpectedly entered a new transaction")
                    chemistry_gate(result, source)
                    if (result["status"] == "RESOLVED_SUBSTANCE") != expected[key]["after"]["exact"]:
                        raise ValueError("Fixture admission diverged from the qualified result")
                print(group, len(sources), flush=True)
    finally:
        derived_index.CACHE = cache_before
    verify_checkpoint(permit, concepts, sources)
    substance, concept, outcomes, aliases, canonical = records(FIXTURE)
    with closing(reader(substance)) as db, rdBase.BlockLogs():
        verify_history(db, meta["compaction"])
        signatures = {sid: structure_signature(describe(smiles)) for sid, smiles in db.execute(
            "SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
    if len(set(signatures.values())) != len(signatures) or len(outcomes) != len(selection):
        raise ValueError("Duplicate chemical identity or incomplete fixture")
    mappings = []
    for row in outcomes:
        if row["status"] != "RESOLVED_SUBSTANCE":
            continue
        view = expected[row["referent"]]["after"]
        alias = aliases.get(row["source"])
        if (signatures[row["target"]] != structure_signature(view["graph"])
                or bool(alias) != view["alias_eligible"] or (alias and alias != row["designation"].strip())):
            raise ValueError("Persisted graph or exact alias disagrees with frozen evidence")
        mappings.append({"referent": row["referent"], "designation": row["designation"], "target": row["target"],
                         "outcome": row["outcome"], "alias": alias, "receipt": row["receipt"]})
    observed = {"files": [file_digest(path) for path in (substance, concept, CACHE)], "canonical": canonical,
                "decisions": digest(outcomes), "aliases": digest(aliases)}
    if verify_protected() != seal["protected"] or baseline()[2] != seal["history"]:
        raise ValueError("Protected inputs changed during fixture operation")
    if replay:
        if read(checkpoint) != observed:
            raise ValueError("Replay altered sealed decisions or fixture state")
    else:
        write(ROOT / "fixture_mappings.json", mappings)
        write(checkpoint, observed)
    metrics = {"records": len(outcomes), "exact": len(mappings), "aliases": len(aliases), "unresolved": len(outcomes)-len(mappings),
               "outcomes": dict(Counter(r["outcome"] for r in mappings)), "duplicate_graphs": 0, "sqlite_integrity": "PASS",
               "foreign_key_violations": 0, "seconds": perf_counter()-start, "setup_seconds": cold_setup}
    write(ROOT / ("replay.json" if replay else "fixture_metrics.json"), metrics)
    print(metrics, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("compare", "execute", "replay"))
    operation = parser.parse_args().operation
    if operation == "compare":
        compare_all()
    else:
        execute(replay=operation == "replay")


if __name__ == "__main__":
    main()
