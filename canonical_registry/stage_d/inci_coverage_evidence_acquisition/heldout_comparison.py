"""Compare frozen source-first judgments with the subsequent updated execution."""
from .diagnostic import ROOT, read, sha, write


def main():
    seal = read(ROOT / 'heldout_assessment_freeze.json')
    assert all(sha(ROOT / filename) == expected for filename, expected in seal['files'].items())
    expected = read(ROOT / 'scope_heldout.json')['records']
    observed = read(ROOT / 'heldout/results.json')['records']
    assert len(expected) == len(observed) == 80 and set(expected) == set(observed)
    graphs = {
        'CIC_00009923': ('IAOZJIPTCAWIRG-QWRGUYRKSA-N', 'https://www.ebi.ac.uk/chebi/CHEBI:2877'),
        'CIC_00026166': ('SGAWOGXMMPSZPB-UHFFFAOYSA-N', 'https://precision.fda.gov/uniisearch/srs/unii/4393fr07ea'),
    }
    result = {}
    for key, reference in expected.items():
        row = observed[key]
        decision = row['result']
        exact = row['after'] == 'RESOLVED_SUBSTANCE'
        defined = reference['documentary_reference'] == 'DEFINED_WHOLE_IDENTITY'
        graph_key = (decision['qualification']['specificity'] or {}).get('inchikey') if exact else None
        comparison = 'DOCUMENTED_IDENTITY_HELD' if defined else 'ABSTENTION_CONSISTENT_WITH_REFERENCE'
        if exact:
            comparison = ('EXACT_CORROBORATED_BY_REFERENCE'
                          if defined and key in graphs and graph_key == graphs[key][0]
                          else 'EXACT_REQUIRES_REVIEW')
        if key == 'CIC_00004443' and not exact:
            comparison = 'DOCUMENTED_SALT_OUTSIDE_NEW_SINGLE_COMPONENT_ROUTE'
        result[key] = {'reference': reference, 'historical_status': row['before'], 'updated_status': row['after'],
                       'updated_evidence': row['correspondence'], 'updated_reasons': decision['qualification']['reasons'],
                       'graph_inchikey': graph_key, 'reference_graph_key': graphs.get(key),
                       'comparison': comparison,
                       'interpretation': 'The full graph is checked by the engine. Supplementary published key checks '
                                         'do not replace fixed-H, site-charge or form validation.'}
    write(ROOT / 'heldout_comparison.json', {'references_unchanged': True, 'records': result,
          'attention': [key for key, r in result.items() if r['comparison'] == 'EXACT_REQUIRES_REVIEW']})


if __name__ == '__main__':
    main()
