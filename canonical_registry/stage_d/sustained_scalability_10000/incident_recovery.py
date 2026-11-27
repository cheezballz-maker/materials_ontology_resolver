"""Verify the committed prefix after a progress-file publication interruption."""
from pathlib import Path
import shutil
from .baseline import ROOT, read, atomic, implementation, sha
from .execution import Supervisor, recover_orphan
from .lease import FileLease
from .run import keyfile, verify_checkpoint


def main():
    incident = ROOT / 'incidents/progress_replace_6796'
    incident.mkdir(parents=True, exist_ok=True)
    for name in ('stopped.json', 'progress.json', 'progress.pending'):
        origin = ROOT / 'run' / name
        target = incident / name
        if origin.exists() and not target.exists():
            shutil.copyfile(origin, target)
    stopped = read(incident / 'stopped.json')
    assert stopped['reason'] == 'PermissionError' and stopped['completed'] == 6796
    assert 'progress.pending' in stopped['message']
    manifest = read(ROOT / 'cohort/manifest.json')
    config = read(ROOT / 'run/config.json')
    assert implementation() == config['implementation']
    assert sha(ROOT / 'cohort/manifest.json') == config['manifest_sha256']
    with FileLease(ROOT / 'run/owner.lock'):
        recover_orphan(ROOT / 'run/config.json')
        controller = Supervisor(ROOT / 'run/config.json')
        results, timings = {}, {}
        for item in manifest['selection'][:6796]:
            key = item['key']
            results[key] = read(ROOT / 'run/decisions' / keyfile(key))
            timings[key] = read(ROOT / 'run/timings' / keyfile(key))
        assert not (ROOT / 'run/decisions' / keyfile(manifest['selection'][6796]['key'])).exists()
        try:
            verify_checkpoint(6796, controller, manifest, results, timings, [])
            atomic(incident / 'verified_recovery.json', {
                'pass': True, 'committed_records': len(results),
                'last_committed_key': manifest['selection'][6795]['key'],
                'stale_progress_cursor': read(incident / 'progress.json')['completed'],
                'chemical_or_source_failures_caused_by_this_incident': 0,
                'chemical_engine_or_frozen_execution_files_changed': False,
                'recovery': 'All source revisions and exact mappings verified; fresh-worker full-prefix '
                            'replay left registry, concept registry and cache bytes unchanged.',
                'cause': 'Windows denied progress-file atomic replacement. The holder was not identified; '
                         'concurrent readers or synchronization interference are plausible, not proven.',
                'continuation': 'Resume the same frozen cohort and same growing fixture once. '
                                'A repeated publication failure stops the experiment for operational remediation.'})
        finally:
            controller.stop()


if __name__ == '__main__':
    main()
