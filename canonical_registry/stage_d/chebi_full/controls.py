"""Gate native evidence in memory before fixture matching or canonical admission."""

from contextlib import ExitStack
from dataclasses import asdict
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import read, write
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.authoritative_lookup.lookup import IdentityLookup
from .adapter import Adapter
from .reader import Reader, INDEX

DATA = INDEX.parent
CASES = {
    "CHEBI:17522": ("alditol", False),
    "CHEBI:35459": ("open branch definition", False),
    "CHEBI:17754": ("glycerol whole referent", True),
    "CHEBI:89718": ("two-star without definition", True),
    "CHEBI:13754": ("verified secondary redirect to class", False),
    "CHEBI:27189": ("deprecated without replacement", False),
    "CHEBI:16571": ("representative polymer repeat unit", False),
    "CHEBI:144357": ("explicit mixture", False),
    "CHEBI:39389": ("fixed stereo isomer mixture", False),
    "CHEBI:26710": ("sodium chloride", True),
    "CHEBI:131395": ("covalent/ionic manganese hydrate representation", False),
    "CHEBI:31404": ("fixed citric acid monohydrate", True),
    "CHEBI:209082": ("native SMILES/InChI stereo discrepancy", False),
    "CHEBI:15377": ("specific parent with isotopic subclasses", True),
}


def run():
    started = perf_counter()
    with ExitStack() as stack, rdBase.BlockLogs():
        reader = stack.enter_context(Reader())
        bridge = _bridge(stack)
        adapter = Adapter(reader, bridge.opsin)
        evaluator = Evaluator(bridge.official)
        lookup = SourceIdentitySafety(IdentityLookup(evaluator, {}), evaluator, {}, form_gate=True,
                                      name_parser=bridge.opsin, scope_documents=[])
        results = {}
        for key, (case, expected) in CASES.items():
            t = perf_counter()
            translated = adapter.translate(key)
            translation_seconds = perf_counter() - t
            record = translated.source
            decision, receipt, diagnostic = lookup.evaluate(record.referent, (), 0)
            decision.pop("source_identity_safety_seconds", None)
            accepted = decision["eligibility"] == "CANDIDATE_READY" and decision["resolution_pathway"] == "SUBSTANCE"
            results[key] = {"case": case, "expected_exact": expected, "qualified_exact": accepted,
                            "pass": accepted == expected, "source": asdict(record), "analysis": translated.analysis,
                            "decision": decision, "receipt": receipt, "diagnostic": diagnostic,
                            "translation_seconds": translation_seconds}
            print(key, accepted, decision["reasons"], translated.analysis["holds"], flush=True)
        write(DATA / "controlled_cases.json", {"cases": results, "all_pass": all(r["pass"] for r in results.values()),
              "independent_expert_adjudication": False, "seconds": perf_counter() - started})
        if not all(r["pass"] for r in results.values()):
            raise ValueError("CHEBI_ADAPTER_CHEMICAL_GATE_FAILED")


if __name__ == "__main__":
    run()
