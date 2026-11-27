"""Verify actual pre-change bytes, including prior experiments and registries."""
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from .freeze import ROOT, read, write

AUTHORIZED = {'providers.py','stage_d/chebi_full/adapter.py','stage_d/adapters.py','stage_d/integration.py',
              'stage_c/referent_verification.py','stage_c/source_identity_safety.py',
              'CHEMICAL_IDENTITY_EVIDENCE_SUFFICIENCY_CONTRACT_V1.md','maintenance/IMPLEMENTATION_INDEX.md'}

def file_sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def main():
    from canonical_registry.authoritative_lookup.protection import DERIVED_CACHE
    before=read(ROOT/'data/prechange_integrity.json');base=ROOT.parents[1].resolve()
    changed={};approved={};cache_changes={};preserved=0
    for name,original in before.items():
        p=Path(name);current=file_sha(p) if p.exists() else None
        if current==original:preserved+=1;continue
        relative=p.resolve().relative_to(base).as_posix() if p.resolve().is_relative_to(base) else None
        row={'before':original,'after':current}
        if p.resolve()==Path(DERIVED_CACHE).resolve():
            # Existing Stage D protected() explicitly excludes this rebuildable
            # current index. Report its change; never restore or conceal it.
            with closing(sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                tables=[x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                valid=db.execute('PRAGMA integrity_check').fetchone()==('ok',) and 'substance_identity' not in tables
            if valid:cache_changes[name]={**row,'tables':tables,'integrity':'ok','canonical_registry':False}
            else:changed[name]={**row,'error':'DERIVED_CACHE_SCHEMA_OR_INTEGRITY_UNEXPECTED'}
        elif relative in AUTHORIZED:
            backup=ROOT/'baseline_code'/relative
            if not backup.exists() or file_sha(backup)!=original:
                changed[name]={**row,'error':'ORIGINAL_IMPLEMENTATION_BACKUP_MISSING_OR_DIFFERENT'}
            else:approved[name]=row
        else:changed[name]=row
    # The targeted pre-change implementation copies additionally cover modules
    # outside the historical experiment's path inventory.
    for relative,original in read(ROOT/'baseline_code/manifest.json').items():
        p=base/relative;backup=ROOT/'baseline_code'/relative
        if file_sha(backup)!=original:changed[str(p)]={'error':'ORIGINAL_BACKUP_CHANGED'};continue
        current=file_sha(p)
        if current!=original:
            if relative in AUTHORIZED:approved[str(p)]={'before':original,'after':current}
            else:changed[str(p)]={'before':original,'after':current}
    result={'pass':not changed,'baseline_paths':len(before),'unchanged_paths':preserved,
        'authorized_implementation_document_changes':approved,'unexpected_differences':changed,
        'reported_rebuildable_current_cache_changes':cache_changes,
        'originally_absent_paths_preserved':sum(v is None and not Path(k).exists() for k,v in before.items()),
        'production_registry_changes':0 if not changed else 'VERIFY_DIFFERENCES',
        'ontology_changed':False if not changed else 'VERIFY_DIFFERENCES',
        'historical_evaluation_artifacts_changed':False if not changed else 'VERIFY_DIFFERENCES',
        'method':'Compare current files to actual pre-task SHA256; preserve missing historical WAL files as absent; never reset data to an older release.'}
    write(ROOT/'evaluation/protected_integrity.json',result)
    print('PROTECTED_INTEGRITY',result['pass'],preserved,'approved',len(approved),'unexpected',len(changed))
    if changed:raise ValueError('AUTHORITATIVE_OR_HISTORICAL_BYTES_CHANGED')

if __name__=='__main__':main()
