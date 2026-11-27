"""Source-first documentary triage. Review ordinals are pinned to source-only seals."""
from .diagnostic import ROOT, read, sha, write

DEVELOPMENT = {
    'DISCRETE': (84, 85, 98, 148),
    'POTENTIALLY_DISCRETE': (1, 7, 8, 11, 22, 31, 50, 54, 65, 90, 92, 149),
    'PARTIAL_MOLECULAR': (14, 24, 30, 38, 49, 53, 69, 72, 75, 95, 102, 114, 122, 128, 138, 143, 150, 152, 154, 155),
    'BROAD_CLASS': (47, 81, 97, 105, 110),
    'VARIABLE': (2, 5, 10, 16, 17, 19, 21, 35, 36, 42, 43, 44, 48, 56, 58, 60, 61, 63, 68, 74,
                 76, 78, 83, 86, 88, 91, 103, 107, 109, 111, 120, 127, 130, 132, 135, 136, 139, 140, 142, 147, 158, 159),
    'MIXTURE_PREPARATION': (12, 34, 40, 45, 82, 99, 100, 115, 118, 131, 133, 145, 153, 160),
}
TARGETED = {
    'DISCRETE': (5, 11, 16, 36, 43, 44, 46, 52, 58),
    'POTENTIALLY_DISCRETE': (7, 9, 10, 28, 32, 33, 37, 51, 54, 55, 60),
    'PARTIAL_MOLECULAR': (4, 6, 13, 14, 35, 38, 39, 40, 41, 42, 45, 47, 49, 50, 53, 56, 57, 59),
    'VARIABLE': (1, 2, 3, 8, 12, 15, 20, 25, 26, 27, 29, 30, 31, 34, 48),
    'MIXTURE_PREPARATION': (19,),
}

NOTES = {
    'DISCRETE': 'Designation or original source description supports a defined species at the scope level. Exact admission still needs graph and correspondence evidence.',
    'POTENTIALLY_DISCRETE': 'A defined species is plausible, but the original material description or form is insufficient to establish it.',
    'PARTIAL_MOLECULAR': 'A molecular foundation is plausible or visible. Positions, stereochemistry, sequence, stoichiometry or another applicable dimension are open.',
    'BROAD_CLASS': 'Named chemical family or bulk inorganic material. A formula or representative disconnected graph does not establish a discrete molecular referent.',
    'VARIABLE': 'Source describes or designates a polymer, distributed feedstock, variable processing product or variable substitution.',
    'MIXTURE_PREPARATION': 'Source designates a preparation, solution, bulk fat, oil, wax or other multi-constituent product.',
    'BIOLOGICAL_COMPLEX': 'Source designates biological material, a cellular product, plant tissue, extract or fermentation product with unresolved composition.',
    'UNCERTAIN': 'Available source assertions do not distinguish a discrete species from another material scope.',
}

SPECIFIC = {
    'CIC_00006712': 'Copper and ATP are named, with whole salt stoichiometry and form left open.',
    'CIC_00006098': 'The source identifies a salt; the referenced formula is absent from the capture. Do not classify solely by component count.',
    'CIC_00008569': 'The definition explicitly covers esters with long-chain saturated and unsaturated fatty acids. The imported molecular name is only one possible member.',
    'CIC_00005145': 'The source designation lacks E/Z selection. A companion trans name does not settle the source scope.',
    'CIC_00017328': 'The source identifies an inorganic oxide; the molecular drawing alone does not represent a bulk material.',
    'CIC_00001701': 'The defining formula is absent from the source capture. The companion 2-isomer and reported CAS are leads.',
    'CIC_00003639': 'The native record reports three CAS values, and the original designation lacks stereochemical selection.',
    'CIC_00008132': 'The source description specifies a cyclic dimethyl material, whereas a reported name describes the parent. Two native CAS values require reconciliation.',
    'CIC_00001119': 'Both locants in the original designation specify the aromatic substitution pattern. A separately verified graph is still required.',
}


def assess(group, assignments):
    path = ROOT / ('source_only_' + group + '.json')
    assert sha(path) == read(ROOT / 'cohort_seal.json')['source_only_sha256'][group]
    cases = read(path)
    numbered = {i: scope for scope, indexes in assignments.items() for i in indexes}
    assert len(numbered) == sum(map(len, assignments.values()))
    output = {}
    for i, row in enumerate(cases, 1):
        parent = row['parent']
        name, description = parent['inci'], parent.get('description')
        scope = numbered.get(i, 'BIOLOGICAL_COMPLEX' if group != 'heldout' else 'UNCERTAIN')
        output[row['key']] = {'ordinal': i, 'name': name, 'definition': description, 'revision': row['revision'],
                              'scope': scope, 'rationale': SPECIFIC.get(row['key'], NOTES[scope]),
                              'evidence_locator': 'source-only view / parent.inci and parent.description',
                              'reported_companions_are_definitional': False}
    write(ROOT / ('scope_' + group + '.json'), {'source_view_sha256': sha(path), 'group': group,
         'method': 'One reviewer’s source-first documentary assessment. No baseline qualification, '
                   'updated prediction, ChEBI result, or canonical target supplied in this view. '
                   'Membership in the previously unresolved cohort is known.', 'records': output})


if __name__ == '__main__':
    assess('development', DEVELOPMENT)
    assess('targeted', TARGETED)
