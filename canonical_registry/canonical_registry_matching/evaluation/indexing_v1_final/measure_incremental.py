"""Measure one disposable synthetic insertion; never opens a canonical registry."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
sys.path[:0] = [str(ROOT.parent), str(ROOT / "canonical_registry_matching")]
import bootstrap
from canonical_registry.substance_explorer.tests.test_explorer import make_snapshot
from registry_identity_adapter import RegistrySnapshot
from constitution_index import ConstitutionIndex
import derived_index

path = OUT / "incremental_1000.sqlite"
if path.exists():
    raise FileExistsError(path)
derived_index.CACHE = OUT / "incremental_sidecar.sqlite"
make_snapshot(path, ["CBr"] * 1000)
started = perf_counter()
snapshot = RegistrySnapshot(path)
initial_snapshot = perf_counter() - started
started = perf_counter()
index = ConstitutionIndex(snapshot)
initial_index = perf_counter() - started
with closing(sqlite3.connect(path)) as db, db:
    db.execute("INSERT INTO substance_identity VALUES(?,?,?)", ("SUB_00001001", "ethanol", "ACCEPTED"))
    db.execute("INSERT INTO substance_structure VALUES(?,?,?)", ("SUB_00001001", "SMILES", "CCO"))
started = perf_counter()
snapshot = RegistrySnapshot(path)
update_snapshot = perf_counter() - started
started = perf_counter()
index = ConstitutionIndex(snapshot)
update_index = perf_counter() - started
assert len(snapshot.entries) == len(index.safe) == 1001
assert index.cache_statistics == {"hits": 1000, "misses": 1}
result = {
    "scope": "Synthetic repeated-graph inventory, one actual disposable insertion; not independent chemical accuracy",
    "initial_records": 1000, "updated_records": 1001,
    "initial_snapshot_seconds": initial_snapshot, "initial_index_seconds": initial_index,
    "update_snapshot_seconds": update_snapshot, "update_index_seconds": update_index,
    "descriptor_cache": snapshot.descriptor_cache, "candidate_cache": index.cache_statistics,
    "sidecar_bytes": derived_index.CACHE.stat().st_size, "engine": derived_index.engine_version(),
}
(OUT / "incremental_results.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
