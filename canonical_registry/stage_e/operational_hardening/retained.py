"""Run the retained Stage D test selection with private Stage E1 output and indexes."""
import inspect
import sys

from canonical_registry.stage_d.sustained_scalability_10000 import regressions

from .baseline import CACHE, ROOT


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    source = inspect.getsource(regressions.main)
    old = "'canonical_registry_matching/evaluation/sustained_scalability_10000'"
    new = "'canonical_registry_matching/evaluation/stage_e1'"
    assert source.count(old) == 1
    program = source.replace(old, new)
    program = program.replace(
        "    atomic(folder/'selection.json'",
        "    selected.append(('latest_inci', BASE/'stage_d/inci_coverage_evidence_acquisition/test_correspondence.py'))\n"
        "    atomic(folder/'selection.json'",
    )
    assert "selected.append(('latest_inci'" in program
    environment = {**vars(regressions), 'ROOT': ROOT}
    exec(compile(program, str(regressions.__file__), 'exec'), environment)
    sys.argv = [sys.argv[0], '--phase', 'after', *sys.argv[1:]]
    environment['main']()


if __name__ == '__main__':
    main()
