"""Frozen qualification comparison and isolated exact-form transactions."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import json
from pathlib import Path
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.lookup import IdentityLookup, SourceReferent
from canonical_registry.authoritative_lookup.sources import cosing_input, file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, Evaluator, WHOLE, digest, structure_signature
from ..cohort import DATA
from ..compact_history import verify_history
from ..fixture import initialize, open_fixture, reader
from ..run import LOCAL_CACHE
from ..source_identity_safety import SourceIdentitySafety
from ..v3_authority import retained_source_input
from ..workflow import StageC
from . import evidence_expansion as expansion
from .correspondence_recovery import ROOT as PREVIOUS
from .cumulative import chemistry_gate, frozen, verify_checkpoint
from .positive_recovery import evidence_group
from .referent_safety import frozen_documents, historical, verify_protected
from .v4 import records
import derived_index


CAPTURE = DATA / "generalized_qualification" / "chebi_source_capture.json"
ROOT = CAPTURE.parent / "validated"
FIXTURE = ROOT / "fixture"
CACHE = LOCAL_CACHE.with_name("stage_c_generalized_qualification_validated.sqlite")


def protected_state():
    prior, concepts, _ = open_fixture(PREVIOUS / "fixture")
    paths = (prior.path, concepts.path, LOCAL_CACHE.with_name("stage_c_correspondence_recovery.sqlite"))
    checkpoint = read(PREVIOUS / "checkpoint.json")
    if [file_digest(p) for p in paths] != checkpoint["files"]:
        raise ValueError("Previous isolated fixture or index changed")
    return {"protected": verify_protected(), "historic_fixture": expansion.baseline()[2],
            "previous_fixture": checkpoint["files"]}


def work(rows, warehouse, bridge):
    for group, subset, candidates, phase, refs in expansion.groups(rows, warehouse):
        evaluator, authorities, gate, _ = evidence_group(
            phase, subset, candidates, bridge, review_refs=refs, generalized=True)
        yield group, subset, candidates, evaluator, authorities, gate


def pins():
    manifest, rows, warehouse = frozen()
    manifest["boundaries"] = list(manifest["boundaries"])
    manifest.update(previous_comparison=file_digest(PREVIOUS / "comparison.json"),
                    audit_code={p.name: file_digest(p) for p in (
                        Path(__file__).parent.parent / "form_assertion.py",
                        Path(__file__).parent.parent / "nomenclature_binding.py",
                        Path(__file__).parents[2] / "identity_sufficiency" / "contract.py",
                    )})
    return manifest, rows, warehouse


def compare():
    ROOT.mkdir(exist_ok=True)
    if (ROOT / "fixture").exists():
        raise FileExistsError("Working fixture already sealed")
    started = perf_counter()
    manifest, rows, warehouse = pins()
    old = {r["referent"]: r for r in read(PREVIOUS / "comparison.json")}
    protected = protected_state()
    result, counts = [], {}
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        controls = historical(frozen_documents()[0], bridge.opsin, publish=False)
        if any(not all(controls[k].values()) for k in ("positive_controls", "negative_controls")):
            raise ValueError("Historical form expectations changed")
        for group, subset, candidates, evaluator, authorities, gate in work(rows, warehouse, bridge):
            lookup = gate(IdentityLookup(evaluator, authorities), improved=True)
            counter = Counter()
            for row in subset:
                key = row["concept_id"]
                prior = old[key]
                if (row["revision"], group) != (prior["revision"], prior["group"]):
                    raise ValueError("Unmatched source revisions")
                source = retained_source_input(row, cosing_input(row))
                count, found = candidates.get(key, (0, []))
                decision, receipt, diagnostics = lookup.evaluate(source, found, count)
                before, after = prior["after"], expansion.decision_view(decision, receipt)
                delta = ("RETAINED" if before["exact"] else "GAINED") if after["exact"] else (
                    "WITHDRAWN" if before["exact"] else "WITHHELD")
                if delta == "RETAINED" and (structure_signature(before["graph"]) != structure_signature(after["graph"])
                                            or before["alias_eligible"] != after["alias_eligible"]):
                    raise ValueError(f"An exact graph or alias classification changed for {key}")
                compared = {"group": group, "referent": key, "designation": source.evidence.designation,
                            "revision": row["revision"], "before": before, "after": after, "delta": delta}
                if delta == "GAINED":
                    compared.update(receipt=receipt, diagnostics=diagnostics,
                                    source=source.evidence.source_reference, definition=source.definition)
                result.append(compared)
                counter[delta] += 1
            counts[group] = dict(counter)
            print(group, counts[group], flush=True)
    if len(result) != 2031 or protected_state() != protected:
        raise ValueError("Incomplete comparison or changed protected state")
    write(ROOT / "comparison.json", result)
    write(ROOT / "comparison_metrics.json", {"status_changes": counts, "controls": controls,
          "seconds": perf_counter() - started})
    write(ROOT / "comparison_seal.json", {"manifest": manifest, "protected": protected,
          "comparison": file_digest(ROOT / "comparison.json")})


def native_chebi(packet, row):
    """Compatibility for the pinned reviewed fixtures. General records use chebi_full."""
    from canonical_registry.stage_d.chebi_full.legacy import require_reviewed_fixture

    require_reviewed_fixture(packet, row)
    key = row["id"]
    url, designation, smiles = (row[k] for k in ("url", "designation", "smiles"))
    if url != f"https://www.ebi.ac.uk/chebi/{key}" or not row["last_modified"]:
        raise ValueError("Native ChEBI accession or revision is missing")
    graph = describe(smiles)
    if any(graph[k] != row[k] for k in ("inchi", "inchikey", "charge")):
        raise ValueError(f"Native ChEBI fields disagree for {key}")
    revision = digest([packet["retrieved_at"], row])
    source_ref = "ChEBI:" + key
    claims = [
        Claim("name", "NAME", designation, WHOLE, source_ref, "ChEBI", ("SOURCE_RECORD",),
              url, "ChEBI Name", revision),
        Claim("default-structure", "SMILES", smiles, WHOLE, source_ref, "ChEBI",
              ("STRUCTURE", "REFERENT", "COMPLETE_COMPOSITION"), url, "Default Structure", revision),
        Claim("standard-key", "INCHIKEY", row["inchikey"], WHOLE, source_ref, "ChEBI",
              ("STRUCTURE",), url, "InChIKey", revision),
    ]
    if form := row.get("whole_form"):
        claims.append(Claim("whole-form", "FORM_SPECIFICATION", json.dumps(form), WHOLE, source_ref, "ChEBI",
                            ("FORM", "REFERENT"), url, form["locator"], revision))
    evidence = Evidence(key, source_ref, revision, designation, tuple(claims))
    return SourceReferent(evidence, "ChEBI chemical entity", (designation,), "", {})


def execute(*, replay):
    started = perf_counter()
    manifest, rows, warehouse = pins()
    seal = read(ROOT / "comparison_seal.json")
    if manifest != seal["manifest"] or file_digest(ROOT / "comparison.json") != seal["comparison"]:
        raise ValueError("Qualification inputs changed")
    expected = {r["referent"]: r for r in read(ROOT / "comparison.json")}
    gains = {r["referent"] for r in expected.values() if r["delta"] == "GAINED"}
    review = read(ROOT / "gain_review.json")
    if review.keys() != gains or any(
        review[k]["inchikey"] != expected[k]["after"]["graph"]["inchikey"]
        or review[k]["revision"] != expected[k]["revision"] for k in gains
    ):
        raise ValueError("Every newly qualified source requires provisional graph and source review")
    named_controls = {"APOCYNIN", "BENZYLHEMIFORMAL", "PYRIDOXINE SALICYLATE", "CYSTEINE",
                      "CICLOPIROX OLAMINE", "SODIUM ACETATE", "SODIUM CHLORIDE", "CITRIC ACID", "MAGNESIUM SULFATE"}
    selection = {k for k, row in expected.items() if row["before"]["exact"] or row["after"]["exact"]
                 or row["group"] == "prior_likely_misses" or row["designation"] in named_controls}
    capture = CAPTURE
    packet = read(capture)
    native = [native_chebi(packet, row) for row in packet["records"]]
    pinned = {"selection": sorted(selection), "comparison": seal["comparison"],
              "native_capture": file_digest(capture), "gain_review": file_digest(ROOT / "gain_review.json"),
              "runner": file_digest(Path(__file__))}
    checkpoint = ROOT / "checkpoint.json"
    if replay:
        permit, concepts, meta = open_fixture(FIXTURE)
        if read(ROOT / "fixture_inputs.json") != pinned:
            raise ValueError("Execution inputs changed")
        if [file_digest(p) for p in (permit.path, concepts.path, CACHE)] != read(checkpoint)["files"]:
            raise ValueError("Sealed fixture state changed")
    else:
        if CACHE.exists():
            raise FileExistsError("Working index already exists")
        permit, concepts, meta = initialize(FIXTURE, manifest["pins"], compact=True)
        write(ROOT / "fixture_inputs.json", pinned)
    setup = perf_counter() - started

    def process(engine, source, found, count, *, expected_exact):
        result = engine.process(source, found, count)
        chemistry_gate(result, source)
        if replay and not result.get("checkpoint_replay"):
            raise ValueError("Replay entered a new transaction")
        if (result["status"] == "RESOLVED_SUBSTANCE") != expected_exact:
            # Keep evidence of a scientifically or technically withheld native
            # case; an unexpected commit for a CosIng control is always fatal.
            if source.evidence.referent in expected or result["status"] == "RESOLVED_SUBSTANCE":
                raise ValueError(f"Unexpected transaction outcome for {source.evidence.referent}")
        print(source.evidence.referent, result["status"], result["outcome"], flush=True)
        return result

    previous_cache = derived_index.CACHE
    derived_index.CACHE = CACHE
    sources = set()
    try:
        with ExitStack() as stack, rdBase.BlockLogs():
            bridge = _bridge(stack)
            evaluator = Evaluator(bridge.official)
            native_engine = StageC(permit, concepts, evaluator, {}, authority_digest=digest([pinned, "native ChEBI"]),
                                   lookup_adapter=lambda lookup: SourceIdentitySafety(
                                       lookup, evaluator, {}, form_gate=True, scope_documents=[]))
            for source in native:
                sources.add(source.evidence.source_reference)
                process(native_engine, source, [], 0, expected_exact=True)
            for group, subset, candidates, evaluator, authorities, gate in work(rows, warehouse, bridge):
                engine = StageC(permit, concepts, evaluator, authorities, authority_digest=digest([pinned, group]),
                                lookup_adapter=lambda lookup: gate(lookup, improved=True))
                for row in subset:
                    key = row["concept_id"]
                    if key not in selection:
                        continue
                    source = retained_source_input(row, cosing_input(row))
                    sources.add(source.evidence.source_reference)
                    count, found = candidates.get(key, (0, []))
                    process(engine, source, found, count, expected_exact=expected[key]["after"]["exact"])
    finally:
        derived_index.CACHE = previous_cache

    verify_checkpoint(permit, concepts, sources)
    substance, concept, decisions, aliases, canonical = records(FIXTURE)
    with closing(reader(substance)) as db, rdBase.BlockLogs():
        verify_history(db, meta["compaction"])
        signatures = {sid: structure_signature(describe(smiles)) for sid, smiles in db.execute(
            "SELECT substance_id,structure_value FROM substance_structure WHERE structure_type='SMILES'")}
        if len(set(signatures.values())) != len(signatures):
            raise ValueError("Duplicate canonical graphs")
        orphans = db.execute("SELECT count(*) FROM stage_c_exact_alias a LEFT JOIN stage_c_request r USING(source_key) "
                             "WHERE r.source_key IS NULL OR r.status!='RESOLVED_SUBSTANCE' "
                             "OR r.substance_id!=a.substance_id").fetchone()[0]
        if orphans:
            raise ValueError("Orphan exact alias")
    native_views, mapping_views = {}, []
    for row in decisions:
        key = row["referent"]
        actual_alias = aliases.get(row["source"])
        if key not in expected:
            native_views[key] = row
        if row["status"] == "RESOLVED_SUBSTANCE":
            graph = row["eligibility"]["specificity"]
            if signatures[row["target"]] != structure_signature(graph):
                raise ValueError("Stored mapping graph differs from qualified form")
            if key in expected and (structure_signature(graph) != structure_signature(expected[key]["after"]["graph"])
                                    or bool(actual_alias) != expected[key]["after"]["alias_eligible"]):
                raise ValueError("Expected exact graph or alias differs from the committed result")
            if actual_alias and actual_alias != row["designation"].strip():
                raise ValueError("Unexpected alias text")
            mapping_views.append({"referent": key, "designation": row["designation"], "revision": row["revision"],
                                  "graph": graph, "alias": actual_alias, "target": row["target"],
                                  "outcome": row["outcome"], "receipt": row["receipt"]})
    observed = {"files": [file_digest(p) for p in (substance, concept, CACHE)], "canonical": canonical,
                "decisions": digest(decisions), "aliases": digest(aliases)}
    if protected_state() != seal["protected"]:
        raise ValueError("Protected artifacts changed")
    if replay and read(checkpoint) != observed:
        raise ValueError("Replay altered sealed content")
    if not replay:
        write(ROOT / "native_decisions.json", native_views)
        write(ROOT / "fixture_mappings.json", mapping_views)
        write(checkpoint, observed)

    metrics = {"records": len(decisions), "exact": len(mapping_views), "aliases": len(aliases),
               "unresolved": len(decisions) - len(mapping_views),
               "outcomes": dict(Counter(r["outcome"] for r in mapping_views)),
               "native_outcomes": {k: r["outcome"] for k, r in native_views.items()},
               "duplicate_graphs": 0, "orphan_aliases": orphans, "foreign_key_violations": 0,
               "checkpoint_replays": len(decisions) if replay else 0,
               "elapsed_seconds": perf_counter() - started, "setup_seconds": setup}
    write(ROOT / ("replay.json" if replay else "fixture_metrics.json"), metrics)
    print(metrics, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("compare", "execute", "replay"))
    operation = parser.parse_args().operation
    if operation == "compare":
        compare()
    else:
        execute(replay=operation == "replay")


if __name__ == "__main__":
    main()
