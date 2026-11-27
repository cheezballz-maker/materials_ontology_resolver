"""Verify retention of exact chemistry in the repaired run on the identical cohort."""

from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.identity_sufficiency.contract import structure_signature
from canonical_registry.stage_c import fixture
from .cohort import CAPTURE_ROOT as FAILED, ROOT
from .run import EXACT


def compare():
    old, new = (read(p / "phase_100_decisions.json") for p in (FAILED, ROOT))
    failure = read(ROOT / "failed_fixture_pin.json")
    permit, concepts, _ = fixture.open_fixture(FAILED / "fixture")
    if ([file_digest(p) for p in (permit.path, concepts.path)] != failure["fixture"] or
            file_digest(FAILED / "phase_100_summary.json") != failure["prior_summary_sha256"] or
            file_digest(FAILED / "phase_100_inputs.json") != file_digest(ROOT / "phase_100_inputs.json") or
            old.keys() != new.keys()):
        raise ValueError("The repaired comparison must preserve its inputs and quarantined fixture")
    outcomes = []
    retained = 0
    for key in old:
        a, b = old[key], new[key]
        if a["status"] == b["status"] == EXACT:
            retained += 1
            if (structure_signature(a["qualification"]["specificity"]) !=
                    structure_signature(b["qualification"]["specificity"])
                    or a["exact_alias"] != b["exact_alias"]):
                raise ValueError(f"Retained exact graph or alias changed for {key}")
        elif a["status"] != b["status"]:
            outcomes.append({"key": key, "designation": a["designation"], "before": a["status"],
                             "after": b["status"], "reason": b["qualification"]["reasons"]})
    if new["CHEBI:17522"]["status"] == EXACT or new["CHEBI:17522"]["exact_alias"]:
        raise ValueError("The alditol source class retained a canonical assertion")
    if any(r["after"] == EXACT for r in outcomes):
        raise ValueError("A new exact admission requires case review before scaling")
    write(ROOT / "phase_100_repair_comparison.json", {"retained_exact_graphs_and_aliases": retained,
         "changed_outcomes": outcomes, "inputs_equal": True, "failed_fixture_preserved": True})


if __name__ == "__main__":
    compare()
