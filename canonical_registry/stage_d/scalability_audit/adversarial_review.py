"""Post-reveal adversarial checks; never changes the frozen initial assessments."""
from collections import Counter, defaultdict
from .collect_checks import ROOT, REGISTRY, read, write_new


def run():
    accepted = read(ROOT / 'work/accepted_comparison.json')
    unresolved = read(ROOT / 'work/unresolved_comparison_v2.json')
    aliases = read(ROOT / 'work/post_reveal_alias_checks.json')
    overrides = {
        'CHEBI:16424': ('JUSTIFIED_ABSTENTION', 'SOURCE_DEFINITION_CONTRADICTS_SUBSTITUENT_IDENTITY',
            'The native phenylacetaldehyde definition says acetaldehyde bears a methyl substituent, whereas its name and C8 graph contain a phenyl group. These are different substituent claims, not a reason to choose a three-carbon or eight-carbon identity automatically. The existing abstention remains justified pending source clarification; do not count this among the class/member filter coverage defects.'),
        'CIC_00026932': ('UNCERTAIN', 'SOURCE_PARENT_VERSUS_SUBSTITUTED_FORM_CLAIMS',
            'Initial source check matched parent trisiloxane H8O2Si3. The saved GLOBAL COSING alias "Trisiloxane, Octamethyl-" and seven parseable imported names instead describe a different C8H24O2Si3 graph. Untyped alias roles do not prove which is the whole INCI referent; the parent match is not sufficient to call this a software false rejection.'),
        'CIC_00029718': ('UNCERTAIN', 'SOURCE_TAUTOMERIC_ALIAS_SCOPE_UNESTABLISHED',
            'Initial source check matched the trione graph. Original aliases 8-hydroxyxanthine and 2,6,8-trihydroxypurine produce different exact tautomer graphs with the same Standard InChI. Their whole-form roles are unverified; do not choose a tautomer from agreement of normalized identifiers.'),
        'CIC_00018740': ('UNCERTAIN', 'SOURCE_ACID_VERSUS_REGULATORY_SALT_GROUP_SCOPE',
            'The source designation and graph identify neutral 6-aminohexanoic acid, but original GLOBAL COSING names say "Aminocaproic acid and its salts". These could be regulatory group labels; neither assuming they define the ingredient nor ignoring their scope is justified without role clarification.'),
        'CIC_00003568': ('UNCERTAIN', 'UNVERIFIED_IDENTIFIER_TO_ISOMER_CORRESPONDENCE',
            'Original preferred designation and native graph agree on 8-tert-butylquinoline. The saved CAS-only retrieval points to the constitutional isomer 8-sec-butylquinoline. That retrieval snippet is not independently qualified authority evidence and is not used as chemical ground truth; the identifier-to-referent link remains unverified, so the existing hold cannot be called a demonstrated software error.'),
        'CHEBI:748959': ('UNCERTAIN', 'AUDIT_STEREO_MODEL_LIMITATION',
            'For eucalyptol the potential-stereo routine and bounded enumeration flag bridgehead alternatives, but this audit does not establish their physical realizability or independent configurational meaning. A tool flag alone is insufficient to declare a genuine unspecified-isomer source; retain uncertainty rather than count a justified chemical abstention or false rejection.'),
    }
    for key, (verdict, cause, explanation) in overrides.items():
        row = unresolved[key]
        row['pre_adversarial_comparison_verdict'] = row['audit_verdict']
        row.update(audit_verdict=verdict, root_cause=cause, comparison_justification=explanation,
                   confidence='UNCERTAIN_AFTER_POST_REVEAL_ADVERSARIAL_REVIEW',
                   next_action='Resolve the original source/alias/identifier or stereochemical scope with independently checked evidence; preserve the current unresolved state.')
        row['post_reveal_additional_evidence'] = aliases.get(key) or {'source_key':key, 'references':row['evidence_references']}
    # Remaining potential rejections are hypotheses, not confirmed bugs or admission permission.
    for key, row in unresolved.items():
        if row['audit_verdict'] != 'POTENTIAL_FALSE_REJECT':
            continue
        reasons = row['original_qualification_reasons'] or []
        if 'INCHI_WARNING_REQUIRES_REVIEW' in reasons:
            row['root_cause'] = 'STRUCTURAL_VALIDATION_WARNING_HANDLING'
            row['comparison_justification'] = 'Native definition, name and full graph agree. Fresh official InChI agrees but emits charge-rearrangement/unusual-valence warnings; investigate the specific warning before changing the deliberately conservative gate. This is a potentially recoverable validation limitation, not permission to ignore warnings.'
        elif 'UNSPECIFIED_STEREO_NOT_SOURCE_DEFINED' in reasons:
            row['root_cause'] = 'STEREOCHEMICAL_CAPABILITY_CLASSIFICATION'
            row['comparison_justification'] = 'Potential-stereo flag on the isothiocyanate cumulene generates no distinct stereoisomer in bounded enumeration. The explicit native definition and nomenclature agree with the source graph. Verify the applicable stereochemical requirement independently before any classifier correction.'
        elif 'CONFLICTING_STRUCTURE_DIMENSIONS' in reasons:
            row['root_cause'] = 'SOURCE_FORM_RECONCILIATION_DIAGNOSTIC'
            row['comparison_justification'] = 'Fresh checks of the original native graph, source nomenclature and available alias spellings find agreement; the older conflicting-dimension decision is not independently explained by these retained observations. Trace the complete original claim receipts before asserting a confirmed defect.'
        elif 'IDENTITY_SIGNIFICANT_REVIEW' in reasons:
            row['root_cause'] = 'SOURCE_ALIAS_ROLE_AND_PARSING'
            row['comparison_justification'] = 'Coumarin and the native systematic name match the original complete graph. An original cell contains two apparent naming alternatives separated by a semicolon; OPSIN treats it as a two-component graph. The correct field/alias role must be established rather than treating parser output as a competing whole identity.'
        elif key == 'CHEBI:77388':
            row['root_cause'] = 'SOURCE_DEFINITION_NOMENCLATURE_INTERPRETATION'
            row['comparison_justification'] = 'The explicit native three-acyl/glycerol composition was verified against the complete original graph using two transparent systematic descriptions; the original trivial-name path fails. See the pre-reveal supplement.'
        else:
            row['comparison_justification'] = 'Frozen source-first assessment found a specific, coherent whole molecular identity. Original source correspondence was not established. This is a potential qualification coverage miss requiring independent confirmation, not a measured false-negative label.'
    from canonical_registry.substance_explorer.registry_search import Registry
    registry = Registry(REGISTRY / 'stage_d/reliability_1000/data/checkpoint_1000/substances.sqlite')
    groups = defaultdict(list)
    for row in accepted.values():
        groups[row['original_substance_id']].append(row)
    cross = []
    for sid, rows in sorted(groups.items()):
        if len({r['domain'] for r in rows}) < 2:
            continue
        supported = all(r['candidate_exact_identity'] for r in rows)
        identical = supported and len({r['candidate_exact_identity']['smiles'] for r in rows}) == 1
        cross.append({'substance_id':sid, 'source_keys':[r['source_key'] for r in rows],
                      'source_names':[r['name'] for r in rows], 'independent_source_first_assessments_supported':supported,
                      'all_exact_graphs_equal':bool(identical)})
    controls = []
    for a, b in [('CHEBI:17561','CHEBI:16375'),('CHEBI:15366','CHEBI:30089'),
                 ('CHEBI:15366','CHEBI:32954'),('CHEBI:30769','CHEBI:31404'),
                 ('CHEBI:52342','CHEBI:77700')]:
        x,y=accepted[a],accepted[b]
        controls.append({'source_pair':[a,b], 'ids':[x['original_substance_id'],y['original_substance_id']],
                         'distinct_ids':x['original_substance_id']!=y['original_substance_id'],
                         'distinct_exact_graphs':x['target_graph']['smiles']!=y['target_graph']['smiles'],
                         'fixed_h_distinct':x['target_graph']['fixed_h_inchi']!=y['target_graph']['fixed_h_inchi']})
    alias_audit = []
    decisions=read(REGISTRY/'stage_d/reliability_1000/data/checkpoint_1000/decisions.json')
    for key, row in accepted.items():
        assertion=decisions[key].get('exact_alias')
        if not assertion:
            continue
        value=assertion if isinstance(assertion,str) else assertion.get('alias')
        target=registry.detail(row['original_substance_id'])
        alias_audit.append({'source_key':key,'alias':value,'present_in_registry':value in target['aliases'],
                            'source_correspondence_audit':row['audit_verdict']})
    complex_rows = [r for r in accepted.values() if r['target_graph']['components']>1 or
                    r['target_graph']['specified_stereo'] or r['target_graph']['isotopes'] or r['target_graph']['atom_count']>=40]
    adversarial = {'post_reveal_comparison_refinements':overrides,
                   'initial_assessments_unchanged':True,'cross_domain_groups':cross,'form_controls':controls,
                   'complex_accepted_sources':[r['source_key'] for r in complex_rows],
                   'all_176_native_graphs_match_committed_targets':all(r['source_target_graph_relation']=='EXACT_GRAPH' for r in accepted.values()),
                   'accepted_isotope_labelled_graphs':sum(bool(r['target_graph']['isotopes']) for r in accepted.values()),
                   'alias_assertions':alias_audit,'potential_false_merge_groups_observed':sum(not r['all_exact_graphs_equal'] for r in cross)}
    write_new(ROOT/'work/adversarial_review_v2.json',adversarial)
    write_new(ROOT/'work/final_comparison_v2.json',{**accepted,**unresolved})
    print('FINAL',dict(Counter(r['audit_verdict'] for r in unresolved.values())))
    print('CROSS_DOMAIN',len(cross),'COMPLEX_ACCEPTED',len(complex_rows),'ALIASES',len(alias_audit))


if __name__=='__main__':
    run()
