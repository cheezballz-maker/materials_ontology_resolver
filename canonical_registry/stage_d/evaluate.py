"""Demonstrate qualified cross-domain reuse in one fresh disposable registry."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.protection import DERIVED_CACHE
from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator, digest, structure_signature
from canonical_registry.identity_sufficiency.evaluate import _guards
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.captures import inputs
from canonical_registry.stage_c.compact_history import verify_history
from canonical_registry.stage_c.evaluation.generalized_qualification import CAPTURE as PRIOR_CHEBI, ROOT as PRIOR_RUN
from canonical_registry.stage_c.evaluation.generalized_qualification import CACHE as PRIOR_CACHE, work
from canonical_registry.stage_c.evaluation.v5 import ROOT as V5, phase_path
from canonical_registry.stage_c.run import LOCAL_CACHE
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_c.workflow import StageC
from fixture_registry import registry_digest
from .adapters import chebi, cosing, documented_cosing_source
from .export import ONTOLOGY, export, source_iri
from .integration import CrossDomainIntegration
from .ontology_validation import validate
import derived_index


CAPTURE = Path(__file__).parent / "data" / "chebi_capture.json"
ROOT = CAPTURE.parent / "validated"
FIXTURE = ROOT / "fixture"
CACHE = LOCAL_CACHE.with_name("stage_d_cross_domain_validated.sqlite")
COSING_TARGETS = {
    "CIC_00016716": "CHEBI:52342",
    "CIC_00019456": "CHEBI:41237",
    "CIC_00018580": "CHEBI:30764",
}
HELD = {"CIC_00027621", "CIC_00026043", "CIC_00004069"}
FORM_CONTROLS = (("CHEBI:17561", "CHEBI:16375"), ("CHEBI:15366", "CHEBI:30089"),
                 ("CHEBI:15366", "CHEBI:32954"), ("CHEBI:30769", "CHEBI:31404"))


def protected():
    frozen = read(V5 / "freeze.json")
    actual = _guards()
    ontology = next(Path(p) for p in actual if Path(p).name == "substance_ontology.ttl")
    archived = ontology.with_name("substance_ontology.v0.7.0.ttl")
    before = frozen["protected"]
    # Only the explicitly versioned ontology may differ from the original
    # guards. The full prior byte sequence must remain independently available.
    frozen_style = dict(actual)
    frozen_style[str(ontology)] = file_digest(archived)
    if ({k: v for k, v in frozen_style.items() if k != str(DERIVED_CACHE)} !=
            {k: v for k, v in before.items() if k != str(DERIVED_CACHE)}):
        raise ValueError("Frozen authoritative inputs changed")
    history, concepts, _ = fixture.open_fixture(PRIOR_RUN / "fixture")
    files = [file_digest(p) for p in (history.path, concepts.path, PRIOR_CACHE)]
    if files != read(PRIOR_RUN / "checkpoint.json")["files"]:
        raise ValueError("Previous Stage C fixture changed")
    return {"guards": actual, "previous_fixture": files,
            "archived_ontology": file_digest(archived)}, ontology, archived, frozen["pins"]


def sealed_inputs():
    phases = {}
    for n in range(1, 4):
        path = phase_path(n) / "seal.json"
        for name, sha in read(path).items():
            if file_digest(V5 / name) != sha:
                raise ValueError("Captured Stage C phase evidence changed")
        phases[str(n)] = file_digest(path)
    _, warehouse, queries = inputs(V5, fresh_limit=2000)
    rows = read(V5 / "fresh.json")
    if len(rows) != 2000 or len({r["concept_id"] for r in rows}) != 2000:
        raise ValueError("Frozen Stage C cohort changed")
    cyst = V5.parent / "evidence_coverage_expansion/cysteine_source_audit.json"
    local = {str(p.name): file_digest(p) for p in Path(__file__).parent.glob("*.py")}
    seal = {"phases": phases, "queries": queries, "cohort": file_digest(V5 / "fresh.json"), "code": local,
            "cysteine": file_digest(cyst), "chebi": file_digest(CAPTURE),
            "prior_chebi": file_digest(PRIOR_CHEBI)}
    return seal, rows, warehouse, read(cyst)


def integrity(permit, concepts, meta, results):
    with closing(fixture.reader(permit.path)) as db, closing(fixture.reader(concepts.path)) as concept_db, rdBase.BlockLogs():
        for connection in (db, concept_db):
            if (connection.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                    or connection.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError("Fixture integrity check failed")
        verify_history(db, meta["compaction"])
        graphs = [structure_signature(describe(smiles)) for smiles, in db.execute(
            "SELECT structure_value FROM substance_structure WHERE structure_type='SMILES'")]
        checks = {
            "duplicate_canonical_graphs": len(graphs) - len(set(graphs)),
            "duplicate_active_source_associations": db.execute(
                "SELECT count(*) FROM (SELECT concept_id FROM current_exact_association GROUP BY concept_id HAVING count(*)>1)"
            ).fetchone()[0],
            "orphan_aliases": db.execute(
                "SELECT count(*) FROM stage_c_exact_alias a LEFT JOIN substance_alias b USING(substance_id,alias) "
                "WHERE b.alias IS NULL").fetchone()[0],
        }
        if any(checks.values()):
            raise ValueError(f"Registry integrity checks failed: {checks}")
        ids = [r["source_concept_id"] for r in results]
        rdf = export(db, ids)
        for row in results:
            concept_id = row["source_concept_id"]
            if db.execute("SELECT 1 FROM source_concept_revision WHERE concept_id=? AND revision_id=?",
                          (concept_id, row["source_revision_id"])).fetchone() is None:
                raise ValueError("Missing source registration or revision")
            if db.execute("SELECT 1 FROM concept_resolution_event WHERE event_id=? AND concept_id=? AND source_revision_id=?",
                          (row["event_id"], concept_id, row["source_revision_id"])).fetchone() is None:
                raise ValueError("Missing audit for source revision")
            mapped = list(rdf.objects(source_iri(concept_id), ONTOLOGY.mapsToSubstance))
            if bool(mapped) != (row["status"] == "RESOLVED_SUBSTANCE"):
                raise ValueError("Unconfirmed mapping in RDF")
        return checks, registry_digest(db), rdf


def run(*, replay=False):
    start = perf_counter()
    before, ontology, archive, pins = protected()
    inputs_seal, rows, warehouse, cyst = sealed_inputs()
    seal = {"protected": before, "inputs": inputs_seal}
    if replay:
        if seal != read(ROOT / "input_seal.json"):
            raise ValueError("Stage D input seal changed")
        permit, concepts, meta = fixture.open_fixture(FIXTURE)
    else:
        if CACHE.exists():
            raise FileExistsError("Stage D cache already exists")
        ROOT.mkdir(exist_ok=True)
        validate(ontology, archive)
        permit, concepts, meta = fixture.initialize(FIXTURE, pins, compact=True)
        write(ROOT / "input_seal.json", seal)
    paths = (permit.path, concepts.path, CACHE)
    if replay and [file_digest(p) for p in paths] != read(ROOT / "checkpoint.json")["files"]:
        raise ValueError("Stage D fixture changed before replay")
    cache = derived_index.CACHE
    derived_index.CACHE = CACHE
    results, cos_results, chebi_results = [], {}, {}

    def process(engine, record, found=(), count=None):
        row = engine.process(record, found, count)
        if bool(row.pop("checkpoint_replay", False)) != replay:
            raise ValueError("Checkpoint behavior disagrees with run mode")
        if row["status"] == "RESOLVED_SUBSTANCE" and (
            not row["search_complete"] or not row["current_mapping"] or row["admission"] != "AUTO_ACCEPT"
        ):
            raise ValueError("Exact result lacks complete committed admission")
        results.append(row)
        print(row["source_system"], row["designation"], row["outcome"], row["substance_id"], flush=True)
        return row

    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            bridge = _bridge(stack)
            for group, subset, candidates, evaluator, authorities, gate in work(rows, warehouse, bridge):
                stage_c = StageC(permit, concepts, evaluator, authorities,
                                 lookup_adapter=lambda lookup: gate(lookup, improved=True))
                engine = CrossDomainIntegration(stage_c, evidence_version=digest([inputs_seal, group]))
                for row in subset:
                    tag = row["concept_id"]
                    if tag in COSING_TARGETS or tag in HELD:
                        count, found = candidates.get(tag, (0, []))
                        cos_results[tag] = process(engine, cosing(row), found, count)
            evaluator = Evaluator(bridge.official)
            stage_c = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda lookup: SourceIdentitySafety(
                lookup, evaluator, {}, form_gate=True, scope_documents=[]))
            engine = CrossDomainIntegration(stage_c, evidence_version=digest([inputs_seal, "native"]))
            (cysteine,) = cyst["registration"]
            cos_results[cysteine["concept"]] = process(
                engine, documented_cosing_source(cysteine, cyst["reported_claims"]))
            for capture in (read(CAPTURE), read(PRIOR_CHEBI)):
                for row in capture["records"]:
                    chebi_results[row["id"]] = process(engine, chebi(capture, row))
    finally:
        derived_index.CACHE = cache

    pairs = []
    for cic, chebi_id in COSING_TARGETS.items():
        a, b = cos_results[cic], chebi_results[chebi_id]
        if (not a["substance_id"] or a["substance_id"] != b["substance_id"]
                or a["source_concept_id"] == b["source_concept_id"]
                or b["outcome"] != "EXISTING_SUBSTANCE_REUSED" or b["exact_alias"]
                or structure_signature(a["qualification"]["specificity"]) !=
                structure_signature(b["qualification"]["specificity"])):
            raise ValueError(f"Cross-domain proof failed for {cic} and {chebi_id}")
        pairs.append({"cosing": cic, "chebi": chebi_id, "substance": a["substance_id"],
                      "source_concepts": [a["source_concept_id"], b["source_concept_id"]]})
    for a, b in FORM_CONTROLS:
        targets = [chebi_results[k]["substance_id"] for k in (a, b)]
        if not all(targets) or targets[0] == targets[1]:
            raise ValueError(f"Chemical forms were not independently admitted: {a}, {b}")
    for row in [*(cos_results[k] for k in HELD | {cysteine["concept"]}), chebi_results["CHEBI:15356"]]:
        if row["status"] != "UNRESOLVED" or row["exact_alias"]:
            raise ValueError("Ambiguous source has an exact association or alias")
    checks, canonical, graph = integrity(permit, concepts, meta, results)
    checkpoint = {"files": [file_digest(p) for p in paths], "canonical": canonical, "decisions": digest(results),
                  "triples": digest(sorted([str(a), str(b), str(c)] for a, b, c in graph))}
    if protected()[0] != before:
        raise ValueError("Protected inputs changed during Stage D")
    summary = {"counts": {name: dict(Counter(r["status"] for r in subset.values()))
                         for name, subset in (("CosIng", cos_results), ("ChEBI", chebi_results))},
               "outcomes": dict(Counter(r["outcome"] for r in results)), "cross_domain_pairs": pairs,
               "exact_aliases": sum(bool(r["exact_alias"]) for r in results), "integrity": checks,
               "seconds": perf_counter() - start}
    if replay:
        if checkpoint != read(ROOT / "checkpoint.json"):
            raise ValueError("Replay did not preserve the complete result")
    else:
        write(ROOT / "checkpoint.json", checkpoint)
        write(ROOT / "decisions.json", {"cosing": cos_results, "chebi": chebi_results})
        write(ROOT / "ontology_validation.json", validate(ontology, archive))
        graph.serialize(destination=ROOT / "current_mappings.ttl", format="turtle")
    write(ROOT / ("replay.json" if replay else "execution_summary.json"), summary)
    print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("execute", "replay"))
    run(replay=parser.parse_args().operation == "replay")
