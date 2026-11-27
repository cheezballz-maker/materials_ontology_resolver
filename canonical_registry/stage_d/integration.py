"""Persist source revisions and Stage C decisions through the existing transaction."""

from contextlib import closing
from dataclasses import asdict, dataclass, replace
import json

from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c.fixture import reader
from canonical_registry.stage_c.form_assertion import FormQualificationError, qualified_form
from canonical_registry.stage_c.workflow import _adapt
from adapter_registry import AdaptedRecord
from correspondence_models import IncomingConcept
from creation_transaction import CreationTransactionFailure
from evidence_adapter_contract import EvidencePackage
from registry_matching_models import MatchingInput, RetrievalPolicy
from source_concept_models import SourceConcept, SourceRevision, canonical


VERSION = "stage-d-source-substance-v1"


@dataclass(frozen=True)
class SourceRecord:
    key: SourceConcept
    revision: SourceRevision
    referent: SourceReferent

    def validate(self):
        self.key.validate()
        e = self.referent.evidence
        if (e.source_reference != f"{self.key.source_system}:{self.key.source_record_id}"
                or self.referent.record_type != self.key.source_record_type
                or not e.source_revision or e.source_revision != self.revision.source_revision
                or not isinstance(self.revision.payload, dict) or not self.revision.payload):
            raise ValueError("SOURCE_ENVELOPE_BINDING_MISMATCH")


class _CheckpointCommitted(Exception):
    pass


class CrossDomainIntegration:
    """Use Stage C chemistry and the shared source/identity transaction."""

    def __init__(self, stage_c, *, evidence_version):
        if not evidence_version:
            raise ValueError("PINNED_EVIDENCE_VERSION_REQUIRED")
        self.stage_c = stage_c
        self.evidence_version = evidence_version

    def _saved(self, request, record):
        with closing(reader(self.stage_c.permit.path)) as db:
            row = db.execute(
                "SELECT r.result_json, a.substance_id, a.validated_revision_id FROM stage_c_request r "
                "LEFT JOIN current_exact_association a ON a.concept_id=? "
                "AND a.validated_revision_id=json_extract(r.result_json,'$.source_revision_id') "
                "WHERE r.source_key=?",
                (record.key.concept_id, request),
            ).fetchone()
        if row:
            result = json.loads(row[0])
            result["current_mapping"] = {"substance_id": row[1], "revision_id": row[2]} if row[1] else None
            return result
        return None

    def process(self, record, candidates=(), total=None, *, authority_source=False, failure_injector=None):
        record.validate()
        total = len(candidates) if total is None else total
        request = "stage-d:" + digest([VERSION, self.evidence_version, asdict(record), candidates, total, authority_source])
        if cached := self._saved(request, record):
            return {**cached, "checkpoint_replay": True}

        source = record.referent
        decision, receipt, diagnostics = self.stage_c.lookup.evaluate(
            source, candidates, total, authority_source=authority_source)
        decision.pop("source_identity_safety_seconds", None)
        assertion = {}
        if decision["eligibility"] == "CANDIDATE_READY" and decision["resolution_pathway"] == "SUBSTANCE":
            try:
                assertion = qualified_form(source, decision, receipt)
            except FormQualificationError as exc:
                decision = {**decision, "eligibility": "REVIEW_HOLD", "reasons": [str(exc)]}

        key, rev = record.key, record.revision
        provenance = {"referent_key": key.referent_key, "source_revision": rev.source_revision, "workflow": VERSION}
        exact_eligible = (decision["eligibility"] == "CANDIDATE_READY" and decision["resolution_pathway"] == "SUBSTANCE")
        if exact_eligible:
            adapted = _adapt(source, decision, receipt, form_assertion=assertion).incoming
            incoming = replace(adapted, concept=replace(adapted.concept, source_concept_id=key.concept_id,
                                                        provenance=provenance))
        else:
            # Store unresolved source records through the same transaction.
            # Candidates remain in the decision and are never structural claims.
            package = EvidencePackage(key.source_system, key.source_record_type, key.source_record_id, provenance)
            package.source_attributes = {"qualification": decision, "authority_receipt": receipt}
            concept = IncomingConcept(key.concept_id, package, {}, "UNESTABLISHED", provenance)
            incoming = MatchingInput(concept, source.evidence.designation, evidence_origin=VERSION)

        def save(db, transaction):
            if db.execute("SELECT 1 FROM stage_c_request WHERE source_key=?", (request,)).fetchone():
                raise _CheckpointCommitted()
            association = transaction["association"]
            target = transaction["substance_id"] if association["exact_current"] else None
            designation = source.evidence.designation
            alias = designation.strip()
            proof = decision.get("source_identity_safety", {}).get("source_referent_verification", {})
            alias = alias if (target and receipt and proof.get("designation_scope_verified")
                              and proof.get("canonical_alias_eligible", True)
                              and receipt["supporting_source_evidence"].get("binding_value") == designation
                              and alias and all(ord(c) >= 32 for c in alias)) else None
            result = {
                "source_system": key.source_system, "source_record_id": key.source_record_id,
                "source_concept_id": key.concept_id, "source_revision": rev.source_revision,
                "source_revision_id": association["revision_id"], "designation": designation,
                "status": "RESOLVED_SUBSTANCE" if target else "UNRESOLVED",
                "substance_id": target, "qualification": decision, "qualification_route": decision["evidence_pathway"],
                "receipt": receipt, "candidate_diagnostics": diagnostics, "qualified_form_assertion": assertion,
                "exact_alias": alias, "association": association, "event_id": transaction["event_id"],
                "outcome": transaction["outcome"], "matching_status": transaction["matching"]["status"],
                "search_complete": transaction["matching"]["uniqueness"]["all_registry_records_examined"],
                "admission": transaction["matching"]["admission"]["existing_policy_result"]["status"],
                "transaction_seconds": transaction["transaction_seconds"],
            }
            db.execute("INSERT INTO stage_c_request VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (request, rev.source_revision, request, designation, result["status"], target, None,
                        result["event_id"], "mapsToSubstance" if target else None, canonical(result)))
            if alias:
                db.execute("INSERT OR IGNORE INTO substance_alias VALUES(?,?)", (target, alias))
                db.execute("INSERT INTO stage_c_exact_alias VALUES(?,?,?,?)",
                           (request, target, alias, receipt["receipt_sha256"]))

        try:
            self.stage_c.creation._execute(AdaptedRecord(key, rev, incoming), request,
                                            retrieval_policy=RetrievalPolicy(exhaustive=exact_eligible, max_candidates=750),
                                            failure_injector=failure_injector, finalize=save)
        except CreationTransactionFailure as exc:
            if not isinstance(exc.__cause__, _CheckpointCommitted):
                raise
            return {**self._saved(request, record), "checkpoint_replay": True}
        return self._saved(request, record)
