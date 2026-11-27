"""Synthetic retrieval scaling, kept distinct from real chemical validation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from time import perf_counter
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

def main():
 out=Path(__file__).resolve().parent/"evaluation/indexing_v1_final"
 out.mkdir(parents=True,exist_ok=True)
 derived_index.CACHE=out/"synthetic_sidecar.sqlite"
 bridge=Bridge();offline=OfflineEvidence();local=Resolver(bridge,offline,offline)
 _,incoming=MolecularInputAdapter().interpret(ChemicalInput("",smiles="CCO"),local,bridge)
 rows=[]
 try:
  for count in (1000,5000):
   path=out/f"synthetic_{count}.sqlite"
   if path.exists():raise FileExistsError(path)
   make_snapshot(path,["CBr"]*(count-2)+["CCO","OCC"])
   t=perf_counter()
   snapshot=RegistrySnapshot(path);loading=perf_counter()-t
   matcher=RegistryMatcher(snapshot,official_validator=bridge.official)
   results={}
   for strategy in ("exhaustive","indexed"):
    t=perf_counter();r=matcher.match(incoming.incoming,RetrievalPolicy(strategy=strategy))
    results[strategy]={"seconds":perf_counter()-t,"compared":r["uniqueness"]["compared"],"status":r["status"],"ids":r["supported_candidate_ids"],"complete":r["retrieval"]["search_complete"]}
   assert results["exhaustive"]["status"]==results["indexed"]["status"]=="MULTIPLE_CANONICAL_MATCHES"
   assert results["exhaustive"]["ids"]==results["indexed"]["ids"]
   assert results["indexed"]["compared"]==2
   rows.append({"synthetic_records":count,"loading_seconds":loading,"results":results})
   print(count,results,flush=True)
 finally:bridge.close()
 (out/"synthetic_results.json").write_text(json.dumps({"scope":"Synthetic duplicate-ID stress fixtures, not independent chemical accuracy","records":rows},indent=2)+"\n")
if __name__=="__main__":main()
