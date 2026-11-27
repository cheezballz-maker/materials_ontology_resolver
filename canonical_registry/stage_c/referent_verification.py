"""Verify whole-referent scope independently of a provider's molecular graph."""

import re

from canonical_registry.authoritative_lookup.lookup import normalize
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import WHOLE, structure_signature
from identity_comparator import compare
from .nomenclature_binding import NAME_BINDING


VERSION = "stage-c-whole-source-referent-v2"
INCOMPLETE_DEFINITION = re.compile(
    r"\b(?:conforms?|corresponds?|according|shown|represented|given)"
    r"(?:\s+\w+){0,9}\s+(?:formula|structure|figure|diagram)(?:\s+below)?\s*[:.]?\s*$", re.I,
)
VARIABLE_DEFINITION = re.compile(
    r"\b(?:average|mean)\s+(?:(?:molecular|molar|formal)\s+)?(?:repeat count|degree of polymeri[sz]ation|"
    r"number of repeat units|molar ratio)|\bdistribution of (?:oligomers|chain lengths|isomers|homologues)"
    r"|\b(?:technical grade|commercial grade)\s+(?:mixture|blend)"
    r"|\b(?:extract|filtrate|lysate|ferment|powder|polymer|copolymer|mixture|reaction product|aqueous solution)"
    r"\s+(?:of|from|obtained|containing|derived|prepared|resulting)\b", re.I,
)
# An explicit locant can supply structural meaning in a complete, parseable
# source name. Plain synonyms and unqualified names containing digits cannot.
LOCANTED = re.compile(r"^(?:\([\d,RSZE]+\)-)?(?:\d+[a-z]?(?:,\d+[a-z]?)*-|[NOS](?:,[NOS])*-)[a-z]", re.I)
MATERIAL_CATEGORIES = {"VARIABLE_COMPOSITION_OR_DISTRIBUTION", "CONSTITUENT_OR_REPRESENTATIVE_STRUCTURE"}
CONFLICT_REASONS = {
    "SOURCE_IDENTIFIER_STRUCTURE_CONFLICT", "SOURCE_AND_AUTHORITY_CLAIMS_DISAGREE",
    "CONTRADICTORY_EXCLUSIVE_ASSERTIONS",
    "COMPETING_AUTHORITY_STRUCTURAL_FORMS", "COMPETING_QUALIFIED_WHOLE_REFERENTS",
    "INCHIKEY_DISAGREES_WITH_ALL_GRAPHS", "QUALIFIED_STRUCTURES_DIFFER_OR_REPRESENTATION_UNRESOLVED",
    "DISCRETE_STRUCTURE_CONTRADICTS_SOURCE_MATERIAL_SCOPE",
}


def _compare_named_graph(name, graph, parser):
    if not parser or not name or len(name) > 350:
        return "UNRESOLVED"
    try:
        parsed = parser(name)
        if parsed["status"] == "SUCCESS":
            return compare(graph, describe(parsed["smiles"]))["assessment"]
    except (ValueError, RuntimeError, KeyError, TypeError):
        pass
    return "UNRESOLVED"


def _matches_graph(name, graph, parser):
    return _compare_named_graph(name, graph, parser) == "EXACT"


def _matching_documents(source, documents):
    evidence = source.evidence
    for row in documents:
        if (normalize(row["designation"]) != normalize(evidence.designation)
                or row.get("source_system") != evidence.source_reference.partition(":")[0]
                or not all(row.get(field) for field in ("authority", "document", "locator", "observed", "retrieved"))
                or not row["identifiers"] or any(source.identifiers.get(namespace) != (value,)
                                                for namespace, value in row["identifiers"].items())):
            continue
        if row.get("source_revision") and (
                row["source_revision"] != evidence.source_revision or row.get("source_reference") != evidence.source_reference):
            continue
        yield row


def original_whole_structure(evidence, decision):
    if decision.get("evidence_pathway") != "A_DIRECT_STRUCTURE":
        return None
    return next((c for c in evidence.claims if c.claim_id in decision["supporting_claim_ids"] and c.scope == WHOLE
                 and c.entity in {evidence.referent, evidence.source_reference}
                 and c.kind in {"SMILES", "INCHI"} and c.qualified("STRUCTURE", "REFERENT")
                 and (c.binding_revision or c.revision) == evidence.source_revision), None)


def original_exact_form_link(evidence, decision):
    return next((c for c in evidence.claims if c.claim_id in decision["supporting_claim_ids"] and c.scope == WHOLE
                 and c.kind in {"NOMENCLATURE_LINK", "IDENTIFIER_LINK"} and c.qualified("REFERENT", "SPECIFICATION")
                 and (c.binding_revision or c.revision) == evidence.source_revision), None)


def verify_referent(source, decision, receipt, safety, *, documents=(), name_parser=None):
    """Assess a candidate against the original source and applicable specifications."""
    evidence = source.evidence
    reasons = set(decision["reasons"]) | set(safety["reasons"])
    definitions = [c for c in evidence.claims if c.kind == "DEFINITION" and c.entity == evidence.referent
                   and c.revision == evidence.source_revision and c.qualified("SOURCE_RECORD")]
    incomplete = [c.claim_id for c in definitions if INCOMPLETE_DEFINITION.search(c.value)]
    variable = [c.claim_id for c in definitions if VARIABLE_DEFINITION.search(c.value)]
    variable.extend(r["claim_id"] for r in safety["scope_observations"] if r["category"] in MATERIAL_CATEGORIES)
    scoped_docs = list(_matching_documents(source, documents))
    alternatives = [r for r in scoped_docs if r["relationship"] in {"VARIABLE", "ALTERNATE_FORM", "CONSTITUENT"}]
    specificity = decision["specificity"]
    proof = {"version": VERSION, "referent": evidence.referent, "source_reference": evidence.source_reference,
             "source_revision": evidence.source_revision, "source_designation": evidence.designation,
             "source_identifiers": source.identifiers, "original_claims": [c.claim_id for c in definitions],
             "incomplete_definition_claims": incomplete, "variable_definition_claims": sorted(set(variable)),
             "candidate_authority": receipt and receipt.get("authority"), "candidate_document": receipt and receipt.get("record_reference"),
             "candidate_binding": receipt and receipt.get("assertion_type"), "candidate_structure": specificity,
             "material_scope_evidence": scoped_docs, "assessment": "UNDETERMINED",
             "reason": "AFFIRMATIVE_WHOLE_REFERENT_EVIDENCE_MISSING", "basis": None,
             "designation_scope_verified": False}
    if reasons & CONFLICT_REASONS:
        return {**proof, "assessment": "CONFLICTING", "reason": "SOURCE_REFERENT_IDENTITY_CONFLICT"}
    typed_scope = ("SOURCE_DEFINITION_EXPLICIT_CLASS_OR_MIXTURE" in evidence.scope_evidence or
                   any(item == evidence.source_reference + "#substance_type" for item in evidence.scope_evidence))
    if variable or typed_scope:
        return {**proof, "assessment": "VARIABLE", "reason": "SOURCE_ATTESTED_VARIABLE_OR_NONDISCRETE_SCOPE"}
    if alternatives and any(r.get("source_revision") for r in alternatives):
        return {**proof, "assessment": "CONFLICTING", "reason": "REVISION_BOUND_ALTERNATE_FORM_CONFLICT"}
    if decision["eligibility"] != "CANDIDATE_READY" or not specificity or safety["reasons"]:
        return {**proof, "reason": "CANDIDATE_OR_EXISTING_FORM_CHECK_UNRESOLVED"}

    graph = describe(specificity["smiles"])
    exact_docs = [r for r in scoped_docs if r["relationship"] == "EXACT_MOLECULAR_SPECIFICATION"]
    document_comparisons = [
        _compare_named_graph(r.get("systematic_name"), graph, name_parser) for r in exact_docs
    ]
    if "DISTINCT" in document_comparisons:
        return {**proof, "assessment": "CONFLICTING", "reason": "INGREDIENT_SPECIFICATION_GRAPH_CONFLICT"}
    if any(result != "EXACT" for result in document_comparisons):
        return {**proof, "reason": "INGREDIENT_SPECIFICATION_GRAPH_UNCONFIRMED"}
    binding = receipt and receipt["assertion_type"]
    native = (binding == "SOURCE_NATIVE_STRUCTURE_WHOLE" and receipt.get("warehouse_candidate")
              and tuple(source.identifiers.get("UNII", ())) == (receipt["warehouse_candidate"]["source_id"],))
    direct = original_whole_structure(evidence, decision)
    link = original_exact_form_link(evidence, decision)
    basis = None
    if safety["whole_specification_claim"] or native or direct:
        basis = {"kind": "REVISION_BOUND_WHOLE_STRUCTURE",
                 "claim": safety["whole_specification_claim"] or (direct.claim_id if direct else "lookup:structure")}
    elif link:
        basis = {"kind": "ORIGINAL_QUALIFIED_EXACT_FORM_RELATIONSHIP", "claim": link.claim_id}
    elif alternatives:
        return {**proof, "reason": "APPLICABLE_ALTERNATIVE_WITHOUT_REVISION_BOUND_FORM_SELECTION"}
    elif binding == NAME_BINDING:
        typed = receipt["supporting_source_evidence"]
        basis = {"kind": "VALIDATED_NOMENCLATURE_AND_QUALIFIED_SPECIES",
                 "source_name_claim": typed["original_name_claim"],
                 "source_identifier_claim": typed["original_identifier_claim"],
                 "species": receipt["authority_entity"]}
    elif binding in {"EXPLICIT_STEREO_NAME_AND_SPECIES_CAS", "SPECIFIED_SOURCE_NAME_AND_SPECIES_CAS"}:
        typed = receipt["supporting_source_evidence"]
        basis = {"kind": "EXPLICIT_SOURCE_STEREO_AND_SPECIES_REFERENCE" if binding.startswith("EXPLICIT_STEREO")
                 else "EXPLICIT_SOURCE_NOMENCLATURE_AND_SPECIES_REFERENCE",
                 "source_identifier_claim": typed.get("original_identifier_claim"),
                 "nomenclature_rule": typed.get("nomenclature_rule")}
    elif exact_docs:
        basis = {"kind": "APPLICABLE_INGREDIENT_SPECIFICATION", "references": exact_docs}
    else:
        definition = next((c for c in definitions if c.claim_id not in incomplete
                           and normalize(c.value) != normalize(evidence.designation)
                           and _matches_graph(c.value, graph, name_parser)), None)
        if definition:
            basis = {"kind": "SOURCE_MOLECULAR_DEFINITION", "claim": definition.claim_id}
        elif (not incomplete and not safety["scope_observations"] and LOCANTED.match(evidence.designation)
              and any(c.kind == "NAME" and c.value == evidence.designation and c.entity == evidence.referent
                      and c.revision == evidence.source_revision and c.qualified("SOURCE_RECORD")
                      for c in evidence.claims)
              and any(r["category"] == "CONSISTENT_EXACT_IDENTITY"
                      and r.get("basis") == "NIST_SPECIES_CAS_FULL_STANDARD_KEY"
                      for r in safety["identifier_observations"])
              and _matches_graph(evidence.designation, graph, name_parser)):
            basis = {"kind": "EXPLICIT_LOCANTED_SOURCE_NAME_AND_SPECIES_REFERENCE"}
    if basis:
        designation_verified = not alternatives and (native or bool(exact_docs) or basis["kind"] in {
            "APPLICABLE_INGREDIENT_SPECIFICATION", "EXPLICIT_SOURCE_STEREO_AND_SPECIES_REFERENCE",
            "EXPLICIT_SOURCE_NOMENCLATURE_AND_SPECIES_REFERENCE",
            "EXPLICIT_LOCANTED_SOURCE_NAME_AND_SPECIES_REFERENCE", "SOURCE_MOLECULAR_DEFINITION",
            "VALIDATED_NOMENCLATURE_AND_QUALIFIED_SPECIES",
        })
        # Domain correspondence is not a global lexical equivalence claim.
        # In particular an INCI designation can have a different systematic
        # meaning. Preserve the concept mapping but withhold that Alias.
        systematic_designation = _compare_named_graph(evidence.designation, graph, name_parser)
        return {**proof, "assessment": "EXACT", "reason": "AFFIRMATIVE_WHOLE_REFERENT_VERIFIED", "basis": basis,
                "designation_scope_verified": bool(designation_verified),
                "systematic_designation_comparison": systematic_designation,
                "canonical_alias_eligible": bool(designation_verified) and systematic_designation != "DISTINCT"}
    return proof
