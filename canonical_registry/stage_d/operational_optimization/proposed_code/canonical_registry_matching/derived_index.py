"""Reproducible SQLite cache of derived chemistry. Never stores identity decisions."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import sqlite3
from time import perf_counter
from collections import OrderedDict
from threading import RLock
from rdkit import rdBase

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "enrichment/local/chemical_index.sqlite"
VERSION = "connectivity-proof-v1"
_CODE_BYTES = {}
_ARTIFACT_DIGESTS = {}
_CODE_LOCK = RLock()
_MEMORY = OrderedDict()
_MEMORY_LOCK = RLock()
MEMORY_LIMIT = 32768


def _file_token(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _artifact_digest(path):
    path = Path(path).resolve()
    token = _file_token(path)
    with _CODE_LOCK:
        cached = _ARTIFACT_DIGESTS.get(path)
    if cached is not None and cached[0] == token:
        return cached[1]
    with path.open('rb') as stream:
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
    if token != _file_token(path):
        raise RuntimeError('DERIVATION_ARTIFACT_CHANGED_DURING_FINGERPRINT')
    with _CODE_LOCK:
        _ARTIFACT_DIGESTS[path] = (token, value)
    return value


def engine_version():
    directories = ("", "canonical_registry_matching", "source_candidate_correspondence",
                   "identity_reconciliation", "chemical_correspondence_hardening",
                   "charge_dimension_evidence", "real_world_validation")
    h = hashlib.sha256((VERSION + rdBase.rdkitVersion).encode())
    from providers import DEFAULT_JAR
    h.update(str(getattr(rdBase, 'rdkitBuild', 'UNREPORTED_BUILD')).encode())
    try:
        parser_fingerprint = _artifact_digest(DEFAULT_JAR)
    except OSError:
        # Explicit-structure matching must not gain a mandatory name-parser
        # dependency merely to namespace a rebuildable chemistry cache.
        parser_fingerprint = 'OPTIONAL_PARSER_ARTIFACT_UNAVAILABLE'
    h.update(parser_fingerprint.encode())
    for directory in directories:
        for path in sorted((ROOT / directory).glob("*.py")):
            h.update(str(path.relative_to(ROOT)).encode())
            # Preserve the exact content-hash protocol. Bytes can be reused
            # only while the complete file metadata token is unchanged.
            # Code deployment remains immutable for a running worker; a
            # replacement implementation must restart its interpreter.
            token = _file_token(path)
            with _CODE_LOCK:
                previous = _CODE_BYTES.get(path)
            if previous is not None and previous[0] == token:
                raw = previous[1]
            else:
                raw = path.read_bytes()
                if token != _file_token(path):
                    raise RuntimeError("DERIVATION_CODE_CHANGED_DURING_FINGERPRINT")
                with _CODE_LOCK:
                    _CODE_BYTES[path] = (token, raw)
            h.update(raw)
    return h.hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class DerivedIndex:
    def __init__(self, path=None):
        self.path = Path(path or CACHE).absolute()
        for part in (self.path, *self.path.parents):
            if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
                raise PermissionError("INDEX_LINK_PATH_REJECTED")
        self.path = self.path.resolve()
        allowed = (ROOT / "enrichment/local", ROOT / "canonical_registry_matching/evaluation")
        if not any(directory.resolve() in self.path.parents for directory in allowed):
            raise PermissionError("INDEX_OUTSIDE_MANAGED_CACHE_LOCATION")
        if self.path.exists():
            if self.path.stat().st_nlink != 1:
                raise PermissionError("INDEX_SHARED_FILE_REJECTED")
            with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as existing:
                tables = {row[0] for row in existing.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables & {"substance_identity", "concept", "fixture_authorization"}:
                raise PermissionError("CANONICAL_DATABASE_CANNOT_BE_AN_INDEX")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.version = engine_version()
        self.db = sqlite3.connect(self.path, timeout=60)
        try:
            self.db.execute("""CREATE TABLE IF NOT EXISTS derived (
                engine TEXT NOT NULL, kind TEXT NOT NULL, input_key TEXT NOT NULL,
                payload TEXT NOT NULL, checksum TEXT NOT NULL,
                PRIMARY KEY(engine,kind,input_key))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS chemical_candidate_key (
                engine TEXT NOT NULL, snapshot TEXT NOT NULL, substance_id TEXT NOT NULL,
                signature TEXT, PRIMARY KEY(engine,snapshot,substance_id))""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS chemical_signature_lookup
                ON chemical_candidate_key(engine,snapshot,signature)""")
        except BaseException:
            self.db.close()
            raise
        self.hits = self.misses = self.memory_hits = 0
        self.started = perf_counter()

    def get(self, kind, key, compute):
        # Every row is bound to its exact derivation inputs and engine version.
        key = hashlib.sha256(encode(key).encode()).hexdigest()
        def checksum(raw):
            return hashlib.sha256(encode([self.version, kind, key, raw]).encode()).hexdigest()
        memo_key = (str(self.path), self.version, kind, key)
        with _MEMORY_LOCK:
            cached = _MEMORY.get(memo_key)
            if cached is not None:
                _MEMORY.move_to_end(memo_key)
        if cached is not None and checksum(cached[0]) == cached[1]:
            try:
                value = json.loads(cached[0])
                self.hits += 1
                self.memory_hits += 1
                return value
            except ValueError:
                pass

        def remember(raw):
            # Immutable serialization prevents a caller mutating a cached
            # descriptor. This caches derivation facts, never registry presence,
            # search completeness, admission, associations or transaction state.
            with _MEMORY_LOCK:
                _MEMORY[memo_key] = (raw, checksum(raw))
                _MEMORY.move_to_end(memo_key)
                while len(_MEMORY) > MEMORY_LIMIT:
                    _MEMORY.popitem(last=False)
        row = self.db.execute("SELECT payload,checksum FROM derived WHERE engine=? AND kind=? AND input_key=?",
                              (self.version, kind, key)).fetchone()
        if row and checksum(row[0]) == row[1]:
            try:
                value = json.loads(row[0])
                remember(row[0])
                self.hits += 1
                return value
            except ValueError:
                pass
        value = compute()
        raw = encode(value)
        self.db.execute("INSERT OR REPLACE INTO derived VALUES(?,?,?,?,?)",
                        (self.version, kind, key, raw, checksum(raw)))
        self.misses += 1
        remember(raw)
        return value

    def close(self):
        self.db.commit()
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0]:
            self.db.rollback()
        self.close()
