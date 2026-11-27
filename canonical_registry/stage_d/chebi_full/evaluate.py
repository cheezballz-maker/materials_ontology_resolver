"""Run the original 100 source keys using FULL evidence for every ChEBI record."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

import psutil
from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import read, write, file_digest
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator, digest, structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_c.workflow import StageC
from canonical_registry.stage_d.adapters import cosing, documented_cosing_source
from canonical_registry.stage_d.evaluate import ROOT as HISTORIC, CACHE as HISTORIC_CACHE
from canonical_registry.stage_d.evaluate import integrity, protected, sealed_inputs, work, COSING_TARGETS
from canonical_registry.stage_d.integration import CrossDomainIntegration
from canonical_registry.stage_c.run import LOCAL_CACHE
from .adapter import Adapter
from .reader import Reader, INDEX, ARTIFACT, SHA256, hash_file
import derived_index

DATA = INDEX.parent
PRIOR = HISTORIC.parent / "expansion_corrected"
CACHE = LOCAL_CACHE.with_name("stage_d_chebi_full_v1.sqlite")


def guards():
    baseline = read(DATA / "baseline.json")
    before = protected()[0]
    if baseline["protected"] != before or hash_file(ARTIFACT) != SHA256:
        raise ValueError("Protected input or source artifact changed")
    a, b, _ = fixture.open_fixture(HISTORIC / "fixture")
    if [file_digest(p) for p in (a.path, b.path, HISTORIC_CACHE)] != baseline["stage_d_files"]:
        raise ValueError("Historical Stage D changed")
    a, b, _ = fixture.open_fixture(PRIOR / "fixture")
    if [file_digest(p) for p in (a.path, b.path)] != baseline["scaleup_files"]:
        raise ValueError("Quarantined scale-up fixture changed")
    return before


def inputs():
    path = PRIOR / "phase_100_inputs.json"
    seal = read(PRIOR / "phase_100_seal.json")
    if file_digest(path) != seal["cohort"]:
        raise ValueError("Original 100-record cohort changed")
    spec = read(path)
    previous = read(PRIOR / "phase_100_decisions.json")
    if len(spec) != 100 or len(previous) != 100:
        raise ValueError("Complete 100-record cohort required")
    source_seal, rows, warehouse, cyst = sealed_inputs()
    frozen = {"cohort_sha256": file_digest(path), "prior_results_sha256": file_digest(PRIOR / "phase_100_decisions.json"),
              "full_artifact_sha256": SHA256, "full_index_sha256": file_digest(INDEX),
              "runner_code": {p.name: file_digest(p) for p in Path(__file__).parent.glob("*.py")},
              "generalized_qualification": file_digest(Path(__file__).parents[2] / "stage_c/evaluation/generalized_qualification.py"),
              "source_inputs": source_seal}
    return spec, previous, rows, warehouse, cyst, frozen


def engines(stack, permit, concepts, rows, warehouse, evidence_version):
    bridge = _bridge(stack)
    reader = stack.enter_context(Reader())
    adapter = Adapter(reader, bridge.opsin)
    evaluator = Evaluator(bridge.official)
    stage = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda lookup: SourceIdentitySafety(
        lookup, evaluator, {}, form_gate=True, name_parser=bridge.opsin, scope_documents=[]))
    native = CrossDomainIntegration(stage, evidence_version=evidence_version)
    cosing_jobs = {}
    for group, subset, candidates, evaluator, authorities, gate in work(rows, warehouse, bridge):
        engine = CrossDomainIntegration(StageC(permit, concepts, evaluator, authorities,
            lookup_adapter=lambda lookup: gate(lookup, improved=True)), evidence_version=evidence_version + group)
        for row in subset:
            cosing_jobs[row["concept_id"]] = (engine, cosing(row), *candidates.get(row["concept_id"], (0, [])))
    return native, adapter, cosing_jobs


def run(*, replay=False, limit=None):
    started = perf_counter()
    if not read(DATA / "controlled_cases.json")["all_pass"]:
        raise ValueError("Controlled chemical gate must pass before fixture admission")
    spec, previous, rows, warehouse, cyst, manifest = inputs()
    frozen_controls = read(DATA / "controlled_cases.json")
    if any(case["analysis"]["adapter_sha256"] != manifest["runner_code"]["adapter.py"]
           for case in frozen_controls["cases"].values()):
        raise ValueError("Controls used a different adapter")
    manifest["controls"] = file_digest(DATA / "controlled_cases.json")
    if (DATA / "input_seal.json").exists():
        if read(DATA / "input_seal.json") != manifest:
            raise ValueError("Frozen execution evidence changed")
    elif replay:
        raise ValueError("An execution is required before replay")
    else:
        write(DATA / "input_seal.json", manifest)
    guards()
    permit, concepts, meta = fixture.open_fixture(DATA / "fixture")
    prior_digest = None
    if replay:
        prior_digest = read(DATA / "checkpoint.json")
        if [file_digest(p) for p in (permit.path, concepts.path, CACHE)] != prior_digest["files"]:
            raise ValueError("Sealed fixture changed before replay")
    cache = derived_index.CACHE
    derived_index.CACHE = CACHE
    outcomes, timings = {}, []
    peak = psutil.Process().memory_info().rss
    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            native, adapter, cos_jobs = engines(stack, permit, concepts, rows, warehouse, digest(manifest))
            build_seconds = perf_counter() - started
            (cysteine,) = cyst["registration"]
            for i, item in enumerate(spec[:limit]):
                key = item["key"]
                tick = perf_counter()
                if item["domain"] == "ChEBI":
                    translated = adapter.translate(key)
                    source, engine, total, found = translated.source, native, 0, ()
                elif key == cysteine["concept"]:
                    translated = None
                    source, engine, total, found = documented_cosing_source(
                        cysteine, cyst["reported_claims"]), native, 0, ()
                else:
                    translated = None
                    engine, source, total, found = cos_jobs[key]
                translation_seconds = perf_counter() - tick
                if translated and not replay:
                    capture_path = DATA / "packets" / (key.replace(":", "_") + ".json")
                    if not capture_path.exists():
                        capture_path.parent.mkdir(exist_ok=True)
                        write(capture_path, {"source": asdict(source), "analysis": translated.analysis})
                tick = perf_counter()
                result = engine.process(source, found, total)
                is_replay = bool(result.pop("checkpoint_replay", False))
                if replay and not is_replay:
                    raise ValueError("Replay wrote an unexpected source revision")
                if result["status"] == "RESOLVED_SUBSTANCE" and (
                        not result["current_mapping"] or not result["search_complete"] or result["admission"] != "AUTO_ACCEPT"):
                    raise ValueError("Uncommitted or incomplete canonical assignment")
                outcomes[key] = result
                measurement = {"key": key, "translation_seconds": translation_seconds,
                               "process_seconds": perf_counter() - tick, "transaction_seconds": result["transaction_seconds"],
                               "domain": item["domain"], "status": result["status"], "replayed": is_replay}
                peak = max(peak, psutil.Process().memory_info().rss)
                if not replay:
                    folder = DATA / "timings"
                    folder.mkdir(exist_ok=True)
                    timing_path = folder / f"{i + 1:03}.json"
                    if not timing_path.exists():
                        write(timing_path, measurement)
                    timings.append(read(timing_path))
                if i == 0 or (i + 1) % 20 == 0:
                    print(i + 1, key, result["status"], result["outcome"], round(perf_counter() - started, 2), flush=True)
            if len(outcomes) < 100:
                write(DATA / "interruption.json", {"records": len(outcomes), "manifest": digest(manifest)})
                return
            checks, canonical, graph = integrity(permit, concepts, meta, list(outcomes.values()))
            checkpoint = {"files": [file_digest(p) for p in (permit.path, concepts.path, CACHE)],
                          "canonical": canonical, "decisions": digest(outcomes),
                          "rdf": digest(sorted(tuple(str(v) for v in t) for t in graph))}
            guards()
            if replay:
                if checkpoint != prior_digest:
                    raise ValueError("Replay did not preserve decisions, registry, evidence or graph")
                write(DATA / "replay.json", {"records": 100, "seconds": perf_counter() - started, "identical": True})
            else:
                changes, overlap = {}, {}
                for key, old in previous.items():
                    new = outcomes[key]
                    old_exact, new_exact = (x["status"] == "RESOLVED_SUBSTANCE" for x in (old, new))
                    same_graph = (structure_signature(old["qualification"]["specificity"]) ==
                                  structure_signature(new["qualification"]["specificity"])) if old_exact and new_exact else None
                    changes[key] = {"previous_status": old["status"], "new_status": new["status"],
                                    "previous_target": old["substance_id"], "new_target": new["substance_id"],
                                    "previous_eligibility": old["qualification"]["eligibility"],
                                    "new_eligibility": new["qualification"]["eligibility"],
                                    "previous_reasons": old["qualification"]["reasons"],
                                    "new_reasons": new["qualification"]["reasons"],
                                    "previous_alias": old["exact_alias"], "new_alias": new["exact_alias"],
                                    "same_graph": same_graph, "domain": new["source_system"],
                                    "chemical_status_changed": old_exact != new_exact or same_graph is False,
                                    "source_change": "FULL_256_NATIVE_ASSERTIONS" if key.startswith("CHEBI:") else "SAME_COSING_INPUT"}
                    if not key.startswith("CHEBI:") and (old_exact != new_exact or same_graph is False
                                                         or old["exact_alias"] != new["exact_alias"]):
                        raise ValueError(f"CosIng processing changed for {key}")
                for a, b in COSING_TARGETS.items():
                    x, y = outcomes[a], outcomes[b]
                    if x["status"] == y["status"] == "RESOLVED_SUBSTANCE":
                        if not x["substance_id"] or x["substance_id"] != y["substance_id"]:
                            raise ValueError("Qualified cross-domain graph failed canonical reuse")
                        overlap[a + "/" + b] = x["substance_id"]
                summary = {"records": 100, "domains": dict(Counter(s["domain"] for s in spec)),
                           "counts": dict(Counter(r["status"] for r in outcomes.values())),
                           "outcomes": dict(Counter(r["outcome"] for r in outcomes.values())),
                           "cross_domain_controls": overlap, "integrity": checks,
                           "exact_aliases": sum(bool(r["exact_alias"]) for r in outcomes.values()),
                           "seconds": perf_counter() - started, "warmup_seconds": build_seconds,
                           "processing_seconds": sum(t["process_seconds"] for t in timings),
                           "translation_seconds": sum(t["translation_seconds"] for t in timings),
                           "peak_sampled_python_rss": peak,
                           "registry_bytes": permit.path.stat().st_size, "cache_bytes": CACHE.stat().st_size}
                write(DATA / "checkpoint.json", checkpoint)
                write(DATA / "decisions.json", outcomes)
                write(DATA / "comparison.json", changes)
                write(DATA / "summary.json", summary)
                graph.serialize(destination=DATA / "mappings.ttl", format="turtle")
                print(summary, flush=True)
    finally:
        derived_index.CACHE = cache


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("execute", "replay"))
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and not 0 < args.limit < 100:
        parser.error("Limit must be between 1 and 99")
    run(replay=args.operation == "replay", limit=args.limit)
