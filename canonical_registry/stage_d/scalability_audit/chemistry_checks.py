"""Audit-only representation checks. No resolver qualification or admission calls."""
from collections import Counter
import html
import re
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors


def plain(value):
    return html.unescape(re.sub(r'<[^>]*>', '', value or '')).strip()


def mol(value, kind='SMILES'):
    if kind == 'InChI':
        if not re.fullmatch(r'InChI=1S?/\S+', value):
            raise ValueError('Unconsumed or malformed InChI text')
        result = Chem.MolFromInchi(value, sanitize=True, removeHs=False)
    else:
        params = Chem.SmilesParserParams()
        params.parseName = False
        params.allowCXSMILES = False
        if not value or any(c.isspace() for c in value):
            raise ValueError('Unconsumed or empty SMILES')
        result = Chem.MolFromSmiles(value, params)
    if result is None or not result.GetNumAtoms():
        raise ValueError('Invalid molecular representation')
    if any(a.GetAtomicNum() == 0 for a in result.GetAtoms()):
        raise ValueError('Wildcard / undefined atom')
    Chem.SanitizeMol(result)
    Chem.AssignStereochemistry(result, cleanIt=True, force=True)
    return result


def signature(m):
    # No parent, charge, isotope, stereo, tautomer or fragment standardization.
    return Chem.MolToSmiles(Chem.RemoveHs(m), canonical=True, isomericSmiles=True)


def features(m):
    m = Chem.RemoveHs(m)
    inchi = Chem.MolToInchi(m)
    unassigned = [str(x.type) + ':' + str(x.centeredOn) for x in Chem.FindPotentialStereo(m)
                  if str(x.specified) != 'Specified']
    return {'smiles': signature(m), 'inchi': inchi, 'inchikey': Chem.InchiToInchiKey(inchi) if inchi else '',
            'fixed_h_inchi': Chem.MolToInchi(m, options='/FixedH'),
            'formula': rdMolDescriptors.CalcMolFormula(m, separateIsotopes=True),
            'charge': Chem.GetFormalCharge(m), 'components': len(Chem.GetMolFrags(m)),
            'component_smiles': sorted(signature(c) for c in Chem.GetMolFrags(m, asMols=True)),
            'atom_count': m.GetNumAtoms(), 'isotopes': sorted((a.GetSymbol(), a.GetIsotope()) for a in m.GetAtoms() if a.GetIsotope()),
            'radicals': sum(a.GetNumRadicalElectrons() for a in m.GetAtoms()),
            'unassigned_stereo': unassigned, 'specified_stereo': sum(str(x.specified) == 'Specified' for x in Chem.FindPotentialStereo(m))}


def formula_counts(text):
    """Fixed source component formula only; variable/generic formulae fail explicitly."""
    text = text.strip().replace('·', '.')
    if not text:
        return None
    result = Counter()
    for part in text.split('.'):
        coefficient = re.match(r'^(\d+)(?=[A-Z])', part)
        factor = int(coefficient[1]) if coefficient else 1
        if coefficient:
            part = part[len(coefficient[1]):]
        # ChEBI formula has no charge suffix; preserve separate charge field.
        tokens = re.findall(r'([A-Z][a-z]?)(\d*)', part)
        if ''.join(e + n for e, n in tokens) != part or not tokens:
            return None
        for element, number in tokens:
            if element in {'R', 'X'}:
                return None
            result[element] += factor * int(number or 1)
    return dict(sorted(result.items()))


def molecular_counts(m):
    result = Counter()
    for atom in Chem.AddHs(m).GetAtoms():
        result[atom.GetSymbol()] += 1
    return dict(sorted(result.items()))


def relation(a, b):
    if a['smiles'] == b['smiles']:
        return 'EXACT_GRAPH'
    if a['inchi'] and a['inchi'] == b['inchi']:
        return 'SAME_STANDARD_INCHI_DIFFERENT_EXACT_GRAPH'
    if a['inchikey'][:14] == b['inchikey'][:14]:
        return 'RELATED_CONNECTIVITY_NOT_EXACT'
    return 'DIFFERENT_GRAPH'
