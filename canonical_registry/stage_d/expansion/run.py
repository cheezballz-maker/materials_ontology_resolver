"""Execute frozen cohorts in one disposable, progressively growing Stage D registry."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from statistics import median, quantiles
from time import perf_counter

import psutil
from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator, digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_c.workflow import StageC
from canonical_registry.stage_d.adapters import chebi, cosing, documented_cosing_source
from canonical_registry.stage_d.evaluate import COSING_TARGETS, FORM_CONTROLS, HELD, ROOT as PRIOR, CACHE as PRIOR_CACHE
from canonical_registry.stage_d.evaluate import integrity, protected, sealed_inputs, work
from canonical_registry.stage_d.integration import CrossDomainIntegration
from .cohort import PHASES, ROOT, native, prepare, runtime_pins
from canonical_registry.stage_c.run import LOCAL_CACHE
import derived_index

CACHE = LOCAL_CACHE.with_name("stage_d_expansion_corrected_v1.sqlite")
FIXTURE = ROOT / "fixture"
EXACT = "RESOLVED_SUBSTANCE"


class TimedLookup:
    def __init__(self, lookup):
        self.lookup = lookup
        self.seconds = None

    def evaluate(self, *args, **kwargs):
        start = perf_counter()
        result = self.lookup.evaluate(*args, **kwargs)
        self.seconds = perf_counter() - start
        return result


def load(size):
    cohort_path = ROOT / f"phase_{size}_inputs.json"
    freeze = read(ROOT / f"phase_{size}_seal.json")
    base, rows, warehouse, cyst = sealed_inputs()
    if (file_digest(cohort_path) != freeze["cohort"] or base != freeze["stage_d_inputs"]
            or freeze["runtime"] != runtime_pins()
            or any(file_digest(Path(p)) != sha for p, sha in freeze["sources"].items())
            or any(file_digest(Path(__file__).parent / p) != sha for p, sha in freeze["code"].items())):
        raise ValueError("Frozen cohort inputs or runner changed")
    return read(cohort_path), rows, warehouse, cyst, base


def jobs(stack, selected, permit, concepts, rows, warehouse, cyst, base):
    wanted = {r["key"] for r in selected}
    bridge = _bridge(stack)
    entries = {}
    for group, subset, candidates, evaluator, authorities, gate in work(rows, warehouse, bridge):
        engine = CrossDomainIntegration(StageC(
            permit, concepts, evaluator, authorities,
            lookup_adapter=lambda lookup: TimedLookup(gate(lookup, improved=True))),
            evidence_version=digest([base, group, "expansion-v1"]))
        for row in subset:
            key = row["concept_id"]
            if key in wanted:
                total, found = candidates.get(key, (0, []))
                entries[key] = (engine, cosing(row), found, total)
    evaluator = Evaluator(bridge.official)
    engine = CrossDomainIntegration(StageC(permit, concepts, evaluator, {},
        lookup_adapter=lambda lookup: TimedLookup(SourceIdentitySafety(
            lookup, evaluator, {}, form_gate=True, scope_documents=[]))),
        evidence_version=digest([base, "native", "expansion-v1"]))
    (cysteine,) = cyst["registration"]
    for row in selected:
        if row["domain"] == "ChEBI":
            payload = row["raw"]
            record = (chebi({"retrieved_at": row["retrieved_at"]}, payload)
                      if row["stratum"] == "previous_form_or_overlap_control" else native(payload))
            entries[row["key"]] = (engine, record, (), 0)
        elif row["key"] == cysteine["concept"]:
            entries[row["key"]] = (engine, documented_cosing_source(cysteine, cyst["reported_claims"]), (), 0)
    if set(entries) != wanted:
        raise ValueError("Cohort source coverage mismatch")
    return entries


def protected_check():
    baseline = read(ROOT / "baseline.json")
    state, _, _, _ = protected()
    old, concepts, _ = fixture.open_fixture(PRIOR / "fixture")
    if (state != baseline["protected"] or
        [file_digest(p) for p in (old.path, concepts.path, PRIOR_CACHE)] != baseline["previous_stage_d"]):
        raise ValueError("Protected input changed")
    return baseline


def verify_result(db, record, result):
    if (result["source_concept_id"] != record.key.concept_id or
            result["source_revision"] != record.revision.source_revision):
        raise ValueError("Source registration or revision mismatch")
    if result["status"] != EXACT:
        if result["current_mapping"] or result["substance_id"] or result["exact_alias"]:
            raise ValueError("Abstention has an exact assertion")
        return
    specificity = result["qualification"]["specificity"]
    mapping = result["current_mapping"]
    variants = db.execute(
        "SELECT structure_value FROM substance_structure WHERE substance_id=? AND structure_type='SMILES'",
        (result["substance_id"],)).fetchall()
    if (not result["search_complete"] or result["admission"] != "AUTO_ACCEPT"
            or not mapping or mapping["substance_id"] != result["substance_id"]
            or not variants or any(structure_signature(describe(s)) != structure_signature(specificity)
                                   for s, in variants)):
        raise ValueError("Exact assertion violates existing chemical, complete search or commit requirements")
    if result["source_system"] == "ChEBI" and result["exact_alias"]:
        raise ValueError("Native source label was promoted without exact designation qualification")


def controls(results):
    pairs = {}
    for a, b in COSING_TARGETS.items():
        x, y = results[a], results[b]
        if y["outcome"] != "EXISTING_SUBSTANCE_REUSED" or not x["substance_id"] or (
            x["substance_id"] != y["substance_id"] or x["source_concept_id"] == y["source_concept_id"]
        ):
            raise ValueError(f"Cross-domain control failed: {a} and {b}")
        pairs[a + "/" + b] = x["substance_id"]
    for a, b in FORM_CONTROLS:
        x, y = results[a]["substance_id"], results[b]["substance_id"]
        if not x or not y or x == y:
            raise ValueError(f"Distinct chemical form control failed: {a} and {b}")
    previous = read(PRIOR / "decisions.json")["cosing"]
    for key in HELD | {"CIC_00014273", "CHEBI:15356", "CHEBI:17522"}:
        result = results.get(key) or previous[key]
        if result["status"] == EXACT:
            raise ValueError(f"Historical hold was admitted: {key}")
    return pairs


def _metrics(rows, field):
    samples = [r[field] for r in rows if r[field] is not None]
    return {"median": median(samples), "p95": quantiles(samples, n=20, method="inclusive")[18]
            if len(samples) > 1 else samples[0]} if samples else None


def artifact_digests(permit, concepts):
    return [file_digest(permit.path), file_digest(concepts.path),
            file_digest(CACHE) if CACHE.is_file() else None]


def run(size, *, batch_size, limit=None, replay=False):
    with closing(sqlite3.connect(ROOT / "driver_lock.sqlite", timeout=0)) as lease:
        if any(ROOT.glob("phase_*_quarantine.json")):
            raise PermissionError("DISPOSABLE_FIXTURE_QUARANTINED")
        lease.execute("BEGIN IMMEDIATE")
        return execute(size, batch_size=batch_size, limit=limit, replay=replay)


def execute(size, *, batch_size, limit=None, replay=False):
    started = perf_counter()
    selected, rows, warehouse, cyst, base = load(size)
    baseline = read(ROOT / "baseline.json")
    if size != 100 and any(not (ROOT / f"phase_{size // 10}_{artifact}.json").is_file()
                           for artifact in ("replay", "audit_reference_checks", "review_packets")):
        raise ValueError("Preceding phase must pass replay, audit and scientific review preparation")
    permit, concepts, meta = fixture.open_fixture(FIXTURE)
    if not replay and (ROOT / f"phase_{size}_summary.json").exists():
        raise ValueError("Completed phase is sealed")
    if replay:
        saved = read(ROOT / f"phase_{size}_summary.json")
        if artifact_digests(permit, concepts) != saved["files"]:
            raise ValueError("Fixture has changed before sealed replay")
    else:
        saved = None

    journal = ROOT / "metrics"
    journal.mkdir(exist_ok=True)
    cache = derived_index.CACHE
    derived_index.CACHE = CACHE
    diagnostics, decisions = [], {}
    high_water = psutil.Process()
    memory = high_water.memory_info().rss
    cold_done = None
    replay_count = 0
    try:
        with ExitStack() as stack, closing(fixture.reader(permit.path)) as db, rdBase.BlockLogs():
            entries = jobs(stack, selected, permit, concepts, rows, warehouse, cyst, base)
            cold_done = perf_counter()
            for i, spec in enumerate(selected[:limit]):
                key = spec["key"]
                if i == 0:
                    print(f"{i + 1}/{size} {key}", flush=True)
                engine, record, found, total = entries[key]
                tick = perf_counter()
                engine.stage_c.lookup.seconds = None
                try:
                    result = engine.process(record, found, total)
                    is_replay = bool(result.pop("checkpoint_replay", False))
                    if replay and not is_replay:
                        raise ValueError("Replay unexpectedly executed a source transaction")
                    verify_result(db, record, result)
                except Exception as exc:
                    write(ROOT / f"phase_{size}_failure.json",
                          {"key": key, "ordinal": i + 1, "error_type": type(exc).__name__, "message": str(exc)})
                    raise
                elapsed = perf_counter() - tick
                replay_count += is_replay
                sample = {"elapsed": elapsed, "qualification": engine.stage_c.lookup.seconds,
                          "transaction": result["transaction_seconds"], "status": result["status"],
                          "outcome": result["outcome"], "domain": spec["domain"], "batch": i // batch_size}
                path = journal / f"{i + 1:05}.json"
                if not replay and not path.exists():
                    if is_replay:
                        sample.update(elapsed=None, recovered_after_commit=True)
                    write(path, sample)
                diagnostics.append(sample if replay else read(path))
                decisions[key] = result
                memory = max(memory, high_water.memory_info().rss)
                if (i + 1) % batch_size == 0 or i + 1 == size:
                    print(i + 1, size, key, result["outcome"], round(perf_counter() - started, 2), flush=True)
            if len(decisions) < size:
                write(ROOT / f"phase_{size}_partial.json", {
                    "processed": len(decisions), "new_transactions": len(decisions) - replay_count,
                    "run_elapsed": perf_counter() - started,
                    "outcomes": dict(Counter(r["outcome"] for r in decisions.values())),
                    "counts": dict(Counter(r["source_system"] + ":" + r["status"] for r in decisions.values())),
                    "protected_after": protected_check()["protected"]})
                print("CHECKPOINT_STOP", len(decisions), flush=True)
                return
            process_done = perf_counter()
            pairs = controls(decisions)
            checks, canonical, graph = integrity(permit, concepts, meta, list(decisions.values()))
            inherited = {key: v for key, v in baseline.items() if key != "cold_seconds"}
            verified = {k: v for k, v in protected_check().items() if k != "cold_seconds"}
            if verified != inherited:
                raise ValueError("Protected baseline changed")
            files = artifact_digests(permit, concepts)
            seal = {"files": files, "canonical": canonical, "decisions": digest(decisions),
                    "rdf": digest(sorted(tuple(str(part) for part in t) for t in graph))}
            if replay:
                if any(saved[k] != v for k, v in seal.items()) or replay_count != size:
                    raise ValueError("Replay differs from sealed result")
                write(ROOT / f"phase_{size}_replay.json", {**seal, "replayed": replay_count,
                      "processing_seconds": process_done - cold_done, "verified_seconds": perf_counter() - started})
                return
            exact = [r for r in diagnostics if r["status"] == EXACT]
            abstentions = [r for r in diagnostics if r["status"] != EXACT]
            domains = {spec["key"]: spec["domain"] for spec in selected}
            by_target = {}
            for i, (key, result) in enumerate(decisions.items()):
                if result["substance_id"]:
                    by_target.setdefault(result["substance_id"], []).append(
                        {"key": key, "domain": domains[key], "batch": diagnostics[i]["batch"],
                         "outcome": result["outcome"]})
            reuse = [group for group in by_target.values() if len({r["domain"] for r in group}) > 1]
            new_rows = [r for r in diagnostics if r["elapsed"] is not None]
            execution_seconds = sum(r["elapsed"] for r in new_rows)
            summary = {**seal, "controls": pairs, "cross_domain_groups": reuse, "integrity": checks,
                       "counts": dict(Counter(r["domain"] + ":" + r["status"] for r in diagnostics)),
                       "outcomes": dict(Counter(r["outcome"] for r in diagnostics)),
                       "exact_aliases": sum(r["exact_alias"] is not None for r in decisions.values()),
                       "quarantined": sum(r["qualification"]["eligibility"] == "REVIEW_HOLD"
                                          for r in decisions.values()),
                       "current_invocation_replayed": replay_count, "sampled_peak_rss": memory,
                       "registry_bytes": permit.path.stat().st_size, "cache_bytes": CACHE.stat().st_size if CACHE.is_file() else 0,
                       "cold_fixture_seconds": baseline["cold_seconds"], "warmup_seconds": cold_done - started,
                       "current_invocation_seconds": process_done - cold_done,
                       "cumulative_record_seconds": execution_seconds,
                       "records_per_minute": len(new_rows) * 60 / execution_seconds,
                       "exact_transaction": _metrics(exact, "transaction"), "abstention": _metrics(abstentions, "elapsed"),
                       "qualification": _metrics(diagnostics, "qualification"), "elapsed": _metrics(diagnostics, "elapsed")}
            write(ROOT / f"phase_{size}_decisions.json", decisions)
            graph.serialize(destination=ROOT / f"phase_{size}_mappings.ttl", format="turtle")
            write(ROOT / f"phase_{size}_summary.json", summary)
    finally:
        derived_index.CACHE = cache


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "execute", "replay"))
    parser.add_argument("size", type=int, choices=PHASES)
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.batch_size < 1 or (args.limit is not None and
            (args.operation != "execute" or not 0 < args.limit < args.size)):
        parser.error("Expected a positive batch size and optional smaller checkpoint limit")
    if args.operation == "prepare":
        prepare(args.size)
    else:
        run(args.size, batch_size=args.batch_size, limit=args.limit, replay=args.operation == "replay")

