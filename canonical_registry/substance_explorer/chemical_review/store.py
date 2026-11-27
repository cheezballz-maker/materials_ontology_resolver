"""Append-only human review journal, isolated from all canonical registries."""
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3

from .snapshot import ROOT, COHORT, digest, encoded

JUDGMENTS = {
    "EXACT": "Exact chemical identity established",
    "BROAD_VARIABLE_MIXTURE": "Broad, variable or mixture referent",
    "INSUFFICIENT": "Insufficient evidence to establish exact identity",
    "CONFLICT": "Conflicting chemical evidence",
    "UNABLE": "Unable to judge",
}
STATUSES = ("NOT_REVIEWED", "DRAFT", "BLIND_REVIEW_SUBMITTED", "COMPARISON_COMPLETED",
            "NEEDS_ADJUDICATION", "FINALIZED")
SCHEMA = """
CREATE TABLE review_store_identity(marker TEXT PRIMARY KEY, provenance TEXT NOT NULL);
CREATE TABLE review_record(
 review_id TEXT PRIMARY KEY, cohort TEXT NOT NULL, case_id TEXT NOT NULL,
 source_system TEXT NOT NULL, source_record_id TEXT NOT NULL, source_revision TEXT NOT NULL,
 source_dataset_version TEXT NOT NULL, prediction_version TEXT NOT NULL,
 snapshot_binding TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(cohort,case_id,reviewer));
CREATE TABLE review_event(
 event_id INTEGER PRIMARY KEY AUTOINCREMENT, review_id TEXT NOT NULL REFERENCES review_record(review_id),
 operation TEXT NOT NULL CHECK(operation IN ('DRAFT','SUBMIT','REVEAL','COMPARE')),
 payload_json TEXT NOT NULL CHECK(json_valid(payload_json)), timestamp TEXT NOT NULL);
CREATE INDEX review_event_history ON review_event(review_id,event_id);
CREATE TRIGGER records_no_update BEFORE UPDATE ON review_record BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER records_no_delete BEFORE DELETE ON review_record BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER events_no_update BEFORE UPDATE ON review_event BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON review_event BEGIN SELECT RAISE(ABORT,'append only'); END;
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def checked_path(path):
    """Writable paths are confined to dedicated local/evaluation review directories."""
    raw = Path(path).absolute()
    resolved = raw.resolve()
    roots = [ROOT / "local", ROOT / "evaluation"]
    if not any(resolved.is_relative_to(root) and raw.is_relative_to(root) for root in roots):
        raise ValueError("Review writes require the dedicated chemical_review/local or evaluation directory")
    # Reject symlinks, junctions and hardlinks, including links within permitted roots.
    for part in (raw, *raw.parents):
        if part == ROOT.parent:
            break
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError("Linked review paths are forbidden")
    if raw.exists() and (not raw.is_file() or raw.stat().st_nlink != 1):
        raise ValueError("Review database must be a standalone regular file")
    return resolved


class ReviewStore:
    def __init__(self, snapshot, path=None):
        self.snapshot = snapshot
        self.path = checked_path(path or os.environ.get("SUBSTANCE_REVIEW_DB", ROOT / "local/reviews.sqlite"))
        self.provenance = "SYNTHETIC_UI_TEST" if self.path.is_relative_to(ROOT / "evaluation") else "HUMAN_SELF_REPORTED"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            with self._readonly() as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables != {"review_store_identity", "review_record", "review_event", "sqlite_sequence"}:
                    raise ValueError("This is not an isolated review store")
                if db.execute("SELECT marker,provenance FROM review_store_identity").fetchall() != [
                        ("CHEMICAL_REVIEW_ONLY_V1", self.provenance)]:
                    raise ValueError("Review store identity mismatch")
        else:
            # Exclusive file creation prevents accidentally initializing an existing registry.
            self.path.open("xb").close()
            with self._connection() as db:
                db.executescript("BEGIN IMMEDIATE;" + SCHEMA)
                db.execute("INSERT INTO review_store_identity VALUES (?,?)", ("CHEMICAL_REVIEW_ONLY_V1", self.provenance))
                db.commit()

    @contextmanager
    def _connection(self):
        checked_path(self.path)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _readonly(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        db.execute("PRAGMA query_only=ON")
        try:
            yield db
        finally:
            db.close()

    def record_id(self, case, reviewer):
        if case not in self.snapshot.sources or not reviewer.strip() or len(reviewer) > 120:
            raise ValueError("Choose a source record and enter a reviewer identifier (up to 120 characters)")
        return "REVIEW_" + digest([COHORT, case, reviewer.strip()])[:32]

    def state(self, case, reviewer, db=None):
        rid = self.record_id(case, reviewer)
        if db is None:
            with self._readonly() as conn:
                return self.state(case, reviewer, conn)
        binding = db.execute("SELECT snapshot_binding FROM review_record WHERE review_id=?", (rid,)).fetchone()
        if binding and binding[0] != self.snapshot.binding:
            raise ValueError("Review is bound to a different frozen snapshot")
        rows = db.execute("SELECT event_id,operation,payload_json,timestamp FROM review_event WHERE review_id=? ORDER BY event_id", (rid,))
        events = [{"event_id": r[0], "operation": r[1], "payload": json.loads(r[2]), "timestamp": r[3]} for r in rows]
        submissions = [e for e in events if e["operation"] == "SUBMIT"]
        revealed = any(e["operation"] == "REVEAL" for e in events)
        last = events[-1] if events else None
        status = "NOT_REVIEWED"
        if last:
            status = {"DRAFT": "DRAFT", "SUBMIT": "BLIND_REVIEW_SUBMITTED", "REVEAL": "BLIND_REVIEW_SUBMITTED",
                      "COMPARE": last["payload"].get("status", "COMPARISON_COMPLETED")}[last["operation"]]
        current = next((e["payload"] for e in reversed(events) if e["operation"] in {"DRAFT", "SUBMIT"}), {})
        comparison = last["payload"] if last and last["operation"] == "COMPARE" else None
        return {"review_id": rid, "head": last["event_id"] if last else 0, "status": status,
                "revealed": revealed, "current": current, "submissions": submissions, "events": events,
                "comparison": comparison, "provenance": self.provenance}

    def append(self, case, reviewer, operation, payload, expected_head):
        payload = json.loads(encoded(payload))
        if operation not in {"DRAFT", "SUBMIT", "REVEAL", "COMPARE"}:
            raise ValueError("Unknown review operation")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = self.state(case, reviewer, db)
                if state["head"] != expected_head:
                    raise ValueError("This review changed in another session. Reload before saving.")
                if operation == "DRAFT" and state["submissions"]:
                    raise ValueError("Submitted judgments require an explicit revision, not a draft overwrite")
                if operation == "SUBMIT":
                    if payload.get("judgment") not in JUDGMENTS or not payload.get("explanation", "").strip():
                        raise ValueError("Select a judgment and explain the evidence")
                    if payload.get("prior_exposure") not in {"No", "Yes", "Unsure"}:
                        raise ValueError("Record prior exposure to this resolver prediction")
                    if payload["judgment"] == "EXACT" and (not payload.get("whole_source_correspondence") or
                            not any(payload.get(k, "").strip() for k in ("structure", "inchi", "identity_reference")) or
                            not payload.get("evidence_reference", "").strip()):
                        raise ValueError("Exact review requires an identity, evidence reference and whole-source correspondence confirmation")
                    if state["submissions"] and not payload.get("revision_reason", "").strip():
                        raise ValueError("A correction requires a revision reason; earlier judgments are retained")
                    payload["review_provenance"] = ("POST_REVEAL_REVISION" if state["revealed"] else
                        "PRE_REVEAL_SELF_REPORTED" if payload["prior_exposure"] == "No" else "PRIOR_EXPOSURE_OR_UNCERTAIN")
                if operation == "REVEAL":
                    if not state["submissions"]:
                        raise ValueError("Submit a reference judgment before revealing predictions")
                    if state["revealed"]:
                        return state
                    payload = {"prediction_version": self.snapshot.manifest["prediction_version"]}
                if operation == "COMPARE":
                    if not state["revealed"] or not state["submissions"]:
                        raise ValueError("Submit and reveal before comparing")
                    if payload.get("outcome") not in {"AGREE", "DISAGREE", "UNCERTAIN"} or payload.get("status") not in STATUSES[3:]:
                        raise ValueError("Choose agreement, disagreement or uncertainty and a completion status")
                    if payload["outcome"] != "AGREE" and not payload.get("observations", "").strip():
                        raise ValueError("Explain the disagreement or uncertainty")
                    payload["reference_event_id"] = state["submissions"][-1]["event_id"]
                source = self.snapshot.source(case)
                db.execute("INSERT OR IGNORE INTO review_record VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                    state["review_id"], COHORT, case, source["source_identity"]["source_system"],
                    source["source_identity"]["source_record_id"], source["source_revision"], source["source_dataset_version"],
                    self.snapshot.manifest["prediction_version"], self.snapshot.binding, reviewer.strip(), now()))
                db.execute("INSERT INTO review_event(review_id,operation,payload_json,timestamp) VALUES (?,?,?,?)",
                           (state["review_id"], operation, encoded(payload), now()))
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.state(case, reviewer)

    def prediction(self, case, reviewer):
        if not self.state(case, reviewer)["revealed"]:
            raise ValueError("Prediction is hidden until submitted review and explicit reveal")
        return self.snapshot._prediction(case)

    def progress(self, cases, reviewer):
        counts = dict.fromkeys(STATUSES, 0)
        with self._readonly() as db:
            for case in cases:
                counts[self.state(case, reviewer, db)["status"]] += 1
        return counts

    def export(self, cases, reviewer):
        records = []
        for case in cases:
            source = self.snapshot.source(case)
            state = self.state(case, reviewer)
            records.append({"cohort": COHORT, "source": source,
                            "snapshot_binding": self.snapshot.binding, "prediction_version": self.snapshot.manifest["prediction_version"],
                            "reviewer": reviewer.strip(), "review": state,
                            "initial_human_reference": state["submissions"][0]["payload"] if state["submissions"] else None,
                            "human_reference": state["submissions"][-1]["payload"] if state["submissions"] else None,
                            "prediction": self.prediction(case, reviewer) if state["revealed"] else None,
                            "prediction_visibility": "REVEALED" if state["revealed"] else "HIDDEN"})
        output = io.StringIO(newline="")
        columns = ["source_key", "source_name", "source_revision", "review_id", "reviewer", "review_status", "provenance",
                   "human_judgment", "human_reference_json", "prediction_visibility", "prediction_json", "comparison_json", "source_evidence_json"]
        columns += ["cohort", "source_dataset_version", "prediction_version", "snapshot_binding", "review_history_json", "initial_human_reference_json"]
        writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for item in records:
            source, state = item["source"], item["review"]
            row = dict(zip(columns, [source["source_key"], source["name"], source["source_revision"], state["review_id"],
                item["reviewer"], state["status"], state["provenance"], (item["human_reference"] or {}).get("judgment", ""),
                encoded(item["human_reference"]), item["prediction_visibility"], encoded(item["prediction"]),
                encoded(state["comparison"]), encoded(source), COHORT, source["source_dataset_version"],
                self.snapshot.manifest["prediction_version"], self.snapshot.binding, encoded(state["events"]), encoded(item["initial_human_reference"])]))
            writer.writerow({k: "'" + str(v) if str(v).startswith(("=", "+", "-", "@")) else v for k, v in row.items()})
        return encoded({"schema": "chemical-review-export-v1", "records": records}) + "\n", output.getvalue()
