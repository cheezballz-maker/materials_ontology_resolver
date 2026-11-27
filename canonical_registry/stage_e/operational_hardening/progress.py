"""Committed receipts drive the queue. Progress files and telemetry are projections."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch

from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.ontology_conformance_v1.controls import decode
from canonical_registry.stage_d.sustained_scalability_10000 import execution, worker
from .baseline import ROOT, atomic, read, safe_key
from .sqlite_profile import require_valid_snapshots, writer_profile

PUBLICATION_DELAYS = (0., .025, .075)


def worker_entry(path, pipe):
    # The original worker authorizes injection only for marked test fixtures
    # under its recovery root. Ordinary jobs retain the original pin locations.
    recovery = Path(path).resolve().is_relative_to((ROOT / 'recovery').resolve())
    config = read(path)
    target = execution.permit_from(config['permit']).path
    with writer_profile(target, config.get('stage_e_read_cache', False)), require_valid_snapshots():
        if recovery:
            with patch.object(worker, 'ROOT', ROOT):
                worker.worker(path, pipe)
        else:
            worker.worker(path, pipe)


class Supervisor(execution.Supervisor):
    def __init__(self, config):
        with patch.object(execution, 'ROOT', ROOT):
            super().__init__(config)

    def start(self):
        with patch.object(worker, 'worker', worker_entry):
            return super().start()

    def event(self, kind, **values):
        try:
            super().event(kind, **values)
        except OSError as exc:
            warn({'event': 'EXECUTION_TELEMETRY_UNAVAILABLE', 'original_event': kind,
                  'request': values.get('request'), 'error': str(exc)})


def warn(value):
    try:
        print(json.dumps(value), file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def recover_owner(config):
    """Use the existing PID/capability checks; degradation of the mirror is harmless."""
    projection = Projection(Path(config).resolve().parent)

    def publish(path, value):
        assert Path(path).name == 'orphan_recovery.json'
        projection.publish('orphan_recovery.json', value)

    with patch.object(execution, 'atomic', publish):
        return execution.recover_orphan(config)


class Projection:
    def __init__(self, folder):
        self.folder = folder
        self.failures = 0
        self.degraded = False

    def publish(self, relative, value):
        errors = []
        for delay in PUBLICATION_DELAYS:
            if delay:
                time.sleep(delay)
            try:
                atomic(self.folder / relative, value)
            except OSError as exc:
                errors.append({'type': type(exc).__name__, 'errno': exc.errno,
                               'winerror': getattr(exc, 'winerror', None)})
            else:
                if errors or (relative == 'progress.json' and self.degraded):
                    self.record(relative, errors, True)
                if relative == 'progress.json':
                    self.degraded = False
                return True
        if relative == 'progress.json':
            self.degraded = True
        self.record(relative, errors, False)
        return False

    def record(self, name, errors, published):
        self.failures += len(errors)
        row = {'event': 'MONITORING_PUBLICATION', 'target': name, 'errors': errors,
               'published': published, 'time': time.time()}
        try:
            with (self.folder / 'publication.jsonl').open('a', encoding='utf8') as stream:
                stream.write(json.dumps(row) + '\n')
        except OSError:
            warn(row)


def check_packet(packet, item=None):
    if packet['request'] != execution.request_key(packet):
        raise ValueError('DURABLE_REQUEST_DIGEST_CHANGED')
    record = decode(packet['source'])
    record.validate()
    if item is not None:
        if (record.referent.evidence.referent != item['key']
                or ('revision' in item and record.revision.source_revision != item['revision'])
                or ('source' in item and digest(item['source']) != digest(packet['source']))):
            raise RuntimeError('PACKET_CONTRADICTS_FROZEN_QUEUE_ITEM:' + item['key'])
    return record


# Bind the receipt to the committed source revision and event. For this queue
# each source referent is processed once. A later conflicting head stops the
# resume instead of silently deriving progress from a superseded assignment.
RECEIPT = """
SELECT r.source_key,r.request_digest,r.source_revision,r.status,r.substance_id,r.event_id,
       r.result_json,v.source_payload_hash,v.source_revision,v.concept_id,v.evidence_hash,
       ev.concept_id,ev.source_revision_id,ev.evidence_digest,
       a.substance_id,a.validated_revision_id,v.evidence_json,cr.event_id,cr.revision_id
FROM stage_c_request r
LEFT JOIN source_concept_revision v ON v.revision_id=json_extract(r.result_json,'$.source_revision_id')
LEFT JOIN concept_resolution_event ev ON ev.event_id=r.event_id
LEFT JOIN current_exact_association a ON a.concept_id=v.concept_id
LEFT JOIN creation_request cr ON cr.idempotency_key=r.source_key
WHERE r.source_key=?
"""


def receipt(db, packet, *, verify_payload, item=None):
    record = check_packet(packet, item)
    key = packet['request']
    row = db.execute(RECEIPT, (key,)).fetchone()
    if row is None:
        if db.execute('SELECT 1 FROM creation_request WHERE idempotency_key=?', (key,)).fetchone():
            raise RuntimeError('CREATION_COMMITTED_WITHOUT_STAGE_D_RECEIPT:' + key)
        return None
    (stored, request_hash, version, status, target, event, payload, source_hash,
     source_revision, source_id, evidence_hash, event_source, event_revision, event_hash,
     head_target, head_revision, evidence_json, created_event, created_revision) = row
    result = json.loads(payload)
    rkey, rv = record.key.concept_id, record.revision.source_revision
    if not (
        stored == request_hash == key and source_id == event_source == result.get('source_concept_id') == rkey
        and version == source_revision == result.get('source_revision') == rv
        and event == created_event == result.get('event_id')
        and event_revision == created_revision == result.get('source_revision_id')
        and isinstance(event_revision, str) and evidence_hash == event_hash
        and status == result.get('status') and target == result.get('substance_id')
        and status in {'RESOLVED_SUBSTANCE', 'UNRESOLVED'}
        and (head_target, head_revision) == ((target, event_revision) if target else (None, None))
        and source_hash == digest(record.revision.payload)
    ):
        raise RuntimeError('COMMITTED_RECEIPT_INCONSISTENT:' + key)
    if verify_payload:
        proof = json.loads(evidence_json)
        if digest(proof['incoming']) != evidence_hash or digest(proof['revision']['payload']) != source_hash:
            raise RuntimeError('COMMITTED_RECEIPT_EVIDENCE_INCONSISTENT:' + key)
    result['current_mapping'] = {'substance_id': target, 'revision_id': event_revision} if target else None
    return result


class Queue:
    def __init__(self, controller, folder, plan, *, preceding_requests=()):
        folder = Path(folder).resolve()
        if folder != controller.path.parent or not folder.is_relative_to(ROOT.resolve()):
            raise PermissionError('QUEUE_CONFIGURATION_DIRECTORY_MISMATCH')
        keys = [r['key'] for r in plan]
        if any(not re.fullmatch(r'[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*', k) for k in keys):
            raise ValueError('INVALID_QUEUE_KEY')
        if len({safe_key(k) for k in keys}) != len(plan):
            raise ValueError('DUPLICATE_NORMALIZED_QUEUE_KEY')
        self.controller = controller
        self.folder = folder
        self.plan = plan
        self.publish = Projection(folder)
        self.permit = execution.permit_from(controller.config['permit'])
        self.preceding = frozenset(preceding_requests)
        self.results = {}
        self.counts = Counter()

    def capture(self, item):
        path = self.folder / 'packets' / (safe_key(item['key']) + '.json')
        return read(path) if path.exists() else None

    def reconstruct(self, packets=None):
        """One consistent snapshot and strict frozen-order resume validation."""
        self.results.clear()
        self.counts.clear()
        assigned = set()
        unfinished = False
        with closing(fixture.reader(self.permit.path)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            committed = {key for key, in db.execute('SELECT source_key FROM stage_c_request')}
            if not self.preceding <= committed:
                raise RuntimeError('MISSING_PREEXISTING_CHECKPOINT_RECEIPT')
            for item in self.plan:
                key = item['key']
                packet = packets.get(key) if packets is not None else self.capture(item)
                if packets is not None:
                    captured = self.capture(item)
                    if captured is not None and captured != packet:
                        raise RuntimeError('FROZEN_PACKET_DIFFERS_FROM_CAPTURE:' + key)
                result = receipt(db, packet, verify_payload=True, item=item) if packet is not None else None
                if result is None:
                    unfinished = True
                    continue
                if unfinished or packet['request'] in assigned or packet['request'] in self.preceding:
                    raise RuntimeError('COMMITTED_QUEUE_PREFIX_OR_REQUEST_IDENTITY_INVALID')
                assigned.add(packet['request'])
                self.results[key] = result
                self.counts[result['status']] += 1
            if (committed - self.preceding) != assigned:
                raise RuntimeError('COMMITTED_QUEUE_RECEIPT_WITHOUT_DURABLE_PACKET')
        self.progress()
        return list(self.results)

    def progress(self, pending=None):
        return self.publish.publish('progress.json', {
            'completed': len(self.results), 'total': len(self.plan), 'counts': dict(self.counts),
            'last_key': next(reversed(self.results), None), 'in_flight': pending, 'updated_at': time.time(),
            'authority': 'committed_stage_c_receipts'})

    def process(self, item, *, packet=None, fault=None, limits=None):
        key = item['key']
        if key in self.results:
            return self.results[key], {'reconciled': True}
        if len(self.results) >= len(self.plan) or self.plan[len(self.results)]['key'] != key:
            raise RuntimeError('QUEUE_ORDER_INVALID')
        frozen = packet or self.capture(item)
        if frozen:
            check_packet(frozen, item)
        self.progress(pending=key)
        try:
            result, meta, packet = self.controller.submit(item, packet=frozen,
                                                         fault=fault, limits=limits)
        except (BrokenPipeError, EOFError):
            self.controller.stop()
            frozen = self.capture(item) or packet
            if frozen:
                check_packet(frozen, item)
            self.controller.event('WORKER_PIPE_RECOVERY', key=key,
                                  request=frozen['request'] if frozen else None)
            result, meta, packet = self.controller.submit(item, packet=frozen, limits=limits)
        if result is None:
            self.publish.publish('operational_failure.json', {'key': key, **meta})
            raise RuntimeError('SOURCE_OPERATIONAL_FAILURE:' + key)
        with closing(fixture.reader(self.permit.path)) as db:
            db.execute('PRAGMA query_only=ON')
            verified = receipt(db, packet, verify_payload=False, item=item)
        if not verified or verified['event_id'] != result.get('event_id'):
            raise RuntimeError('UNVERIFIED_COMMITTED_RECEIPT:' + key)
        self.results[key] = verified
        self.counts[verified['status']] += 1
        self.publish.publish('decisions/' + safe_key(key) + '.json', verified)
        self.publish.publish('timings/' + safe_key(key) + '.json', meta)
        self.progress()
        return verified, meta
