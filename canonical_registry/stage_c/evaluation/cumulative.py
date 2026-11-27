"""Operate the frozen v5 cohorts against one authorized disposable fixture."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import cProfile
import json
from pathlib import Path
from pstats import Stats
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.cosing_pilot.benchmark_readiness import peak_rss
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from ..captures import inputs
from ..cohort import DATA
from ..compact_history import verify_history
from ..fixture import initialize, open_fixture, reader
from ..run import LOCAL_CACHE, _manifest, _source_guards_match
from ..v3_authority import retained_source_input
from ..workflow import StageC
from .positive_recovery import ROOT as RECOVERY, evidence_group, exact
from .referent_safety import frozen_documents, historical, verify_protected
from .restricted_expansion import stats
from .v4 import records
from .v5 import BOUNDARIES, ROOT as V5, phase_path
import derived_index


ROOT = DATA / "validation_cumulative"
FIXTURE = ROOT / "fixture"
CACHE = LOCAL_CACHE.with_name("stage_c_validation_cumulative.sqlite")
BATCH_SIZE = 100


def frozen():
    freeze = read(V5 / "freeze.json")
    if not _source_guards_match(freeze, v4=True):
        raise ValueError("Frozen source state changed")
    _, warehouse, queries = inputs(V5, fresh_limit=2000)
    rows = read(V5 / "fresh.json")
    if len(rows) != 2000 or len({r["concept_id"] for r in rows}) != 2000:
        raise ValueError("Unexpected frozen cohort membership")
    manifest = _manifest(freeze, queries)
    phase_seals = {}
    for number in range(1, 4):
        seal = phase_path(number) / "seal.json"
        if any(file_digest(V5 / path) != sha for path, sha in read(seal).items()):
            raise ValueError(f"Frozen phase {number} evidence changed")
        phase_seals[str(number)] = file_digest(seal)
    manifest.update(phase_seals=phase_seals, boundaries=BOUNDARIES, batch_size=BATCH_SIZE,
                    scope_documents=frozen_documents()[1], chemistry_cache_engine=derived_index.engine_version(),
                    rdkit=rdBase.rdkitVersion, ontology_version="0.7.0",
                    review_scope="PROVISIONAL_ISOLATED_EXECUTION",
                    evaluation_code={name: file_digest(Path(__file__).with_name(name)) for name in (
                        "cumulative.py", "positive_recovery.py", "stereo_binding.py", "live_records.py")})
    return manifest, rows, warehouse


def prepare():
    start = perf_counter()
    ROOT.mkdir(exist_ok=True)
    if FIXTURE.exists() or CACHE.exists():
        raise FileExistsError("The cumulative fixture or its cache already exists")
    manifest, rows, _ = frozen()
    write(ROOT / "protected_before.json", verify_protected())
    baseline = read(RECOVERY / "comparison_metrics.json")
    if baseline["five_misses"]["corrected"] != 5 or baseline["prior_92"]["corrected"] != 4:
        raise ValueError("Missing positive recovery proof")
    write(ROOT / "source_packets.json", {r["concept_id"]: {
        "revision": r["revision"], "designation": r["parent"]["inci"], "definition": r["parent"]["description"],
        "queries": r["queries"], "stage_b": r["old_evidence"], "stratum": r["stratum"]} for r in rows})
    clone_start = perf_counter()
    permit, concepts, meta = initialize(FIXTURE, manifest["pins"], compact=True)
    baseline_ids = []
    with closing(reader(permit.path)) as db:
        baseline_ids = [key for key, in db.execute("SELECT substance_id FROM substance_identity ORDER BY substance_id")]
    write(ROOT / "baseline_ids.json", baseline_ids)
    manifest["boundaries"] = list(BOUNDARIES)
    manifest["run_id"] = meta["run_id"]
    write(ROOT / "manifest.json", manifest)
    write(ROOT / "initialization.json", {"total_setup_seconds": perf_counter() - start,
          "fixture_initialization_seconds": perf_counter() - clone_start, "baseline_counts": meta["baseline_counts"],
          "baseline_digest": meta["baseline_digest"], "compaction": meta["compaction"],
          "initial_fixture_digests": meta["initial_clone_digests"], "bytes": permit.path.stat().st_size,
          "chemical_concept_bytes": concepts.path.stat().st_size, "peak_rss_bytes": peak_rss()})


def matched_profile(call, output):
    profiler = cProfile.Profile()
    start = perf_counter()
    try:
        return profiler.runcall(call)
    finally:
        rows = Stats(profiler).stats
        output.update(elapsed_seconds=perf_counter() - start, functions=[
            {"file": Path(f).name, "line": line, "function": name, "calls": detail[1],
             "exclusive_seconds": detail[2], "inclusive_seconds": detail[3]}
            for (f, line, name), detail in sorted(rows.items(), key=lambda r: -r[1][3])
            if any(token in name.lower() for token in (
                "execut", "commit", "encode", "cache", "integrity", "material", "fingerprint", "digest", "snapshot",
                "retrieve", "compar", "match", "insert", "build", "close", "process", "allocat", "save"))][:110])


def verify_checkpoint(permit, concepts, expected):
    with closing(reader(permit.path)) as db, closing(reader(concepts.path)) as cc:
        for connection in (db, cc):
            if (connection.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                    or connection.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError("Cumulative SQLite integrity or foreign keys failed")
        sources = {source for source, in db.execute("SELECT source_key FROM stage_c_request")}
        if sources != expected:
            raise ValueError("Cumulative checkpoint membership mismatch")


def result_rows():
    return records(FIXTURE)


def chemistry_gate(result, source):
    if result["status"] != "RESOLVED_SUBSTANCE":
        return
    decision = result["eligibility"]
    proof = decision["source_identity_safety"]["source_referent_verification"]
    form = decision["source_identity_safety"]["chemical_form"]
    matching = result["match"]["uniqueness"]
    if (not exact(decision) or proof["assessment"] != "EXACT" or proof["source_revision"] != source.evidence.source_revision
            or form["assessment"] != "EXACT_FORM_ESTABLISHED" or not matching["all_registry_records_examined"]
            or not result["association"]["exact_current"] or not result["association"]["committed"]):
        raise ValueError("Committed mapping lacks required chemical, source or transactional proof")


def summarize(manifest, rows):
    substance, concept, decisions, aliases, snapshot = result_rows()
    indices = {r["concept_id"]: i for i, r in enumerate(rows)}
    decisions.sort(key=lambda r: indices[r["referent"]])
    baseline = set(read(ROOT / "baseline_ids.json"))
    created = {}
    exact_rows = []
    with closing(reader(substance)) as db:
        signatures = {key: structure_signature(describe(smiles)) for key, smiles in db.execute(
            "SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
        verify_history(db, read(FIXTURE / "fixture.json")["compaction"])
        audit_bytes = db.execute("SELECT sum(length(compressed)) FROM resolution_audit_payload").fetchone()[0]
        baseline_sig = Counter(signatures.values())
        for r in decisions:
            if r["status"] != "RESOLVED_SUBSTANCE":
                continue
            idx = indices[r["referent"]]
            target = r["target"]
            batch = idx // BATCH_SIZE
            same = r["outcome"] == "NEW_SUBSTANCE_CREATED"
            if same:
                if target in created or target in baseline or baseline_sig[signatures[target]] != 1:
                    raise ValueError("New identity collision")
                created[target] = batch
            category = ("NEWLY_ADMITTED" if same else "BASELINE_REUSE" if target in baseline else
                        "SAME_BATCH_REUSE" if created[target] == batch else "PRIOR_BATCH_REUSE")
            proof = r["eligibility"]["source_identity_safety"]["source_referent_verification"]
            actual = signatures[target]
            expected = structure_signature(describe(r["eligibility"]["specificity"]["smiles"]))
            alias = aliases.get(r["source"])
            if actual != expected or (alias and (alias != r["designation"].strip() or not proof["designation_scope_verified"])):
                raise ValueError("Committed mapping or alias lacks exact structural or designation proof")
            exact_rows.append({"referent": r["referent"], "revision": r["revision"], "designation": r["designation"],
                               "substance_id": target, "batch": batch + 1, "kind": category, "alias": alias,
                               "creation_event_id": r["creation_event_id"], "structure": actual,
                               "proof": proof, "authority_receipt": r["receipt"]})
    hashes = {"substance": file_digest(substance), "concept": file_digest(concept), "cache": file_digest(CACHE),
              "canonical": snapshot, "decisions": digest(decisions), "aliases": digest(aliases)}
    phase_index = lambda r: next(i for i, end in enumerate(BOUNDARIES[1:], 1) if indices[r["referent"]] < end)
    phases = {str(n): {"statuses": dict(Counter(r["status"] for r in decisions if phase_index(r) == n)),
                       "reuse_admission": dict(Counter(r["kind"] for r in exact_rows if phase_index(r) == n))}
              for n in range(1, 4)}
    metrics = {"processed": len(decisions), "qualified": sum(exact(r["eligibility"]) for r in decisions),
               "statuses": dict(Counter(r["status"] for r in decisions)), "phases": phases,
               "mappings": len(exact_rows), "aliases": len(aliases), "registry_count": len(signatures),
               "distinct_targets": len({r["substance_id"] for r in exact_rows}),
               "reuse_admission": dict(Counter(r["kind"] for r in exact_rows)), "duplicates_created": 0,
               "transaction_seconds": stats([r["timings"]["canonical_transaction_seconds"] for r in decisions
                                            if "canonical_transaction_seconds" in r["timings"]]),
               "abstention_seconds": stats([r["timings"]["elapsed_seconds"] for r in decisions
                                            if "canonical_transaction_seconds" not in r["timings"]]),
               "fixture_bytes": substance.stat().st_size, "audit_compressed_bytes": audit_bytes,
               "cache_bytes": CACHE.stat().st_size, "hashes": hashes}
    return metrics, exact_rows


def benchmark(engine, prepared, permit):
    from creation_transaction import CreationTransactionFailure
    from fixture_registry import registry_digest

    def state():
        with closing(reader(permit.path)) as db:
            return registry_digest(db), db.execute("SELECT count(*) FROM stage_c_request").fetchone()[0]

    name = next((source, found, total) for source, found, total in prepared
                if exact(engine.lookup.evaluate(source, found, total)[0]))
    before = state()
    sentinel = "CUMULATIVE_MATCHED_PROFILE_ROLLBACK"

    def interrupt(step):
        if step == "BEFORE_COMMIT":
            raise RuntimeError(sentinel)

    packet = {"referent": name[0].evidence.referent, "starting_canonical_digest": before[0], "runs": {}}
    for label in ("cold", "warm"):
        profile = {}
        try:
            matched_profile(lambda: engine.process(*name, failure_injector=interrupt), profile)
        except CreationTransactionFailure as exc:
            if str(exc) != sentinel or exc.phase != "BEFORE_COMMIT" or state() != before:
                raise
            profile["complete_search"] = exc.matching["uniqueness"]["all_registry_records_examined"]
            profile["match_status"] = exc.matching["status"]
            profile["rollback_verified"] = True
            packet["runs"][label] = profile
        else:
            raise ValueError("Matched performance fixture was not rolled back")
    write(ROOT / "matched_profile.json", packet)


def execute(*, replay=False):
    start = perf_counter()
    manifest, rows, warehouse = frozen()
    permit, concepts, meta = open_fixture(FIXTURE)
    manifest["boundaries"] = list(BOUNDARIES)
    manifest["run_id"] = meta["run_id"]
    if manifest != read(ROOT / "manifest.json") or (ROOT / "quarantine.json").exists():
        raise ValueError("Frozen runner inputs changed or a critical case is quarantined")
    sealed_path = ROOT / "metrics.json"
    if replay != sealed_path.exists():
        raise ValueError("Replay requires a completed seal; use execute to resume an unfinished run")
    sealed = read(sealed_path) if replay else None
    if replay:
        files = {"substance": permit.path, "concept": concepts.path, "cache": CACHE}
        if any(file_digest(path) != sealed["hashes"][key] for key, path in files.items()):
            raise ValueError("Cumulative fixture or index changed after sealing")
    prior = derived_index.CACHE
    derived_index.CACHE = CACHE
    completed = set()
    samples = {}
    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            bridge = _bridge(stack)
            if not replay and not (ROOT / "controls.json").exists():
                controls = historical(frozen_documents()[0], bridge.opsin, publish=False)
                if (len(controls["negative_controls"]) != 10 or len(controls["positive_controls"]) != 10
                        or not all(controls["negative_controls"].values()) or not all(controls["positive_controls"].values())):
                    raise ValueError("Pinned chemistry controls did not pass")
                write(ROOT / "controls.json", controls)
            for number, (left, right) in enumerate(zip(BOUNDARIES, BOUNDARIES[1:]), 1):
                subset = rows[left:right]
                evaluator, authority, gate, _ = evidence_group(phase_path(number), subset, warehouse, bridge)
                engine = StageC(permit, concepts, evaluator, authority,
                                lookup_adapter=lambda lookup: gate(lookup, improved=True),
                                authority_digest=digest([manifest, number]))
                if number == 1 and not replay and not (ROOT / "matched_profile.json").exists():
                    prepared = [(retained_source_input(r, cosing_input(r)),
                                 warehouse.get(r["concept_id"], (0, []))[1],
                                 warehouse.get(r["concept_id"], (0, []))[0]) for r in subset]
                    benchmark(engine, prepared, permit)
                for offset in range(0, len(subset), BATCH_SIZE):
                    tick = perf_counter()
                    tranche = subset[offset:offset + BATCH_SIZE]
                    batch_status = Counter()
                    for row in tranche:
                        source = retained_source_input(row, cosing_input(row))
                        total, found = warehouse.get(row["concept_id"], (0, []))
                        result = engine.process(source, found, total)
                        if replay and not result.get("checkpoint_replay"):
                            raise ValueError("Replay encountered an unsaved request")
                        try:
                            chemistry_gate(result, source)
                        except Exception as exc:
                            if not replay:
                                write(ROOT / "quarantine.json", {"referent": row["concept_id"], "revision": row["revision"],
                                      "event": result.get("creation_event_id"), "reason": str(exc),
                                      "aliases_and_mappings_excluded": True})
                            raise
                        completed.add(source.evidence.source_reference)
                        batch_status[result["status"]] += 1
                    last = left + offset + len(tranche)
                    if not replay:
                        # A resumed fixture can already contain later checkpoints in the same frozen order.
                        with closing(reader(permit.path)) as db:
                            pending = {v for v, in db.execute("SELECT source_key FROM stage_c_request")}
                        if completed - pending or pending - {r["source_reference"] for r in rows}:
                            raise ValueError("Cumulative checkpoint membership mismatch")
                        verify_checkpoint(permit, concepts, pending)
                        if not _source_guards_match(read(V5 / "freeze.json"), v4=True):
                            raise ValueError("Protected state changed at batch boundary")
                        outcome = {"processed_through": last, "phase": number, "statuses": dict(batch_status),
                                   "seconds": perf_counter() - tick, "peak_rss_bytes": peak_rss()}
                        path = ROOT / f"batch_{last:04}.json"
                        if not path.exists():
                            write(path, outcome)
                        print(outcome, flush=True)
        verify_checkpoint(permit, concepts, completed)
        metrics, mapped = summarize(manifest, rows)
        expected = read(ROOT / "protected_before.json")
        if verify_protected() != expected:
            raise ValueError("Protected registry or audit changed")
    finally:
        derived_index.CACHE = prior
    metrics.update(elapsed_seconds=perf_counter() - start, peak_rss_bytes=peak_rss())
    if replay:
        if metrics["hashes"] != sealed["hashes"] or metrics["processed"] != sealed["processed"]:
            raise ValueError("Replay changed sealed cumulative state")
        write(ROOT / "replay.json", metrics)
    else:
        write(ROOT / "assignments.json", {"accepted_within_exercised_rules": mapped, "provisional_review": [],
              "quarantine": [], "scientific_status": "PROVISIONAL",
              "unresolved": [r["concept_id"] for r in rows if not any(m["referent"] == r["concept_id"] for m in mapped)]})
        write(ROOT / "protected_after.json", expected)
        write(sealed_path, metrics)
    print(metrics, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "execute", "replay"))
    args = parser.parse_args()
    if args.operation == "prepare":
        prepare()
    else:
        execute(replay=args.operation == "replay")


if __name__ == "__main__":
    main()
