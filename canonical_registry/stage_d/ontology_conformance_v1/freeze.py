"""Freeze independently sourced chemical controls before implementation changes."""
import csv
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).parent
AUDIT = ROOT.parent / 'scalability_audit'

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def write(path, value):
    Path(path).parent.mkdir(exist_ok=True, parents=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')

def main():
    sources = read(AUDIT/'work/source_only.json')
    rows = list(csv.DictReader((AUDIT/'record_audit.csv').open(encoding='utf8')))
    positives = ['CHEBI:15743','CHEBI:167091','CHEBI:18088','CHEBI:28671','CHEBI:28831',
                 'CHEBI:48408','CHEBI:89197','CHEBI:77388']
    negatives = ['CHEBI:17522','CHEBI:35459','CHEBI:16235','CHEBI:190298','CHEBI:16424',
                 'CIC_00003114','CIC_00029718']
    boundaries = [r['source_key'] for r in rows if r['audit_verdict']=='ADMISSION_CAPABILITY_GAP']
    documentary = {
        'CIC_00026932': {'authority':'Environment Canada / Health Canada',
          'document':'https://www.canada.ca/en/environment-climate-change/services/evaluating-existing-substances/screening-assessment-forchallenge83.html',
          'locator':'Table 1, substance identity, INCI designation',
          'systematic_name':'octamethyltrisiloxane', 'identifiers':{'CAS':'107-51-7','EC':'203-497-4'},
          'smiles':'C[Si](C)(C)O[Si](C)(C)O[Si](C)(C)C',
          'expected':'EXACT_ONLY_WITH_DOCUMENTARY_WHOLE_CORRESPONDENCE', 'alias_expected':False,
          'reason':'INCI designation has a distinct systematic interpretation; retain designation on ingredient concept only.'},
        'CIC_00013496': {'authority':'European Commission',
          'document':'https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32006D0257',
          'locator':'Annex: BEHENAMINE OXIDE entry; observed EUR-Lex English text',
          'systematic_name':'N,N-dimethyldocosan-1-amine oxide',
          'identifiers':{'CAS':'26483-35-2','EC':'247-730-8'},
          'smiles':'CCCCCCCCCCCCCCCCCCCCCC[N+](C)(C)[O-]',
          'expected':'EXACT', 'alias_expected':True,
          'reason':'Official INCI entry explicitly identifies N,N-dimethyldocosylamine N-oxide, not an unconstrained amine oxide class.'},
    }
    controls = [{'key':k,'original_source':sources[k], 'expected_qualification':'EXACT',
                 'expected_admission':'EXISTING_POLICY', 'basis':'Native specific member definition and concordant original full descriptors; tricaprin has explicit three glycerol hydroxyl/decanoic acyl composition.'} for k in positives]
    controls += [{'key':k,'original_source':sources[k], 'expected_qualification':'HOLD',
                  'expected_admission':'NO_EXACT', 'basis':next(r['scientific_justification'] for r in rows if r['source_key']==k)} for k in negatives]
    controls += [{'key':k,'original_source':sources[k], 'expected_qualification':'MAY_QUALIFY',
                  'expected_admission':'NO_NEW_SCOPE', 'basis':'Frozen admission capability boundary; no expansion authorized.'} for k in boundaries]
    for k,d in documentary.items():
        controls.append({'key':k,'original_source':sources[k], 'documentary_reference':d,
                         'expected_admission':'EXACT_IF_ALL_EXISTING_CHECKS_PASS'})
    validation_seven = ['CHEBI:25812','CHEBI:76261','CHEBI:76394','CHEBI:136921',
                        'CIC_00005654','CIC_00026584','CIC_00029936']
    controls += [{'key':k,'original_source':sources[k], 'expected_qualification':'HOLD_UNLESS_SPECIFIC_CHEMICAL_PROOF',
                  'expected_admission':'NO_BLANKET_WARNING_OR_STEREO_RELAXATION'} for k in validation_seven]
    controls += [ {'name':'trisiloxane','expected_formula':'H8O2Si3','smiles':'[SiH3]O[SiH2]O[SiH3]',
                   'reference':'https://goldbook.iupac.org/terms/view/S05671','expected':'CANDIDATE_ONLY'},
                  {'name':'octamethyltrisiloxane','expected_formula':'C8H24O2Si3','smiles':documentary['CIC_00026932']['smiles'],
                   'reference':'https://iupac.qmul.ac.uk/BlueBook/P4.html','expected':'CANDIDATE_ONLY'},
                  {'name':'lanostane','expected':read(ROOT/'data/pubchem_9548665.json')['response']['PropertyTable']['Properties'][0],
                   'reference':'https://iupac.qmul.ac.uk/sectionF/terpenoid/terp29.html'},
                  {'name':'lanosta-8,24-dien-3beta-ol','expected':read(ROOT/'data/pubchem_246983.json')['response']['PropertyTable']['Properties'][0],
                   'reference':'IUPAC retained lanostane numbering and substitutive unsaturation / beta hydroxy descriptor'} ]
    # Freeze all potentially recovered record graphs as provisional documentary
    # references. These audit assessments are not independently expert-labelled truth.
    recovery = [r for r in rows if r['audit_verdict']=='POTENTIAL_FALSE_REJECT']
    frozen = {'created_utc':datetime.now(timezone.utc).isoformat(),'purpose':'Pre-implementation documentary/structural controls; not an independent chemical accuracy benchmark',
              'controls':controls,'potential_recovery_reference':recovery,
              'references':{'audit':sha(AUDIT/'record_audit.csv'), 'source_only':sha(AUDIT/'work/source_only.json'),
                            'lanostane_reference':sha(ROOT/'data/lanostane_template_reference.json')},
              'source_correspondence_documents':documentary}
    p=ROOT/'data/frozen_controls.json'
    if p.exists():
        raise FileExistsError('Controls already frozen; do not overwrite')
    write(p,frozen)
    write(ROOT/'data/controls_freeze.json',{'sha256':sha(p),'controls':len(controls),'potential_recoveries':len(recovery),
                                          'runtime_baseline':read(ROOT/'baseline_code/manifest.json')})
    print('FROZEN', len(controls),sha(p))

if __name__=='__main__': main()
