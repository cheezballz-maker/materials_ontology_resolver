"""Atomic creation/reuse with live indexed duplicate exclusion and incremental cache updates."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from time import perf_counter
from canonical_registry.enrichment.development import open_development,DEFAULT_DB,file_digest
from canonical_registry.enrichment.workflow import ChemicalInput,Enrichment
from creation_transaction import CreationService
import derived_index

def main():
 root=Path(__file__).resolve().parents[1];out=root/"canonical_registry_matching/evaluation/indexing_v1_final"
 out.mkdir(parents=True,exist_ok=True)
 derived_index.CACHE=out/"transaction_sidecar.sqlite"
 directory=root/"enrichment/local/indexing_transactions_v1"
 permit,concepts=open_development(directory,create=True)
 protected={str(p):file_digest(p) for p in (DEFAULT_DB,root/"output/registry.sqlite")}
 records=[]
 with Enrichment(directory) as engine:
  item=ChemicalInput("water")
  hashes=[file_digest(permit.path),file_digest(concepts.path)]
  t=perf_counter();preview=engine.resolve(item);preview_time=perf_counter()-t
  assert hashes==[file_digest(permit.path),file_digest(concepts.path)]
  assert preview["commit_eligible"]
  def inventory():
   with closing(sqlite3.connect(derived_index.CACHE)) as db:
    return db.execute("SELECT kind,count(*) FROM derived WHERE engine=? GROUP BY kind",(derived_index.engine_version(),)).fetchall()
  before=inventory()
  t=perf_counter();created=engine.commit(item,preview);commit_time=perf_counter()-t
  after=inventory()
  assert created["outcome"]=="NEW_SUBSTANCE_CREATED"
  next_preview=engine.resolve(ChemicalInput("",smiles="O"))
  reused=engine.commit(ChemicalInput("",smiles="O"),next_preview)
  assert reused["committed_id"]==created["committed_id"]
  _,source=engine.input_adapter.interpret(ChemicalInput("",smiles="ClCCl"),engine.local,engine.bridge)
  def race(_):
   return CreationService(permit,engine.bridge.official).execute(source,"indexed-concurrent")
  with ThreadPoolExecutor(2) as pool:races=list(pool.map(race,range(2)))
  assert sorted(r["outcome"] for r in races)==["EXISTING_SUBSTANCE_REUSED","NEW_SUBSTANCE_CREATED"]
  _,source=engine.input_adapter.interpret(ChemicalInput("",smiles="CCN"),engine.local,engine.bridge)
  with closing(sqlite3.connect(permit.path)) as db:
   count_before=db.execute("SELECT count(*) FROM substance_identity").fetchone()[0]
  def fail(stage):
   if stage=="AFTER_IDENTITY_INSERTION":raise RuntimeError("ROLLBACK_CONTROL")
  try:
   CreationService(permit,engine.bridge.official).execute(source,"index-rollback",failure_injector=fail)
   raise AssertionError("Injection not reached")
  except RuntimeError:pass
 with closing(sqlite3.connect(permit.path)) as db:
  count=db.execute("SELECT count(*) FROM substance_identity").fetchone()[0]
  assert count==count_before
  integrity=db.execute("PRAGMA integrity_check").fetchall()
  fk=db.execute("PRAGMA foreign_key_check").fetchall()
  duplicate=db.execute("SELECT concept_id FROM concept_substance_association WHERE association_status='ACTIVE' GROUP BY concept_id HAVING count(*)>1").fetchall()
 final={str(p):file_digest(p) for p in (DEFAULT_DB,root/"output/registry.sqlite")}
 assert protected==final and integrity==[("ok",)] and not fk and not duplicate
 data={"preview_seconds":preview_time,"commit_seconds":commit_time,"preview":preview,"creation":created,"reuse":reused,"index_rows_before":before,"index_rows_after":after,"concurrency":[{"outcome":r["outcome"],"id":r["substance_id"]} for r in races],"rollback":True,"integrity":integrity,"foreign_keys":fk,"duplicate_active_associations":duplicate,"protected_before":protected,"protected_after":final,"canonical_records":count,"registry_path":str(permit.path)}
 (out/"transaction_results.json").write_text(json.dumps(data,indent=2)+"\n")
 print("Indexed creation, reuse, concurrent requests, rollback, and integrity passed",flush=True)
if __name__=="__main__":main()
