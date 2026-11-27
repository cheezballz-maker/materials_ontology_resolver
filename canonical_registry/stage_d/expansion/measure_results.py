"""Measure audit storage and observed ID reuse on a completed or checkpointed prefix."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json

from canonical_registry.authoritative_lookup.sources import read, write
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.adapters import chebi, cosing, documented_cosing_source
from canonical_registry.stage_d.evaluate import COSING_TARGETS, sealed_inputs
from canonical_registry.stage_c.evaluation.evidence_expansion import RECOVERY
from .cohort import native
from .run import ROOT, EXACT


def analyze(size):
    specs = read(ROOT / f"phase_{size}_inputs.json")
    permit, _, _ = fixture.open_fixture(ROOT / "fixture")
    seen = defaultdict(list)
    counts = Counter()
    audit = Counter()
    natural = []
    journal = ROOT / "metrics"
    prefix = []
    for ordinal, spec in enumerate(specs, 1):
        path = journal / f"{ordinal:05}.json"
        if not path.exists():
            break
        prefix.append((ordinal, spec, path))
    with closing(fixture.reader(permit.path)) as db:
        _, rows, _, cyst = sealed_inputs()
        registered = {r["concept_id"]: r for r in read(RECOVERY / "fresh.json")}
        registered.update({r["concept_id"]: r for r in rows})

        db.execute("BEGIN")
        saved = {}
        for raw, value in db.execute("SELECT result_json,length(CAST(result_json AS BLOB)) FROM stage_c_request"):
            result = json.loads(raw)
            saved[result["source_concept_id"]] = (result, value)
        for ordinal, spec, path in prefix:
            key, domain = spec["key"], spec["domain"]
            if domain == "ChEBI":
                rec = (chebi({"retrieved_at": spec["retrieved_at"]}, spec["raw"])
                       if spec["stratum"] == "previous_form_or_overlap_control" else native(spec["raw"]))
            elif key in registered:
                rec = cosing(registered[key])
            else:
                rec = documented_cosing_source(cyst["registration"][0], cyst["reported_claims"])
            result, bytes_checkpoint = saved[rec.key.concept_id]
            if result["source_revision"] != rec.revision.source_revision:
                raise ValueError("Checkpoint revision does not match the frozen source")
            audit["checkpoint_logical_bytes"] += bytes_checkpoint
            audit["processing_journal_bytes"] += path.stat().st_size
            event, packed = db.execute(
                "SELECT length(CAST(e.decision_json AS BLOB)), "
                "COALESCE(length(a.compressed),0) FROM concept_resolution_event e "
                "LEFT JOIN resolution_audit_payload a ON a.sha256=json_extract(e.decision_json,'$.audit_sha256') "
                "WHERE e.event_id=?", (result["event_id"],)).fetchone()
            audit["creation_event_and_blob_bytes"] += event + packed
            audit["records_with_creation_audit"] += 1
            if result["status"] != EXACT:
                continue
            target = result["substance_id"]
            batch = (1 if ordinal <= 100 else 2, read(path)["batch"])
            previous = seen[target]
            counts["exact_records"] += 1
            if result["outcome"] == "EXISTING_SUBSTANCE_REUSED":
                if not previous:
                    counts["reuse_against_starting_registry"] += 1
                elif previous[0]["batch"] == batch:
                    counts["reuse_against_same_batch_record"] += 1
                else:
                    counts["reuse_against_earlier_batch_record"] += 1
                other = [r for r in previous if r["domain"] != domain]
                if other:
                    counts["cross_domain_reuse_events"] += 1
                    earlier = other[0]
                    pair = frozenset((key, earlier["key"]))
                    is_control = any(pair == frozenset((c, h)) for c, h in COSING_TARGETS.items())
                    counts["control_cross_domain_reuse" if is_control else "observed_noncontrol_cross_domain_reuse"] += 1
                    if not is_control:
                        natural.append({"substance_id": target, "source": key, "earlier_source": earlier["key"],
                                        "name": result["designation"], "batch": batch})
            previous.append({"key": key, "domain": domain, "batch": batch})
    write(ROOT / f"phase_{size}_storage_and_reuse.json", {"counts": dict(counts), "storage": dict(audit),
         "noncontrol_overlap": natural, "evaluated_against": "read-only database transaction and committed metrics prefix"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int)
    analyze(parser.parse_args().size)

