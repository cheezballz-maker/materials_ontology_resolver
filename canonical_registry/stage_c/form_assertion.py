"""Translate qualified whole-form claims into the existing admission contract."""

from dataclasses import asdict
import json

from form_characterizer import characterize
from canonical_registry.chemistry import describe
from canonical_registry.identity_sufficiency.contract import Claim, WHOLE, digest, structure_signature


class FormQualificationError(ValueError):
    pass


def qualified_form(source, decision, receipt):
    graph = decision["specificity"]
    evidence = source.evidence
    original = evidence.claims
    claims = original
    if receipt and receipt.get("source_revision") == evidence.source_revision and (
        receipt.get("source_record") == evidence.source_reference
        and receipt.get("referent_scope") == WHOLE
        and receipt.get("receipt_sha256") == digest({k: v for k, v in receipt.items() if k != "receipt_sha256"})
    ):
        claims += tuple(Claim(**row) for row in receipt["qualified_claims"])
    forms = [c for c in claims if c.kind == "FORM_SPECIFICATION" and c.qualified("FORM", "REFERENT")]
    if not forms and graph["components"] == 1:
        return {}
    supported = set(decision["supporting_claim_ids"])
    structures = [c for c in claims if c.claim_id in supported and c.kind in {"SMILES", "INCHI"}
                  and c.qualified("STRUCTURE", "COMPLETE_COMPOSITION")
                  and structure_signature(describe(c.value, c.kind.lower())) == structure_signature(graph)]
    if not forms:
        raise FormQualificationError("WHOLE_FORM_SPECIFICATION_MISSING")
    if not structures or any(
        c.scope != WHOLE or (c.binding_revision or c.revision) != evidence.source_revision
        or not any(s.entity == c.entity and (s.binding_revision or s.revision) == evidence.source_revision
                   for s in structures)
        for c in forms
    ):
        raise FormQualificationError("WHOLE_FORM_SPECIFICATION_UNBOUND")

    assertions = [_checked_components(c, graph) for c in forms]
    if any(row != assertions[0] for row in assertions):
        raise FormQualificationError("COMPETING_WHOLE_FORM_SPECIFICATIONS")
    return {**assertions[0], "source_revision": evidence.source_revision,
            "form_evidence": [asdict(c) for c in forms],
            "composition_evidence": [asdict(c) for c in structures]}


def _checked_components(claim, graph):
    try:
        data = json.loads(claim.value)
        kind, components = data["form_kind"], data["components"]
        if kind not in {"salt", "hydrate"} or not isinstance(components, list) or len(components) < 2:
            raise ValueError
        reported = {}
        for row in components:
            component = describe(row["smiles"])
            key, count, charge, role = component["smiles"], row["count"], row["charge"], row["role"]
            if (component["components"] != 1 or key in reported or type(count) is not int or count < 1
                    or type(charge) is not int or component["charge"] != charge or not isinstance(role, str)):
                raise ValueError
            reported[key] = {"smiles": key, "count": count, "charge": charge, "role": role}
    except (ValueError, RuntimeError, KeyError, TypeError) as exc:
        raise FormQualificationError("WHOLE_FORM_COMPONENT_SPECIFICATION_INVALID") from exc

    observed = characterize(graph)
    counts = {key: row["count"] for key, row in reported.items()}
    if counts != observed["component_stoichiometry"]:
        raise FormQualificationError("WHOLE_FORM_COMPONENTS_DISAGREE")
    roles = {row["role"] for row in reported.values()}
    water = reported.get("O")
    if kind == "salt":
        ions = [row for row in reported.values() if row["role"] != "water"]
        if (roles - {"cation", "anion", "water"} or not {"cation", "anion"} <= roles
                or graph["charge"] != 0
                or any(not (row["charge"] > 0 if row["role"] == "cation" else row["charge"] < 0) for row in ions)):
            raise FormQualificationError("WHOLE_FORM_ION_ROLES_DISAGREE")
    elif roles != {"core", "water"} or len(reported) != 2:
        raise FormQualificationError("WHOLE_FORM_HYDRATE_ROLES_DISAGREE")
    if any(row["role"] == "water" and key != "O" for key, row in reported.items()) or (
        water and water["role"] != "water"
    ):
        raise FormQualificationError("WHOLE_FORM_WATER_ROLE_DISAGREES")
    return {"form_kind": kind, "component_stoichiometry": counts,
            "solvent_counts": {"water": water["count"]} if water else {},
            "components": [reported[key] for key in sorted(reported)]}
