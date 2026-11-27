"""Synthetic workflow tests; none of these entries is a human chemical judgment."""
import csv
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from canonical_registry.substance_explorer.chemical_review.snapshot import Snapshot, ROOT, SEALED, DATA, read, sha, source_projection
from canonical_registry.substance_explorer.chemical_review.store import ReviewStore, checked_path
from canonical_registry.substance_explorer.chemical_review.ui import source_fields
from canonical_registry.substance_explorer.registry_search import Registry


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = Snapshot()
        (ROOT / "evaluation").mkdir(exist_ok=True)

    def setUp(self):
        self.temp = TemporaryDirectory(dir=ROOT / "evaluation")
        self.addCleanup(self.temp.cleanup)
        self.store = ReviewStore(self.snapshot, Path(self.temp.name) / "reviews.sqlite")
        self.case = next(c for c, s in self.snapshot.sources.items() if s["source_key"] == "CHEBI:17754")
        self.reviewer = "SYNTHETIC_TEST_ACTOR"

    def submit(self, **changes):
        payload = {"judgment": "UNABLE", "explanation": "Synthetic workflow exercise; no scientific judgment.", "prior_exposure": "No"}
        payload.update(changes)
        return self.store.append(self.case, self.reviewer, "SUBMIT", payload, self.store.state(self.case, self.reviewer)["head"])

    def test_immutable_membership_original_predictions_and_native_projection(self):
        self.assertEqual(len(self.snapshot.membership["Review set A"]), 176)
        self.assertEqual(len(self.snapshot.membership["Mixed source set"]), 1000)
        decisions = read(SEALED / "checkpoint_1000/decisions.json")
        expected = {k for k, v in decisions.items() if v["status"] == "RESOLVED_SUBSTANCE"}
        actual = {self.snapshot.source(c)["source_key"] for c in self.snapshot.membership["Review set A"]}
        self.assertEqual(actual, expected)
        for c in self.snapshot.membership["Mixed source set"]:
            source = self.snapshot.source(c)
            packet = read(SEALED / "packets" / (source["source_key"].replace(":", "_") + ".json"))
            self.assertEqual(source, source_projection(source["source_key"], packet))
            self.assertEqual(source["source_revision"], packet["source"]["revision"]["source_revision"])
            self.assertNotIn("translation", source["original"])
            self.assertNotIn("analysis", source)
            self.assertNotIn("evidence", source)
        predictions = read(DATA / "predictions.json")
        for c, row in predictions.items():
            self.assertEqual(row["decision"], decisions[self.snapshot.source(c)["source_key"]])
        self.assertEqual(sha(SEALED / "checkpoint_1000/decisions.json"), self.snapshot.manifest["prediction_version"])

    def test_required_chemical_display_boundaries(self):
        for key in ("CHEBI:17754", "CHEBI:17522", "CHEBI:35459", "CHEBI:89718", "CHEBI:17561", "CHEBI:32954", "CHEBI:31404"):
            with self.subTest(key=key):
                source = next(s for s in self.snapshot.sources.values() if s["source_key"] == key)
                fields, definitions, structures = source_fields(source)
                self.assertTrue(fields)
                native_definitions = [a['value'] for a in source['original']['record']['assertions'] if a['predicate'].endswith('IAO_0000115')]
                self.assertEqual(definitions, native_definitions)  # Missing definitions must stay missing.
                for value, kind, _ in structures:
                    self.assertTrue(any(f[1] == value for f in fields))
        empty = next(s for s in self.snapshot.sources.values() if not source_fields(s)[2])
        self.assertFalse(source_fields(empty)[2])
        alditol = next(s for s in self.snapshot.sources.values() if s["source_key"] == "CHEBI:17522")
        self.assertIn("(CH2O)n.C2H6O2", [f[1] for f in source_fields(alditol)[0]])

    def test_drafts_not_reference_and_reveal_guard(self):
        for action in ("REVEAL", "COMPARE"):
            with self.assertRaises(ValueError):
                self.store.append(self.case, self.reviewer, action, {}, 0)
        with self.assertRaises(ValueError):
            self.store.prediction(self.case, self.reviewer)
        state = self.store.append(self.case, self.reviewer, "DRAFT", {"structure": "[13CH4]", "judgment": None}, 0)
        self.assertEqual(state["status"], "DRAFT")
        self.assertFalse(state["submissions"])
        exported = json.loads(self.store.export([self.case], self.reviewer)[0])["records"][0]
        self.assertIsNone(exported["human_reference"])
        self.assertIsNone(exported["prediction"])
        with self.assertRaises(ValueError):
            self.store.append(self.case, self.reviewer, "REVEAL", {}, state["head"])
        restored = ReviewStore(self.snapshot, self.store.path)
        self.assertEqual(restored.state(self.case, self.reviewer)["current"]["structure"], "[13CH4]")

    def test_submit_reveal_compare_revision_restart_and_exports(self):
        state = self.submit()
        original = state["submissions"][0]
        self.assertIsNone(json.loads(self.store.export([self.case], self.reviewer)[0])["records"][0]["prediction"])
        state = self.store.append(self.case, self.reviewer, "REVEAL", {}, state["head"])
        prediction = self.store.prediction(self.case, self.reviewer)
        self.assertEqual(prediction["decision"]["source_record_id"], "CHEBI:17754")
        state = self.store.append(self.case, self.reviewer, "COMPARE", {"outcome": "UNCERTAIN", "observations": "Synthetic test", "status": "NEEDS_ADJUDICATION"}, state["head"])
        self.assertEqual(state["status"], "NEEDS_ADJUDICATION")
        with self.assertRaises(ValueError):
            self.submit()
        state = self.submit(revision_reason="Synthetic correction", explanation="Revised synthetic explanation")
        self.assertEqual(state["submissions"][0], original)
        self.assertEqual(state["submissions"][-1]["payload"]["review_provenance"], "POST_REVEAL_REVISION")
        self.assertIsNone(state["comparison"])
        self.assertEqual(ReviewStore(self.snapshot, self.store.path).state(self.case, self.reviewer), state)
        text, csv_text = self.store.export([self.case], self.reviewer)
        self.assertEqual((text, csv_text), self.store.export([self.case], self.reviewer))
        row = next(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(row["human_judgment"], "UNABLE")
        self.assertEqual(len(json.loads(row["review_history_json"])), 4)
        self.assertEqual(json.loads(text)["records"][0]["review"]["provenance"], "SYNTHETIC_UI_TEST")

    def test_exact_requires_whole_source_and_identity_evidence(self):
        for changes in ({}, {"structure": "O"}, {"structure": "O", "evidence_reference": "Source graph"}):
            with self.assertRaises(ValueError):
                self.submit(judgment="EXACT", **changes)
        state = self.submit(judgment="EXACT", structure="[2H]O[2H]", inchi="retained verbatim", chemical_form="isotope-specific", evidence_reference="SYNTHETIC ONLY", whole_source_correspondence=True)
        self.assertEqual(state["current"]["structure"], "[2H]O[2H]")
        self.assertEqual(state["current"]["inchi"], "retained verbatim")

    def test_concurrent_stale_head_and_append_only_history(self):
        other = ReviewStore(self.snapshot, self.store.path)
        self.submit()
        with self.assertRaisesRegex(ValueError, "another session"):
            other.append(self.case, self.reviewer, "DRAFT", {}, 0)
        with closing(sqlite3.connect(self.store.path)) as db:
            for sql in ("DELETE FROM review_event", "UPDATE review_event SET payload_json='{}'", "DELETE FROM review_record"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_simultaneous_saves_commit_only_one_revision(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        gate = Barrier(2)
        def write():
            store = ReviewStore(self.snapshot, self.store.path)
            gate.wait(timeout=10)
            try:
                store.append(self.case, self.reviewer, "DRAFT", {"explanation": "Synthetic concurrent draft"}, 0)
                return "COMMITTED"
            except ValueError as exc:
                self.assertIn("another session", str(exc))
                return "STALE"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: write(), range(2)))
        self.assertEqual(sorted(results), ["COMMITTED", "STALE"])
        self.assertEqual(len(self.store.state(self.case, self.reviewer)["events"]), 1)

    def test_readonly_registry_and_write_path_rejection(self):
        path = SEALED / "checkpoint_1000/substances.sqlite"
        before = sha(path)
        with closing(Registry(path).connect()) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM substance_identity")
        for target in (path, DATA / "sources.json", ROOT.parent / "registry_access.py"):
            with self.assertRaises(ValueError):
                ReviewStore(self.snapshot, target)
        fake = Path(self.temp.name) / "canonical.sqlite"
        with closing(sqlite3.connect(fake)) as db, db:
            db.execute("CREATE TABLE substance_identity(substance_id TEXT)")
        original = sha(fake)
        with self.assertRaises(ValueError):
            ReviewStore(self.snapshot, fake)
        self.assertEqual(original, sha(fake))
        # Windows sandbox denies hardlink creation; exercise the guarded filesystem metadata.
        from types import SimpleNamespace
        with patch.object(Path, 'stat', return_value=SimpleNamespace(st_mode=0o100600, st_nlink=2)):
            with self.assertRaisesRegex(ValueError, 'standalone'):
                checked_path(fake)
        self.assertEqual(before, sha(path))

    def test_frozen_snapshot_tamper_detection_without_changing_files(self):
        from canonical_registry.substance_explorer.chemical_review import snapshot
        original = snapshot.sha
        with patch.object(snapshot, "sha", side_effect=lambda p: "changed" if Path(p).name == "sources.json" else original(p)):
            with self.assertRaisesRegex(ValueError, "changed"):
                Snapshot()
        changed = Snapshot()
        changed.binding = "different-frozen-binding"
        self.submit()
        with self.assertRaisesRegex(ValueError, "different frozen"):
            ReviewStore(changed, self.store.path).state(self.case, self.reviewer)

    def test_existing_explorer_can_browse_the_evaluated_registry_readonly(self):
        path = SEALED / "checkpoint_1000/substances.sqlite"
        before = sha(path)
        with patch.dict(os.environ, {"SUBSTANCE_EXPLORER_DB": str(path)}):
            app = AppTest.from_file(str(ROOT.parent / "app.py"), default_timeout=45).run()
            app.text_input(key="substances-search").set_value("glycerol")
            next(b for b in app.button if b.label == "Search").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.radio(key="substances-records").value, "SUB_00000635")
        self.assertEqual(before, sha(path))

    def test_ui_blind_draft_submit_reveal_compare_export_and_navigation(self):
        app_path = ROOT.parent / "app.py"
        with patch.dict(os.environ, {"SUBSTANCE_REVIEW_DB": str(self.store.path)}):
            app = AppTest.from_file(str(app_path), default_timeout=45)
            app.session_state["registry_section"] = "Chemical Review"
            app.run()
            self.assertFalse(app.exception)
            app.text_input(key="chemical-reviewer").set_value(self.reviewer).run()
            self.assertEqual(next(s for s in app.selectbox if s.label == "Review queue").value, "Review set A")
            app.text_input(key="review-search").set_value("CHEBI:17754").run()
            self.assertFalse(app.exception)
            self.assertFalse(any("Reveal frozen" in b.label for b in app.button))
            self.assertEqual(next(r for r in app.radio if r.label == "Reference judgment").value, None)
            self.assertFalse(any("SUB_" in str(v.value) for v in app.markdown))
            next(b for b in app.button if b.label == "Submit reference").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any('Select a judgment' in e.value for e in app.error))
            self.assertEqual(self.store.state(self.case, self.reviewer)['head'], 0)
            next(t for t in app.text_area if t.label == "Evidence and source-correspondence explanation").set_value("Synthetic UI test; unable to judge.")
            next(b for b in app.button if b.label == "Save draft").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any("1 drafts" in c.value for c in app.caption))
            next(r for r in app.radio if r.label == "Reference judgment").set_value("UNABLE")
            next(r for r in app.radio if r.label.startswith("Had you seen")).set_value("No")
            next(b for b in app.button if b.label == "Submit reference").click().run()
            self.assertFalse(app.exception)
            next(b for b in app.button if b.label == "Reveal frozen resolver prediction").click().run()
            self.assertFalse(app.exception)
            next(r for r in app.radio if r.label == "Comparison to your submitted reference").set_value("UNCERTAIN")
            next(t for t in app.text_area if t.label == "Additional observations").set_value("Synthetic workflow only")
            next(b for b in app.button if b.label == "Save comparison").click().run()
            self.assertFalse(app.exception)
            next(b for b in app.button if b.label == "Prepare CSV and JSON exports").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(b.label == "Download JSON" for b in app.get("download_button")))
            app.text_input(key="review-search").set_value("").run()
            radio = next(r for r in app.radio if r.label == "Source records")
            old = radio.value
            radio.set_value(next(c for c in self.snapshot.membership["Review set A"] if c != old)).run()
            self.assertFalse(app.exception)
            self.assertFalse(any("Reveal frozen" in b.label for b in app.button))


if __name__ == "__main__":
    unittest.main()
