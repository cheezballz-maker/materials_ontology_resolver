"""Reproducible exhaustive/indexed benchmark against the same frozen 560 identities."""
from contextlib import closing
import argparse
import cProfile
import json
from pathlib import Path
import pstats
import sqlite3
from statistics import median
from time import perf_counter

from canonical_registry.enrichment.development import DEFAULT_DB, file_digest
from canonical_registry.enrichment.workflow import ChemicalInput, Enrichment
from canonical_registry.enrichment.chemical_qualification import MolecularInputAdapter, QualificationError
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
from registry_matching_models import RetrievalPolicy
from providers import Bridge
from resolver import Resolver
from canonical_registry.substance_explorer.resolution_bridge import OfflineEvidence
import derived_index

HERE=Path(__file__).resolve().parent
CASES=[
 ("no-match-water", {"smiles":"O"}),
 ("existing-pyridine", {"smiles":"c1ccncc1"}),
 ("alternate-pyridine", {"smiles":"n1ccccc1"}),
 ("stereo-R", {"smiles":"CC[C@H](C)O"}),
 ("stereo-S", {"smiles":"CC[C@@H](C)O"}),
 ("open-stereo", {"smiles":"CCC(C)O"}),
 ("tautomer-enol", {"smiles":"Oc1ccccn1"}),
 ("tautomer-keto", {"smiles":"O=c1cccc[nH]1"}),
 ("neutral", {"smiles":"CN"}),
 ("charged", {"smiles":"C[NH3+]"}),
 ("isotope", {"smiles":"[13CH3]CO"}),
 ("components", {"smiles":"CO.O"}),
 ("unsupported-complex", {"smiles":"Cl[Pt](Cl)(N)N"}),
 ("invalid", {"smiles":"O trailing"}),
 ("conflict", {"name":"water","smiles":"CCO"}),
]

def percentile(values,q):
 return sorted(values)[min(len(values)-1,int(q*(len(values)-1)))]

def worker(strategy,out,tag=None):
 label=tag or strategy
 out.mkdir(parents=True,exist_ok=True)
 derived_index.CACHE=out/f"{strategy}_sidecar.sqlite"
 profile=cProfile.Profile();profile.enable()
 t=perf_counter();before=file_digest(DEFAULT_DB)
 bridge=Bridge();offline=OfflineEvidence();local=Resolver(bridge,offline,offline);adapter=MolecularInputAdapter()
 records=[]
 try:
  with closing(sqlite3.connect(DEFAULT_DB.resolve().as_uri()+"?mode=ro",uri=True)) as db:
   db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
   tload=perf_counter();snapshot=RegistrySnapshot.from_connection(db)
   loading=perf_counter()-tload
   matcher=RegistryMatcher(snapshot,official_validator=bridge.official)
   for phase in ("cold","warm-new-record","warm-replay"):
    for case,fields in CASES:
     item=ChemicalInput(**{"name":"",**fields,"source_system":"IndexBenchmark","source_record_id":case+("1" if phase!="cold" else "0")})
     timings={};started=perf_counter()
     try:
      ti=perf_counter();graph,qualified=adapter.interpret(item,local,bridge)
      timings["input_interpretation_and_validation"]=perf_counter()-ti
      result=matcher.match(qualified.incoming,RetrievalPolicy(strategy=strategy),timings=timings)
      row={"status":result["status"],"target":result["unique_matched_substance_id"],
           "supported":result["supported_candidate_ids"],"unresolved":result["unresolved_possible_candidate_ids"],
           "complete":result["retrieval"]["search_complete"],"admission":result["admission"]["admission_eligible"],
           "compared":result["uniqueness"]["compared"],"excluded":result["uniqueness"]["excluded_by_necessary_condition"],
           "fallback":result["retrieval"]["completeness_basis"]!="VALIDATED_CONSTITUTION_NECESSARY_CONDITION",
           "basis":result["retrieval"]["completeness_basis"]}
     except QualificationError as error:
      row={"status":error.status,"reasons":error.reasons,"complete":False,"admission":False,"target":None,"compared":0,"excluded":0,"fallback":False}
     row.update(case=case,phase=phase,seconds=perf_counter()-started,timings=timings)
     records.append(row)
     (out/f"{label}_progress.json").write_text(json.dumps(records,indent=2)+"\n")
     print(strategy,phase,case,row["status"],row["compared"],round(row["seconds"],3),flush=True)
   snapshot.assert_unchanged()
 finally:
  bridge.close()
 profile.disable();profile.dump_stats(str(out/f"{label}.prof"))
 stats=pstats.Stats(profile)
 categories={}
 for (filename,line,func),(cc,nc,tt,ct,callers) in stats.stats.items():
  if func in ("parse","describe","comparison_views","MolToInchi","MolToInchiKey","_features","compare_registry_candidate","safe_candidate","_build_entries"):
   key=filename.split("/")[-1].split("\\")[-1]+":"+func
   categories[key]={"calls":nc,"own_seconds":tt,"cumulative_seconds":ct}
 summaries={}
 for phase in ("cold","warm-new-record","warm-replay"):
  rows=[r for r in records if r["phase"]==phase];times=[r["seconds"] for r in rows]
  summaries[phase]={"median":median(times),"p95":percentile(times,.95),"max":max(times),
   "records_per_second":len(rows)/sum(times),"compared":sum(r["compared"] for r in rows),
   "fallbacks":sum(r["fallback"] for r in rows),"incomplete":sum(not r["complete"] and r["status"]=="MATCH_UNRESOLVED" for r in rows),"not_searched":sum(r["status"] in ("INVALID","CONFLICT") for r in rows)}
 data={"strategy":strategy,"registry_sha256":before,"unchanged":before==file_digest(DEFAULT_DB),
  "loading_seconds":loading,"snapshot_timings":snapshot.timings,"descriptor_cache":snapshot.descriptor_cache,
  "records":records,"summary":summaries,"profile":categories,
  "sidecar_bytes":derived_index.CACHE.stat().st_size,"elapsed":perf_counter()-t}
 (out/f"{label}.json").write_text(json.dumps(data,indent=2)+"\n")

def compare(out):
 baseline=json.loads((out/"exhaustive.json").read_text());indexed=json.loads((out/"indexed.json").read_text())
 differences=[]
 keys=("status","target","supported","unresolved","complete","admission","reasons")
 for a,b in zip(baseline["records"],indexed["records"],strict=True):
  if any(a.get(k)!=b.get(k) for k in keys):differences.append({"case":a["case"],"phase":a["phase"],"baseline":a,"indexed":b})
 data={"baseline":baseline,"indexed":indexed,"differential":{"cases":len(indexed["records"]),"disagreements":differences,"passed":not differences}}
 (out/"benchmark_results.json").write_text(json.dumps(data,indent=2)+"\n")
 assert not differences,differences

if __name__=="__main__":
 p=argparse.ArgumentParser();p.add_argument("mode",choices=("exhaustive","indexed","compare"));p.add_argument("--tag");p.add_argument("--output",type=Path,default=HERE/"evaluation/indexing_v1")
 args=p.parse_args()
 compare(args.output) if args.mode=="compare" else worker(args.mode,args.output,args.tag)
