"""Verify a restored checkout and exercise chemistry on disposable registries only."""
import argparse
from contextlib import closing, ExitStack
import csv
import hashlib
from importlib import metadata
import json
from pathlib import Path
import platform
import re
import sqlite3
import subprocess
import tempfile
from uuid import uuid4

from .benchmark import HANDOVER, PROJECT
from .transfer import frozen_sqlite
from canonical_registry.stage_e.operational_hardening.baseline import (
    BASE, CACHE, ROOT, atomic, connection_mode, implementation, read, sha,
)

CANONICAL_TABLES = ('substance_identity', 'substance_alias', 'substance_identifier',
                    'substance_structure', 'substance_reconciliation')
AUDIT_TABLES = ('source_concept', 'source_concept_revision', 'concept_substance_association',
                'concept_resolution_event', 'resolution_audit_payload', 'stage_c_request',
                'domain_concept', 'source_revision', 'assessment', 'stage_c_eligibility',
                'concept_alignment', 'record', 'term')


def no_sidecars(path):
    return not any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-shm', '-journal'))


def inspect_database(path):
    with frozen_sqlite(path):
        return _inspect_closed_snapshot(path)


def _inspect_closed_snapshot(path):
    path = path.resolve(strict=True)
    if not no_sidecars(path):
        raise RuntimeError(f'SQLite sidecar present. Use a consistent backup after the writer has stopped. {path}')
    before = sha(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        mode = db.execute('PRAGMA journal_mode').fetchone()[0]
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], path
        assert not db.execute('PRAGMA foreign_key_check').fetchall(), path
        present = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        counts = {name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                  for name in CANONICAL_TABLES + AUDIT_TABLES if name in present}
        fingerprints = {}
        for name in CANONICAL_TABLES:
            if name not in present:
                continue
            h = hashlib.sha256()
            for row in db.execute(f'SELECT * FROM "{name}" ORDER BY 1,2'):
                h.update(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf8') + b'\n')
            fingerprints[name] = h.hexdigest()
    assert no_sidecars(path) and sha(path) == before, path
    return {'sha256': before, 'bytes': path.stat().st_size, 'journal_mode': mode, 'sidecars': [],
            'integrity': True, 'foreign_keys': True, 'counts': counts, 'canonical_table_fingerprints': fingerprints}


def transfer_rows(path=HANDOVER / 'MANUAL_TRANSFER_MANIFEST.csv'):
    with path.open(newline='', encoding='utf-8') as stream:
        return list(csv.DictReader(stream))


def verify_files(include_recommended=False):
    checksum_lines = (HANDOVER / 'TRANSFER_CHECKSUMS.sha256').read_text(encoding='utf-8').splitlines()
    checksums = dict(line.split('  ', 1)[::-1] for line in checksum_lines)
    checked = 0
    for row in transfer_rows():
        rel = row['relative_path']
        assert checksums[rel] == row['sha256']
        if row['category'] == 'recommended' and not include_recommended and not (PROJECT / rel).exists():
            continue
        path = PROJECT / rel
        assert path.resolve().is_relative_to(PROJECT), rel
        assert path.stat().st_size == int(row['size_bytes']) and sha(path) == row['sha256'], rel
        checked += 1
    return checked


def configure(pins):
    from canonical_registry.cosing_pilot.mapping_preview import development_targets
    output = BASE / 'enrichment/local/registries.json'
    expected = {k: PROJECT / v['path'] for k, v in pins['starting_registry'].items()}
    if not output.exists():
        atomic(output, {'association': {'path': str(expected['Substance'])},
                       'concept_database': str(expected['ChemicalConcept'])})
    assert development_targets() == expected


def chemistry_smoke(pins, smoke):
    from rdkit import rdBase
    from canonical_registry.chemistry import describe
    from canonical_registry.identity_sufficiency.contract import digest
    from canonical_registry.providers import Bridge
    from canonical_registry.stage_d.chebi_full.reader import Reader
    from canonical_registry.stage_d.inci_coverage_evidence_acquisition.acquisition import Acquisition
    from canonical_registry.stage_d.inci_coverage_evidence_acquisition.correspondence import bind_document
    from canonical_registry.stage_d.ontology_conformance_v1.controls import decode

    with ExitStack() as stack, rdBase.BlockLogs():
        bridge = Bridge(build_directory=stack.enter_context(tempfile.TemporaryDirectory()))
        stack.callback(bridge.close)
        jar = pins['opsin']['sha256']
        assert bridge.digest == jar
        parsed = bridge.opsin('lanostane')
        assert parsed['status'] == 'SUCCESS'
        graph = describe(parsed['smiles'])
        assert graph['inchikey'] == smoke['opsin_lanostane_inchikey']
        official = bridge.official(graph)
        assert official['agrees'] and official['version'] == pins['inchi_version']
        native = stack.enter_context(Reader())
        assert native.meta['release'] == '256'
        acquired = Acquisition(stack)
        record = decode(smoke['source'])
        evidence, _ = acquired.acquire(record)
        assert digest(evidence) == smoke['acquisition_digest']
        _, proof = bind_document(record, smoke['document'], acquired, evidence)
        assert proof['assessment'] == 'REVISION_BOUND_DOCUMENT_AND_NATIVE_GRAPH'
        assert proof['graph_key'] == smoke['expected_inchikey']
    return {'rdkit': rdBase.rdkitVersion, 'opsin': parsed['version'], 'inchi': official['version'],
            'chebi_release': native.meta['release'], 'correspondence': proof['assessment']}


def supervisor_smoke(run_full_recovery):
    from unittest.mock import patch
    from canonical_registry.stage_d.sustained_scalability_10000 import recovery
    from canonical_registry.stage_e.operational_hardening import recovery_checks
    base = ROOT / 'recovery' / ('desktop_' + uuid4().hex)
    with connection_mode(False), patch.object(recovery_checks, 'FOLDER', base):
        if run_full_recovery:
            recovery_checks.test_all()
            assert read(base / 'test_results.json')['all_pass']
        path, _ = recovery_checks.make('smoke')
        reuse = recovery.item('reuse', 'O', 'water')
        unresolved = recovery.item('unresolved', 'O', 'Unspecified mixture')
        unresolved['source']['referent']['evidence']['claims'] = ()
        unresolved['source']['revision']['payload'].pop('graph')
        plan = [reuse, unresolved]
        with recovery_checks.own(path, plan) as (queue, _):
            assert not queue.reconstruct()
            first, _ = queue.process(reuse)
            second, _ = queue.process(unresolved)
            again, timing = queue.process(reuse)
            assert first['status'] == 'RESOLVED_SUBSTANCE' and first['outcome'] == 'EXISTING_SUBSTANCE_REUSED'
            assert first['substance_id'] == 'SUB_00000001' and second['status'] == 'UNRESOLVED'
            assert timing['reconciled'] and again['event_id'] == first['event_id']
    return {'ready': True, 'reuse': first['substance_id'], 'unresolved': second['status'],
            'idempotent': True, 'full_recovery_controls_run': run_full_recovery}


def verify_environment(env):
    assert platform.python_version() == env['python_version']
    assert platform.machine().upper() == env['architecture']
    assert sqlite3.sqlite_version == env['sqlite_version']
    for package, version in env['pinned_packages'].items():
        assert metadata.version(package) == version, package
    java = subprocess.run(['java', '-version'], check=True, capture_output=True, text=True)
    javac = subprocess.run(['javac', '-version'], check=True, capture_output=True, text=True)
    assert re.search(r'"' + re.escape(env['jdk_version']) + '"', java.stderr)
    assert env['jdk_version'] in javac.stdout + javac.stderr


def run(args):
    from rdflib import Graph, OWL, RDF
    from canonical_registry.cosing_pilot.stage_b_handoff import _inventory
    pins = read(HANDOVER / 'frozen/runtime_pins.json')
    if not args.laptop:
        expected = read(HANDOVER / 'GIT_STATE.json')['commit_sha']
        actual = subprocess.check_output(['git', '-C', str(PROJECT), 'rev-parse', 'HEAD'], text=True).strip()
        assert actual == expected, (actual, expected)
    env = read(HANDOVER / 'ENVIRONMENT_VERSIONS.json')
    verify_environment(env)
    checked = verify_files(args.include_recommended)
    configure(pins)
    onto = PROJECT / pins['ontology']['path']
    if args.laptop:
        onto = Path(pins['original_ontology'])
    assert sha(onto) == pins['ontology']['sha256']
    graph = Graph().parse(onto, format='turtle')
    versions = {str(v) for s in graph.subjects(RDF.type, OWL.Ontology) for v in graph.objects(s, OWL.versionInfo)}
    assert versions == {'0.8.0'}, versions
    assert implementation() == pins['implementation']
    for filename, wanted in pins['chemical_policy'].items():
        assert sha(BASE / filename) == wanted, filename
    databases = {k: inspect_database(PROJECT / p['path']) for k, p in pins['databases'].items()}
    assert databases['Substance']['counts']['substance_identity'] == 562
    assert databases['CosIng']['counts']['domain_concept'] == databases['Handoff']['counts']['stage_c_eligibility'] == 30360
    parents, _, _ = _inventory()
    assert len(parents) == 30360
    smoke = read(HANDOVER / 'frozen/smoke_source.json')
    tool_results = chemistry_smoke(pins, smoke)
    results = {'pass': True, 'verified_files': checked, 'ontology_version': '0.8.0',
               'databases': databases, 'tool_smoke': tool_results,
               'supervisor': supervisor_smoke(args.recovery)}
    atomic(args.output, results)
    print('MIGRATION_VALIDATION_PASS', checked, flush=True)


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--laptop', action='store_true', help='Inspect the original non-Git workspace')
    cli.add_argument('--include-recommended', action='store_true')
    cli.add_argument('--recovery', action='store_true')
    cli.add_argument('--output', type=Path, required=True)
    run(cli.parse_args())
