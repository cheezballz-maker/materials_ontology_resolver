"""One controlled continuation after verified recovery, without changing the run."""
import sys
import time
from .baseline import ROOT, read, atomic, sha, verify
from .run import main as run


def main():
    recovery = read(ROOT / 'incidents/progress_replace_6796/verified_recovery.json')
    assert recovery['pass'] and recovery['committed_records'] == 6796
    assert read(ROOT / 'checkpoints/6796/verified.json')['pass']
    assert not (ROOT / 'resume_started.json').exists(), 'ONLY_ONE_CONTROLLED_CONTINUATION_ALLOWED'
    atomic(ROOT / 'resume_started.json', {'at': time.time(),
        'incident_verified_sha256': sha(ROOT / 'incidents/progress_replace_6796/verified_recovery.json'),
        'manifest_sha256': sha(ROOT / 'cohort/manifest.json'),
        'unchanged_frozen_cohort_and_execution': True,
        'observer': 'Append-only logs only; progress.json is not opened during publication.'})
    try:
        sys.argv = [__file__, '--until', '10000']
        run()
        protection = verify()
        atomic(ROOT / 'resume_status.json', {'pass': True, 'finished_at': time.time(),
                                            'protected_integrity': protection})
    except BaseException as exc:
        atomic(ROOT / 'resume_status.json', {'pass': False, 'finished_at': time.time(),
            'type': type(exc).__name__, 'message': str(exc),
            'action': 'Stopped; no second continuation permitted in this experiment.'})
        raise


if __name__ == '__main__':
    main()
