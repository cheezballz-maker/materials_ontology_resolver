"""Evaluation-only timing wrappers around the existing resolver operations."""

from contextlib import ExitStack, contextmanager
from functools import wraps
from time import perf_counter
from unittest.mock import patch

from canonical_registry.identity_sufficiency import contract
from canonical_registry.stage_c import source_identity_safety
from canonical_registry.stage_d.chebi_full import adapter, reader
import creation_transaction
import registry_matcher
import registry_identity_adapter
import registry_candidate_retriever
import transactional_association
import providers


class StageTimings:
    """Keep clocks outside chemistry, evidence, checkpoints and audit decisions."""

    def __init__(self):
        self.current = None
        self.frames = []
        self.patches = ExitStack()

    def _call(self, label, function, *args, **kwargs):
        if self.current is None:
            return function(*args, **kwargs)
        start = perf_counter()
        frame = {"children": 0.0}
        self.frames.append(frame)
        try:
            return function(*args, **kwargs)
        finally:
            elapsed = perf_counter() - start
            self.frames.pop()
            if self.frames:
                self.frames[-1]["children"] += elapsed
            row = self.current.setdefault(label, {"calls": 0, "inclusive": 0.0, "exclusive": 0.0})
            row["calls"] += 1
            row["inclusive"] += elapsed
            row["exclusive"] += max(0.0, elapsed - frame["children"])

    def _wrap(self, target, name, label):
        original = getattr(target, name)

        @wraps(original)
        def measured(*args, **kwargs):
            return self._call(label, original, *args, **kwargs)

        self.patches.enter_context(patch.object(target, name, measured))

    def note(self, label, seconds):
        row = self.current.setdefault(label, {"calls": 0, "inclusive": 0.0, "exclusive": 0.0,
                                              "reported_by_existing_operation": True})
        row["calls"] += 1
        row["inclusive"] += seconds

    def __enter__(self):
        self._wrap(reader.Reader, "lookup", "chebi_index_lookup")
        self._wrap(adapter.Adapter, "translate", "evidence_translation")
        self._wrap(adapter, "describe", "adapter_graph_validation")
        self._wrap(contract.Evaluator, "_graph", "qualifier_graph_validation")
        self._wrap(contract.Evaluator, "evaluate", "evidence_qualification")
        self._wrap(providers.Bridge, "official", "official_structural_validation")
        self._wrap(source_identity_safety.SourceIdentitySafety, "evaluate", "source_correspondence")
        self._wrap(registry_candidate_retriever.RegistryRetriever, "retrieve", "canonical_candidate_search")
        original_match = registry_matcher.RegistryMatcher.match

        def measured_match(instance, *args, **kwargs):
            kwargs = dict(kwargs)
            stages = kwargs.get("timings")
            if stages is None:
                stages = {}
                kwargs["timings"] = stages
            result = self._call("complete_matching", original_match, instance, *args, **kwargs)
            if self.current is not None:
                for label, seconds in stages.items():
                    self.note("matching_" + label, seconds)
            return result

        self.patches.enter_context(patch.object(registry_matcher.RegistryMatcher, "match", measured_match))
        self._wrap(creation_transaction, "assess", "new_identity_admission")
        self._wrap(creation_transaction, "build", "new_identity_construction")
        self._wrap(creation_transaction, "insert", "new_identity_insert")
        self._wrap(creation_transaction, "insert_representations", "new_identity_representations")
        self._wrap(transactional_association.AssociationService, "_associate_locked", "source_association")
        self._wrap(creation_transaction, "encode_audit", "creation_audit_encoding")
        self._wrap(transactional_association, "encode_audit", "association_audit_encoding")
        original_transaction = creation_transaction.CreationService._execute

        def measured_transaction(instance, *args, **kwargs):
            kwargs = dict(kwargs)
            finalize = kwargs.get("finalize")
            if finalize is not None:
                def measured_finalize(*arguments):
                    return self._call("checkpoint_and_alias_publication", finalize, *arguments)
                kwargs["finalize"] = measured_finalize
            return self._call("creation_or_reuse_transaction", original_transaction, instance, *args, **kwargs)

        self.patches.enter_context(patch.object(creation_transaction.CreationService, "_execute", measured_transaction))
        snapshot = registry_identity_adapter.RegistrySnapshot
        original = snapshot.for_locked_writer

        def measured_snapshot(cls, *args, **kwargs):
            result = self._call("registry_snapshot_and_integrity", original, *args, **kwargs)
            if self.current is not None:
                for label, seconds in result.timings.items():
                    self.note("snapshot_" + label, seconds)
            return result

        self.patches.enter_context(patch.object(snapshot, "for_locked_writer", classmethod(measured_snapshot)))
        self._wrap(snapshot, "_logical_digest", "registry_snapshot_digest")
        self._wrap(snapshot, "_read_rows", "registry_read_and_integrity")
        self._wrap(snapshot, "_build_entries", "registry_chemical_inventory")
        self._wrap(creation_transaction, "registry_digest", "creation_canonical_digest")
        return self

    def __exit__(self, *args):
        self.patches.close()

    @contextmanager
    def record(self):
        if self.current is not None:
            raise RuntimeError("Nested timing records are not supported")
        values = {}
        self.current = values
        try:
            yield values
        finally:
            self.current = None
