"""Preserve native source records while using Stage C evidence adapters."""

from dataclasses import replace

from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.authoritative_lookup.sources import cosing_input
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, WHOLE, digest, structure_signature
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


def with_documented_structure(record, specification, name_parser):
    """Attach a revision-bound, externally documented *explicit* structure.

    This is source evidence, not admission. The adapter requires the actual
    literal structural field and exact designation/identifier correspondence;
    systematic parsing independently checks it. Original source observations
    and the original source revision payload are preserved. A name-only
    document cannot use this route.
    """
    from canonical_registry.chemistry import describe
    record.validate()
    source = record.referent
    e = source.evidence
    required = ("authority", "document", "locator", "observed", "retrieved", "explicit_smiles",
                "designation", "systematic_name", "source_reference", "source_revision")
    if (not all(specification.get(k) for k in required)
            or specification["designation"] != e.designation
            or specification["source_reference"] != e.source_reference
            or specification["source_revision"] != e.source_revision
            or not specification.get("identifiers")
            or any(tuple(source.identifiers.get(ns, ())) != (value,)
                   for ns, value in specification["identifiers"].items())):
        raise ValueError("DOCUMENTED_STRUCTURE_SOURCE_BINDING_UNCONFIRMED")
    if e.holds or e.material_scope not in {"UNESTABLISHED", "MOLECULAR"}:
        raise ValueError("DOCUMENTED_STRUCTURE_CANNOT_OVERRIDE_SOURCE_HOLD_OR_SCOPE")
    graph = describe(specification["explicit_smiles"])
    parsed = name_parser(specification["systematic_name"])
    if (parsed.get("status") != "SUCCESS"
            or structure_signature(describe(parsed["smiles"])) != structure_signature(graph)
            or graph["components"] != 1):
        raise ValueError("DOCUMENTED_STRUCTURE_SYSTEMATIC_OR_COMPONENT_CHECK_FAILED")
    for claim in e.claims:
        if claim.kind in {"SMILES", "INCHI"} and claim.scope == WHOLE and claim.qualified("STRUCTURE", "REFERENT"):
            if structure_signature(describe(claim.value, claim.kind.lower())) != structure_signature(graph):
                raise ValueError("DOCUMENTED_STRUCTURE_CONTRADICTS_QUALIFIED_SOURCE_GRAPH")
    proof = digest(specification)
    claim = Claim("documented-structure:" + proof, "SMILES", specification["explicit_smiles"], WHOLE,
                  e.source_reference, specification["authority"], ("STRUCTURE", "REFERENT"),
                  specification["document"], specification["locator"], proof,
                  binding_revision=e.source_revision)
    return replace(record, referent=replace(source, evidence=replace(e, claims=(*e.claims, claim))))
