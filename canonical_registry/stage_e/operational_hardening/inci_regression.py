"""Repeat the sealed latest INCI experiment in isolated output and cache paths."""
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from canonical_registry.stage_d.inci_coverage_evidence_acquisition import evaluate
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.identity_sufficiency.contract import digest

from .baseline import CACHE, INCI, ROOT, STAGE_D, atomic, connection_mode, read, sha
from .sqlite_profile import require_valid_snapshots, writer_profile


def main():
    assert read(ROOT / 'matched_1000/verified.json')['pass']
    tune = read(ROOT / 'sql_selection.json')['apply_page_cache']
    folder = ROOT / 'inci_regression'
    folder.mkdir(exist_ok=True)
    cache = CACHE / 'inci_regression'
    cache.mkdir(parents=True, exist_ok=True)
    runtime_settings = (STAGE_D / 'run/config.json').resolve()
    original_cache = Path(read(runtime_settings)['cache'])
    arm_cache_anchor = cache / 'placeholder.sqlite'
    frozen_code = evaluate.frozen_code()
    assert frozen_code == read(INCI / 'implementation_freeze.json')['code']

    def read_into_arm(path):
        path = Path(path)
        if path.resolve() == runtime_settings:
            return read(path) | {'cache': str(arm_cache_anchor)}
        if path.parent == folder and not path.exists():
            path = INCI / path.name
        return read(path)

    def sha_for_arm(path):
        path = Path(path)
        if path == arm_cache_anchor:
            # evaluate uses the config cache for the old-arm verification.
            # The actual new cache is a separate sibling file.
            path = original_cache
        elif path.parent == folder and not path.exists():
            path = INCI / path.name
        return sha(path)

    # One input reads directly via Path rather than evaluate.read.
    for name in ('documentary_sources.json', 'documentary_sources_heldout.json'):
        data = (INCI / name).read_bytes()
        dest = folder / name
        if not dest.exists():
            dest.write_bytes(data)
        assert sha(dest) == sha(INCI / name)
    for phase, subdirectory in (('development', 'development_corrected'), ('heldout', 'heldout')):
        with ExitStack() as profiles:
            initialize = evaluate.fixture.initialize

            def initialize_arm(*args, **kwargs):
                result = initialize(*args, **kwargs)
                profiles.enter_context(writer_profile(result[0].path, tune))
                return result

            for target, attr, replacement in (
                (evaluate, 'ROOT', folder), (evaluate, 'read', read_into_arm),
                (evaluate, 'sha', sha_for_arm), (evaluate, 'frozen_code', lambda: frozen_code),
                (evaluate.fixture, 'initialize', initialize_arm),
            ):
                profiles.enter_context(patch.object(target, attr, replacement))
            profiles.enter_context(connection_mode(False))
            profiles.enter_context(require_valid_snapshots())
            if not (folder / subdirectory / 'results.json').exists():
                evaluate.evaluate(phase)
    comparison, controls = {}, {}
    for tag in ('development_corrected', 'heldout'):
        before = read(INCI / tag / 'results.json')
        after = read(folder / tag / 'results.json')
        assert before['registry_logical_digest'] == after['registry_logical_digest']
        assert before['records'].keys() == after['records'].keys()
        for key, old in before['records'].items():
            new = after['records'][key]
            a, b = [digest(chemical_decision(row['result'])) for row in (old, new)]
            correspondence = lambda row: {k: v for k, v in row['correspondence'].items() if k != 'seconds'}
            comparison[key] = {'pass': a == b and correspondence(old) == correspondence(new),
                               'before': a, 'after': b, 'status': new['after']}
        assert before['controls'].keys() == after['controls'].keys()
        controls.update({k: after['controls'][k] == val for k, val in before['controls'].items()})
    recovered = sorted(k for k, v in comparison.items() if v['status'] == 'RESOLVED_SUBSTANCE')
    passed = (len(comparison) == 300 and len(controls) == 29 and all(controls.values())
              and all(v['pass'] for v in comparison.values()) and len(recovered) == 4)
    atomic(folder / 'comparison.json', {'pass': passed, 'diagnostic_records': comparison,
           'accepted_controls': controls, 'recovered': recovered, 'deterministic_chEBI_retrieval': passed})
    assert passed
    print('E1_INCI_VERIFIED', len(comparison), len(controls), recovered, flush=True)


if __name__ == '__main__':
    main()
