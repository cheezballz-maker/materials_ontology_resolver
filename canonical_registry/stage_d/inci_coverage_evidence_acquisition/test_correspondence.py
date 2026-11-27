"""Exercise fail-closed evidence translation against actual frozen source packets."""
from contextlib import ExitStack
from dataclasses import replace

import pytest
from rdkit import rdBase

from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from .acquisition import Acquisition
from .correspondence import bind_document
from .diagnostic import ROOT, packet, read
from .evaluate import reviewed_documents


@pytest.fixture(scope='module')
def acquired():
    scopes = {}
    for group in ('development', 'targeted'):
        scopes.update(read(ROOT / ('scope_' + group + '.json'))['records'])
    docs, _ = reviewed_documents('development', scopes)
    with ExitStack() as stack, rdBase.BlockLogs():
        yield Acquisition(stack), docs


@pytest.mark.parametrize('key,expected_key', [
    ('CIC_00001119', 'SWFNPENEBHAHEB-UHFFFAOYSA-N'),
    ('CIC_00024695', 'MHDVGSVTJDSBDK-UHFFFAOYSA-N'),
    ('CIC_00019360', 'REZQBEBOWJAQKS-UHFFFAOYSA-N'),
])
def test_revision_bound_document_path(acquired, key, expected_key):
    acquisition, docs = acquired
    record = decode(packet(key)['source'])
    hits, _ = acquisition.acquire(record)
    added, detail = bind_document(record, docs[key], acquisition, hits)
    assert detail['assessment'] == 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH'
    assert added.revision == record.revision
    evaluator = acquisition.evaluator
    gate = SourceIdentitySafety(IdentityLookup(evaluator, {}), evaluator, {}, form_gate=True,
                                name_parser=acquisition.bridge.opsin, scope_documents=[docs[key]])
    decision, _, _ = gate.evaluate(added.referent, (), 0)
    assert decision['eligibility'] == 'CANDIDATE_READY', decision['reasons']
    assert decision['specificity']['inchikey'] == expected_key
    assert decision['evidence_pathway'] in ('B_NOMENCLATURE', 'C_IDENTIFIER')

    for altered, evidence, receipt, expected in (
        (record, hits, None, 'NO_REVIEWED_INGREDIENT_DOCUMENT'),
        (record, {**hits, 'truncated': True}, docs[key], 'INCOMPLETE_OR_UNPINNED_CHEBI_CANDIDATES'),
        (record, hits, {**docs[key], 'source_revision': 'different'}, 'DOCUMENT_SOURCE_BINDING_UNCONFIRMED'),
        (replace(record, referent=replace(record.referent, evidence=replace(record.referent.evidence,
                 material_scope='VARIABLE', scope_evidence=('original declared distribution',)))), hits,
         docs[key], 'ACTIVE_HOLD_OR_SCOPE_UNESTABLISHED'),
    ):
        result, outcome = bind_document(altered, receipt, acquisition, evidence)
        assert result == altered and outcome['assessment'] == expected


@pytest.mark.parametrize('key', ['CIC_00005145', 'CIC_00016917', 'CIC_00001701'])
def test_documentary_leads_keep_forms_and_conflicts_unlinked(acquired, key):
    acquisition, docs = acquired
    record = decode(packet(key)['source'])
    hits, _ = acquisition.acquire(record)
    result, issue = bind_document(record, docs[key], acquisition, hits)
    assert result == record
    assert issue['assessment'] == 'DOCUMENT_DOES_NOT_ESTABLISH_EXACT_CURRENT_SCOPE'
