"""Preserve native source records while using Stage C evidence adapters."""

from dataclasses import replace

from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.authoritative_lookup.sources import cosing_input
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, digest
from canonical_registry.stage_c.evaluation.generalized_qualification import native_chebi
from canonical_registry.stage_c.v3_authority import retained_source_input
from source_concept_models import SourceConcept, SourceRevision
from .integration import SourceRecord


def envelope(source, payload, *, timestamp=None):
    system, delim, record_id = source.evidence.source_reference.partition(":")
    if not delim or not record_id:
        raise ValueError("SOURCE_RECORD_REFERENCE_REQUIRED")
    return SourceRecord(SourceConcept(system, source.record_type, record_id, "primary-record-referent"),
                        SourceRevision(source.evidence.source_revision, payload, timestamp), source)


def cosing(row):
    return envelope(retained_source_input(row, cosing_input(row)),
                    {"concept_id": row["concept_id"], "source": row["parent"], "aliases": row["aliases"]})


def chebi(packet, raw):
    source = native_chebi(packet, raw)
    evidence = source.evidence
    # A second capture of the same record has the same source identity and
    # content revision. The transport timestamp is retained in the capture.
    revision = digest(raw)
    evidence = replace(evidence, source_revision=revision,
                       claims=tuple(replace(c, revision=revision) for c in evidence.claims))
    names = (raw["designation"], *raw.get("alternate_names", ()))
    # Secondary ChEBI accessions are redirects to this native entity, not
    # alternative chemical forms. Preserve them in the raw revision payload.
    identifiers = {k: tuple(v) for k, v in raw.get("identifiers", {}).items() if k in {"CAS", "EC", "UNII"}}
    definition = raw.get("definition", "")
    return envelope(replace(source, evidence=evidence, names=names, identifiers=identifiers, definition=definition),
                    raw, timestamp=raw["last_modified"])


def documented_cosing_source(registered, aliases):
    """Registration plus unqualified source observations when Stage B is absent."""
    ref, rev, designation = (registered[k] for k in ("source_reference", "revision", "designation"))
    cid = registered["concept"]
    parent = registered["original"]["source"]
    if parent["inci"] != designation or any(a["inci_id"] != parent["inci_id"] for a in aliases):
        raise ValueError("COSING_CAPTURE_PARENT_MISMATCH")
    claims = [Claim("designation", "NAME", designation, "SCOPE_UNESTABLISHED", cid, "CosIng", ("SOURCE_RECORD",),
                    ref, "inci", rev)]
    identifiers = {ns: tuple(parent.get(field) or ()) for ns, field in (("CAS", "cas_nos"), ("EC", "ec_nos"))}
    for ns, values in identifiers.items():
        claims.extend(Claim(f"{ns}:{i}", "IDENTIFIER", value, "SCOPE_UNESTABLISHED", cid, "CosIng", (), ref,
                            f"{ns}[{i}]", rev, namespace=ns) for i, value in enumerate(values))
    for alias in aliases:
        if alias.get("alias_type") in {"SMILES", "INCHI", "INCHI_KEY"}:
            claims.append(Claim(alias["inci_alias_id"], alias["alias_type"].replace("INCHI_KEY", "INCHIKEY"),
                                alias["alias"], "SCOPE_UNESTABLISHED", cid, alias.get("source") or "CosIng", (),
                                ref, alias["inci_alias_id"], rev))
    evidence = Evidence(cid, ref, rev, designation, tuple(claims))
    source = SourceReferent(evidence, "CosIng ingredient record", (designation,), parent.get("description") or "",
                            identifiers)
    return envelope(source, {"concept_id": cid, "source": parent, "aliases": aliases})
