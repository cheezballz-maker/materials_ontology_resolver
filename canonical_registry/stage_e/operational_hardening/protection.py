"""Check prior releases and run artifacts by digest without opening them for writing."""
import argparse
from pathlib import Path

from .baseline import BASE, INCI, ROOT, STAGE_D, atomic, implementation, read, sha


def observed(path):
    return sha(path) if path.is_file() else None


def seal():
    historical = read(STAGE_D / 'baseline_seal.json')
    protected = {Path(path): value for path, value in historical['protected'].items()}
    prior_cache_change = read(INCI / 'protected_integrity.json')['disclosed_derived_cache_change']
    for path, versions in prior_cache_change.items():
        assert protected[Path(path)] == versions['before']
        protected[Path(path)] = versions['after']
    protected.update({BASE / p: v for p, v in historical['chemical_policy'].items()})
    assert implementation() == historical['implementation']
    for directory in (STAGE_D, INCI):
        for path in directory.rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                protected.setdefault(path, None)
                if path.name == 'fixture.json':
                    meta = read(path)
                    if 'capability' in meta:
                        protected.setdefault(Path(meta['capability']['path']), None)
                        protected.setdefault(Path(meta['concept']), None)
    for path in BASE.glob('STAGE_D_*_REPORT.md'):
        protected.setdefault(path, None)
    for path in read(STAGE_D / 'cohort/manifest.json')['initial_pins'].values():
        protected[Path(path['path'])] = path['sha256']
    for n in (1000, 5000, 10000):
        folder = STAGE_D / 'checkpoints' / str(n)
        protected[folder / 'substance_recovery.sqlite'] = read(folder / 'recovery_fingerprints.json')['backup_registry_sha256']
    actual = {str(path): observed(path) for path in sorted(protected)}
    missing_or_changed = {str(p): (v, actual[str(p)]) for p, v in protected.items()
                          if v is not None and v != actual[str(p)]}
    assert not missing_or_changed, missing_or_changed
    atomic(ROOT / 'protected_inputs.json', {'paths': actual, 'implementation': implementation(),
           'historical_cache_exception': prior_cache_change})
    print('PROTECTED_INPUTS_SEALED', len(actual), flush=True)


def verify():
    expected = read(ROOT / 'protected_inputs.json')
    changes = {}
    for name, value in expected['paths'].items():
        current = observed(Path(name))
        if current != value:
            changes[name] = {'before': value, 'after': current}
    implementation_ok = implementation() == expected['implementation']
    passed = not changes and implementation_ok
    atomic(ROOT / 'protected_integrity.json', {'pass': passed,
           'protected_paths': len(expected['paths']), 'changes': changes,
           'active_implementation_unchanged': implementation_ok,
           'historical_cache_exception': expected['historical_cache_exception']})
    assert passed, changes
    print('PROTECTED_INPUTS_VERIFIED', len(expected['paths']), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('seal', 'verify'))
    args = parser.parse_args()
    (seal if args.action == 'seal' else verify)()
