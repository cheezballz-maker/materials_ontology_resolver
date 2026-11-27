"""Compare the existing managed index and uncached matching on a frozen Stage D fixture."""

import argparse
from contextlib import ExitStack
from time import perf_counter

from rdkit import rdBase

from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.cosing_pilot.staged_assessment import _bridge
from canonical_registry.identity_sufficiency.contract import Evaluator
from canonical_registry.stage_c import fixture
from canonical_registry.stage_c.form_assertion import qualified_form
from canonical_registry.stage_c.source_identity_safety import SourceIdentitySafety
from canonical_registry.stage_c.workflow import StageC, _adapt
from canonical_registry.stage_d.adapters import chebi
from canonical_registry.stage_d.evaluate import CAPTURE, PRIOR_CHEBI, ROOT as PRIOR
from .cohort import ROOT
from .run import CACHE as RUN_CACHE
from registry_identity_adapter import RegistrySnapshot
from registry_matcher import RegistryMatcher
import derived_index


CACHE = RUN_CACHE.with_name("stage_d_expansion_matching_benchmark_v1.sqlite")


def bench(mode):
    permit, concepts, _ = fixture.open_fixture(PRIOR / "fixture")
    before = file_digest(permit.path)
    if before != read(PRIOR / "checkpoint.json")["files"][0]:
        raise ValueError("Previous frozen registry fixture differs")
    if mode == "managed" and CACHE.exists():
        raise FileExistsError("Matched cold-index benchmark requires the empty expansion cache")
    derived_index.CACHE = CACHE
    start = perf_counter()
    keep = {"CHEBI:52342", "CHEBI:41237", "CHEBI:17561", "CHEBI:32954", "CHEBI:31404"}
    cases = [chebi(packet, row) for path in (CAPTURE, PRIOR_CHEBI)
             for packet in [read(path)] for row in packet["records"] if row["id"] in keep]
    data = []
    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = _bridge(stack)
        evaluator = Evaluator(bridge.official)
        lookup = StageC(permit, concepts, evaluator, {}, lookup_adapter=lambda base: SourceIdentitySafety(
            base, evaluator, {}, form_gate=True, scope_documents=[])).lookup
        actual = read(PRIOR / "decisions.json")["chebi"]
        for case in cases:
            source = case.referent
            decision, receipt, _ = lookup.evaluate(source, (), 0)
            incoming = _adapt(source, decision, receipt, form_assertion=qualified_form(source, decision, receipt)).incoming
            key = case.key.source_record_id
            tick = perf_counter()
            snapshot = RegistrySnapshot(permit.path, use_derived_cache=mode == "managed")
            snapshot_seconds = perf_counter() - tick
            timings = {}
            tick = perf_counter()
            match = RegistryMatcher(snapshot, official_validator=bridge.official).match(incoming, timings=timings)
            seconds = perf_counter() - tick
            if (match["unique_matched_substance_id"] != actual[key]["substance_id"]
                    or not match["uniqueness"]["all_registry_records_examined"]):
                raise ValueError(f"Matching performance benchmark did not preserve the live target for {key}")
            data.append({"case": key, "substance_id": match["unique_matched_substance_id"],
                         "status": match["status"], "admission": match["admission"]["existing_policy_result"]["status"],
                         "snapshot_seconds": snapshot_seconds, "match_seconds": seconds, "breakdown": timings})
    if file_digest(permit.path) != before:
        raise ValueError("Frozen fixture changed")
    write(ROOT / f"matching_{mode}.json", {"fixture_sha256": before, "rows": data, "seconds": perf_counter() - start})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("uncached", "managed"))
    bench(parser.parse_args().mode)

