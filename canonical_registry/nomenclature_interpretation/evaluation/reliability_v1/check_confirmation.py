"""Score targeted fresh references and extra alias/identifier permutations."""

from collections import Counter
from itertools import chain

from canonical_registry.nomenclature_interpretation.preview import ChemicalEligibilityPreview
from canonical_registry.nomenclature_interpretation.reliability_controls import item, equivalent_variant, duplicate_evidence
from canonical_registry.nomenclature_interpretation.reliability_eval import Bridge, engine, load, normalized, trace_preserved, write


def main():
    reference = load("confirmation_targeted_reference")
    predictions = {r["id"]: r for r in load("confirmation.predictions")}
    results = []
    for key, record in reference.items():
        outcome = predictions[key]
        result = outcome["interpretation"]
        facts = {(a["predicate"], a["value"].casefold()) for a in result["assertions"] if isinstance(a["value"], str)}
        predicates = {p for p, _ in facts}
        expectation = record["expectation"]
        if expectation == "NONTERMINAL_SOURCE_OIL":
            passed = (("reported_preparation_source_phrase", "seed oil") in facts
                      and ("reported_preparation_qualifier", "seed oil") not in facts and not outcome["preview"]["route"])
        elif expectation == "ORGANIC_OXIDE_NEGATIVE":
            passed = not (predicates & {"reported_oxide_name", "reported_inorganic_multimetal_oxide"})
        else:
            passed = not (predicates & {"source_anatomical_structure", "reported_taxon_text"}) and not outcome["preview"]["route"]
        results.append({"id": key, **record, "pass": passed, "predicates": sorted(predicates)})
    write("confirmation_targeted_checks", results)

    bridge = Bridge()
    try:
        framework = engine(bridge)
        preview = ChemicalEligibilityPreview(bridge)
        inputs = {
            "distinct_identifiers": item("ethanol", [("smiles", "CCO"), ("smiles", "OCC")],
                                         [("InChIKey", "LFQSCWFLJHTTHZ-UHFFFAOYSA-N"), ("CAS", "64-17-5"),
                                          ("EC", "200-578-6"), ("MolecularFormula", "C2H6O")]),
            "directional_stereo_pair": item("unspecified QZ sample",
                                            [("smiles", "CC(O)C(=O)O"), ("smiles", "C[C@@H](O)C(=O)O")]),
        }
        metamorphic = []
        for name, sample in inputs.items():
            baseline = framework.interpret(sample)
            expected = normalized(baseline, preview.evaluate(baseline))
            counts = Counter()
            for index in range(10):
                for kind in ("reorder", "duplicate"):
                    variant = equivalent_variant(sample, index)
                    if kind == "duplicate":
                        variant = duplicate_evidence(variant)
                    result = framework.interpret(variant)
                    equivalent = normalized(result, preview.evaluate(result)) == expected
                    counts[(kind, "pass" if equivalent and trace_preserved(variant, result) else "fail")] += 1
            metamorphic.append({"case": name, "counts": {"_".join(k): v for k, v in counts.items()}})
    finally:
        bridge.close()
    write("corrected.supplemental_determinism", metamorphic)
    print(f"Targeted fresh checks: {sum(r['pass'] for r in results)}/{len(results)}")
    print(metamorphic)


if __name__ == "__main__":
    main()
