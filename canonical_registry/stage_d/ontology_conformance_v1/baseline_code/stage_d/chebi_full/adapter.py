"""Translate pinned native ChEBI observations into the existing evidence contract."""

from collections import Counter
from dataclasses import dataclass, replace
from html import unescape
import json
from pathlib import Path
import re

from rdkit import Chem
from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.chemistry import describe, parse
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, WHOLE, digest, structure_signature
from canonical_registry.stage_c.source_identity_safety import OPEN_BRANCH
from canonical_registry.stage_c.evaluation.stereo_binding import specified_source_name
from canonical_registry.stage_d.adapters import envelope
from canonical_registry.stage_d.integration import SourceRecord
from .reader import DEFINITION, FIELDS, OIO, OWL
from .reader import hash_file, values

VERSION = "faithful-chebi-full-adapter-v1"


def plain(value):
    return unescape(re.sub(r"<[^>]*>", "", value)).strip()


def fixed_formula(value):
    """Accept only explicit elemental counts, including dot-separated fixed components."""
    if not value:
        return None
    total = Counter()
    for part in value.split("."):
        coefficient = re.match(r"([1-9][0-9]*)(?=[A-Z])", part)
        multiplier = int(coefficient[1]) if coefficient else 1
        part = part[coefficient.end():] if coefficient else part
        groups = re.findall(r"([A-Z][a-z]?)([1-9][0-9]*)?", part)
        if not groups or "".join(a + n for a, n in groups) != part:
            return None
        for element, count in groups:
            total[element] += multiplier * int(count or 1)
    return dict(total)


def native_names(row):
    names = []
    for ordinal, assertion in enumerate(row["assertions"]):
        predicate = assertion["predicate"]
        if predicate not in {OIO + "has" + k + "Synonym" for k in ("Exact", "Related", "Broad", "Narrow")}:
            continue
        annotations = []
        for axiom in row["annotated_axioms"]:
            children = axiom.get("children", [])
            if (values(children, OWL + "annotatedProperty") == [predicate]
                    and values(children, OWL + "annotatedTarget") == [assertion["value"]]):
                annotations.append(axiom)
        kinds = [t for ax in annotations for t in values(ax.get("children", []), OIO + "hasSynonymType")]
        names.append({"value": assertion["value"], "predicate": predicate, "synonym_types": sorted(set(kinds)),
                      "assertion": ordinal, "annotations": annotations})
    return names


@dataclass(frozen=True)
class Translation:
    source: SourceRecord
    analysis: dict


class Adapter:
    def __init__(self, reader, name_parser):
        self.reader, self.name_parser = reader, name_parser
        self.parser_cache = {}
        self.code_sha256 = hash_file(Path(__file__))

    def _name(self, value):
        query = plain(value)
        if query not in self.parser_cache:
            if not query or len(query) > 350:
                parsed = {"status": "NOT_PARSED", "diagnostic": "BOUNDED_NAME_INPUT"}
            else:
                try:
                    parsed = self.name_parser(query)
                except (ValueError, RuntimeError, OSError) as exc:
                    parsed = {"status": "ERROR", "diagnostic": str(exc)}
            self.parser_cache[query] = {"original": value, "query": query, "result": parsed}
        receipt = self.parser_cache[query]
        try:
            graph = describe(receipt["result"]["smiles"]) if receipt["result"].get("status") == "SUCCESS" else None
        except (ValueError, RuntimeError, KeyError):
            graph = None
        return receipt, graph

    def translate(self, accession):
        packet = self.reader.lookup(accession)
        row = packet["record"]
        analysis = {"adapter_version": VERSION, "adapter_sha256": self.code_sha256,
                    "candidate_graphs": [], "name_checks": [], "scope_evidence": [],
                    "binding": None, "holds": [], "native_scope": "UNESTABLISHED"}
        revision = digest([VERSION, self.code_sha256, packet])
        ref = "ChEBI:" + accession
        entity = ref
        claims = []

        def claim(cid, kind, value, predicate, *, scope="SCOPE_UNESTABLISHED", grants=("SOURCE_RECORD",)):
            c = Claim(cid, kind, value, scope, entity, "ChEBI", grants, packet["source"]["version_iri"],
                      (row["iri"] if row else ref) + " " + predicate, revision)
            claims.append(c)
            return c

        if row is None:
            name = accession
            analysis["holds"].append("CHEBI_SOURCE_ACCESSION_NOT_FOUND")
            names, definition, identifiers = [], "", {}
        else:
            assertions = row["assertions"]
            fields = {key: values(assertions, pred) for key, pred in FIELDS.items()}
            labels = fields["name"]
            name = labels[0] if labels else accession
            names = native_names(row)
            definition = fields["definition"][0] if len(fields["definition"]) == 1 else ""
            identifiers = {}
            for i, value in enumerate(fields["xrefs"]):
                namespace, _, identifier = value.partition(":")
                ns = {"cas": "CAS", "ec": "EC", "unii": "UNII"}.get(namespace.lower(), namespace)
                if ns in {"CAS", "EC", "UNII"}:
                    identifiers.setdefault(ns, []).append(identifier)
                claims.append(Claim(f"xref:{i}", "IDENTIFIER", value, "SCOPE_UNESTABLISHED", entity, "ChEBI",
                                    ("SOURCE_RECORD",), packet["source"]["version_iri"],
                                    row["iri"] + " " + FIELDS["xrefs"], revision, namespace=ns))
            identifiers = {k: tuple(dict.fromkeys(v)) for k, v in identifiers.items()}
            claim("designation", "NAME", name, FIELDS["name"])
            for i, value in enumerate(fields["definition"]):
                claim(f"definition:{i}", "DEFINITION", value, DEFINITION)
            for i, item in enumerate(names):
                claim(f"source-name:{i}", "NAME", item["value"], item["predicate"])
            for key, kind in (("smiles", "SMILES"), ("inchi", "INCHI"), ("inchikey", "INCHIKEY"),
                              ("formula", "NATIVE_FORMULA"), ("charge", "NATIVE_CHARGE"), ("wurcs", "WURCS")):
                for i, value in enumerate(fields[key]):
                    claim(f"{key}:{i}", kind, value, FIELDS[key],
                          grants=("STRUCTURE",) if key in {"smiles", "inchi", "inchikey"} else ("SOURCE_RECORD",))

            lifecycle = packet["lifecycle"]
            if lifecycle not in {"PRIMARY", "VERIFIED_SECONDARY_REDIRECT"} or fields["deprecated"] == ["true"]:
                analysis["holds"].append("CHEBI_OBSOLETE_OR_UNESTABLISHED_SOURCE_IDENTITY")
            else:
                self._qualify(fields, row, packet, names, claims, analysis, revision, entity)

        scope = analysis["native_scope"]
        evidence = Evidence(accession, ref, revision, name, tuple(claims), material_scope=scope,
                            scope_evidence=tuple(analysis["scope_evidence"]), holds=tuple(analysis["holds"]))
        source = SourceReferent(evidence, "ChEBI chemical entity", (name, *(n["value"] for n in names)),
                                definition, identifiers)
        payload = {"native_source": packet, "translation": analysis}
        result = envelope(source, payload)
        result.validate()
        return Translation(result, analysis)

    def _qualify(self, fields, row, packet, names, claims, analysis, revision, entity):
        graphs = []
        for kind in ("smiles", "inchi"):
            for i, raw in enumerate(fields[kind]):
                try:
                    g = describe(raw, kind)
                    analysis["candidate_graphs"].append({"claim": f"{kind}:{i}", "representation": kind,
                                                         "original": raw, "validated_graph": g})
                    graphs.append((kind, g))
                except (ValueError, RuntimeError) as exc:
                    analysis["holds"].append("CHEBI_NATIVE_STRUCTURE_INVALID")
                    analysis["candidate_graphs"].append({"claim": f"{kind}:{i}", "original": raw,
                                                         "error": str(exc)})
        smiles = [g for k, g in graphs if k == "smiles"]
        g = smiles[0] if smiles else next((g for _, g in graphs), None)
        definition = " ".join(plain(d) for d in fields["definition"])
        formulas = fields["formula"]
        variable = any(re.search(r"\)[nmx]|\][nmx]|\bR\d*\b", f) for f in formulas)
        wildcard = any("*" in value for value in fields["smiles"])
        is_class = bool(re.search(r"\b(?:general formula|class of|family of|any member of)\b", definition, re.I))
        if variable:
            analysis["native_scope"] = "VARIABLE"
            analysis["scope_evidence"].extend(["CHEBI_NATIVE_VARIABLE_FORMULA", "SOURCE_DEFINITION_EXPLICIT_CLASS_OR_MIXTURE"])
        if re.match(r"^(?:an? |the )?(?:(?:racemic|equimolar|commercial|complex|isomeric) )?mixture\b",
                    definition, re.I) or re.search(r"\bis (?:an? )?mixture of\b", definition, re.I):
            analysis["native_scope"] = "MIXTURE"
            analysis["scope_evidence"].append("SOURCE_DEFINITION_EXPLICIT_CLASS_OR_MIXTURE")
        if re.search(r"\b(?:representative|illustrative|idealized) (?:chemical |molecular )?(?:structure|repeat)", definition, re.I):
            analysis["scope_evidence"].append("CHEBI_SOURCE_REPRESENTATIVE_STRUCTURE")
            analysis["holds"].append("CHEBI_REPRESENTATIVE_STRUCTURE_WHOLE_SCOPE_UNESTABLISHED")
        if is_class:
            analysis["scope_evidence"].append("CHEBI_DEFINITION_CLASS_SCOPE")
        if wildcard:
            analysis["holds"].append("CHEBI_PARTIAL_OR_VARIABLE_STRUCTURE")
        if g is None:
            if not analysis["holds"] and analysis["native_scope"] == "UNESTABLISHED" and not is_class:
                candidates = [n["value"] for n in names if any(t.endswith("/IUPAC_NAME") for t in n["synonym_types"])]
                for name in candidates[:4]:
                    receipt, graph = self._name(name)
                    analysis["name_checks"].append({"role": "candidate-generation-only", **receipt})
                    if graph:
                        analysis["candidate_graphs"].append({"representation": "OPSIN", "original": name,
                                                             "validated_graph": graph, "correspondence": "UNESTABLISHED"})
            return
        if analysis["holds"] or analysis["native_scope"] != "UNESTABLISHED" or is_class:
            return
        if len({structure_signature(x) for k, x in graphs if k == "smiles"}) > 1:
            analysis["holds"].append("CHEBI_NATIVE_STRUCTURES_DISAGREE")
            return
        # Standard InChI is a projection. Compare each literal with the
        # projection of the original explicit graph, retaining fixed-H in g.
        if (any(x != g["inchi"] for x in fields["inchi"]) or
                any(x != g["inchikey"] for x in fields["inchikey"])):
            analysis["holds"].append("CHEBI_NATIVE_STRUCTURE_DESCRIPTOR_DISAGREES")
            return
        if (len(fields["charge"]) != 1 or not re.fullmatch(r"-?\d+", fields["charge"][0])
                or int(fields["charge"][0]) != g["charge"]):
            analysis["holds"].append("CHEBI_NATIVE_CHARGE_UNCONFIRMED")
            return
        calculated_formula = re.sub(r"[+-]\d*$", "", g["formula"])
        if (len(formulas) != 1 or fixed_formula(formulas[0]) is None
                or fixed_formula(formulas[0]) != fixed_formula(calculated_formula)):
            analysis["holds"].append("CHEBI_NATIVE_FIXED_COMPOSITION_UNCONFIRMED")
            return
        if OPEN_BRANCH.search(plain(fields["name"][0])):
            analysis["holds"].append("SOURCE_WHOLE_BRANCH_SPECIFICATION_MISSING")
            return

        preferred_receipt, preferred_graph = self._name(fields["name"][0])
        analysis["name_checks"].append({"role": "preferred-designation", **preferred_receipt})
        match = preferred_graph and structure_signature(preferred_graph) == structure_signature(g)
        # Typed nomenclature in the native ontology is a claim about this
        # entity. It is distinct from an arbitrary supplied display alias.
        systematic = [n for n in names if any(t.endswith("/IUPAC_NAME") for t in n["synonym_types"])]
        matches = []
        for item in systematic[:12]:
            receipt, named_graph = self._name(item["value"])
            equal = named_graph and structure_signature(named_graph) == structure_signature(g)
            analysis["name_checks"].append({"role": "native-systematic-synonym", "predicate": item["predicate"],
                                           "assertion": item["assertion"], "matches": bool(equal), **receipt})
            if equal:
                matches.append(item)
            elif named_graph:
                analysis["holds"].append("CHEBI_SYSTEMATIC_NAME_GRAPH_DISAGREEMENT")
        if analysis["holds"]:
            return
        nomenclature = specified_source_name(plain(fields["name"][0]))
        if nomenclature and not matches:
            # Related synonyms remain unqualified source terminology. A
            # matching structurally explicit designation may corroborate
            # the preferred nomenclature route without promoting the synonym.
            alternatives = [n for n in names if specified_source_name(plain(n["value"]))]
            for item in alternatives[:12]:
                receipt, named_graph = self._name(item["value"])
                equal = named_graph and structure_signature(named_graph) == structure_signature(g)
                analysis["name_checks"].append({"role": "related-name-comparison-only",
                                               "assertion": item["assertion"], "matches": bool(equal), **receipt})
                if equal:
                    matches.append(item)
        form = self._form(fields, g, analysis)
        if not match or not (matches or form):
            return
        # An exact preferred designation plus a native typed IUPAC assertion,
        # concordant native descriptors and non-variable source context
        # establish the original source's nomenclature-to-graph binding.
        # No canonical alias is produced by this translation.
        if g["components"] > 1 and form is None:
            analysis["holds"].append("CHEBI_FIXED_WHOLE_FORM_SPECIFICATION_UNESTABLISHED")
            return
        analysis["binding"] = {"route": "NATIVE_SYSTEMATIC_DESIGNATION_AND_SOURCE_CONTEXT",
                               "preferred_claim": "designation",
                               "systematic_assertions": [n["assertion"] for n in matches],
                               "nomenclature_rule": nomenclature, "form": form,
                               "native_descriptors_checked": ["SMILES", "InChI", "InChIKey", "formula", "charge"],
                               "relationship_scope": "direct assertions retained without inferred equality"}
        for i, c in enumerate(claims):
            if c.kind == "SMILES" and c.claim_id.startswith("smiles:"):
                claims[i] = replace(c, scope=WHOLE, grants=("STRUCTURE", "REFERENT",
                                   *(("COMPLETE_COMPOSITION",) if form else ())))
            elif c.kind == "INCHI":
                # Native Standard InChI remains an observed descriptor. Its
                # normalized graph must not overwrite explicit ionic forms.
                claims[i] = replace(c, kind="NATIVE_INCHI", grants=("SOURCE_RECORD",))
        if not smiles:
            return
        if form:
            claims.append(Claim("native-whole-form", "FORM_SPECIFICATION", json.dumps(form), WHOLE,
                                entity, "ChEBI", ("FORM", "REFERENT"), packet["source"]["version_iri"],
                                row["iri"] + " native name, formula and component graph", revision))

    def _form(self, fields, graph, analysis):
        if graph["components"] == 1:
            return None
        name = plain(fields["name"][0])
        fragments = Counter(Chem.MolToSmiles(m, isomericSmiles=True) for m in Chem.GetMolFrags(
            parse(graph["smiles"]), asMols=True))
        waters = fragments.get("O", 0)
        hydration = re.search(r"\b(mono|di|tri|tetra|penta|hexa|hepta|octa|nona|deca)?hydrate\b", name, re.I)
        hydration_counts = {"mono": 1, "di": 2, "tri": 3, "tetra": 4, "penta": 5, "hexa": 6,
                            "hepta": 7, "octa": 8, "nona": 9, "deca": 10}
        if hydration:
            fixed = hydration_counts.get((hydration[1] or "").lower())
            if fixed is None or fixed != waters:
                return None
        elif waters:
            return None
        rows = []
        for smiles, count in sorted(fragments.items()):
            g = describe(smiles)
            role = "water" if smiles == "O" else "cation" if g["charge"] > 0 else "anion" if g["charge"] < 0 else "core"
            rows.append({"smiles": smiles, "count": count, "charge": g["charge"], "role": role})
        roles = {r["role"] for r in rows}
        if "cation" in roles and "anion" in roles and roles <= {"cation", "anion", "water"} and graph["charge"] == 0:
            return {"form_kind": "salt", "components": rows}
        if roles == {"core", "water"} and len(rows) == 2:
            return {"form_kind": "hydrate", "components": rows}
        return None
