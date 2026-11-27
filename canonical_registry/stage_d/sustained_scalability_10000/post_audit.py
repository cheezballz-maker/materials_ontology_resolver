"""Additional documentary requalification of every held/competing source case.

Run after source execution; no registry writes, new evidence or reference labels.
"""
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from rdkit import rdBase
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from .baseline import ROOT, read, atomic, sha
from .execution import permit_from
from .inputs import Runtime
from .run import CHECKPOINTS, keyfile
from .worker import OperationalStop


def main():
    number = max(n for n in CHECKPOINTS if (ROOT / 'checkpoints' / str(n) / 'verified.json').exists())
    manifest, config = read(ROOT / 'cohort/manifest.json'), read(ROOT / 'run/config.json')
    folder = ROOT / 'analysis/held_and_competing_source_audit'
    selection, rows = {}, {}
    for item in manifest['selection'][:number]:
        row = read(ROOT / 'run/decisions' / keyfile(item['key']))
        if row['status'] == 'RESOLVED_SUBSTANCE':
            continue
        q = row['qualification']
        proof = q.get('source_identity_safety', {}).get('source_referent_verification', {})
        reasons = q.get('reasons', [])
        flags = []
        if q['eligibility'] == 'REVIEW_HOLD':
            flags.append('ALL_REVIEW_HOLDS')
        if q['eligibility'] == 'CANDIDATE_READY':
            flags.append('QUALIFIED_BUT_NOT_ADMITTED')
        if any(any(token in code for token in ('CONFLICT', 'CONTRADICT', 'MISMATCH', 'DISAGREE', 'COMPETING')) for code in reasons):
            flags.append('REPRESENTATION_OR_CLAIM_DISAGREEMENT')
        comparison = proof.get('systematic_designation_comparison')
        if comparison and comparison not in ('EXACT', 'UNPARSEABLE'):
            flags.append('COMPETING_DESIGNATION_COMPARISON')
        if flags:
            packet_path = ROOT / 'run/packets' / keyfile(item['key'])
            selection[item['key']] = {'flags': flags, 'packet_sha256': sha(packet_path),
                                      'eligibility': q['eligibility'], 'reasons': reasons}
            rows[item['key']] = row
    atomic(folder / 'selection.json', {'verified_prefix': number, 'selected': selection,
        'selection_rule': 'Every unresolved REVIEW_HOLD, qualified-not-admitted source, explicit disagreement '
                          'reason, or non-exact systematic-designation comparison. Frozen before requalification.',
        'independently_adjudicated': False})
    permit = permit_from(config['permit'])
    protected_paths = [permit.path, Path(config['concept_registry'])]
    before_hashes = {str(path): sha(path) for path in protected_paths}
    assessments, differences = {}, []
    with ExitStack() as stack, rdBase.BlockLogs():
        import providers
        request = providers.Bridge.request
        def guarded(self, *args, **kwargs):
            response = request(self, *args, **kwargs)
            if response[0] == 'ERROR' and len(response) < 4:
                raise OperationalStop('DOCUMENTARY_AUDIT_TOOL_EXECUTION_FAILURE:' + str(response[2]))
            return response
        stack.enter_context(patch.object(providers.Bridge, 'request', guarded))
        runtime = Runtime(stack, config, permit)
        for ordinal, (key, spec) in enumerate(selection.items(), 1):
            packet_path = ROOT / 'run/packets' / keyfile(key)
            assert sha(packet_path) == spec['packet_sha256']
            packet = read(packet_path)
            source = decode(packet['source'])
            source.validate()
            assert source.revision.source_revision == rows[key]['source_revision']
            fresh, receipt, diagnostics = runtime.engine(packet['engine']).stage_c.lookup.evaluate(
                source.referent, packet['candidates'], packet['total'])
            same = fresh['eligibility'] == spec['eligibility'] and fresh['reasons'] == spec['reasons']
            if not same:
                differences.append({'key': key, 'original': spec,
                                    'fresh_eligibility': fresh['eligibility'], 'fresh_reasons': fresh['reasons']})
            assessments[key] = {
                'designation': rows[key]['designation'], 'source_revision': source.revision.source_revision,
                'packet_sha256': spec['packet_sha256'], 'selected_for': spec['flags'],
                'original_definition': source.referent.definition,
                'original_claims': [dict(id=c.claim_id, kind=c.kind, value=c.value, scope=c.scope,
                    authority=c.authority, document=c.document, locator=c.locator, revision=c.revision,
                    grants=c.grants) for c in source.referent.evidence.claims],
                'original_eligibility': spec['eligibility'], 'original_reasons': spec['reasons'],
                'fresh_eligibility': fresh['eligibility'], 'fresh_reasons': fresh['reasons'],
                'source_correspondence': fresh.get('source_identity_safety', {}),
                'canonical_outcome': rows[key]['status'], 'matching_status': rows[key]['matching_status'],
                'candidate_diagnostics': rows[key].get('candidate_diagnostics'),
                'assessment': 'HELD_SOURCE_EVIDENCE_REPRODUCIBLE' if same else 'NONREPRODUCIBLE_REQUIRES_INVESTIGATION',
                'independent_ground_truth': False}
            if ordinal % 100 == 0:
                print('DOCUMENTARY_AUDIT', ordinal, len(selection), flush=True)
    assert before_hashes == {str(path): sha(path) for path in protected_paths}, 'DOCUMENTARY_AUDIT_CHANGED_A_REGISTRY'
    atomic(folder / 'results.json', {'pass': not differences, 'verified_prefix': number,
        'assessments': assessments, 'nonreproducible': differences,
        'selection_counts': dict(Counter(flag for s in selection.values() for flag in s['flags'])),
        'chemical_policy_changes': 0, 'registry_writes': 0, 'unchanged_registry_hashes': before_hashes,
        'scope': 'Automated documentary consistency and requalification, not independent chemical accuracy.'})
    assert not differences, 'HELD_SOURCE_REQUALIFICATION_CHANGED'
    print('HELD_AND_COMPETING_DOCUMENTARY_AUDIT_PASS', len(assessments), flush=True)


if __name__ == '__main__':
    main()
