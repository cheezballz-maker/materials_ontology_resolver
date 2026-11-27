"""Read-only audit validation; never executes the resolver or registry writers."""
from collections import Counter
import csv
import hashlib
import importlib.util
import unittest

from .collect_checks import ROOT, read
from .chemistry_checks import mol, features, signature, relation


class AuditValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.final=read(ROOT/'work/final_comparison_v2.json')
        cls.sources=read(ROOT/'work/source_only.json')
        cls.blind={**read(ROOT/'blind/accepted_assessments.json'),**read(ROOT/'blind/unresolved_assessments.json')}

    def test_every_original_source_has_one_complete_audit_row(self):
        with (ROOT/'record_audit.csv').open(encoding='utf-8',newline='') as f:
            rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),1000)
        self.assertEqual({r['source_key'] for r in rows},set(self.sources))
        self.assertEqual(Counter(r['domain'] for r in rows),{'CosIng':650,'ChEBI':350})
        for r in rows:
            self.assertEqual(r['source_revision'],self.sources[r['source_key']]['source_revision'])
            self.assertTrue(all(r[k] for k in ('audit_verdict','evidence_references','scientific_justification','root_cause_category','confidence_or_uncertainty','recommended_next_action')))
            if r['audit_verdict'] in {'UNCERTAIN','JUSTIFIED_ABSTENTION','ADDITIONAL_EVIDENCE_REQUIRED'}:
                self.assertEqual(r['proposed_exact_smiles'],'')

    def test_initial_assessment_hashes_and_original_predictions_unchanged(self):
        from .collect_checks import REGISTRY
        for group in ('accepted','unresolved'):
            seal=read(ROOT/'blind'/f'{group}.freeze.json')
            self.assertEqual(hashlib.sha256((ROOT/'blind'/f'{group}_assessments.json').read_bytes()).hexdigest(),seal['sha256'])
            self.assertEqual(hashlib.sha256((ROOT/'work'/f'{group}_checks.json').read_bytes()).hexdigest(),seal['checks_sha256'])
        pin=read(ROOT/'protocol.json')['frozen_prediction_sha256']
        self.assertEqual(hashlib.sha256((REGISTRY/'stage_d/reliability_1000/data/checkpoint_1000/decisions.json').read_bytes()).hexdigest(),pin)

    def test_accepted_source_assessments_reproduce_from_preserved_pre_reveal_code(self):
        path=ROOT/'work/assess_sources_accepted_v1.py'
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),read(ROOT/'blind/accepted.freeze.json')['assessment_code_sha256'])
        spec=importlib.util.spec_from_file_location('canonical_registry.stage_d.scalability_audit.accepted_v1',path)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        rows=read(ROOT/'work/accepted_checks.json')['records']
        self.assertEqual({k:module.assess(v) for k,v in rows.items()},read(ROOT/'blind/accepted_assessments.json'))

    def test_unresolved_source_assessments_reproduce_without_predictions(self):
        from .assess_sources import assess
        rows=read(ROOT/'work/unresolved_checks.json')['records']
        result={k:assess(v) for k,v in rows.items()}
        for key,supplement in read(ROOT/'work/unresolved_source_supplements.json').items():
            result[key].update(supplement['assessment_updates']);result[key]['source_supplement']=supplement
        self.assertEqual(result,read(ROOT/'blind/unresolved_assessments.json'))

    def test_status_partition_and_no_uncertainty_relabelled_as_negative(self):
        a=[r for r in self.final.values() if r['original_resolver_status']=='RESOLVED_SUBSTANCE']
        u=[r for r in self.final.values() if r['original_resolver_status']=='UNRESOLVED']
        self.assertEqual(len(a),176);self.assertEqual(len(u),824)
        self.assertEqual(Counter(r['audit_verdict'] for r in a),{'SUPPORTED':175,'UNCERTAIN':1})
        self.assertEqual(Counter(r['audit_verdict'] for r in u),{'POTENTIAL_FALSE_REJECT':131,'ADMISSION_CAPABILITY_GAP':5,'JUSTIFIED_ABSTENTION':341,'ADDITIONAL_EVIDENCE_REQUIRED':285,'UNCERTAIN':62})
        for r in u:self.assertFalse(r['original_substance_id'])

    def test_adversarial_refinements_preserve_original_reference(self):
        for key in ('CIC_00026932','CIC_00029718','CIC_00018740','CIC_00003568'):
            self.assertEqual(self.blind[key]['assessment'],'EXACT_IDENTITY_SUPPORTED')
            self.assertEqual(self.final[key]['audit_verdict'],'UNCERTAIN')
            self.assertIn('comparison_justification',self.final[key])
        self.assertEqual(self.final['CHEBI:16424']['audit_verdict'],'JUSTIFIED_ABSTENTION')
        self.assertEqual(self.blind['CHEBI:16424']['assessment'],'EXACT_IDENTITY_SUPPORTED')

    def test_chemical_scope_counterexamples(self):
        self.assertEqual(self.final['CHEBI:15743']['audit_verdict'],'POTENTIAL_FALSE_REJECT')
        self.assertEqual(self.final['CHEBI:17522']['audit_verdict'],'JUSTIFIED_ABSTENTION')
        self.assertEqual(self.final['CHEBI:35459']['audit_verdict'],'UNCERTAIN')
        self.assertEqual(self.final['CIC_00003114']['audit_verdict'],'JUSTIFIED_ABSTENTION')
        self.assertEqual(self.final['CHEBI:190298']['audit_verdict'],'JUSTIFIED_ABSTENTION')
        self.assertEqual(self.final['CHEBI:136921']['audit_verdict'],'POTENTIAL_FALSE_REJECT')

    def test_chemistry_boundaries_are_not_normalized_away(self):
        pairs=[('F/C=C/F',r'F/C=C\F'),('[13CH4]','C'),('CN','C[NH3+]'),
               ('CN','CN.Cl'),('O=C(O)CC(O)(CC(=O)O)C(=O)O','O.O=C(O)CC(O)(CC(=O)O)C(=O)O'),
               ('O=c1[nH]cccc1','Oc1ncccc1')]
        for a,b in pairs:
            with self.subTest(pair=(a,b)):
                self.assertNotEqual(relation(features(mol(a)),features(mol(b))),'EXACT_GRAPH')
        self.assertEqual(signature(mol('OCC(O)CO')),signature(mol('C(C(CO)O)O')))
        for raw in ('CN hydrochloride','CCO arbitrary text','C1CC'):
            with self.assertRaises(ValueError):mol(raw)

    def test_cross_domain_complex_and_form_checks(self):
        x=read(ROOT/'work/adversarial_review_v2.json')
        self.assertEqual(len(x['cross_domain_groups']),9)
        self.assertTrue(all(g['all_exact_graphs_equal'] for g in x['cross_domain_groups']))
        self.assertEqual(len(x['complex_accepted_sources']),26)
        self.assertTrue(all(c['distinct_ids'] and c['distinct_exact_graphs'] and c['fixed_h_distinct'] for c in x['form_controls']))
        self.assertEqual(len(x['alias_assertions']),21)
        self.assertTrue(all(a['present_in_registry'] for a in x['alias_assertions']))

    def test_attention_only_exception_set(self):
        e=read(ROOT/'exceptions.json')
        self.assertEqual(len(e['exceptions']),294)
        self.assertEqual(len({r['source_key'] for r in e['exceptions']}),294)
        for item in e['exceptions']:
            self.assertTrue(item['original_source'])
            self.assertTrue(item['initial_frozen_source_assessment'])
            self.assertTrue(item['reproduction_checks'])


if __name__=='__main__':
    unittest.main()
