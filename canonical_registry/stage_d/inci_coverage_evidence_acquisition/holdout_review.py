"""Freeze judgments from the 80 source-only records and bounded public documents."""
from .diagnostic import ROOT, read, sha, write
from .scope_review import assess

ASSIGNMENTS = {
    'DISCRETE': (3, 18, 35),
    'POTENTIALLY_DISCRETE': (5, 8, 16, 24, 50, 56, 80),
    'PARTIAL_MOLECULAR': (6, 23, 25, 30, 38, 45, 48, 49, 52, 60, 68, 71, 73),
    'BROAD_CLASS': (74,),
    'VARIABLE': (1, 2, 4, 14, 20, 21, 22, 31, 37, 41, 44, 58, 59, 66, 67, 69, 70, 72, 77, 78),
    'MIXTURE_PREPARATION': (7, 11, 12, 26, 36, 47, 54, 76),
    'BIOLOGICAL_COMPLEX': (9, 10, 13, 15, 17, 19, 27, 28, 29, 32, 33, 34, 39, 40, 42, 43,
                           46, 51, 53, 55, 57, 61, 62, 63, 64, 65, 75, 79),
}
EXACT_REFERENCE = {
    'CIC_00009923': ('STEREOSPECIFIED_MOLECULE', 'N-L-alpha-aspartyl-L-phenylalanine methyl ester'),
    'CIC_00026166': ('DISCRETE_MOLECULE', '2,6,6-trimethylcyclohexa-1,3-diene-1-carbaldehyde'),
    'CIC_00004443': ('DEFINED_1_TO_1_HYDROCHLORIDE', '5-amino-4-chloro-2-methylphenol hydrochloride'),
}


def main():
    from .evaluate import frozen_code
    assert read(ROOT / 'implementation_freeze.json')['code'] == frozen_code()
    assert not (ROOT / 'heldout_assessment_freeze.json').exists()
    assert not (ROOT / 'heldout/results.json').exists() and not (ROOT / 'acquisition_heldout.json').exists()
    assert sum(map(len, ASSIGNMENTS.values())) == 80
    assess('heldout', ASSIGNMENTS)
    path = ROOT / 'scope_heldout.json'
    scope = read(path)
    docs = read(ROOT / 'documentary_sources_heldout.json')['records']
    limits = {'CIC_00020983': 'The captured ingredient definition ends at formula and no explicit native graph is present.',
              'CIC_00014397': 'The definition refers to a missing formula and the reported name implies a different fluorinated fragment arrangement.',
              'CIC_00014416': 'Imported disodium graph suggests a molecular colorant; its complete source form needs a defining link.',
              'CIC_00000582': 'Definition explicitly covers salts of mono- and disulfonic acids.',
              'CIC_00009069': 'A reported molecular name and CAS provide leads, and the original source has no definition.'}
    for key, row in scope['records'].items():
        if key in EXACT_REFERENCE:
            form, name = EXACT_REFERENCE[key]
            row.update(documentary_reference='DEFINED_WHOLE_IDENTITY', reference_form=form, reference_name=name,
                       documentary_locator=docs[key]['locator'], documentary_reference_url=docs[key]['document'])
        else:
            category = row['scope']
            scoped = category in {'PARTIAL_MOLECULAR', 'VARIABLE', 'BROAD_CLASS', 'BIOLOGICAL_COMPLEX', 'MIXTURE_PREPARATION'}
            row['documentary_reference'] = 'ABSTAIN_ON_AVAILABLE_SOURCE_EVIDENCE' if scoped else 'EVIDENCE_LIMITED'
        if key in limits:
            row['rationale'] = limits[key]
    write(path, scope)
    write(ROOT / 'heldout_assessment_freeze.json', {'files': {
        name: sha(ROOT / name) for name in ('scope_heldout.json', 'source_only_heldout.json',
                                           'documentary_sources_heldout.json', 'implementation_freeze.json')},
        'baseline_known_at_group_level': 'Previously unresolved selection frame.',
        'source_first': 'Record-level historical and updated outcomes and local ChEBI retrieval were withheld '
                         'from this documentary pass. No independent human adjudication.',
        'acquisition_protocol': 'Same approved class of official ingredient inventory or assessment, '
                                'record-bound link, unchanged graph/competing-evidence and admission gates.'})


if __name__ == '__main__':
    main()
