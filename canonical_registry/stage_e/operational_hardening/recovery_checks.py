"""Stage E1 recovery controls with real files, SQLite and spawned workers."""
import argparse
from contextlib import contextmanager, closing
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch
import psutil

from canonical_registry.stage_d.sustained_scalability_10000 import recovery
from canonical_registry.stage_d.sustained_scalability_10000.lease import FileLease
from creation_authorization import connect_creation
from .baseline import CACHE, ROOT, atomic, connection_mode, read
from .progress import Queue, Supervisor, recover_owner

FOLDER = ROOT / 'recovery'


@contextmanager
def reader_lock(path):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def make(name):
    with patch.object(recovery, 'FOLDER', FOLDER):
        path, permit = recovery.make(name)
    config = read(path)
    CACHE.mkdir(parents=True, exist_ok=True)
    config['cache'] = str(CACHE / ('recovery_' + FOLDER.name + '_' + name + '.sqlite'))
    atomic(path, config)
    return path, permit


@contextmanager
def own(path, plan):
    with FileLease(path.parent / 'owner.lock'):
        recovery_status = recover_owner(path)
        engine = Supervisor(path)
        try:
            engine.start()
            yield Queue(engine, path.parent, plan), recovery_status
        finally:
            engine.stop()


def interrupted_driver(path):
    plan = [recovery.item('interrupt'), recovery.item('next')]
    with own(path, plan) as (queue, _):
        driver = psutil.Process()
        atomic(path.parent / 'driver_identity.json', {'pid': driver.pid, 'started': driver.create_time()})
        queue.reconstruct()
        # A parent will kill this driver after observing the real commit and
        # before this worker returns from the commit hook.
        queue.process(plan[0], fault={'phase': 'AFTER_COMMIT', 'action': 'hang'},
                      limits={'active_seconds': 90., 'record_seconds': 120.})


def test_all():
    FOLDER.mkdir(parents=True, exist_ok=True)
    passed = []

    def record(case, **fields):
        passed.append({'case': case, 'pass': True, **fields})
        atomic(FOLDER / 'test_results.partial.json', passed)
        print('RECOVERY_PASS', case, flush=True)

    path, permit = make('locked_progress')
    plan = [recovery.item(k) for k in ('first', 'second', 'third')]
    with own(path, plan) as (queue, orphan):
        assert queue.reconstruct() == []
        progress_file = path.parent / 'progress.json'
        with reader_lock(progress_file):
            first, _ = queue.process(plan[0])
            second, _ = queue.process(plan[1])
            assert first['outcome'] == 'NEW_SUBSTANCE_CREATED'
            assert second['outcome'] == 'EXISTING_SUBSTANCE_REUSED'
            assert read(progress_file)['completed'] == 0
            assert queue.publish.degraded and queue.publish.failures == 12
            assert len(recovery.state(permit)['stage_c_request']) == 2
        rows = [json.loads(line) for line in (path.parent / 'publication.jsonl').read_text().splitlines()]
        assert len(rows) == 4 and all(not r['published'] and r['errors'] for r in rows)
        record('WINDOWS_READER_LOCK_BEFORE_AND_AFTER_COMMIT', failures=rows,
               original_failure_mechanism_reproduced=True, committed=2)
        queue.process(plan[2])
        assert read(progress_file)['completed'] == 3 and not queue.publish.degraded
        body = recovery.state(permit)
        assert [len(body[k]) for k in ('stage_c_request', 'substance_identity', 'concept_substance_association')] == [3,3,3]
        _, meta = queue.process(plan[0])
        assert meta['reconciled'] and recovery.state(permit) == body
        record('REPEATED_PUBLICATION_DEGRADATION_AND_DUPLICATE_REPLAY', committed=3)
    progress_file.write_text('{corrupted', encoding='utf8')
    with own(path, plan) as (queue, _):
        assert queue.reconstruct() == [i['key'] for i in plan]
        assert read(progress_file)['completed'] == 3
        record('CORRUPT_PROGRESS_REBUILT')
        progress_file.unlink()
        assert queue.reconstruct() == [i['key'] for i in plan]
        assert read(progress_file)['completed'] == 3
        record('MISSING_PROGRESS_REBUILT')

    for case, stage, action in [('WORKER_TERMINATED_UNCOMMITTED', 'BEFORE_COMMIT', 'exit'),
                                ('COMMITTED_ACK_LOST', 'AFTER_COMMIT', 'exit')]:
        path, permit = make(case.lower())
        plan = [recovery.item(case)]
        with own(path, plan) as (queue, _):
            queue.reconstruct()
            result, timing = queue.process(plan[0], fault={'phase': stage, 'action': action})
            assert result['outcome'] == 'NEW_SUBSTANCE_CREATED' and timing['failures']
            assert timing.get('reconciled', False) == (stage == 'AFTER_COMMIT')
            rows = recovery.state(permit)
            assert len(rows['stage_c_request']) == 1 and len(rows['concept_substance_association']) == 1
            lines = [json.loads(line) for line in (path.parent / 'execution.jsonl').read_text().splitlines()]
            fault = next(row['payload'] for row in lines if row['event'] == 'FAULT_POINT')
            if stage == 'BEFORE_COMMIT':
                assert fault['journal_magic'] == 'd9d505f920a163d7'
                assert fault['journal_bytes'] > 512
            record(case, attempts=timing['attempts'], observed_fault=fault, committed=1)

    path, permit = make('driver_kill')
    driver_log = path.parent / 'driver.log'
    with driver_log.open('w', encoding='utf8') as output, subprocess.Popen(
        [sys.executable, '-B', '-X', 'utf8', '-m', __package__ + '.recovery_checks',
         '--interrupted-child', str(path)], stdout=output, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    ) as process:
        stop_at = time.monotonic() + 120
        found = False
        journal = path.parent / 'execution.jsonl'
        driver = None
        try:
            while time.monotonic() < stop_at and process.poll() is None:
                if journal.exists() and '"phase": "AFTER_COMMIT"' in journal.read_text(encoding='utf8'):
                    found = True
                    break
                time.sleep(.05)
            assert found, driver_log.read_text(encoding='utf8')
            identity = read(path.parent / 'driver_identity.json')
            launcher = psutil.Process(process.pid)
            candidate = psutil.Process(identity['pid'])
            assert abs(candidate.create_time() - identity['started']) < .001
            # Windows venv Python can launch the actual interpreter as a child.
            # Kill the confirmed lock owner and leave its worker for recovery.
            assert candidate.pid == launcher.pid or candidate in launcher.children(recursive=True)
            driver = candidate
        finally:
            if driver is not None:
                driver.kill()
                driver.wait(timeout=15)
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)
    plan = [recovery.item('interrupt'), recovery.item('next')]
    with own(path, plan) as (queue, orphan):
        assert orphan['orphan_found'] and orphan['terminated']
        assert queue.reconstruct() == ['interrupt']
        first_event = queue.results['interrupt']['event_id']
        queue.process(plan[1])
        again, _ = queue.process(plan[0])
        assert again['event_id'] == first_event
        assert len(recovery.state(permit)['stage_c_request']) == 2
        record('DRIVER_KILL_AFTER_COMMIT_AUTOMATIC_PREFIX_RESUME', orphan=orphan, committed=2)
    # Remove a durable packet from a finished fixture. The DB receipt exists,
    # but the queue cannot verify its evidence and must stop immediately.
    packet = path.parent / 'packets' / 'next.json'
    packet.rename(packet.with_suffix('.isolated.json'))
    with own(path, plan) as (queue, _):
        try:
            queue.reconstruct()
        except RuntimeError as exc:
            assert str(exc) == 'COMMITTED_QUEUE_RECEIPT_WITHOUT_DURABLE_PACKET'
        else:
            raise AssertionError('missing source packet was accepted')
        assert len(recovery.state(permit)['stage_c_request']) == 2
        record('MISSING_DURABLE_EVIDENCE_STOPS_WITHOUT_WRITES')
    atomic(FOLDER / 'test_results.json', {'all_pass': True, 'cases': passed})


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--interrupted-child', type=Path)
    cli.add_argument('--repeat', action='store_true', help='Use a separate clean fixture tree')
    args = cli.parse_args()
    if args.repeat:
        FOLDER = FOLDER / 'repeat'
    with connection_mode(False):
        interrupted_driver(args.interrupted_child) if args.interrupted_child else test_all()
