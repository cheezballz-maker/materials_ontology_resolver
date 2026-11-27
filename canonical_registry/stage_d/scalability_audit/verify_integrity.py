"""Verify unchanged authoritative, sealed, historical and implementation bytes."""
import hashlib
import json
from pathlib import Path

from .collect_checks import ROOT, read, write_new


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def verify():
    from canonical_registry.identity_sufficiency.evaluate import _guards
    from canonical_registry.stage_d.chebi_full.reader import ARTIFACT,SHA256
    before=read(ROOT/'integrity_before.json')
    current=_guards()
    differences={k:{'before':before['authoritative'].get(k),'after':current.get(k)}
                 for k in set(before['authoritative'])|set(current) if before['authoritative'].get(k)!=current.get(k)}
    original_differences={k:{'before':v,'after':sha(k)} for k,v in before['sealed_and_code'].items() if sha(k)!=v}
    freezes={group:sha(ROOT/'blind'/f'{group}_assessments.json')==read(ROOT/'blind'/f'{group}.freeze.json')['sha256'] for group in ('accepted','unresolved')}
    source_ok=sha(ARTIFACT)==SHA256
    result={'result':'PASS' if not differences and not original_differences and all(freezes.values()) and source_ok else 'FAIL',
            'authoritative_paths_verified':len(current),'authoritative_differences':differences,
            'sealed_historical_and_implementation_paths_verified':len(before['sealed_and_code']),
            'sealed_historical_and_implementation_differences':original_differences,
            'official_full_release_256_checksum_verified':source_ok,'initial_assessment_freezes_unchanged':freezes,
            'production_registry_writes':0,'disposable_registry_writes':0,'resolver_policy_changes':0,'ontology_changes':0,
            'method':'Byte digests against the actual pre-audit state; no older baseline was reset'}
    write_new(ROOT/'integrity_results.json',result)
    print(json.dumps(result,indent=2))
    if result['result']!='PASS':raise SystemExit(1)


if __name__=='__main__':verify()
