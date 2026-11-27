import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "warehouse_admission_consolidation"))
import bootstrap  # noqa: F401,E402
from chemistry import ChemicalValidationError, describe, hydrogen_comparison_smiles
from form_characterizer import _features, characterize, interpret
from identity_comparator import compare
from rdkit import Chem, rdBase
from rdkit.Chem import rdinchi
from stereo_comparison import compare as stereo_compare


class CorrectionsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(rdBase.BlockLogs())

    def test_no_stereo_witness_can_precede_symmetry_budget(self):
        same = stereo_compare("CC(C)C", "C(C)(C)C", mapping_limit=1)
        self.assertEqual(same["result"], "NOT_APPLICABLE")
        self.assertEqual(same["mapping_enumeration"], "SINGLE_EXACT_WITNESS")
        self.assertEqual(stereo_compare("CCCO", "CCOC", mapping_limit=1)["reason"],
                         "STEREO_FRAMEWORK_DIFFERENT")
        self.assertEqual(stereo_compare("CCCO", "CCCO free text")["reason"], "STEREO_INPUT_INVALID")

    def test_actual_stereo_requires_mapping_or_abstention(self):
        cases = (
            ("F[C@](Cl)(Br)I", "F[C@@](Cl)(Br)I", "DIFFERENT"),
            ("C[C@H](O)C(O)C", "C[C@@H](O)[C@@H](O)C", "UNKNOWN"),
            ("F/C=C/F", "F/C=C\\F", "DIFFERENT"),
            ("FC=CF", "FC=CF", "UNKNOWN"),
            ("Cl[Pt@SP1](Cl)(N)N", "Cl[Pt@SP1](Cl)(N)N", "UNKNOWN"),
            ("F[C@H](Cl)Br |&1:1|", "F[C@H](Cl)Br |&1:1|", "UNKNOWN"),
        )
        for left, right, expected in cases:
            with self.subTest(left=left, right=right):
                result = stereo_compare(left, right)
                self.assertEqual(result["result"], expected)
                self.assertNotIn("mapping_enumeration", result)
        # A symmetric molecular graph with open or explicit stereo still uses the budget.
        for graph in ("CC(O)C(O)C", "C[C@H](O)[C@H](O)C"):
            with self.subTest(graph=graph):
                self.assertEqual(stereo_compare(graph, graph, mapping_limit=1)["reason"],
                                 "SYMMETRY_ENUMERATION_LIMIT")

    def test_hydrogen_comparison_keeps_input_and_component_form(self):
        for left, right in (("[HH]", "[H][H]"), ("CC.[HH].[HH]", "[H][H].CC.[H][H]")):
            with self.subTest(left=left, right=right):
                a, b = describe(left), describe(right)
                self.assertEqual(compare(a, b)["assessment"], "EXACT")
                self.assertEqual(a["original_input"], left)
                self.assertIn("[HH]", a["smiles"])
                self.assertIn("[HH]", characterize(a)["component_stoichiometry"])
        mixture = interpret(describe("CC.[HH]"), "", {"explicit_structure": True})
        self.assertIn("MULTICOMPONENT_SEMANTICS_UNKNOWN", mixture["reason_codes"])

    def test_hydrogen_differences_are_not_exact(self):
        left = describe("CC.[HH]")
        cases = (
            ("CC.[H][2H]", "isotope_specification"),
            ("CC.[2H][2H]", "isotope_specification"),
            ("CC.[H].[H]", "electronic_state"),
            ("CC.[H+].[H-]", "components"),
            ("CC.[H][H].[HH]", "component_stoichiometry"),
            ("CC.[H][H].[H+]", "protonation_charge"),
            ("CC.O.[H][H]", "components"),
        )
        for right, dimension in cases:
            with self.subTest(right=right):
                self.assertEqual(compare(left, describe(right))["dimensions"][dimension], "DIFFERENT")
        for graph in ("[H][2H]", "[2H][2H]", "[H+]", "[H-]", "[H].[H]"):
            self.assertEqual(hydrogen_comparison_smiles(graph), graph)

    def test_inchi_failure_checks_standard_and_fixed_h(self):
        failure = ("", 2, "Unrecognized bond type: 0", "", "")
        with patch.object(rdinchi, "MolToInchi", return_value=failure):
            with self.assertRaises(ChemicalValidationError) as caught:
                describe("CCO")
        self.assertEqual((caught.exception.code, caught.exception.operation),
                         ("INCHI_GENERATION_FAILED", "STANDARD_INCHI"))
        standard = rdinchi.MolToInchi(Chem.MolFromSmiles("CCO"))
        with patch.object(rdinchi, "MolToInchi", side_effect=[standard, failure]):
            with self.assertRaises(ChemicalValidationError) as caught:
                describe("CCO")
        self.assertEqual(caught.exception.operation, "FIXED_H_INCHI")

    def test_null_and_invalid_contributors_fail_even_after_valid_contributor(self):
        original = Chem.MolFromSmiles("CCO")
        invalid = Chem.MolFromSmiles("[CH5]", sanitize=False)
        for bad in (None, invalid):
            with self.subTest(contributor=bad):
                _features.cache_clear()
                with patch.object(Chem, "ResonanceMolSupplier", return_value=[original, bad]):
                    with self.assertRaises(ChemicalValidationError) as caught:
                        characterize(describe("CCO"))
                self.assertEqual(caught.exception.code, "RESONANCE_VALIDATION_FAILED")
                self.assertEqual(caught.exception.operation, "RESONANCE_CONTRIBUTOR")
                self.assertIn("2", str(caught.exception))

    def test_valid_resonance_and_existing_capability_restrictions(self):
        self.assertTrue(characterize(describe("CC(=O)[O-]"))["resonance_complete"])
        sodium = interpret(describe("CC(=O)[O-].[Na+]"), "", {"explicit_structure": True, "form_kind": "salt"})
        self.assertNotIn("UNSUPPORTED_ELEMENT_CAPABILITY", sodium["reason_codes"])
        self.assertEqual(sodium["form_kind"], "salt")
        for graph, code in (("C[Sn](C)(C)C", "UNSUPPORTED_ELEMENT_CAPABILITY"),
                            ("C[CH2]", "ELECTRONIC_STATE_UNSUPPORTED")):
            with self.subTest(graph=graph):
                self.assertIn(code, interpret(describe(graph), "", {"explicit_structure": True})["reason_codes"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
