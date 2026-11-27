"""Full saved-name comparison and independent numbered-parent controls."""
from collections import Counter
from contextlib import ExitStack
import csv
import json
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET
from rdkit import Chem, rdBase

from canonical_registry.providers import Bridge
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import structure_signature
from .freeze import ROOT, AUDIT, read, write, sha

FORK = ROOT/'opsin_fork'
NEW_JAR = FORK/'opsin-cli/target/opsin-cli-3.0-SNAPSHOT-jar-with-dependencies.jar'

def reference_graph(template, modifications):
    """Independent transformations on IUPAC-numbered reference, never parser output."""
    m=Chem.MolFromSmiles(template['value']); labels=template['labels'].split('/')
    rw=Chem.RWMol(m)
    for kind, a, b in modifications:
        i=labels.index(str(a))
        if kind=='double':
            rw.GetBondBetweenAtoms(i,labels.index(str(b))).SetBondType(Chem.BondType.DOUBLE)
            rw.GetAtomWithIdx(i).SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            rw.GetAtomWithIdx(labels.index(str(b))).SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            for idx in (i,labels.index(str(b))):
                rw.GetAtomWithIdx(idx).SetNumExplicitHs(0)
                rw.GetAtomWithIdx(idx).SetNoImplicit(False)
        elif kind=='oxo':
            j=rw.AddAtom(Chem.Atom('O'));rw.AddBond(i,j,Chem.BondType.DOUBLE)
            rw.GetAtomWithIdx(i).SetNumExplicitHs(0);rw.GetAtomWithIdx(i).SetNoImplicit(False)
    out=rw.GetMol();Chem.SanitizeMol(out)
    return describe(Chem.MolToSmiles(out))

def main():
    frozen=read(ROOT/'data/controls_freeze.json')
    assert frozen['sha256']==sha(ROOT/'data/frozen_controls.json')
    suites=[ET.parse(p).getroot() for p in FORK.glob('*/target/surefire-reports/TEST-*.xml')]
    suite_stats={k:sum(int(s.get(k,0)) for s in suites) for k in ('tests','failures','errors','skipped')}
    assert suites and not suite_stats['failures'] and not suite_stats['errors']
    cache={r['query']:r for r in map(json.loads,(AUDIT/'work/name_checks.jsonl').open(encoding='utf8'))}
    template=read(ROOT/'data/lanostane_template_reference.json')
    cases=[]; all_names=[]
    def control(old,new,name,expected=None,expected_status='SUCCESS'):
        a,b=old.opsin(name),new.opsin(name)
        graph=describe(b['smiles']) if b['status']=='SUCCESS' else None
        ok=b['status']==expected_status and (expected is None or graph and structure_signature(graph)==structure_signature(expected))
        cases.append({'input':name,'original':a,'updated':b,'expected_graph':expected,'pass':bool(ok)})
        return graph
    with ExitStack() as stack, rdBase.BlockLogs():
        old=Bridge(ROOT/'data/original-opsin.jar',build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT/'data')))
        new=Bridge(NEW_JAR,build_directory=stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT/'data')))
        stack.callback(old.close);stack.callback(new.close)
        control(old,new,'trisiloxane',describe('[SiH3]O[SiH2]O[SiH3]'))
        control(old,new,'octamethyltrisiloxane',describe('C[Si](C)(C)O[Si](C)(C)O[Si](C)(C)C'))
        control(old,new,'lanostane',describe(template['reference']['SMILES']))
        control(old,new,'lanosta-8,24-dien-3beta-ol',describe(read(ROOT/'data/pubchem_246983.json')['response']['PropertyTable']['Properties'][0]['SMILES']))
        control(old,new,'3-oxolanostane',reference_graph(template,[('oxo',3,None)]))
        # Unfamiliar unsaturation positions test locants independently of the motivating source molecule.
        control(old,new,'lanost-7-ene',reference_graph(template,[('double',7,8)]))
        alpha=control(old,new,'lanostan-3alpha-ol'); beta=control(old,new,'lanostan-3beta-ol')
        cases.append({'input':'3alpha/3beta boundary','pass':bool(alpha and beta and structure_signature(alpha)!=structure_signature(beta))})
        for name in ('31-methyllanostane','lanost','lanostane nonsense','trisiloxane arbitrary text'):
            control(old,new,name,expected_status='FAILURE')
        for name,a in sorted(cache.items()):
            b=new.opsin(name)
            same = a['status']==b['status']
            if a['status']==b['status']=='SUCCESS':
                same=structure_signature(describe(a['smiles']))==structure_signature(describe(b['smiles']))
            all_names.append({'input':name,'original':a,'updated':b,'equivalent':same})
        rows=list(csv.DictReader((AUDIT/'record_audit.csv').open(encoding='utf8')))
        sources=read(AUDIT/'work/source_only.json'); coverage=[]
        checks={**read(AUDIT/'work/accepted_checks.json')['records'],**read(AUDIT/'work/unresolved_checks.json')['records']}
        comparisons={n['input']:n for n in all_names}
        for row in rows:
            if row['audit_verdict'] not in {'POTENTIAL_FALSE_REJECT','ADDITIONAL_EVIDENCE_REQUIRED','UNCERTAIN'} or row['original_resolver_status']=='RESOLVED_SUBSTANCE':
                continue
            key=row['source_key']; source=sources[key]; record_checks=checks[key]
            # Extract only actual OPSIN query receipts, never structural or formula fields.
            def receipts(v):
                if isinstance(v,dict):
                    if v.get('provider')=='OPSIN' and 'query' in v: yield v
                    for x in v.values(): yield from receipts(x)
                elif isinstance(v,list):
                    for x in v: yield from receipts(x)
            parsed={r['query']:r for r in receipts(record_checks)}
            parsed.setdefault(source['name'], cache.get(source['name']) or old.opsin(source['name']))
            names=[]
            for query,a in parsed.items():
                if query not in comparisons:
                    b=new.opsin(query); comparisons[query]={'input':query,'original':a,'updated':b,
                        'equivalent':a.get('status')==b['status'] and (a.get('status')!='SUCCESS' or structure_signature(describe(a['smiles']))==structure_signature(describe(b['smiles'])))}
                    all_names.append(comparisons[query])
                names.append(comparisons[query])
            improved=[n for n in names if n['original'].get('status')!='SUCCESS' and n['updated']['status']=='SUCCESS']
            lanost=[n for n in improved if 'lanost' in n['input'].lower()]
            typed=[]
            if source['domain']=='ChEBI':
                from canonical_registry.stage_d.chebi_full.adapter import native_names
                typed=[n['value'] for n in native_names(source['original']['record']) if any(t.endswith('/IUPAC_NAME') for t in n['synonym_types'])]
            else:
                typed=[a['alias'] for a in source['original']['aliases'] if a.get('alias_type')=='IUPAC']
            failed_typed=[n for n in names if n['input'] in typed and n['original'].get('status')=='FAILURE']
            category=('CONFIRMED_RETAINED_PARENT_VOCABULARY' if lanost else
                      'SUSPECTED_SYSTEMATIC_COVERAGE_NOT_CHEMICALLY_PROVEN' if failed_typed else 'NON_PARSER_LIMITATION')
            coverage.append({'key':key,'input':source['name'],'source_designation_type':'curated chemical entity' if source['domain']=='ChEBI' else 'INCI domain designation',
                'audit_verdict':row['audit_verdict'],'baseline_identity_limitation':row['root_cause_category'],
                'root_cause':category,'queries':names,'applicable_rule':'IUPAC Section F retained numbered lanostane parent' if lanost else None,
                'correction':'lanost XML parent token' if lanost else 'No speculative OPSIN extension; retain source evidence/validation requirements',
                'validation':'Original graph and exact descriptors checked separately in matched evaluation; parser success is not admission'})
    assert len(coverage)==478,len(coverage)
    changed=[r for r in all_names if not r['equivalent']]
    unexpected=[r for r in changed if not ('lanost' in r['input'].lower() and r['original'].get('status')!='SUCCESS' and r['updated']['status']=='SUCCESS')]
    report={'controls':cases,'upstream_suite':suite_stats,'saved_queries_compared':len(all_names),'changed_queries':changed,
            'unexpected_changes':unexpected,'all_pass':all(c['pass'] for c in cases) and not unexpected,
            'original_jar_sha256':sha(ROOT/'data/original-opsin.jar'),'updated_jar_sha256':sha(NEW_JAR),
            'coverage_categories':dict(Counter(r['root_cause'] for r in coverage)),
            'source_independence':'Same exact query passed through original/new Bridge, without any source/provider context',
            'limitations':'Typed source nomenclature marks suspicion, not proof of an IUPAC defect. No independent expert precision measurement.'}
    write(ROOT/'evaluation/parser_validation.json',report)
    write(ROOT/'evaluation/parser_query_comparison.json',all_names)
    write(ROOT/'evaluation/opsin_coverage_assessment.json',coverage)
    print({k:v for k,v in report.items() if k not in {'controls','changed_queries','unexpected_changes'}})
    if not report['all_pass']:
        print([(c['input'],c.get('updated',{}).get('diagnostic')) for c in cases if not c['pass']])
        raise ValueError('PARSER_CHEMICAL_VALIDATION_FAILED')

if __name__=='__main__': main()
