"""Qualify bounded, fully specified nomenclature with a source-bound species record."""

import re

from canonical_registry.authoritative_lookup.lookup import AuthorityRecord, _attach, normalize
from canonical_registry.chemistry import describe, parse
from canonical_registry.identity_sufficiency.contract import digest, structure_signature
from identity_comparator import compare
from rdkit import Chem


STEMS = {"hexa": 6, "hepta": 7, "octa": 8, "nona": 9, "deca": 10, "undeca": 11, "dodeca": 12}
DIENOL = re.compile(
    r"([1-9]\d?)-(cis|trans)\s*,\s*([1-9]\d?)-(cis|trans)-("
    + "|".join(STEMS) + r")dienol", re.I
)
ALKYL = r"(?:methyl|ethyl|propyl|isopropyl|butyl|isobutyl|tert-butyl|pentyl|hexyl|heptyl|octyl|nonyl|decyl)"
ESTER_ACIDS = {
    "formic acid": "formate", "acetic acid": "acetate", "propionic acid": "propionate",
    "butyric acid": "butyrate", "valeric acid": "valerate", "caproic acid": "caproate",
    "heptanoic acid": "heptanoate", "octanoic acid": "octanoate", "nonanoic acid": "nonanoate",
    "decanoic acid": "decanoate", "benzoic acid": "benzoate",
}
ESTER_DEFINITION = re.compile(
    rf"the ester of ({ALKYL}) alcohol and ({'|'.join(ESTER_ACIDS)})"
)
FORMULA_POINTER = r"conforms to the formula[:.]?"
FUNCTIONAL_CLASS = re.compile(
    rf"(?:{ALKYL} {ALKYL} ketone|{ALKYL} (?:formate|acetate|propionate|butyrate|valerate|caproate|"
    rf"heptanoate|octanoate|nonanoate|decanoate|benzoate)|"
    rf"{ALKYL} {ALKYL} sul(?:f|ph)ide|"
    rf"{ALKYL} methyl ether|"
    rf"di{ALKYL}\s*sul(?:f|ph)ide|"
    r"di(?:methyl|ethyl|propyl|isopropyl|butyl|isobutyl|allyl)\s*disul(?:f|ph)ide)", re.I,
)
ALKENAL_STEMS = {"pent": 5, "hex": 6, "hept": 7, "oct": 8, "non": 9, "dec": 10}
ALKENAL = re.compile(r"(cis|trans)-(\d+)-(" + "|".join(ALKENAL_STEMS) + r")enal", re.I)
ALKANONE_STEMS = {"but": 4, **ALKENAL_STEMS, "undec": 11, "dodec": 12}
ALKANONE = re.compile(r"(" + "|".join(ALKANONE_STEMS) + r")an-(\d+)-one", re.I)
ALKANENITRILE = re.compile(r"(?:eth|prop|" + "|".join(ALKANONE_STEMS) + r")anenitrile", re.I)
ALKANE = re.compile(
    r"(?:meth|eth|prop|" + "|".join(ALKANONE_STEMS)
    + r"|tridec|tetradec|pentadec|hexadec|heptadec|octadec|nonadec|eicos|heneicos|docos)ane", re.I,
)
SPECIES_BINDING = "SPECIFIED_SOURCE_NAME_AND_SPECIES_CAS"


def systematic_name(name):
    # Each alkene carbon bears one hydrogen in this narrow linear primary
    # alcohol grammar. Accordingly cis is Z and trans is E at both positions.
    if not (match := DIENOL.fullmatch(name.strip())):
        return None
    left, right = int(match[1]), int(match[3])
    stem = match[5].lower()
    if not 2 <= left < right - 1 or right >= STEMS[stem] - 1:
        return None
    geometry = {"cis": "Z", "trans": "E"}
    return f"({left}{geometry[match[2].lower()]},{right}{geometry[match[4].lower()]})-{stem}-{left},{right}-dien-1-ol"


def specified_source_name(name):
    from ..referent_verification import LOCANTED
    from ..source_identity_safety import ASSOCIATION, OPEN_BRANCH

    name = name.strip()
    if ASSOCIATION.search(name) or OPEN_BRANCH.search(name) or "/" in name:
        return None
    if match := ALKENAL.fullmatch(name):
        locant = int(match[2])
        stem = match[3].lower()
        if not 2 <= locant < ALKENAL_STEMS[stem] - 1:
            return None
        geometry = "E" if match[1].lower() == "trans" else "Z"
        return f"({locant}{geometry})-{stem}-{locant}-enal", "EXPLICIT_ALKENAL_GEOMETRY"
    if FUNCTIONAL_CLASS.fullmatch(name):
        return name, "DEFINED_FUNCTIONAL_CLASS_SUBSTITUENTS"
    if match := ALKANONE.fullmatch(name):
        if 2 <= int(match[2]) < ALKANONE_STEMS[match[1].lower()]:
            return name, "EXPLICIT_ACYCLIC_KETONE_LOCANT"
        return None
    if ALKANENITRILE.fullmatch(name):
        return name, "EXPLICIT_UNBRANCHED_ALKANENITRILE"
    if ALKANE.fullmatch(name):
        return name, "EXPLICIT_UNBRANCHED_ALKANE"
    if LOCANTED.match(name):
        return name, "EXPLICIT_LOCANTED_NAME"
    return None


def source_definition_check(source, graph, rule, name_parser):
    """Check every recorded definition without relaxing the species evidence."""
    from ..referent_verification import _compare_named_graph

    evidence = source.evidence
    definitions = [c for c in evidence.claims if c.kind == "DEFINITION" and c.qualified("SOURCE_RECORD")]
    if source.definition and not any(c.value == source.definition for c in definitions):
        raise ValueError("SOURCE_DEFINITION_CLAIM_UNVERIFIED")
    observed = []
    designation = normalize(evidence.designation)
    for claim in definitions:
        if claim.entity != evidence.referent or claim.revision != evidence.source_revision:
            raise ValueError("SOURCE_DEFINITION_CLAIM_UNVERIFIED")
        definition = normalize(claim.value)
        if definition == designation:
            kind = "REPEATS_EXPLICIT_DESIGNATION"
        elif definition.startswith(designation + " is "):
            body = definition[len(designation) + len(" is "):]
            description = r"the organic compound"
            if rule == "EXPLICIT_UNBRANCHED_ALKANE":
                description += r"|the saturated straight[- ]chain alkane"
            if re.fullmatch(rf"(?:{description})(?: that {FORMULA_POINTER}|\.)?", body):
                kind = "NO_ADDITIONAL_FORM_ASSERTION"
            else:
                ester = re.fullmatch(rf"{ESTER_DEFINITION.pattern}(?:\. it {FORMULA_POINTER}|\.)?", body)
                if not ester or designation != f"{ester[1]} {ESTER_ACIDS[ester[2]]}":
                    raise ValueError("SOURCE_DEFINITION_SCOPE_UNESTABLISHED")
                kind = "CONCORDANT_MONOESTER_SPECIFICATION"
        else:
            comparison = _compare_named_graph(claim.value, graph, name_parser)
            if comparison != "EXACT":
                raise ValueError("SOURCE_DEFINITION_GRAPH_DISAGREES" if comparison == "DISTINCT"
                                 else "SOURCE_DEFINITION_SCOPE_UNESTABLISHED")
            kind = "CONCORDANT_EXACT_MOLECULAR_DEFINITION"
        observed.append({"claim": claim.claim_id, "assessment": kind})
    return observed


def incomplete_projection_claims(source, candidate, exact):
    """Accept only a provenance-scoped omission of already established stereo."""
    observed = []
    for claim in source.evidence.claims:
        if claim.kind not in {"SMILES", "INCHI"}:
            continue
        graph = describe(claim.value, claim.kind.lower())
        if structure_signature(graph) == candidate:
            observed.append(claim)
    if (not observed or any(c.authority.upper() != "PUBCHEM" or c.grants or
                            c.scope != "SCOPE_UNESTABLISHED" for c in observed)):
        return []
    partial = describe(candidate[0])
    if (not partial["stereo"] or any(s["specified"] == "Specified" for s in partial["stereo"])):
        return []
    stereo_free = parse(exact["smiles"])
    Chem.RemoveStereochemistry(stereo_free)
    neutral = describe(Chem.MolToSmiles(stereo_free, isomericSmiles=True))
    return [c.claim_id for c in observed] if structure_signature(neutral) == candidate else []


class StereoSpeciesBinding:
    """Add a revision-bound nomenclature receipt through the existing evaluator."""

    def __init__(self, lookup, evaluator, references, name_parser, *, specified_names=False):
        self.lookup = lookup
        self.authorities = lookup.authorities
        self.rejected = lookup.rejected
        self.evaluator = evaluator
        self.references = references
        self.name_parser = name_parser
        self.specified_names = specified_names

    def evaluate(self, source, candidates, total, *, authority_source=False):
        decision, receipt, diagnostics = self.lookup.evaluate(source, candidates, total, authority_source=authority_source)
        evidence = source.evidence
        if (authority_source or total != len(candidates) or evidence.holds or
                (decision["eligibility"] != "NEEDS_MORE_EVIDENCE" and not (
                    self.specified_names and decision["resolution_pathway"] == "SUBSTANCE")) or
                evidence.material_scope != "UNESTABLISHED"):
            return decision, receipt, diagnostics
        if any({"SOURCE_GRAPH_FORM_DISAGREEMENT", "TYPED_IDENTIFIER_DISAGREEMENT",
                "AUTHORITY_AND_WAREHOUSE_FORM_DISAGREE", "AUTHORITY_STRUCTURE_DESCRIPTOR_DISAGREES"}
               .intersection(row["assessment"]) for row in diagnostics):
            return decision, receipt, diagnostics
        name = systematic_name(evidence.designation)
        rule = "EXPLICIT_LINEAR_DIENOL_GEOMETRY"
        binding = "EXPLICIT_STEREO_NAME_AND_SPECIES_CAS"
        if (not name or receipt) and self.specified_names and (reading := specified_source_name(evidence.designation)):
            name, rule = reading
            binding = SPECIES_BINDING
        if receipt and binding != SPECIES_BINDING:
            return decision, receipt, diagnostics
        codes = source.identifiers.get("CAS", ())
        if (not name or len(codes) != 1 or any(len(values) > 1 for values in source.identifiers.values()) or
                not any(claim.kind == "NAME" and claim.entity == evidence.referent
                        and claim.revision == evidence.source_revision and claim.value == evidence.designation
                        and claim.qualified("SOURCE_RECORD") for claim in evidence.claims)):
            return decision, receipt, diagnostics
        original_cas = None
        if binding == SPECIES_BINDING:
            original_cas = next((c for c in evidence.claims if c.kind == "IDENTIFIER" and c.namespace == "CAS"
                                 and c.value.strip() == codes[0] and c.entity == evidence.referent
                                 and c.revision == evidence.source_revision and c.qualified()), None)
            if not original_cas:
                return decision, receipt, diagnostics
        ref = self.references.get(codes[0], {})
        diagnostic = {"assessment": ["STEREO_SPECIES_REFERENCE_UNAVAILABLE"], "source_name": evidence.designation,
                      "systematic_name": name, "cas": codes[0]}
        diagnostics.append(diagnostic)
        if (ref.get("status") != "STRUCTURAL_REFERENCE" or ref.get("cas") != codes[0] or
                not ref.get("sha256") or ref.get("url") !=
                "https://webbook.nist.gov/cgi/cbook.cgi?ID=C" + codes[0].replace("-", "")):
            return decision, receipt, diagnostics
        parsed = self.name_parser(name)
        projection_omissions = []
        try:
            if parsed["status"] != "SUCCESS":
                raise ValueError("SYSTEMATIC_NAME_PARSE_FAILED")
            graph = describe(parsed["smiles"])
            reference = describe(ref["inchi"], "inchi")
            stereo = Chem.FindPotentialStereo(parse(graph["smiles"]))
            if binding == SPECIES_BINDING:
                if graph["components"] != 1 or any(graph[k] for k in ("charge", "radicals", "isotopes")) or any(
                        item.specified != Chem.StereoSpecified.Specified for item in stereo):
                    raise ValueError("SOURCE_FORM_OUTSIDE_SPECIFIED_NAME_PATHWAY")
                if rule == "EXPLICIT_ALKENAL_GEOMETRY" and (
                        len(stereo) != 1 or stereo[0].type != Chem.StereoType.Bond_Double):
                    raise ValueError("SOURCE_STEREOCHEMISTRY_UNESTABLISHED")
            elif (len(stereo) != 2 or any(item.type != Chem.StereoType.Bond_Double or
                    item.specified != Chem.StereoSpecified.Specified for item in stereo)):
                raise ValueError("SOURCE_STEREOCHEMISTRY_UNESTABLISHED")
            if (reference["inchikey"] != ref["inchikey"] or compare(graph, reference)["assessment"] != "EXACT"):
                raise ValueError("SOURCE_SPECIES_STRUCTURE_DISAGREES")
            if receipt and compare(graph, describe(decision["specificity"]["smiles"]))["assessment"] != "EXACT":
                raise ValueError("PRIOR_AUTHORITY_FORM_DISAGREES")
            for other in source.graph_signatures:
                if other[2] == graph["inchikey"] and compare(graph, describe(other[0]))["assessment"] == "EXACT":
                    continue
                missing = incomplete_projection_claims(source, other, graph) if rule == "EXPLICIT_ALKENAL_GEOMETRY" else []
                if not missing:
                    raise ValueError("SOURCE_GRAPH_FORM_DISAGREEMENT")
                projection_omissions.extend(missing)
            for candidate in candidates:
                if not any(route.startswith(("PREFERRED_NAME:", "REPORTED_ALIAS:NAME:", "REPORTED_IDENTIFIER:"))
                           for route in candidate["routes"]):
                    continue
                if (candidate["substance_type"] != "chemical" or candidate["ingredient_type"] != "INGREDIENT SUBSTANCE"
                        or candidate["inchikey"] != graph["inchikey"] or
                        compare(graph, describe(candidate["smiles"]))["assessment"] != "EXACT"):
                    raise ValueError("COMPETING_REPORTED_SOURCE_IDENTITY")
            definition_checks = source_definition_check(source, graph, rule, self.name_parser)
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            diagnostic["assessment"] = ["STEREO_SPECIES_BINDING_WITHHELD"]
            diagnostic["reason"] = str(exc)
            return decision, receipt, diagnostics

        authority = AuthorityRecord(
            "NIST:CAS:" + codes[0], "NIST Chemistry WebBook", "INCHI", ref["inchi"], ref["inchikey"],
            (ref["title"],), {"CAS": codes}, ref["url"], "CAS Registry Number and Standard InChI", ref
        )
        attached, candidate_receipt = _attach(
            evidence, authority, None, reference, binding,
            {"binding_value": evidence.designation, "systematic_name": name, "parser_result": parsed,
             "matching_identifiers": {"CAS": codes}, "compared_source_graphs": source.graph_signatures,
             **({"source_definition_checks": definition_checks} if definition_checks else {}),
             **({"nomenclature_rule": rule, "original_identifier_claim": original_cas.claim_id,
                 "stereo_omission_claims": projection_omissions,
                 "identifier_role": "CORROBORATES_EXPLICIT_SOURCE_FORM"} if original_cas else {})},
            [("The species identity corroborates the explicit source nomenclature at this revision."
              if original_cas else
              "Exact binding is restricted to the original fully specified linear dienol designation and revision.")],
        )
        qualified = self.evaluator.evaluate(attached)
        diagnostic["assessment"] = ["STEREO_SPECIES_BINDING_ESTABLISHED"]
        if qualified["eligibility"] != "CANDIDATE_READY":
            return qualified, None, diagnostics
        candidate_receipt["validation"] = {"eligibility": qualified["eligibility"], "reasons": qualified["reasons"],
                                           "official_inchi": qualified.get("official_validation")}
        candidate_receipt["receipt_sha256"] = digest(candidate_receipt)
        return qualified, candidate_receipt, diagnostics
