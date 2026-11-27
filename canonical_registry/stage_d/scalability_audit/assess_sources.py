"""Source-first automated assessment, independent of saved resolver verdicts.

Outputs are frozen before the separate comparison program may read predictions.
This is a conservative documentary audit, not expert-established reference truth.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
from datetime import datetime, timezone
from rdkit import Chem
from rdkit.Chem.EnumerateStereoisomers import EnumerateStereoisomers, StereoEnumerationOptions

from .chemistry_checks import plain, formula_counts, relation
from .collect_checks import read, write_new, ROOT


def semantic_scope(row):
    name = plain(row['name'])
    text = plain(' '.join(row['definitions']))
    flags = []
    for pattern, code in (
        (r'\b(?:mixture of|mixture consisting|mixture containing|isomeric mixture|racemic mixture|variable composition|variable amounts|average molecular|average of|average number|average degree)\b', 'EXPLICIT_VARIABLE_OR_MIXTURE'),
        (r'^(?:any\b|(?:a|an|the) (?:class|family|group) of\b)|\b(?:general formula|generic structure|general structure|representative structure)\b', 'EXPLICIT_CLASS_OR_REPRESENTATIVE'),
    ):
        if re.search(pattern, text, re.I):
            flags.append({'code': code, 'quote': text, 'field': 'definition'})
    if re.search(r'\b(?:extract|distillate|ferment|lysate|hydrolysate|juice|resin|wax|powder|oil|butter)\b', name, re.I):
        flags.append({'code': 'PREPARATION_OR_MATERIAL_DESIGNATION', 'quote': name, 'field': 'name'})
    if re.search(r'\b(?:PEG|PPG)[-\s]?\d+|\bC\d{1,2}[-–]\d{1,2}\b|\b(?:POLYMER|COPOLYMER|CROSSPOLYMER|POLYSILOXANE|DIMETHICONE)\b', name, re.I):
        flags.append({'code': 'POLYMER_OR_CHAIN_DISTRIBUTION_DESIGNATION', 'quote': name, 'field': 'name'})
    if re.search(r'\b(?:polysaccharide|polymer|copolymer|protein|polypeptide|enzyme|hydroly[sz]ed)\b', text, re.I):
        # Fixed named small compounds described as polymer precursors are not polymers themselves.
        if not re.search(r'\b(?:monomer|precursor|used (?:in|for)|production of|intermediate)\b', text, re.I):
            flags.append({'code': 'MACROMOLECULAR_OR_PROCESS_MATERIAL', 'quote': text, 'field': 'definition'})
    for formula in row['formulas']:
        if formula_counts(formula['value']) is None and re.search(r'[?*]|\)[nmx]|\bR\d*\b|\(R\)', formula['value']):
            flags.append({'code': 'VARIABLE_OR_GENERIC_FORMULA', 'quote': formula['value'], 'field': formula['ref']})
    # Specific members of a named chemical class are not the class itself.
    # An explicitly defined abstract role/category without a graph remains non-exact.
    if not row['structures'] and re.search(r'\b(?:entity|compound|macromolecule|molecule|substance|ion|herbicide|solvent|nutrient|antidepressant)\b', name, re.I):
        flags.append({'code': 'ABSTRACT_CHEMICAL_CLASS_OR_FUNCTION_WITHOUT_INDIVIDUAL_IDENTITY', 'quote': text or name, 'field': 'definition' if text else 'name'})
    if any('*' in g['value'] for g in row['structures'] if g['kind']=='SMILES'):
        flags.append({'code': 'NATIVE_WILDCARD_LEAVES_OPEN_CONSTITUTION', 'quote': next(g['value'] for g in row['structures'] if g['kind']=='SMILES' and '*' in g['value']), 'field': 'structure'})
    return flags


def assess(row):
    scope = semantic_scope(row)
    checks = row['graph_checks']
    valid = [g for g in checks if g['valid']]
    smiles = [g for g in valid if g['kind'] == 'SMILES']
    base = (smiles or valid or [None])[0]
    graph = base['graph'] if base else None
    conflicts, warnings, supports, names_other = [], [], [], []
    scope_uncertainties = []
    stereo_diagnostic = None
    if any(not c['valid'] for c in checks):
        warnings.append('INVALID_OR_UNDEFINED_SOURCE_REPRESENTATION')
    if base:
        for other in valid:
            if other['kind'] == 'SMILES' and other['graph']['smiles'] != graph['smiles']:
                conflicts.append({'code': 'DIFFERENT_NATIVE_SMILES_GRAPHS', 'ref': other['ref'], 'value': other['value']})
            elif other['graph']['inchi'] != graph['inchi']:
                conflicts.append({'code': 'NATIVE_STRUCTURE_INCHI_CONFLICT', 'ref': other['ref'], 'value': other['value']})
        for item in row['inchikeys']:
            if item['value'] != graph['inchikey']:
                conflicts.append({'code': 'SOURCE_INCHIKEY_CONTRADICTS_GRAPH', **item})
        for item in row['formulas']:
            counts = formula_counts(item['value'])
            if counts is not None and counts != base['elemental_counts']:
                conflicts.append({'code': 'FIXED_SOURCE_FORMULA_CONTRADICTS_GRAPH', **item})
        for item in row['charges']:
            try:
                if int(item['value']) != graph['charge']:
                    conflicts.append({'code': 'NATIVE_CHARGE_CONTRADICTS_GRAPH', **item})
            except ValueError:
                warnings.append('NON_INTEGER_SOURCE_CHARGE')
        for name in row['name_checks']:
            ng = name['opsin'].get('graph')
            if ng:
                comparison = relation(graph, ng)
                item = {'name': name['value'], 'role': name['role'], 'ref': name['ref'],
                        'smiles': ng['smiles'], 'relation': comparison, 'parser_status': name['opsin']['status']}
                if name['opsin']['status'] == 'SUCCESS' and comparison == 'EXACT_GRAPH' and name['whole_binding']:
                    supports.append(item)
                elif comparison != 'EXACT_GRAPH':
                    names_other.append(item)
        if graph['unassigned_stereo']:
            variants = None
            if len(graph['unassigned_stereo']) <= 6:
                variants = sorted({Chem.MolToSmiles(x, canonical=True, isomericSmiles=True) for x in EnumerateStereoisomers(
                    Chem.MolFromSmiles(graph['smiles']), options=StereoEnumerationOptions(onlyUnassigned=True, unique=True, maxIsomers=64, tryEmbedding=False))})
            stereo_diagnostic = {'potential_stereo_flags': graph['unassigned_stereo'], 'bounded_unique_variants': variants,
                                 'interpretation': 'No geometry/energy claim; no enumerated graph is substituted for the source'}
            if variants != [graph['smiles']]:
                warnings.append('UNSPECIFIED_STEREOCHEMICAL_DIMENSIONS')
        if base.get('official') and not base['official'].get('agrees'):
            warnings.append('OFFICIAL_INCHI_NOT_AGREEING')
        # All candidate names are compared. An unverified related/imported name cannot override
        # an explicit definition. Opposed native structures/formula/charge are never ignored.
        preferred_different = [n for n in names_other if n['role'] == 'PREFERRED_DESIGNATION']
        if preferred_different:
            warnings.append('PREFERRED_DESIGNATION_GRAPH_DISCREPANCY')
        name = plain(row['name'])
        # These source designations do not themselves document a whole-branch distribution.
        # Do not declare a mixture: hold the exact correspondence question open.
        if re.search(r'iso(?:hexyl|heptyl|octyl|nonyl|decyl|undecyl|dodecyl|tridecyl|tetradecyl|palmityl|stearyl|nonanoate|decanoate|stearate|octanal)', name, re.I):
            scope_uncertainties.append('LONG_BRANCH_DESIGNATION_NEEDS_EXPLICIT_WHOLE_ISOMER_SCOPE')
        if re.search(r'\b(?:cis|trans)[-\s].*cyclo', name, re.I) and graph['specified_stereo'] >= 2 and not re.search(r'\d[RS]|\d[rs]', name):
            scope_uncertainties.append('RELATIVE_RING_STEREO_DOES_NOT_DEFINE_AN_ABSOLUTE_ENANTIOMER')
        if re.search(r'\bmetallic element\b|\ba metal\b', plain(' '.join(row['definitions'])), re.I) and graph['atom_count'] == 1:
            scope.append({'code': 'BULK_METALLIC_MATERIAL_NOT_AN_EXPLICIT_ATOMIC_REFERENT', 'quote': plain(' '.join(row['definitions'])), 'field': 'definition'})
        if re.search(r'\b(?:hydrochloride|HCL)\b', name, re.I) and graph['components'] > 1 and all(
                not any(a.GetFormalCharge() for a in Chem.MolFromSmiles(s).GetAtoms()) for s in graph['component_smiles']):
            scope_uncertainties.append('NEUTRAL_ACID_BASE_ADDUCT_REQUIRES_PROTONATION_RECONCILIATION')
        if graph['radicals'] and not (graph['atom_count']==1 and re.search(r'\(0\)|\batom\b', name, re.I)):
            scope_uncertainties.append('RADICAL_ELECTRONIC_STATE_NOT_SEPARATELY_ESTABLISHED')
        if scope_uncertainties:
            warnings.extend(scope_uncertainties)
        if not supports and any('hasExactSynonym/IUPAC_NAME' == n['role'] for n in row['name_checks']):
            warnings.append('AUDIT_CANNOT_VERIFY_NATIVE_EXACT_NOMENCLATURE_OR_FORM')
    # Native quantitative prose must agree with its own components; a general name/graph
    # agreement cannot erase a directly opposed source ratio.
    for definition in row['definitions']:
        text = plain(definition)
        ratio = re.search(r'magnesium and phosphate ions in a (\d+):(\d+) ratio', text, re.I)
        if ratio and base:
            actual = (base['elemental_counts'].get('Mg', 0), base['elemental_counts'].get('P', 0))
            if actual[0] * int(ratio[2]) != actual[1] * int(ratio[1]):
                conflicts.append({'code': 'EXPLICIT_SOURCE_ION_RATIO_CONTRADICTS_GRAPH', 'quote': text,
                                  'source_ratio': [int(ratio[1]), int(ratio[2])], 'graph_ratio': list(actual),
                                  'ref': f"source:{row['source_key']}@{row['source_revision']}#/original/record/assertions"})
    source_supported = bool(graph and supports and not conflicts and not scope and not scope_uncertainties and
                            not any(w in warnings for w in ('UNSPECIFIED_STEREOCHEMICAL_DIMENSIONS',
                                'OFFICIAL_INCHI_NOT_AGREEING', 'PREFERRED_DESIGNATION_GRAPH_DISCREPANCY',
                                'INVALID_OR_UNDEFINED_SOURCE_REPRESENTATION')))
    if scope:
        judgment = 'NON_EXACT_REFERENT'
        reason = 'SOURCE_EXPLICIT_BROAD_VARIABLE_OR_PREPARATION_SCOPE'
        confidence = 'HIGH' if any(f['field'] == 'definition' or 'FORMULA' in f['code'] for f in scope) else 'MODERATE'
        justification = 'Original source scope is not a single fully specified molecular identity: ' + '; '.join(f['code'] for f in scope)
    elif conflicts:
        judgment = 'CONFLICTING_SOURCE_EVIDENCE'
        reason = 'SOURCE_REPRESENTATION_OR_DESCRIPTOR_CONFLICT'
        confidence = 'HIGH_FOR_DETECTED_INCONSISTENCY'
        justification = 'Native representations/descriptors disagree: ' + '; '.join(sorted({c['code'] for c in conflicts})) + '. No exact form is selected.'
    elif source_supported:
        judgment = 'EXACT_IDENTITY_SUPPORTED'
        reason = 'SOURCE_BOUND_SPECIFIC_NOMENCLATURE_AND_COHERENT_GRAPH'
        confidence = 'MODERATE_DOCUMENTARY_NOT_EXPERT'
        justification = ('The ' + ('preferred designation' if any(s['role']=='PREFERRED_DESIGNATION' for s in supports) else 'native exact synonym') +
            ' parses without warnings to the entire supplied graph, with specified applicable stereo/isotope/charge/component dimensions. ' +
            ('Native definition provides additional whole-record context. ' if row['definitions'] else 'No textual definition is present; exact typed nomenclature and native descriptors supply the context. ') +
            'All supplied structure/identifier/formula/charge checks were considered; parser success alone was not the criterion.')
    elif graph and ('RELATIVE_RING_STEREO_DOES_NOT_DEFINE_AN_ABSOLUTE_ENANTIOMER' in scope_uncertainties):
        judgment = 'INCOMPLETELY_SPECIFIED_IDENTITY'
        reason = 'RELATIVE_SOURCE_CONFIGURATION_NOT_ABSOLUTE_IDENTITY'
        confidence = 'HIGH_FOR_MISSING_ABSOLUTE_CORRESPONDENCE'
        justification = 'The source designation specifies relative ring configuration, but the imported graph selects one absolute enantiomer. Parser agreement cannot establish that extra specificity.'
    elif graph and 'UNSPECIFIED_STEREOCHEMICAL_DIMENSIONS' in warnings:
        judgment = 'INCOMPLETELY_SPECIFIED_IDENTITY'
        reason = 'SOURCE_DOES_NOT_FIX_ALL_STEREOCHEMICAL_DIMENSIONS'
        confidence = 'HIGH_FOR_OPEN_DIMENSIONS'
        justification = 'The source graph leaves applicable stereochemistry unspecified. A particular isomer cannot be inferred from a generic designation or identifier.'
    elif graph and warnings:
        judgment = 'UNCERTAIN'
        reason = 'FORM_OR_VALIDATION_RECONCILIATION_REQUIRED'
        confidence = 'LOW_FOR_EXACT_WHOLE_CORRESPONDENCE'
        justification = 'A graph is present, but exact source identity is not established because ' + '; '.join(warnings) + '.'
    else:
        judgment = 'EVIDENCE_INSUFFICIENT'
        reason = 'NO_VERIFIED_WHOLE_SOURCE_TO_EXACT_GRAPH_BINDING' if graph else 'NO_VALID_ORIGINAL_EXACT_MOLECULAR_GRAPH'
        confidence = 'LOW_FOR_EXACT_WHOLE_CORRESPONDENCE'
        justification = ('A valid source/imported graph is available but specific whole-source nomenclature/context does not establish its exact correspondence.' if graph else
                         'The saved source evidence does not supply a valid fully defined molecular graph with adequate whole-referent binding. Parsing a name or locating a CAS number would not alone establish that correspondence.')
    return {'source_key': row['source_key'], 'domain': row['domain'], 'name': row['name'],
            'source_revision': row['source_revision'], 'assessment': judgment, 'reason_code': reason,
            'candidate_exact_identity': graph if judgment == 'EXACT_IDENTITY_SUPPORTED' else None,
            'observed_graph': graph, 'confidence': confidence, 'scientific_justification': justification,
            'scope_evidence': scope, 'source_conflicts': conflicts, 'warnings': warnings,
            'whole_name_support': supports, 'other_name_graphs': names_other,
            'stereo_diagnostic': stereo_diagnostic,
            'evidence_references': sorted({g['ref'] for g in checks} | {n['ref'] for n in row['name_checks']}),
            'assessment_provenance': 'AUTOMATED_SOURCE_FIRST_SECOND_PASS; NOT_INDEPENDENT_EXPERT_GROUND_TRUTH'}


def freeze(group):
    if group not in {'accepted', 'unresolved'}:
        raise ValueError(group)
    data = read(ROOT / 'work' / (group + '_checks.json'))
    assessments = {key: assess(row) for key, row in data['records'].items()}
    supplement_path = ROOT / 'work' / (group + '_source_supplements.json')
    if supplement_path.exists():
        for key, supplement in read(supplement_path).items():
            if key not in assessments or supplement['prediction_consulted'] is not False:
                raise ValueError('Source supplement is not a pre-prediction assessment')
            original = assessments[key]
            original.update(supplement['assessment_updates'])
            original['source_supplement'] = supplement
    destination = ROOT / 'blind' / (group + '_assessments.json')
    write_new(destination, assessments)
    seal = {'group': group, 'record_count': len(assessments), 'sha256': hashlib.sha256(destination.read_bytes()).hexdigest(),
            'checks_sha256': hashlib.sha256((ROOT / 'work' / (group + '_checks.json')).read_bytes()).hexdigest(),
            'assessment_code_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'frozen_at_utc': datetime.now(timezone.utc).isoformat(), 'prediction_comparison_not_yet_performed': True,
            'assessment_counts': dict(Counter(x['assessment'] for x in assessments.values()))}
    write_new(ROOT / 'blind' / (group + '.freeze.json'), seal)
    print(json.dumps(seal, indent=2))


if __name__ == '__main__':
    freeze(sys.argv[1])
