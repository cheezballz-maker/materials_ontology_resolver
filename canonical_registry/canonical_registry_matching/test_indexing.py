"""Differential and cache safety controls against the retained authoritative matcher."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
import uuid
from unittest.mock import patch
from canonical_registry.enrichment.development import open_development
from canonical_registry.enrichment.workflow import ChemicalInput
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter
from canonical_registry.substance_explorer.tests.test_explorer import make_snapshot
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from providers import Bridge
from resolver import Resolver
from canonical_registry.substance_explorer.resolution_bridge import OfflineEvidence
import derived_index

class IndexingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge=Bridge();offline=OfflineEvidence()
        cls.local=Resolver(cls.bridge,offline,offline);cls.adapter=MolecularInputAdapter()
    @classmethod
    def tearDownClass(cls):cls.bridge.close()

    def setUp(self):
        self.directory=Path("canonical_registry/enrichment/local")/("index_test_"+uuid.uuid4().hex)
        self.directory.mkdir()
        self.cache=self.directory/"index.sqlite"
        self.override=patch.object(derived_index,"CACHE",self.cache);self.override.start()
        self.path=self.directory/"registry.sqlite"

    def tearDown(self):
        self.override.stop()
        for path in self.directory.iterdir():path.unlink()
        self.directory.rmdir()

    def snapshot(self,graphs):
        make_snapshot(self.path,graphs)
        return RegistrySnapshot(self.path)

    def incoming(self,graph):
        return self.adapter.interpret(ChemicalInput("",smiles=graph),self.local,self.bridge)[1].incoming

    def pair(self,snapshot,graph):
        incoming=self.incoming(graph)
        matcher=RegistryMatcher(snapshot,official_validator=self.bridge.official)
        base=matcher.match(incoming,RetrievalPolicy(strategy="exhaustive"))
        fast=matcher.match(incoming,RetrievalPolicy(strategy="indexed"))
        for key in ("status","unique_matched_substance_id","supported_candidate_ids","unresolved_possible_candidate_ids"):
            self.assertEqual(base[key],fast[key],(graph,key))
        self.assertEqual(base["admission"]["admission_eligible"],fast["admission"]["admission_eligible"])
        self.assertEqual(base["retrieval"]["search_complete"],fast["retrieval"]["search_complete"])
        self.assertEqual(fast["uniqueness"]["accounted_records"],len(snapshot.entries))
        return base,fast

    def test_chemical_boundaries_and_alternative_serializations(self):
        graphs=["CCO","C[C@H](O)F","C[C@@H](O)F","CN","C[NH3+]","[13CH3]CO",
                "CO.O","Oc1ccccn1","O=c1cccc[nH]1","[H][H]"]
        snapshot=self.snapshot(graphs)
        for graph in [*graphs,"OCC","CCC","[2H]C([H])([H])O","[H].[H]"]:
            with self.subTest(graph=graph):self.pair(snapshot,graph)

    def test_fast_complete_no_match_and_duplicate_budget(self):
        snapshot=self.snapshot(["CCO","CBr","CCC"])
        base,fast=self.pair(snapshot,"O")
        self.assertEqual(fast["status"],"NO_MATCH_IN_SEARCHED_REGISTRY")
        self.assertEqual(fast["uniqueness"]["compared"],0)
        self.assertEqual(base["uniqueness"]["compared"],3)
        self.path.unlink()
        snapshot=self.snapshot(["CCO","OCC"])
        result=RegistryMatcher(snapshot,official_validator=self.bridge.official).match(self.incoming("CCO"),RetrievalPolicy(max_candidates=1))
        self.assertFalse(result["retrieval"]["search_complete"])
        self.assertEqual(result["status"],"MATCH_UNRESOLVED")

    def test_unresolved_registry_candidate_is_never_filtered(self):
        snapshot=self.snapshot(["CCO",None])
        _,fast=self.pair(snapshot,"CBr")
        self.assertEqual(fast["status"],"MATCH_UNRESOLVED")
        self.assertEqual(fast["uniqueness"]["compared"],1)
        self.assertTrue(fast["unresolved_possible_candidate_ids"])

    def test_incomplete_source_uses_exhaustive_fallback(self):
        snapshot=self.snapshot(["CCO","CC(C)O","CCC(C)O"])
        _,fast=self.pair(snapshot,"CCC(C)O")
        self.assertEqual(fast["uniqueness"]["compared"],3)
        self.assertIn("FALLBACK",fast["retrieval"]["completeness_basis"])

    def test_corrupt_sidecar_rebuilds(self):
        snapshot=self.snapshot(["CCO","CBr"])
        self.pair(snapshot,"OCC")
        with closing(sqlite3.connect(self.cache)) as db, db:
            db.execute("UPDATE derived SET payload='{}'")
        # Rebuild from current graph facts even when the index already has rows.
        snapshot=RegistrySnapshot(self.path)
        _,fast=self.pair(snapshot,"CCO")
        self.assertEqual(fast["status"],"UNIQUE_CANONICAL_MATCH")

    def test_stale_registry_cannot_authorize_absence(self):
        snapshot=self.snapshot(["CCO"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE substance_structure SET structure_value='CBr' WHERE structure_type='SMILES'")
        with self.assertRaisesRegex(RuntimeError,"SNAPSHOT_CHANGED"):
            RegistryMatcher(snapshot,official_validator=self.bridge.official).match(self.incoming("CBr"))
        fresh=RegistrySnapshot(self.path)
        result=RegistryMatcher(fresh,official_validator=self.bridge.official).match(self.incoming("CBr"))
        self.assertEqual(result["status"],"UNIQUE_CANONICAL_MATCH")
        from chemistry import describe
        with closing(sqlite3.connect(self.path)) as db, db:
            sid=db.execute("SELECT substance_id FROM substance_identity").fetchone()[0]
            db.execute("INSERT INTO substance_identifier VALUES(?,?,?)",(sid,"InChIKey",describe("CCO")["inchikey"]))
        fresh=RegistrySnapshot(self.path)
        self.assertEqual(RegistryMatcher(fresh,official_validator=self.bridge.official).match(self.incoming("CBr"))["status"],"MATCH_UNRESOLVED")

    def test_versioned_index_cannot_reuse_old_derivation(self):
        snapshot=self.snapshot(["CCO","CBr"])
        self.pair(snapshot,"CCO")
        with patch.object(derived_index,"VERSION","test-next-engine"):
            _,fast=self.pair(snapshot,"CCO")
            self.assertEqual(fast["status"],"UNIQUE_CANONICAL_MATCH")
        with closing(sqlite3.connect(self.cache)) as db, db:
            self.assertGreater(db.execute("SELECT count(DISTINCT engine) FROM derived").fetchone()[0],1)

    def test_cached_roster_cannot_hide_a_live_candidate(self):
        snapshot=self.snapshot(["CCO","CBr"])
        incoming=self.incoming("CCO")
        matcher=RegistryMatcher(snapshot,official_validator=self.bridge.official)
        before=matcher.match(incoming)
        with closing(sqlite3.connect(self.cache)) as db, db:
            db.execute("UPDATE chemical_candidate_key SET signature='corrupt-roster'")
        after=matcher.match(incoming)
        self.assertEqual(before["unique_matched_substance_id"],after["unique_matched_substance_id"])
        self.assertEqual(after["status"],"UNIQUE_CANONICAL_MATCH")

    def test_transaction_schema_change_and_end_invalidate_snapshot(self):
        self.snapshot(["CCO"])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            snapshot=RegistrySnapshot.from_connection(db)
            snapshot.assert_unchanged()
            db.execute("""CREATE TEMP VIEW substance_structure AS SELECT substance_id,
                       structure_type, 'CBr' AS structure_value FROM main.substance_structure""")
            with self.assertRaisesRegex(RuntimeError,"SNAPSHOT_CHANGED"):
                snapshot.assert_unchanged()
            db.rollback()
            with self.assertRaisesRegex(RuntimeError,"TRANSACTION_ENDED"):
                snapshot.assert_unchanged()

    def test_creation_retry_survives_index_strategy_and_matcher_version(self):
        self.snapshot(["CCO","CBr"])
        from creation_authorization import create_creation_fixture
        from creation_transaction import CreationService
        permit=create_creation_fixture(self.path)
        try:
            normalized=self.adapter.interpret(ChemicalInput("",smiles="O"),self.local,self.bridge)[1]
            service=CreationService(permit,self.bridge.official)
            first=service.execute(normalized,"same-evidence",retrieval_policy=RetrievalPolicy(strategy="exhaustive"))
            replay=service.execute(normalized,"same-evidence",retrieval_policy=RetrievalPolicy(strategy="indexed"))
            self.assertEqual(replay["outcome"],"EXISTING_SUBSTANCE_REUSED")
            with patch("creation_transaction.version",return_value="next-index-version"), patch("transactional_association.version",return_value="next-index-version"):
                upgraded=service.execute(normalized,"same-evidence")
            self.assertEqual(upgraded["outcome"],"EXISTING_SUBSTANCE_REUSED")
            self.assertEqual(first["substance_id"],upgraded["substance_id"])
        finally:
            permit.path.unlink()

    def test_restarted_read_transaction_cannot_reuse_changed_inventory(self):
        self.snapshot(["CCO"])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            snapshot=RegistrySnapshot.from_connection(db)
            db.rollback()
            with closing(sqlite3.connect(self.path)) as writer, writer:
                writer.execute("UPDATE substance_structure SET structure_value='CBr' WHERE structure_type='SMILES'")
            db.execute("BEGIN")
            with self.assertRaisesRegex(RuntimeError,"SNAPSHOT_CHANGED"):
                snapshot.assert_unchanged()
