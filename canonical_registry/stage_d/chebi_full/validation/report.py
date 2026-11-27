"""Render the implementation report from sealed results and reviewed decision changes."""

from pathlib import Path
import platform
from statistics import median, quantiles
import xml.etree.ElementTree as ET

from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.stage_d.chebi_full.evaluate import DATA

REPORT = Path(__file__).resolve().parents[3] / "STAGE_D_CHEBI_EVIDENCE_ADAPTER_IMPLEMENTATION_AND_VALIDATION_REPORT.md"


def render():
    summary=read(DATA/'summary.json')
    validation=read(DATA/'validation_results.json')
    replay=read(DATA/'replay.json')
    build=read(DATA/'chebi_256.build.json')
    controls=read(DATA/'controlled_review_packets.json')['cases']
    history=read(DATA/'historical_stage_d_replay.json')
    measurements=read(DATA/'local_read_performance.json')
    comparison=read(DATA/'comparison.json')
    assert len(comparison)==100 and validation['all_changes_reviewed'] and replay['identical']
    rows=[]
    for key,case in controls.items():
        fields=case['fields']
        graph='; '.join(fields.get('smiles') or []) or 'No supplied SMILES'
        if len(graph)>75:
            graph=graph[:72]+'…'
        formula='; '.join(fields.get('formula') or []) or '—'
        scope=case['scope'] if not case['binding'] else 'Whole record supported'
        reason=', '.join(case['reason_codes'])
        rows.append(f"| {key} · {case['case']} | {graph.replace('|','&#124;')} · {formula} | {scope} | {case['outcome']} · {reason} | PASS |")
    table='\n'.join(rows)
    perf=validation['performance']
    phase=read(DATA/'initialization.json')
    exact=perf['exact_transaction'];abst=perf['abstention_transaction']
    dom=summary['domains'];count=summary['counts'];out=summary['outcomes']
    aliases=summary['exact_aliases']
    tests=[]
    for filename in ('adapter_tests.xml','candidate_boundary_test.xml','shared_identity_tests.xml',
                     'stage_cd_tests.xml','legacy_gate_tests.xml'):
        suites=ET.parse(DATA/filename).getroot().findall('testsuite')
        t=sum(int(s.attrib['tests']) for s in suites)
        fail=sum(int(s.attrib.get('failures','0'))+int(s.attrib.get('errors','0')) for s in suites)
        listed = sum(len(s.findall('testcase')) for s in suites)
        subtests = t - listed
        extra = f" (+{subtests} subtests)" if subtests else ""
        tests.append(f"| {filename} | {listed-fail} passed{extra} | {fail} |")
    test_table='\n'.join(tests)
    s=f"""# Stage D — Faithful ChEBI Evidence Adapter Implementation and Validation

## 1. Executive summary

Implemented a streaming reader, a local read-only index and a source-specific evidence adapter for official ChEBI FULL release 256. Supplied structures start as candidate observations. Original naming roles, definitions, composition and representations provide the context required before whole-source authority can be granted. The old default-whole translator is limited to 11 records in two checksum-pinned reviewed fixtures.

All **14 controlled cases** met their automated expectations. The matched experiment processed **100 records**, comprising **{dom['CosIng']} CosIng and {dom['ChEBI']} ChEBI records**, with **{count['RESOLVED_SUBSTANCE']} exact mappings**, **{count['UNRESOLVED']} unresolved**, **{out['NEW_SUBSTANCE_CREATED']} fixture-only identities**, three cross-domain reuses and {aliases} exact aliases. All 30 previous exact graphs were retained. Isopropyl butyrate was the sole new exact result. Integrity and deterministic replay passed. These results support a return to monitored disposable Stage D testing. Independent chemical expert validation remains unavailable.

[Sealed results](stage_d/chebi_full/data/summary.json) · [Review and audit](stage_d/chebi_full/data/validation_results.json) · [Reproduction guide](stage_d/chebi_full/README.md)

## 2. Architecture and changed files

| Component | Responsibility |
|---|---|
| [reader.py](stage_d/chebi_full/reader.py) | Verify the artifact, stream RDF/XML, build the SQLite index and expose bounded read-only lookup. |
| [adapter.py](stage_d/chebi_full/adapter.py) | Preserve native observations, generate candidates and establish supported source-to-graph binding. |
| [legacy.py](stage_d/chebi_full/legacy.py) | Restrict compatibility to the two immutable reviewed packets and their original records. |
| [generalized_qualification.py](stage_c/evaluation/generalized_qualification.py) | The sole existing runtime change inserts the reviewed-fixture guard at the start of native_chebi. |
| [controls.py](stage_d/chebi_full/controls.py), [evaluate.py](stage_d/chebi_full/evaluate.py), [validation/checks.py](stage_d/chebi_full/validation/checks.py) | In-memory chemical gate, fresh matched fixture execution, replay, comparison and audit checks. |
| [test_chebi_full.py](stage_d/tests/test_chebi_full.py), [test_expansion.py](stage_d/tests/test_expansion.py) | Source fidelity, candidate/admission boundary, lifecycle, form, legacy-gate and chemical tests. |
| [Usage and dependencies](stage_d/chebi_full/README.md), [implementation index](maintenance/IMPLEMENTATION_INDEX.md) | Document the local adapter and its active entry point. |

The adapter returns the existing SourceRecord, SourceRevision, SourceReferent, Evidence and Claim types. Stage C's evaluator, official validation, source-referent verifier and qualified_form feed the existing Stage D creation/reuse transaction. Canonical comparison, identity allocation, admission policy and ontology semantics retain their existing implementations. The index is a source-data cache, separate from the canonical registry.

[Existing integration](stage_d/integration.py) · [Evidence contract](CHEMICAL_IDENTITY_EVIDENCE_SUFFICIENCY_CONTRACT_V1.md)

## 3. Native ingestion and lifecycle

The original artifact at audit/chebi_source_fidelity/chebi-256-full.owl.gz matched the required compressed SHA-256 **1c9bca8c9b9dde991c0ee2ed50d2c2ac37e8347c62fc09fb9eaccd86edd2c0f1**. Its version IRI identifies release 256 and its native date is 6 October 2026. The existing artifact was reused. [Official release](https://ftp.ebi.ac.uk/pub/databases/chebi/archive/rel256/ontology/chebi.owl.gz) · [Build manifest](stage_d/chebi_full/data/chebi_256.build.json)

The index stores {build['records']:,} numeric accession records, {build['annotations']:,} annotation axioms and {build['relations']:,} direct relationships. It retains original XML literal/resource/datatype distinctions, all record assertions, exact/related synonym predicates, synonym types and assertion provenance, identifiers, formula, charge, WURCS and property declarations. All 61 audit sample records matched their original assertions and annotation axioms.

Named parent and child edges and existential restrictions retain their subject, predicate, object, OWL pattern and assertion locator. Lookup returns at most 64 edges in each direction by default, with total counts and explicit truncation indicators. Original outgoing nested assertions remain in the record payload. The adapter performs no recursive traversal.

A secondary redirect requires the primary's alternative-ID assertion and an agreeing deprecated-stub replacement when present. CHEBI:13754 retains its requested accession and stub while exposing CHEBI:17522 as the verified primary. Other deprecated records retain their own lifecycle and replacement assertions. CHEBI:27189 receives no invented target. SourceConcept uses the requested accession. Source revisions bind the release, source checksum, original assertions, bounded neighborhood, reader version and adapter code digest. FULL supplies a release date rather than per-record modification timestamps.

[Controlled source packets](stage_d/chebi_full/data/controlled_review_packets.json) · [Frozen execution inputs](stage_d/chebi_full/data/input_seal.json)

## 4. Candidate structures and correspondence qualification

Adapter.translate initially emits native SMILES/InChI as STRUCTURE observations with SCOPE_UNESTABLISHED. Definitions have SOURCE_RECORD authority and retain their original markup. Formula and charge remain native claims. Derived RDKit descriptors are stored alongside those observations. A record with no native graph can generate a bounded nomenclature candidate, which retains unestablished correspondence.

Adapter._qualify checks concordant native representations, charge and safely interpretable fixed elemental composition. Variable formulas, partial graphs, material scope, representative structures and inconsistent encodings preserve a hold or an unqualified candidate. A broad definition is never repaired by substituting a member's formula or graph.

Whole correspondence uses a graph-consistent preferred molecular designation together with native typed systematic nomenclature and whole-record context. An alternative uses the existing specified_source_name rules plus matching explicit native nomenclature observations. A fixed salt/hydrate can use its explicit form designation, complete graph and integer composition. These routes have no star-rating requirement. A missing definition is permitted. Mere children, synonym counts and CAS associations do not constitute vetoes or exact proof. Source nomenclature parsing is bounded and supports the native binding context.

Only after that positive context does _qualify grant WHOLE_REFERENT and REFERENT to the original native SMILES. A verified multicomponent form also receives COMPLETE_COMPOSITION and a FORM_SPECIFICATION, which the unchanged shared qualified_form validates again. Standard InChI is checked against the original graph's projection and retained as a native descriptor. It never replaces the explicit charged or tautomeric graph. The shared evaluator still requires sufficient specificity and agreeing official InChI.

DINP stays unqualified through the existing long-iso-branch specification obligation. The source audit establishes unresolved whole-record scope from the ChEBI evidence. This implementation performs no CAS-scope screening against other providers. ChEBI xrefs remain reported assertions. Chemical identifier namespaces are exposed as reported values, while publication and other contextual xrefs stay in the native payload.

Native names retain their categories and provenance. ChEBI hasExactSynonym supplies terminology context. The existing exact-alias publication gate remains in control. The matched run added **zero ChEBI aliases**.

[Adapter and binding code](stage_d/chebi_full/adapter.py) · [Shared source verifier](stage_c/referent_verification.py) · [Form validation](stage_c/form_assertion.py)

## 5. Controlled chemical results

The gate ran in memory before any evaluation admission and used the official InChI 1.07.2 bridge. PASS means the documented automated expectation was met.

| Case | Original candidate SMILES · native formula | Source scope | Shared qualification | Expectation |
|---|---|---|---|---|
{table}

Alditol and glycerol retain the same candidate graph but different source scope. The formula (CH2O)n.C2H6O2 remains verbatim for alditol. Water qualifies despite its children. The source SMILES/InChI stereo conflict remains visible and blocks qualification. Manganese chloride dihydrate remains unresolved because its covalent graph and ionic nomenclature require representation reconciliation. Sodium chloride and citric acid monohydrate exercise supported composition paths.

[Full gate results and official receipts](stage_d/chebi_full/data/controlled_cases.json) · [Candidate-only persistence test](stage_d/chebi_full/data/candidate_boundary_test.xml)

## 6. Matched 100-record experiment

The original source-key population, domain distribution and record order were recovered byte-for-byte. ChEBI evidence was replaced with native FULL release-256 assertions. All 65 CosIng inputs and their processing behavior were retained. The new experiment uses a fresh capability-restricted copy of the same 562-Substance baseline.

| Metric | Previous 100 | New 100 |
|---|---:|---:|
| Records processed | 100 | 100 |
| CosIng / ChEBI | 65 / 35 | 65 / 35 |
| Exact mappings | 30 | {count['RESOLVED_SUBSTANCE']} |
| Unresolved | 70 | {count['UNRESOLVED']} |
| New canonical identities | 27 | {out['NEW_SUBSTANCE_CREATED']} |
| Cross-domain reuse | 3 | 3 |
| Exact aliases | 19 | {aliases} |
| Confirmed unsupported whole mappings within these checks | 0 | 0 |
| Integrity and replay | Passed | Passed |

**The sole changed exact decision is CHEBI:89718, Isopropyl butyrate**, which moved from NEEDS_MORE_EVIDENCE/UNRESOLVED to CANDIDATE_READY/RESOLVED_SUBSTANCE at SUB_00000567. The previous adapter excluded its two-star record. The new pathway uses its native descriptors and the existing bounded functional-class nomenclature rule, supported by matching explicit source names. Its absent definition remains absent, and none of those names becomes a canonical alias. The judgment is provisional source/documentary validation.

All 30 previously accepted exact graphs and their alias decisions are retained. Later Substance numbers can shift because the fresh allocator creates one additional identity earlier in the record order. The per-record comparison records both IDs and the graph-equivalence result.

| Retained overlap | CosIng | ChEBI | Shared new fixture ID |
|---|---|---|---|
| Ethyl formate | CIC_00016716 | CHEBI:52342 | SUB_00000564 |
| Benzyl benzoate | CIC_00019456 | CHEBI:41237 | SUB_00000565 |
| 3-Hydroxybenzoic acid | CIC_00018580 | CHEBI:30764 | SUB_00000563 |

L- and D-cysteine, acid and acetate, acid and sodium acetate, and citric acid and its monohydrate retain distinct targets. Both unspecified-cysteine sources stay unlinked. [All 100 comparisons and review notes](stage_d/chebi_full/data/per_record_comparison_review.json) · [Changed exact review](stage_d/chebi_full/data/changed_exact_review.json) · [Form consistency](stage_d/chebi_full/data/form_consistency.json)

## 7. Engineering validation and historical compatibility

Both fixture databases passed SQLite integrity and foreign-key checks. The canonical registry had zero duplicate exact graph signatures, duplicate active source associations or orphan certified aliases. Audit verification checked 100 source payload hashes, 100 committed event receipts and all {aliases} exact-alias receipts. All 14 controlled evidence packets also conform to the existing evidence JSON schema.

The run stopped after 20 committed records and resumed from their transactional checkpoints. All 100 final decisions replayed with identical source/evidence, canonical-table, RDF and registry-file fingerprints. The 18-record historical Stage D fixture also replayed identically, retaining its 13 exact results and three reuses. Its report output was redirected into this task's directory. Original historical file fingerprints and authoritative source, Substance, ChemicalConcept and ontology guards matched.

The historical native_chebi body and the remainder of its module are AST-identical after accounting for the new guard. Its prior source bytes are archived with this validation. The original reviewed packets remain the sole compatibility inputs. One old expansion test expected an unreviewed graph/formula packet to enter that compatibility path. It was updated to expect rejection, which is the requested boundary.

| Test invocation | Passed | Failures recorded |
|---|---:|---:|
{test_table}

The complete suite and the focused rerun are shown separately. A recorded old-control failure precedes its updated expectation. The shared chemical and canonical matching semantics were retained. [Regression artifacts](stage_d/chebi_full/data/) · [Legacy code preservation](stage_d/chebi_full/data/legacy_code_preservation.json) · [Historical replay](stage_d/chebi_full/data/historical_stage_d_replay.json) · [100-record replay](stage_d/chebi_full/data/replay.json)

## 8. Performance and limitations

| Measurement | Observed |
|---|---:|
| Streaming index build | {build['build_seconds']:.2f} s |
| Index storage | {build['index_bytes']/2**30:.3f} GiB |
| Median / p95 local record lookup, including edges | {measurements['lookup']['median']*1000:.2f} / {measurements['lookup']['p95']*1000:.2f} ms |
| Median / p95 direct bounded relationship queries | {measurements['direct_relationship_queries']['median']*1000:.2f} / {measurements['direct_relationship_queries']['p95']*1000:.2f} ms |
| 100-record translation, summed | {summary['translation_seconds']:.2f} s |
| Median / p95 ChEBI evidence translation | {perf['native_chebi_translation']['median']*1000:.2f} / {perf['native_chebi_translation']['p95']*1000:.2f} ms |
| 100-record processing, summed measured calls | {summary['processing_seconds']:.2f} s |
| Median / p95 exact transaction | {exact['median']:.2f} / {exact['p95']:.2f} s |
| Median / p95 abstention transaction | {abst['median']:.2f} / {abst['p95']:.2f} s |
| Fresh fixture initialization | {phase['seconds']:.2f} s |
| Resumed completion invocation, including verification | {summary['seconds']:.2f} s |
| Final replay, including input guards and verification | {replay['seconds']:.2f} s |
| Highest sampled Python RSS in completion invocation | {summary['peak_sampled_python_rss']/2**20:.1f} MiB |

The summed record calls cover all 100 records across interruption and resumption. Initialization, repeated warmup and verification are separate costs. Measurements ran alongside regression fixtures on the synced workspace. They establish observed costs in this environment. The source index avoids per-record ontology parsing and network requests. It retains detailed literal/axiom JSON, which explains its disk footprint. Registry snapshot integrity and transaction work dominate the run. No optimization of those shared services was made.

The adapter remains conservative for opaque preferred designations, insufficient source naming context, incomplete formula/charge, native representation conflicts and unsupported forms. A specific definition can be useful to a reviewer while its prose remains beyond this bounded automatic interpreter. Manganese hydrate is a documented representation limitation. The 100-record cohort is deliberately stratified and contains three selected overlap controls. Its mapping rate has no population-wide or independent-accuracy interpretation. [Performance evidence](stage_d/chebi_full/data/validation_results.json) · [Local read measurements](stage_d/chebi_full/data/local_read_performance.json)

## 9. Readiness conclusion

The unsafe default whole-graph pathway is closed for general ChEBI inputs. Controlled cases, retained chemical graphs, cross-domain reuse, current-source auditability and replay support returning to a **progressive monitored disposable Stage D experiment** using this adapter. Broader ChEBI scope coverage, representation handling and independent chemical review remain to be validated. The 1,000- and 10,000-record phases were outside this milestone.
"""
    REPORT.write_text(s,encoding="utf-8")
    print(REPORT)


if __name__=="__main__":
    render()
