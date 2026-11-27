"""Attach measured component costs to each reviewed optimization."""
from .compare import load
from .baseline import ROOT
from .run import atomic

def main():
    data=load(ROOT/'performance_comparison.json')
    plans=load(ROOT/'optimization_plan.json')['changes'];applied=load(ROOT/'applied_optimizations.json')
    specs=[('RegistrySnapshot','registry_identity_adapter.py','_from_connection / _logical_digest / _read_rows','snapshot_database_read',
        'Canonical data was fetched for the logical digest and again for inventory construction.',
        'Reuse is limited to one construction under the identical connection/state; no cross-transaction inventory cache. Full and partial integrity/FK frequencies remain unchanged. The local projection/read clock increased in the full run; query elimination alone did not establish an isolated latency gain.'),
        ('DerivedIndex.get','derived_index.py','get','derived_cache_lookup',
        'Unchanged deterministic descriptor/constitution facts caused repeated SQLite reads and JSON processing.',
        'Bounded 32768-entry process memory tier; JSON copying/checksums still cost CPU. Memory contains derived facts, never canonical presence or admission.'),
        ('DerivedIndex.engine_version','derived_index.py','engine_version / _artifact_digest','derivation_version_fingerprint',
        'The complete implementation fingerprint reread source files on each cache/index opening.',
        'File metadata is a trusted immutable-deployment token, not tamper resistance against preserved metadata. Restart workers when code is replaced.'),
        ('ConstitutionIndex','constitution_index.py','__init__ / candidates','sql_bulk_mutation',
        'Identical snapshot rosters were deleted/reinserted and every historical snapshot roster accumulated.',
        'Keep two current-engine rosters only; older/mismatched sidecars fall back to the live partition. SQL clock includes other bulk mutations and is not an isolated ablation.'),
        ('RegistryRetriever','registry_candidate_retriever.py','__init__ / _chemical_routes / retrieve','candidate_index_construction',
        'Queries without a molecular graph eagerly constructed unused graph/formula route maps.',
        'Names and identifiers are still indexed; graph queries and uncertain cases retain full completeness accounting. Other changes also affect this construction clock.')]
    rows=[]
    for component,module,function,clock,bottleneck,limitation in specs:
        plan=next(p for p in plans if p['component']==component)
        measured={arm:data[arm]['stages'].get(clock,{}) for arm in ('original','optimized')}
        rows.append({**plan,'module':'canonical_registry_matching/'+module,'functions':function,'demonstrated_bottleneck':bottleneck,
            'measured_clock':clock,'measurements':measured,'limitations':limitation,
            'validation':['regressions/summary.json','failures/results.json','record_level_comparison.json','integrity_verification.json',
                'runs/original_full_1000/replay.json','runs/optimized_full_1000/replay.json']})
    atomic(ROOT/'implementation_records.json',{'changes':rows,'source_diffs':applied['modified_modules'],
        'attribution_limit':'Combined before/after intervention; stage and storage differences are measurements, not independent causal ablations.'})

if __name__=='__main__':main()
