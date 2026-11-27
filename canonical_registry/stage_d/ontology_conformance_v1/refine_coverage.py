"""Apply the recorded second-pass documentary triage without changing parser outputs."""
from collections import Counter
from .freeze import ROOT, read, write

def main():
    path=ROOT/'evaluation/suspected_parser_case_review.json'
    review=read(path)
    # A mineral's imported single-molecule alias is not its whole identity.
    review['cases']['CIC_00022214'].update(
        category='NON_PARSER_MINERAL_OR_REPRESENTATIVE_SCOPE',
        evidence='LAPIS LAZULI is a mineral designation. The imported calcium/fluorosilicon name does not establish the whole mineral referent; its failure is not a demonstrated missing IUPAC capability for this source concept.')
    review['counts']=dict(Counter(v['category'] for v in review['cases'].values()))
    write(path,review)
    rows=read(ROOT/'evaluation/opsin_coverage_assessment.json')
    for row in rows:
        note=review['cases'].get(row['key'])
        if note:
            row.setdefault('initial_triage',row['root_cause'])
            row['second_pass_review']=note
            row['root_cause']=('SUSPECTED_NOMENCLATURE_NOT_INDEPENDENTLY_PROVEN' if note['category'].startswith('SUSPECTED_')
                               else 'NON_PARSER_LIMITATION')
    counts=dict(Counter(r['root_cause'] for r in rows))
    write(ROOT/'evaluation/opsin_coverage_assessment.json',rows)
    write(ROOT/'evaluation/parser_coverage_summary.json',{'records':len(rows),'categories':counts,
        'initial_typed_failure_flags':34,'second_pass':review['counts'],
        'caveat':'A failed typed database name is not itself proof of a missing IUPAC rule. Five unresolved template/sequence-rule/transform suspects remain unimplemented; no chemistry was invented.'})
    print(counts)

if __name__=='__main__':main()
