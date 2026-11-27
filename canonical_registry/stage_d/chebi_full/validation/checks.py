"""Check saved evidence, exact aliases and audit references without changing registries."""

from contextlib import closing
import json
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

from canonical_registry.authoritative_lookup.sources import read,write,file_digest
from canonical_registry.identity_sufficiency.contract import digest,structure_signature
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import DATA, CACHE, guards, inputs
from canonical_registry.stage_d.chebi_full.reader import Reader
from audit_payload import decode


def distribution(values):
    return {"median": median(values), "p95": quantiles(values,n=20,method="inclusive")[18],
            "sum": sum(values), "n": len(values)} if values else None


def run():
    spec,old,_,_,_,manifest=inputs()
    new=read(DATA/'decisions.json')
    sealed=read(DATA/'checkpoint.json')
    if digest(new)!=sealed['decisions'] or not read(DATA/'replay.json')['identical']:
        raise ValueError('Unsealed or unreproduced decisions')
    permit,concepts,meta=fixture.open_fixture(DATA/'fixture')
    if [file_digest(p) for p in (permit.path,concepts.path,CACHE)]!=sealed['files']:
        raise ValueError('Fixture changed before review')
    checks={'source_payload_hashes':0,'audit_events':0,'exact_alias_receipts':0,'candidate_only_exact_mappings':0,
            'ChEBI_aliases_promoted':0,'missing_or_unreviewed_changed_exact_decisions':0}
    with closing(fixture.reader(permit.path)) as db:
        for key,r in new.items():
            raw=db.execute('SELECT source_payload_hash,evidence_json FROM source_concept_revision WHERE revision_id=?',
                           (r['source_revision_id'],)).fetchone()
            document=json.loads(raw[1])
            if raw[0]!=digest(document['revision']['payload']):
                raise ValueError('Original source payload does not match its stored hash')
            checks['source_payload_hashes']+=1
            event,=db.execute('SELECT decision_json FROM concept_resolution_event WHERE event_id=?',(r['event_id'],)).fetchone()
            event=json.loads(decode(db,event))
            if event['association_receipt']!=r['association']:
                raise ValueError('Committed association does not match event audit')
            checks['audit_events']+=1
            if r['exact_alias']:
                if key.startswith('CHEBI:'):
                    checks['ChEBI_aliases_promoted']+=1
                if (not r['receipt'] or r['receipt']['supporting_source_evidence']['binding_value']!=r['exact_alias']):
                    raise ValueError('Unqualified exact alias')
                checks['exact_alias_receipts']+=1
            if key.startswith('CHEBI:'):
                packet=read(DATA/'packets'/f"{key.replace(':','_')}.json")
                analysis=packet['analysis']
                if r['status']=='RESOLVED_SUBSTANCE' and not analysis['binding']:
                    checks['candidate_only_exact_mappings']+=1
        if checks['ChEBI_aliases_promoted'] or checks['candidate_only_exact_mappings']:
            raise ValueError('ChEBI translation crossed correspondence or alias boundary')
    retrieval,relations=[],[]
    with Reader() as reader:
        for item in spec:
            if item['domain']!='ChEBI':
                continue
            for _ in range(3):
                tick=perf_counter();reader.lookup(item['key']);retrieval.append(perf_counter()-tick)
                tick=perf_counter()
                reader.lookup(item['key'],relationship_limit=1)
                relations.append(perf_counter()-tick)
    timings=[read(p) for p in sorted((DATA/'timings').glob('*.json'))]
    changes=read(DATA/'comparison.json')
    altered=[k for k,r in changes.items() if r['chemical_status_changed']]
    review=read(DATA/'changed_exact_review.json')
    if set(review)!=set(altered) or any(r['assessment'] not in {'SUPPORTED_GAIN','JUSTIFIED_ABSTENTION','SUPPORTED_REPRESENTATION_REVIEW'}
                                        or not r.get('evidence') for r in review.values()):
        raise ValueError('Every changed exact decision requires explicit source evidence review')
    for key in altered:
        if not key.startswith('CHEBI:'):
            raise ValueError('CosIng processing regression')
    before=read(DATA/'baseline.json')
    assert guards()==before['protected']
    write(DATA/'validation_results.json',{'counts':checks,'changed_exact_decisions':altered,'all_changes_reviewed':True,
          'protected_match':True,'expert_adjudication':False,'performance':{
          'lookup_64_edges':distribution(retrieval),'lookup_1_edge':distribution(relations),
          'source_translation':distribution([r['translation_seconds'] for r in timings]),
          'native_chebi_translation':distribution([r['translation_seconds'] for r in timings if r['domain']=='ChEBI']),
          'record_processing':distribution([r['process_seconds'] for r in timings]),
          'exact_transaction':distribution([r['transaction_seconds'] for r in timings if r['status']=='RESOLVED_SUBSTANCE']),
          'abstention_transaction':distribution([r['transaction_seconds'] for r in timings if r['status']!='RESOLVED_SUBSTANCE'])}})


if __name__=='__main__':
    run()
