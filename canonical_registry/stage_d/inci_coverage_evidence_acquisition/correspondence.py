"""Translate reviewed documentary correspondence into existing evidence claim roles."""
from dataclasses import replace
from time import perf_counter

from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Claim, WHOLE, digest, structure_signature


def bind_document(record, review, acquisition, retrieved):
    """Return a new evidence envelope only for an exact, revision-bound document.

    The document establishes INCI meaning. Native ChEBI establishes a graph of
    its own referent. The existing resolver remains responsible for admission.
    """
    start = perf_counter()
    source = record.referent
    e = source.evidence

    def hold(reason):
        return record, {'assessment': reason, 'seconds': perf_counter() - start}

    if review is None:
        return hold('NO_REVIEWED_INGREDIENT_DOCUMENT')
    if review['relationship'] != 'EXACT_MOLECULAR_SPECIFICATION':
        return hold('DOCUMENT_DOES_NOT_ESTABLISH_EXACT_CURRENT_SCOPE')
    if (review['designation'] != e.designation or review['source_reference'] != e.source_reference
            or review['source_revision'] != e.source_revision or not review.get('identifiers')
            or not all(review.get(k) for k in ('authority', 'document', 'locator', 'observed', 'retrieved',
                                                'assertion', 'systematic_name'))
            or any(source.identifiers.get(ns) != (v,) for ns, v in review['identifiers'].items())):
        return hold('DOCUMENT_SOURCE_BINDING_UNCONFIRMED')
    if e.holds or e.material_scope not in {'UNESTABLISHED', 'MOLECULAR'} or any(
            len(values) > 1 for values in source.identifiers.values()):
        return hold('ACTIVE_HOLD_OR_SCOPE_UNESTABLISHED')
    if review['link_kind'] not in {'NOMENCLATURE_LINK', 'IDENTIFIER_LINK'}:
        return hold('UNSUPPORTED_DOCUMENT_ROLE')
    if retrieved['release'] != '256' or retrieved['truncated']:
        return hold('INCOMPLETE_OR_UNPINNED_CHEBI_CANDIDATES')
    parsed = acquisition.bridge.opsin(review['systematic_name'])
    if parsed.get('status') != 'SUCCESS':
        return hold('DOCUMENT_NAME_CANNOT_BE_INTERPRETED')
    graph = describe(parsed['smiles'])
    signature = structure_signature(graph)
    if graph['components'] != 1 or any(g != signature for g in source.graph_signatures):
        return hold('DOCUMENT_HAS_UNSUPPORTED_FORM_OR_CONTRADICTS_REPORTED_GRAPH')
    if any(c.kind == 'INCHIKEY' and c.value != graph['inchikey'] for c in e.claims):
        return hold('DOCUMENT_CONTRADICTS_REPORTED_KEY')
    eligible = []
    for hit in retrieved['candidates']:
        translation, native_decision = acquisition.interpreted(hit['accession'])
        native = translation.source.referent
        evidence = native.evidence
        if translation.source.revision.source_revision != hit['native_revision']:
            return hold('CHEBI_TRANSLATION_REVISION_CHANGED')
        if native_decision['eligibility'] != 'CANDIDATE_READY' or native_decision['resolution_pathway'] != 'SUBSTANCE':
            continue
        native_graph = native_decision['specificity']
        if structure_signature(native_graph) != signature:
            shares_code_or_key = any(r['channel'] in {'CAS', 'EC', 'INCHIKEY'} for r in hit['routes'])
            if shares_code_or_key:
                return hold('CONFLICTING_HIGH_SPECIFICITY_CHEBI_CANDIDATE')
            continue
        if any(native.identifiers.get(ns) and v not in native.identifiers[ns]
               for ns, v in review['identifiers'].items()):
            return hold('NATIVE_IDENTIFIER_CONFLICT')
        if review['link_kind'] == 'IDENTIFIER_LINK' and native.identifiers.get('CAS') != (
                review['identifiers'].get('CAS'),):
            continue
        originals = tuple(c for c in evidence.claims if c.claim_id in native_decision['supporting_claim_ids']
                          and c.kind in {'SMILES', 'INCHI'} and c.qualified('STRUCTURE', 'REFERENT'))
        if originals:
            eligible.append((translation, originals))
    if len(eligible) != 1:
        return hold('UNIQUE_QUALIFIED_NATIVE_GRAPH_UNESTABLISHED')
    translation, originals = eligible[0]
    native = translation.source.referent.evidence
    entities = {claim.entity for claim in originals}
    if len(entities) != 1:
        return hold('NATIVE_GRAPH_ENTITY_UNESTABLISHED')
    entity, = entities
    receipt_hash = digest(review)
    link_kind = review['link_kind']
    namespace = 'CAS' if link_kind == 'IDENTIFIER_LINK' else ''
    link = Claim('ingredient-document:' + receipt_hash, link_kind,
                 review['identifiers']['CAS'] if namespace else review['assertion'], WHOLE,
                 entity, review['authority'],
                 ('IDENTIFIER' if namespace else 'NOMENCLATURE', 'REFERENT', 'SPECIFICATION'),
                 review['document'], review['locator'], receipt_hash, namespace, 'DEFINED_CHEMICAL', e.source_revision)
    # Keep the external structural assertion external. It carries no INCI referent grant.
    graphs = tuple(replace(c, claim_id='chebi-native:' + c.claim_id, scope='SCOPE_UNESTABLISHED',
                           grants=('STRUCTURE',), binding_revision='') for c in originals)
    added = replace(record, referent=replace(source, evidence=replace(e, claims=(*e.claims, link, *graphs))))
    added.validate()
    return added, {'assessment': 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH', 'document_digest': receipt_hash,
                   'graph_key': graph['inchikey'], 'smiles': graph['smiles'], 'native_accession': native.referent,
                   'native_revision': native.source_revision, 'whole_claims_added': [link.claim_id],
                   'seconds': perf_counter() - start}
