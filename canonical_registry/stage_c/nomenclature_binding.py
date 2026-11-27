"""Bind a complete original name to an independently identified reference species."""

from dataclasses import replace

from canonical_registry.authoritative_lookup.lookup import AuthorityRecord, _attach, normalize
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from form_characterizer import characterize
from identity_comparator import compare
from name_interpretation import interpret_preferred


NAME_BINDING = "VALIDATED_SOURCE_NOMENCLATURE_AND_TYPED_SPECIES"
_BLOCKERS = {"SOURCE_GRAPH_FORM_DISAGREEMENT", "TYPED_IDENTIFIER_DISAGREEMENT",
             "AUTHORITY_AND_WAREHOUSE_FORM_DISAGREE", "AUTHORITY_STRUCTURE_DESCRIPTOR_DISAGREES"}
_PRECISE_BINDINGS = {"EXPLICIT_STEREO_NAME_AND_SPECIES_CAS", "SPECIFIED_SOURCE_NAME_AND_SPECIES_CAS"}


def _original_claim(source, kind, value, namespace="", *, same_record=None):
    e = source.evidence
    return next((c for c in e.claims if c.kind == kind and c.value == value and c.namespace == namespace
                 and c.entity == e.referent and c.revision == e.source_revision and
                 (c.qualified("SOURCE_RECORD") if same_record is None else (
                     c.qualified() and c.authority == same_record.authority and c.document == same_record.document
                     and c.locator != same_record.locator))), None)


def _species(source, receipt, references, cas):
    """Adapters establish the reference field roles before shared comparison."""
    ref = references.get(cas, {})
    if (ref.get("status") == "STRUCTURAL_REFERENCE" and ref.get("cas") == cas
            and ref.get("sha256") and ref.get("title")
            and ref.get("url") == f"https://webbook.nist.gov/cgi/cbook.cgi?ID=C{cas.replace('-', '')}"):
        yield AuthorityRecord("NIST:CAS:" + cas, "NIST Chemistry WebBook", "INCHI", ref["inchi"],
                              ref["inchikey"], (ref["title"],), {"CAS": (cas,)}, ref["url"],
                              "CAS Registry Number and Standard InChI", ref)
    # The native adapter has already checked approved primary chemical scope,
    # structural references, graph, and typed CAS reconciliation. The warehouse
    # preferred name must also correspond to the original, not a related alias.
    if not receipt or receipt["assertion_type"] != "NATIVE_PREFERRED_NAME_AND_SOURCE_GRAPH":
        return
    support = receipt["supporting_source_evidence"]
    candidate = receipt.get("warehouse_candidate") or {}
    provenance = receipt["authority_provenance"]
    if (tuple(support.get("matching_identifiers", {}).get("CAS", ())) == (cas,)
            and normalize(candidate["chemical_name"]) == normalize(source.evidence.designation)
            and provenance.get("sha256") and provenance.get("structure_references")):
        yield AuthorityRecord(receipt["authority_entity"], receipt["authority"], "SMILES",
                              receipt["specificity"]["smiles"], receipt["specificity"]["inchikey"],
                              (candidate["chemical_name"],), {"CAS": (cas,)}, receipt["record_reference"],
                              receipt["structure_reference"], provenance)


class QualifiedNomenclature:
    def __init__(self, lookup, evaluator, references, parser):
        self.lookup, self.evaluator, self.references, self.parser = lookup, evaluator, references, parser
        self.authorities, self.rejected = lookup.authorities, lookup.rejected

    def evaluate(self, source, candidates, total, *, authority_source=False):
        from .evaluation.stereo_binding import source_definition_check
        from .referent_verification import LOCANTED
        from .source_identity_safety import ASSOCIATION, OPEN_BRANCH

        decision, receipt, diagnostics = self.lookup.evaluate(source, candidates, total, authority_source=authority_source)
        e = source.evidence
        codes = source.identifiers.get("CAS", ())
        if (authority_source or e.holds or e.material_scope != "UNESTABLISHED" or total != len(candidates)
                or decision["eligibility"] not in {"NEEDS_MORE_EVIDENCE", "CANDIDATE_READY"}
                or (decision["eligibility"] == "CANDIDATE_READY" and decision["resolution_pathway"] != "SUBSTANCE")
                or any(_BLOCKERS.intersection(d["assessment"]) for d in diagnostics)
                or (receipt and receipt["assertion_type"] in _PRECISE_BINDINGS)
                or not source.preferred_name_graph_retained or len(codes) != 1
                or any(len(values) > 1 for values in source.identifiers.values())
                or ASSOCIATION.search(e.designation) or OPEN_BRANCH.search(e.designation) or "/" in e.designation):
            return decision, receipt, diagnostics
        name = _original_claim(source, "NAME", e.designation)
        identifier = _original_claim(source, "IDENTIFIER", codes[0], "CAS", same_record=name) if name else None
        references = list(_species(source, receipt, self.references, codes[0]))
        if not (name and identifier and references):
            return decision, receipt, diagnostics
        # Deterministic parser success also occurs for retained names and
        # material shorthand. Require a structural locant in an original or
        # independently parsed, typed reference designation for this route.
        if not LOCANTED.match(e.designation) and not any(LOCANTED.match(r.names[0]) for r in references):
            return decision, receipt, diagnostics
        try:
            parsed = self.parser(e.designation)
            if parsed["status"] != "SUCCESS":
                return decision, receipt, diagnostics
            graph = describe(parsed["smiles"])
            reading, _ = interpret_preferred(e.designation, {**parsed, "structure": graph})
            if (reading["status"] != "ESTABLISHED" or graph["inchi_warning"] or graph["components"] != 1
                    or any(graph[k] for k in ("charge", "radicals", "isotopes"))
                    or characterize(graph)["advanced_stereo"]):
                return decision, receipt, diagnostics
            sig = structure_signature(graph)
            if (not source.graph_signatures or any(s != sig for s in source.graph_signatures)
                    or any(c.kind == "INCHIKEY" and c.value != graph["inchikey"] for c in e.claims)
                    or (receipt and structure_signature(decision["specificity"]) != sig)):
                return decision, receipt, diagnostics
            for candidate in candidates:
                if any(route.startswith(("PREFERRED_NAME:", "REPORTED_ALIAS:NAME:", "REPORTED_IDENTIFIER:"))
                       for route in candidate["routes"]) and (
                    candidate["substance_type"] != "chemical" or candidate["ingredient_type"] != "INGREDIENT SUBSTANCE"
                    or candidate["inchikey"] != graph["inchikey"]
                    or compare(graph, describe(candidate["smiles"]))["assessment"] != "EXACT"
                ):
                    return decision, receipt, diagnostics
            checks = source_definition_check(source, graph, NAME_BINDING, self.parser)
            for reference in references:
                ref_graph = describe(reference.structure, reference.structure_type.lower())
                if ref_graph["inchikey"] != reference.inchikey or compare(graph, ref_graph)["assessment"] != "EXACT":
                    conflict = "QUALIFIED_NOMENCLATURE_SPECIES_CONFLICT"
                    denied = self.evaluator.evaluate(replace(e, holds=(conflict,)))
                    return denied, None, [*diagnostics, {"assessment": [conflict], "species": reference.entity}]
                if normalize(reference.names[0]) != normalize(e.designation):
                    other = self.parser(reference.names[0])
                    if other["status"] != "SUCCESS" or compare(graph, describe(other["smiles"]))["assessment"] != "EXACT":
                        return decision, receipt, diagnostics
        except (ValueError, RuntimeError, KeyError, TypeError):
            return decision, receipt, diagnostics

        # Use the existing contract for the chosen entity. Keep all compatible
        # sources as evidence, without counting same-lineage records as votes.
        selected = references[-1]
        attached, proposed = _attach(e, selected, None, graph, NAME_BINDING, {
            "binding_value": e.designation, "original_name_claim": name.claim_id,
            "original_identifier_claim": identifier.claim_id, "matching_identifiers": {"CAS": codes},
            "parser_result": parsed, "source_definition_checks": checks,
            "compatible_species": [{"authority": r.authority, "entity": r.entity, "document": r.document,
                                    "provenance": r.provenance} for r in references],
        }, ["Original parsed designation and typed identifier select the same validated reference species."])
        qualified = self.evaluator.evaluate(attached)
        if qualified["eligibility"] != "CANDIDATE_READY":
            return decision, receipt, diagnostics
        proposed["validation"] = {"eligibility": qualified["eligibility"], "reasons": qualified["reasons"],
                                  "official_inchi": qualified["official_validation"]}
        proposed["receipt_sha256"] = digest(proposed)
        return qualified, proposed, [*diagnostics, {"assessment": [NAME_BINDING], "cas": codes[0]}]
