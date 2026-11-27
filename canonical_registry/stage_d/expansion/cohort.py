"""Prepare cumulative cohorts from pinned source records, with no live lookup in execution."""

from collections import Counter
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
import platform
import re

from canonical_registry.authoritative_lookup.lookup import SourceReferent
from canonical_registry.authoritative_lookup.sources import file_digest, read, write
from canonical_registry.chemistry import describe
from canonical_registry.providers import DEFAULT_JAR
from rdkit import rdBase
from canonical_registry.identity_sufficiency.contract import Claim, Evidence, digest
from canonical_registry.stage_d.adapters import chebi, documented_cosing_source, envelope
from canonical_registry.stage_d.evaluate import CAPTURE, COSING_TARGETS, FORM_CONTROLS, HELD, PRIOR_CHEBI
from canonical_registry.stage_d.evaluate import ROOT as PRIOR, PRIOR_RUN, phase_path, sealed_inputs
from canonical_registry.stage_c.evaluation.evidence_expansion import RECOVERY

CAPTURE_ROOT = PRIOR.parent / "expansion"
ROOT = PRIOR.parent / "expansion_corrected"
SEED = "stage-d-expansion-2026-11-v1"
PHASES = {100: (65, 35), 1000: (650, 350), 10000: (6500, 3500)}


def formula_composition(formula):
    """Read a flat fixed-count formula; variable and qualified formulae cannot attest scope."""
    if not isinstance(formula, str):
        return None
    parts = re.findall(r"([A-Z][a-z]?)([1-9][0-9]*)?", formula)
    if not parts or "".join(element + count for element, count in parts) != formula:
        return None
    if len({element for element, _ in parts}) != len(parts):
        return None
    return {element: int(count or 1) for element, count in parts}


def whole_native_scope(raw):
    definition = re.sub(r"<[^>]*>", "", raw.get("definition") or "")
    hierarchy = raw.get("ontology_relations")
    if not isinstance(hierarchy, dict) or not isinstance(hierarchy.get("incoming_relations"), list):
        return "NATIVE_CHEBI_HIERARCHY_SCOPE_UNAVAILABLE"
    if any(r.get("relation_type") == "is a" for r in hierarchy["incoming_relations"]):
        return "NATIVE_CHEBI_SOURCE_HAS_SUBCLASSES_OR_INSTANCES"
    if re.search(r"\b(?:general formula|generic term|class of|group of compounds|family of)\b",
                 definition, re.IGNORECASE):
        return "NATIVE_CHEBI_GENERIC_SOURCE_DEFINITION"
    return None


def native(raw):
    """Keep the full native record; only documented and consistent graphs enter Stage C."""
    key = raw["chebi_accession"]
    if key != f"CHEBI:{raw['id']}" or raw.get("is_released") is not True:
        raise ValueError(f"Unreleased or mismatched ChEBI record {key}")
    name = raw["name"]
    modified = raw.get("modified_on")
    url = f"https://www.ebi.ac.uk/chebi/{key}"
    revision = digest(raw)
    ref = "ChEBI:" + key
    names = tuple(dict.fromkeys([name, *(n["name"] for names in (raw.get("names") or {}).values()
                                         for n in names if n.get("name"))]))
    structure = raw.get("default_structure") or {}
    holds = ()
    chemical_data = raw.get("chemical_data") or {}
    if (modified and raw.get("stars") == 3 and structure.get("is_r_group") is False
            and structure.get("smiles") and structure.get("standard_inchi")
            and structure.get("standard_inchi_key")):
        try:
            graph = describe(structure["smiles"])
            charge = chemical_data.get("charge")
            consistent = (graph["inchi"], graph["inchikey"], graph["charge"]) == (
                structure["standard_inchi"], structure["standard_inchi_key"], charge)
        except (TypeError, ValueError, RuntimeError, KeyError):
            consistent = False
        composition = formula_composition(chemical_data.get("formula"))
        scope_reason = whole_native_scope(raw)
        if not consistent:
            holds = ("NATIVE_CHEBI_NATIVE_FIELDS_DISAGREE",)
        elif graph["components"] != 1:
            holds = ("NATIVE_CHEBI_COMPLETE_COMPONENT_SPECIFICATION_UNVERIFIED",)
        elif scope_reason:
            holds = (scope_reason,)
        elif composition is None or composition != formula_composition(
                re.sub(r"[+-][0-9]*$", "", graph["formula"])):
            holds = ("NATIVE_CHEBI_FIXED_FORMULA_AND_GRAPH_AGREEMENT_UNESTABLISHED",)
        else:
            projected = {"id": key, "url": url, "designation": name, "last_modified": modified,
                         "definition": raw.get("definition") or "", "alternate_names": names[1:],
                         "smiles": structure["smiles"], "inchi": graph["inchi"],
                         "inchikey": graph["inchikey"], "charge": charge}
            old = chebi({"retrieved_at": modified}, projected)
            evidence = replace(old.referent.evidence, source_revision=revision,
                               claims=tuple(replace(c, revision=revision) for c in old.referent.evidence.claims))
            return envelope(replace(old.referent, evidence=evidence), raw, timestamp=modified)
    claim = Claim("name", "NAME", name, "SCOPE_UNESTABLISHED", ref, "ChEBI", ("SOURCE_RECORD",),
                  url, "name", revision)
    evidence = Evidence(key, ref, revision, name, (claim,), holds=holds)
    source = SourceReferent(evidence, "ChEBI chemical entity", names, raw.get("definition") or "", {})
    return envelope(source, raw, timestamp=modified)


def captured_native():
    records, inputs = {}, {}
    for path in sorted(CAPTURE_ROOT.glob("chebi_accession_capture/*.json")):
        capture = read(path)
        inputs[str(path)] = file_digest(path)
        if capture["status"] == "JSON_CAPTURED":
            raw = capture["data"]
            if raw.get("is_released") is True:
                records[raw["chebi_accession"]] = (raw, str(path), capture["retrieved_at"], "accession_control")
    for n in range(1, 4):
        path = phase_path(n) / "chebi_capture.json"
        for url, capture in read(path).items():
            raw = capture.get("data")
            if ("/compound/" in url and isinstance(raw, dict) and raw.get("is_released") is True
                    and raw.get("chebi_accession")):
                records.setdefault(raw["chebi_accession"], (raw, str(path), capture["retrieved_at"], "archived_native"))
        inputs[str(path)] = file_digest(path)
    return records, inputs


def runtime_pins():
    root = Path(__file__).resolve().parents[2]
    packages = ("", "stage_c", "stage_c/evaluation", "identity_sufficiency", "authoritative_lookup",
                "canonical_registry_matching", "canonical_substance_creation", "controlled_identity_reuse")
    files = [p for folder in packages for p in (root / folder).glob("*.py")]
    files.extend([root / "RegistryBridge.java", DEFAULT_JAR])
    return {"python": platform.python_version(), "rdkit": rdBase.rdkitVersion,
            "files": {str(p): file_digest(p) for p in sorted(set(files))}}


def prepare(size):
    cos_count, chebi_count = PHASES[size]
    seal_path = ROOT / f"phase_{size}_seal.json"
    rows_path = ROOT / f"phase_{size}_inputs.json"
    if seal_path.exists():
        raise FileExistsError(seal_path)
    stage_d, rows, _, cyst = sealed_inputs()
    available, pins = captured_native()
    pinned = {p.name: file_digest(p) for p in Path(__file__).parent.glob("*.py")}
    previous = []
    if size != 100:
        previous_size = size // 10
        previous_path = ROOT / f"phase_{previous_size}_inputs.json"
        if file_digest(previous_path) != read(ROOT / f"phase_{previous_size}_seal.json")["cohort"]:
            raise ValueError("Previous cohort changed")
        previous = read(previous_path)
    for packet_path in (CAPTURE, PRIOR_CHEBI):
        packet = read(packet_path)
        for r in packet["records"]:
            available[r["id"]] = (r, str(packet_path), packet["retrieved_at"], "previous_form_or_overlap_control")
        pins[str(packet_path)] = file_digest(packet_path)
    opted = {r["referent"] for r in read(PRIOR_RUN / "comparison.json") if r["after"]["exact"]}
    pins[str(PRIOR_RUN / "comparison.json")] = file_digest(PRIOR_RUN / "comparison.json")
    rank = lambda key: digest([SEED, key])
    selected = {r["key"] for r in previous}
    ordered = list(previous)
    (cysteine,) = cyst["registration"]
    doc = documented_cosing_source(cysteine, cyst["reported_claims"])
    named_controls = set(COSING_TARGETS) | HELD
    named_controls.update(r["concept_id"] for r in rows if r["parent"]["inci"].upper() in {
        "PYRIDOXINE SALICYLATE", "CICLOPIROX OLAMINE", "2-TRANS,6-CIS-NONADIENOL"})

    cosmos = [{"domain": "CosIng", "key": cysteine["concept"], "stratum": "documented_ambiguous",
               "revision": doc.revision.source_revision}]
    ranked = sorted(rows, key=lambda r: rank(r["concept_id"]))
    labels = {r["concept_id"]: ("historical_exact" if r["concept_id"] in opted else r["stratum"]) for r in ranked}
    quotas = {"historical_exact": 16, "broad": 9, "conflict": 7, "forms": 8, "identifier": 6, "defined_graph": 8}
    def append_cos(r, kind):
        cosmos.append({"domain": "CosIng", "key": r["concept_id"], "stratum": kind, "revision": r["revision"]})
    for r in ranked:
        if r["concept_id"] in named_controls:
            append_cos(r, "historical_control")
    for kind, count in quotas.items():
        for r in [r for r in ranked if labels[r["concept_id"]] == kind and r["concept_id"] not in named_controls][:count]:
            append_cos(r, kind)
    cosmos.extend({"domain": "CosIng", "key": r["concept_id"], "stratum": "hash_sample:" + r["stratum"],
                   "revision": r["revision"]} for r in ranked)
    selected_cos = list({r["key"]: r for r in reversed(cosmos) if r["key"] not in selected}.values())
    selected_cos.sort(key=lambda r: (r["stratum"].startswith("hash_sample:"), rank(r["key"])))
    if previous:
        judged = read(RECOVERY / "reference_review.json")
        recovered = [r for r in read(RECOVERY / "fresh.json") if r["concept_id"] in HELD and
                     r["concept_id"] not in selected and
                     judged[r["concept_id"]]["judgment"] == "PROVISIONAL_EXACT_MISSED"]
        selected_cos = [{"domain": "CosIng", "key": r["concept_id"], "stratum": "historical_control",
                         "revision": r["revision"]} for r in recovered] + selected_cos
        for name in ("fresh.json", "reference_review.json", "reference_capture.json"):
            pins[str(RECOVERY / name)] = file_digest(RECOVERY / name)
    need_cos = cos_count - sum(r["domain"] == "CosIng" for r in previous)
    need_chebi = chebi_count - sum(r["domain"] == "ChEBI" for r in previous)
    chebi_ids = sorted((key for key in available if key not in selected), key=lambda key: (
        available[key][3] != "previous_form_or_overlap_control",
        not (available[key][3] == "accession_control" and not available[key][0].get("default_structure")),
        rank(key)))
    if len(selected_cos) < need_cos or len(chebi_ids) < need_chebi:
        raise ValueError(f"Insufficient pinned candidates: CosIng {len(selected_cos)} of {need_cos}, "
                         f"ChEBI {len(chebi_ids)} of {need_chebi}")
    chebis = []
    for key in chebi_ids[:need_chebi]:
        raw, path, date, stratum = available[key]
        chebis.append({"domain": "ChEBI", "key": key, "stratum": stratum,
                       "source": path, "retrieved_at": date, "raw": raw})
    ordered.extend(sorted([*selected_cos[:need_cos], *chebis], key=lambda r: (
        0 if r["key"] in COSING_TARGETS else 2 if r["key"] in COSING_TARGETS.values() else 1, rank(r["key"]))))
    if len({(r["domain"], r["key"]) for r in ordered}) != size:
        raise ValueError("Cohort contains duplicate source keys")
    write(rows_path, ordered)
    write(seal_path, {"seed": SEED, "cohort": file_digest(rows_path), "stage_d_inputs": stage_d,
                      "sources": pins, "code": pinned, "runtime": runtime_pins(),
                      "frozen_at": datetime.now(timezone.utc).isoformat(),
                      "strata": dict(Counter(r["domain"] + ":" + r["stratum"] for r in ordered))})
    return ordered
