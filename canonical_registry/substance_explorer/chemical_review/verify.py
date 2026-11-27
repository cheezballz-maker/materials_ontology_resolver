"""Read-only verification; outputs evidence only under the review evaluation folder."""
from contextlib import closing
import json
import sqlite3

from .snapshot import ROOT, SEALED, DATA, Snapshot, read, sha, source_projection, encoded
from .store import ReviewStore


def verify():
    from canonical_registry.authoritative_lookup.protection import DERIVED_CACHE
    from canonical_registry.stage_d.evaluate import protected as authoritative_state
    from canonical_registry.stage_d.chebi_full.reader import ARTIFACT, INDEX, Reader, SHA256
    from canonical_registry.stage_d.chebi_full.evaluate import DATA as PREVIOUS, CACHE as PREVIOUS_CACHE
    from canonical_registry.stage_c.fixture import open_fixture
    expected = read(SEALED / 'baseline.json')
    actual = authoritative_state()[0]  # Existing check preserves canonical inputs and prior Stage C.
    cache_changes = {k: {'before': expected['authoritative']['guards'].get(k), 'after': actual['guards'].get(k)}
                     for k in set(expected['authoritative']['guards']) | set(actual['guards'])
                     if expected['authoritative']['guards'].get(k) != actual['guards'].get(k)}
    if set(cache_changes) - {str(DERIVED_CACHE)}:
        raise ValueError('Protected canonical/source input changed')
    # The established protection contract explicitly permits regenerated DERIVED_CACHE.
    # Keep the strict historical verifier result separate; never repin or hide the difference.
    same_other_authoritative = ({k: v for k, v in actual.items() if k != 'guards'} ==
                               {k: v for k, v in expected['authoritative'].items() if k != 'guards'})
    old, concepts, _ = open_fixture(PREVIOUS / 'fixture')
    previous_ok = [sha(p) for p in (old.path, concepts.path, PREVIOUS_CACHE)] == expected['previous_full_fixture']
    history_ok = all(sha(path) == value for path, value in expected['history'].items())
    source_ok = sha(ARTIFACT) == SHA256 and sha(INDEX) == expected['index_sha256']
    with Reader() as reader:
        schema = [list(row) for row in reader.db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name')]
        index_ok = schema == expected['index_schema'] and reader.meta['release'] == '256' and reader.meta['artifact_sha256'] == SHA256
    protected = same_other_authoritative and previous_ok and history_ok and source_ok and index_ok
    if not protected:
        raise ValueError('Protected ontology, source index or historical fixture changed')
    snapshot = Snapshot()
    manifest = snapshot.manifest
    sealed = {
        "original_manifest": sha(SEALED / "manifest.json") == manifest["original_manifest_sha256"],
        "original_predictions": sha(SEALED / "checkpoint_1000/decisions.json") == manifest["prediction_version"],
        "archived_canonical_registry": sha(SEALED / "checkpoint_1000/substances.sqlite") == manifest["canonical_sha256"],
        "archived_concept_registry": sha(SEALED / "checkpoint_1000/concepts.sqlite") == read(SEALED / 'checkpoint_1000/summary.json')['backups']['concepts.sqlite'],
    }
    for key, expected in manifest["packet_sha256"].items():
        path = SEALED / "packets" / (key.replace(":", "_") + ".json")
        if sha(path) != expected:
            raise ValueError("Original source packet changed: " + key)
    projection_matches = all(source_projection(s["source_key"], read(SEALED / "packets" /
        (s["source_key"].replace(":", "_") + ".json"))) == s for s in snapshot.sources.values())
    predictions = read(DATA / "predictions.json")
    original = read(SEALED / "checkpoint_1000/decisions.json")
    prediction_matches = all(row["decision"] == original[snapshot.sources[c]["source_key"]] for c, row in predictions.items())
    expected = {k for k, v in original.items() if v["status"] == "RESOLVED_SUBSTANCE"}
    queue = {snapshot.sources[c]["source_key"] for c in snapshot.membership["Review set A"]}
    human = ReviewStore(snapshot)
    with human._readonly() as db:
        counts = {"review_records": db.execute("SELECT count(*) FROM review_record").fetchone()[0],
                  "submitted_references": db.execute("SELECT count(*) FROM review_event WHERE operation='SUBMIT'").fetchone()[0],
                  "events": db.execute("SELECT count(*) FROM review_event").fetchone()[0]}
        integrity = db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        fk = db.execute("PRAGMA foreign_key_check").fetchall()
        mismatches = db.execute("SELECT count(*) FROM review_record WHERE snapshot_binding<>?", (snapshot.binding,)).fetchone()[0]
    with closing(sqlite3.connect((SEALED / "checkpoint_1000/substances.sqlite").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        registry_count = db.execute("SELECT count(*) FROM substance_identity").fetchone()[0]
        target_matches = True
        for c in snapshot.membership["Review set A"]:
            row = predictions[c]
            identity = db.execute("SELECT substance_id,preferred_name,identity_status FROM substance_identity WHERE substance_id=?", (row["decision"]["substance_id"],)).fetchone()
            target_matches &= identity == tuple(row["canonical"][k] for k in ("substance_id", "preferred_name", "identity_status"))
    from canonical_registry.substance_explorer.registry_search import Registry
    registry = Registry(SEALED / "checkpoint_1000/substances.sqlite")
    target_matches &= all(predictions[c]['canonical'] == registry.detail(predictions[c]['decision']['substance_id'])
                          for c in snapshot.membership['Review set A'])
    result = {"protected_canonical_source_and_history_checks": protected,
              "strict_legacy_baseline_result": 'FAIL_DERIVED_CACHE_CHANGED' if cache_changes else 'PASS',
              "derived_cache_changes": cache_changes, "derived_cache_policy": 'Existing authoritative_lookup/protection.py permits regeneration; canonical inputs must match',
              "sealed_artifacts": sealed, "packet_hashes_verified": len(manifest["packet_sha256"]),
              "source_projections_match_original": projection_matches, "predictions_match_original": prediction_matches,
              "queue_exact_membership": queue == expected and len(queue) == 176,
              "frozen_canonical_targets_match": bool(target_matches), "frozen_substance_count": registry_count,
              "human_review_store": counts, "review_store_integrity": integrity, "foreign_key_violations": len(fk),
              "snapshot_binding_violations": mismatches, "snapshot_binding": snapshot.binding,
              "canonical_data_modified": False if protected and all(sealed.values()) else "VERIFICATION_FAILED",
              "task_1_scientific_review": "AWAITING_HUMAN_REVIEW", "tasks_2_and_3": "NOT_STARTED"}
    passed = protected and all(sealed.values()) and projection_matches and prediction_matches and result["queue_exact_membership"] and target_matches and integrity and not fk and not mismatches
    result["result"] = "PASS" if passed else "FAIL"
    path = ROOT / "evaluation/integrity_report.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    result = verify()
    print(encoded(result))
    if result["result"] != "PASS":
        raise SystemExit(1)
