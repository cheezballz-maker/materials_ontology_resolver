"""Blind source inspection followed by explicit, journalled prediction reveal."""
import html
import os
import re
from pathlib import Path

import streamlit as st
from rdkit import Chem

from .snapshot import ROOT, Snapshot, encoded, digest
from .store import JUDGMENTS, STATUSES, ReviewStore


def short(uri):
    return str(uri).rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def source_fields(source):
    """Display original representations only; never substitute generated candidates."""
    original = source["original"]
    if source["domain"] == "ChEBI":
        assertions = original["record"]["assertions"]
        fields = [(short(a["predicate"]), a["value"], "ChEBI FULL") for a in assertions if not a.get("children") and str(a.get("value", "")).strip()]
        definitions = [a["value"] for a in assertions if a["predicate"].endswith("IAO_0000115")]
        structures = [(a["value"], short(a["predicate"]), "ChEBI FULL") for a in assertions if a["predicate"].endswith(("/smiles_string", "/inchi_string"))]
        return fields, definitions, structures
    native = original["source"]
    fields = [(a["alias_type"], a["alias"], a.get("source", "Unspecified")) for a in original["aliases"]]
    for key in ("cas_nos", "ec_nos", "functions"):
        fields.extend((key, value, "CosIng") for value in native.get(key, []) or [])
    structures = [(a["alias"], a["alias_type"], a.get("source", "Unspecified")) for a in original["aliases"] if a["alias_type"] in {"SMILES", "INCHI"}]
    return fields, [native["description"]] if native.get("description") else [], structures


def display_graph(value, kind, label, show_structure):
    smiles = value
    if "inchi" in kind.lower():
        try:
            mol = Chem.MolFromInchi(value)
            smiles = Chem.MolToSmiles(mol, isomericSmiles=True) if mol else None
        except Exception:
            smiles = None
    st.caption(label)
    if smiles:
        show_structure(smiles, [(kind, value)])
    else:
        st.write("Depiction unavailable. Original representation:")
        st.code(value, language=None, wrap_lines=True)


def show_source(source, fields_table, show_table, show_structure):
    st.subheader(source["name"], anchor=False)
    st.caption(source["source_key"] + " · Original source evidence")
    fields, definitions, structures = source_fields(source)
    for definition in definitions:
        # Remove source markup for reading, while preserving original text in exports.
        st.write(html.unescape(re.sub(r"<[^>]+>", "", definition)))
    if not definitions:
        st.caption("No source definition or description was saved.")
    st.info("A supplied graph may describe a constituent or example. Its presence alone does not establish the whole source referent.")
    if source["domain"] == "CosIng":
        st.caption("Structures labelled PUBCHEM are imported metadata in the saved CosIng record, not CosIng-authored structures or newly queried evidence.")
    if not structures:
        st.caption("No original molecular structure is available in this source snapshot.")
    for value, kind, origin in structures:
        display_graph(value, kind, "Original source representation · " + origin, show_structure)
    st.markdown("**Source assertions and names**")
    with st.container(height=320, border=False):
        show_table(["Field", "Original value", "Source"], fields)
    if source["domain"] == "ChEBI":
        relations = source["original"].get("relationships", {})
        st.markdown("**Native source relationships**")
        with st.container(height=260, border=False):
            for direction, group in relations.items():
                st.caption(f"{direction.capitalize()}: {group['total']} available; saved {len(group['assertions'])}" + (" (bounded, truncated)" if group["truncated"] else ""))
                show_table(["Subject", "Relationship", "Object", "Pattern"], [
                    (short(r["subject"]), r["predicate"], short(r["object"]), r["pattern"]) for r in group["assertions"]])
    with st.expander("Source provenance and original evidence download"):
        fields_table([(k, str(v)) for k, v in (
            ("Source system", source["source_identity"]["source_system"]),
            ("Source record", source["source_identity"]["source_record_id"]),
            ("Source dataset", source["source_dataset_version"]), ("Source revision", source["source_revision"]))])
        if source["domain"] == "ChEBI":
            fields_table([(k, str(v)) for k, v in source["original"]["source"].items()])
        st.download_button("Download original source evidence", encoded(source), file_name=source["case_id"] + "-source.json", mime="application/json", key="source-download-" + source["case_id"])


def reference_form(store, case, reviewer, state, fields_table):
    prefix = case + reviewer + str(state["head"])
    submitted_before = bool(state["submissions"])
    current = state["current"]
    st.markdown("**1 · Independent source judgment**")
    if submitted_before:
        st.write("Submitted reference: " + JUDGMENTS[current["judgment"]])
        st.write(current["explanation"])
        fields_table([(label, current.get(key)) for label, key in (
            ("Reference SMILES", "structure"), ("Reference InChI", "inchi"),
            ("Identity reference", "identity_reference"), ("Chemical form", "chemical_form"),
            ("Evidence references", "evidence_reference"))])
        st.caption(f"{len(state['submissions'])} retained reference version(s). " + ("Any correction is now post-reveal." if state["revealed"] else "Prediction remains hidden."))
        if not st.checkbox("Correct the submitted reference (retain prior versions)", key=prefix + "-correct"):
            return
    with st.form("reference-" + prefix):
        judgment = st.radio("Reference judgment", list(JUDGMENTS), format_func=JUDGMENTS.get,
                            index=list(JUDGMENTS).index(current["judgment"]) if current.get("judgment") in JUDGMENTS else None)
        exposure = st.radio("Had you seen this record's resolver result before beginning review?", ["No", "Yes", "Unsure"],
                            index=["No", "Yes", "Unsure"].index(current["prior_exposure"]) if current.get("prior_exposure") else None, horizontal=True)
        st.caption("For an exact judgment, specify the identity and separately establish correspondence to the whole source record.")
        structure = st.text_area("Reference molecular structure (SMILES)", current.get("structure", ""), height=68)
        inchi = st.text_area("Reference InChI", current.get("inchi", ""), height=68)
        identity = st.text_input("Exact identity reference / accession", current.get("identity_reference", ""))
        form = st.text_input("Chemical form, charge, stereo, salt / hydrate / component composition", current.get("chemical_form", ""))
        evidence = st.text_area("Evidence reference(s)", current.get("evidence_reference", ""), height=68)
        explanation = st.text_area("Evidence and source-correspondence explanation", current.get("explanation", ""), height=100)
        whole = st.checkbox("The evidence establishes this exact identity for the whole source referent", value=current.get("whole_source_correspondence", False))
        revision_reason = st.text_input("Reason for correcting the previous reference", "") if submitted_before else ""
        a, b = st.columns(2)
        save = a.form_submit_button("Save draft", disabled=submitted_before)
        submit = b.form_submit_button("Submit reference", type="primary")
    if save or submit:
        payload = {"judgment": judgment, "prior_exposure": exposure, "structure": structure, "inchi": inchi,
                   "identity_reference": identity, "chemical_form": form, "evidence_reference": evidence,
                   "explanation": explanation, "whole_source_correspondence": whole, "revision_reason": revision_reason}
        store.append(case, reviewer, "SUBMIT" if submit else "DRAFT", payload, state["head"])
        st.rerun()


def compare(store, case, reviewer, state, source, show_table, fields_table, show_structure):
    st.markdown("**2 · Reveal and compare**")
    if not state["submissions"]:
        st.caption("Submit a reference judgment to enable prediction reveal. Drafts are not reference answers.")
        return
    if not state["revealed"]:
        if st.button("Reveal frozen resolver prediction", key="reveal-" + case):
            store.append(case, reviewer, "REVEAL", {}, state["head"])
            st.rerun()
        return
    prediction = store.prediction(case, reviewer)
    decision, canonical = prediction["decision"], prediction["canonical"]
    fields_table([(k, str(decision.get(k))) for k in ("status", "outcome", "substance_id", "qualification_route", "admission", "matching_status", "search_complete")])
    left, right = st.columns(2)
    with left:
        st.markdown("**Original source representation**")
        structures = source_fields(source)[2]
        if structures:
            value, kind, origin = structures[0]
            display_graph(value, kind, origin + " · original; other representations above", show_structure)
        else:
            st.caption("No source graph saved")
    with right:
        st.markdown("**Frozen canonical target**")
        if canonical:
            st.write(canonical["preferred_name"] + " · " + canonical["substance_id"])
            for structure in canonical["structures"]:
                display_graph(structure["structure_value"], structure["structure_type"], "Canonical representation", show_structure)
        else:
            st.caption("No canonical identity assigned")
    if canonical:
        show_table(["Identifier", "Value"], [(r["identifier_type"], r["identifier_value"]) for r in canonical["identifiers"]])
        st.write("Canonical aliases: " + (", ".join(a if isinstance(a, str) else str(a) for a in canonical["aliases"]) or "None"))
        show_table(["Source system", "Record ID", "Type", "Status"], [
            (r["source_system"], r["source_record_id"], r["association_type"], r["association_status"]) for r in canonical["sources"]])
    # All qualification/support fields are available only after journalled reveal.
    with st.expander("Saved decision reasons, supporting evidence and assignment receipt"):
        for field in ("qualification", "candidate_diagnostics", "qualified_form_assertion", "association", "receipt", "current_mapping", "exact_alias"):
            value = decision.get(field)
            if value:
                st.markdown("**" + field.replace("_", " ").capitalize() + "**")
                render_evidence(value, show_table)
    comparison = state["comparison"] or {}
    with st.form("compare-" + case + reviewer + str(state["head"])):
        outcome = st.radio("Comparison to your submitted reference", ["AGREE", "DISAGREE", "UNCERTAIN"], index=None, horizontal=True)
        issue = st.multiselect("Issues observed", ["Chemical identity", "Source correspondence", "Chemical form", "Alias assignment", "Further evidence required"])
        observations = st.text_area("Additional observations", comparison.get("observations", ""))
        status = st.selectbox("Save as", ["COMPARISON_COMPLETED", "NEEDS_ADJUDICATION", "FINALIZED"])
        submit = st.form_submit_button("Save comparison")
    if submit:
        store.append(case, reviewer, "COMPARE", {"outcome": outcome, "issues": issue, "observations": observations, "status": status}, state["head"])
        st.rerun()


def render_evidence(value, show_table, prefix=""):
    rows = []
    def walk(item, path):
        if isinstance(item, dict):
            for key, child in item.items():
                walk(child, (path + " / " + str(key)).strip(" /"))
        elif isinstance(item, list):
            for i, child in enumerate(item):
                walk(child, path + f" [{i + 1}]")
        else:
            rows.append((path, str(item)))
    walk(value, prefix)
    show_table(["Evidence field", "Saved value"], rows)


def show_review(*, fields_table, show_table, show_structure):
    snapshot = Snapshot()
    store = ReviewStore(snapshot)
    st.subheader("Chemical Review", anchor=False)
    st.caption("Source judgment → submit → reveal → compare. Single-reviewer references are not expert-adjudicated ground truth.")
    if store.provenance == "SYNTHETIC_UI_TEST":
        st.warning("Synthetic UI test store · entries are excluded from human review completion.")
    reviewer = st.text_input("Reviewer identifier", key="chemical-reviewer", placeholder="Your name or stable reviewer ID")
    if not reviewer.strip():
        st.info("176 source records are prepared in Review set A. Enter a reviewer identifier to open your queue. No prediction is revealed automatically.")
        return
    controls = st.columns([2, 1, 2, 3])
    queue = controls[0].selectbox("Review queue", ["Review set A", "Mixed source set"])
    domain = controls[1].selectbox("Source", ["All", "ChEBI", "CosIng"])
    workflow = controls[2].selectbox("Review status", ["All", *STATUSES])
    query = controls[3].text_input("Find source ID or name", key="review-search")
    members = snapshot.membership[queue]
    counts = store.progress(members, reviewer)
    completed = sum(counts[s] for s in ("COMPARISON_COMPLETED", "FINALIZED"))
    submitted = len(members) - counts["NOT_REVIEWED"] - counts["DRAFT"]
    st.caption(f"{len(members)} records · {submitted} references submitted · {completed} comparisons completed · {counts['DRAFT']} drafts · {counts['NEEDS_ADJUDICATION']} needing adjudication")
    st.progress(completed / len(members))
    cases = [c for c in members if (domain == "All" or snapshot.sources[c]["domain"] == domain) and
             query.casefold() in (snapshot.sources[c]["source_key"] + " " + snapshot.sources[c]["source_identity"]["source_record_id"] + " " + snapshot.sources[c]["name"]).casefold() and
             (workflow == "All" or store.state(c, reviewer)["status"] == workflow)]
    nav, panel = st.columns([1, 4], gap="small")
    with nav:
        st.caption(f"{len(cases)} source records · use ↑ / ↓")
        if cases:
            with st.container(height=500, border=True):
                case = st.radio("Source records", cases, format_func=lambda c: snapshot.sources[c]["source_key"],
                                key="review-case-" + digest([queue, domain, workflow, query, reviewer])[:16], label_visibility="collapsed")
        if st.button("Prepare CSV and JSON exports"):
            text, csv_text = store.export(members, reviewer)
            export_dir = ROOT / "exports"
            export_dir.mkdir(exist_ok=True)
            if export_dir.is_symlink() or (hasattr(export_dir, "is_junction") and export_dir.is_junction()):
                raise ValueError("Linked export directories are forbidden")
            stem = ("synthetic-" if store.provenance == "SYNTHETIC_UI_TEST" else "review-") + digest([reviewer, queue, text])[:16]
            for suffix, content in (("json", text), ("csv", csv_text)):
                path = export_dir / (stem + "." + suffix)
                # Exclusive immutable export; identical requests reuse the exact content.
                if not path.exists():
                    with path.open("x", encoding="utf-8", newline="") as f:
                        f.write(content)
                elif path.is_symlink() or path.stat().st_nlink != 1 or path.read_text(encoding="utf-8") != content:
                    raise ValueError("Export path collision")
            st.session_state["review-export"] = (stem, text, csv_text, reviewer, queue)
            st.success("Exports prepared. Unrevealed predictions remain hidden.")
        prepared = st.session_state.get("review-export")
        if prepared and prepared[3:] == (reviewer, queue):
            stem, text, csv_text, _, _ = prepared
            st.download_button("Download JSON", text, file_name=stem + ".json", mime="application/json")
            st.download_button("Download CSV", csv_text, file_name=stem + ".csv", mime="text/csv")
    with panel:
        if not cases:
            st.info("No records match these filters.")
            return
        source = snapshot.source(case)
        state = store.state(case, reviewer)
        st.caption("Review workflow: " + state["status"])
        source_panel, reference_panel = st.columns([1.15, 1])
        with source_panel:
            show_source(source, fields_table, show_table, show_structure)
        with reference_panel:
            reference_form(store, case, reviewer, state, fields_table)
        compare(store, case, reviewer, state, source, show_table, fields_table, show_structure)
        if len(state["submissions"]) > 1:
            with st.expander("Retained reference versions"):
                show_table(["Version", "Judgment", "Provenance", "Explanation", "Revision reason"], [
                    (i + 1, e["payload"]["judgment"], e["payload"]["review_provenance"], e["payload"]["explanation"], e["payload"].get("revision_reason", ""))
                    for i, e in enumerate(state["submissions"])])
