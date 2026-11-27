"""Compatibility only for the two immutable, manually reviewed ChEBI packets."""

from functools import lru_cache
from pathlib import Path

from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.authoritative_lookup.sources import file_digest, read

PINS = {
    "stage_d/data/chebi_capture.json": "4f3b861ebf5cb2af7a71341e0fd55e218452e7a40ae2df74f47c9c1360183787",
    "stage_c/data/generalized_qualification/chebi_source_capture.json":
        "005d5ffb4b4e6b00be800d5a77f301d69f2d668a473862243c7b936a5c0fa796",
}


def require_reviewed_fixture(packet, raw):
    root = Path(__file__).resolve().parents[2]
    for name, sha in PINS.items():
        path = root / name
        if file_digest(path) != sha:
            raise ValueError("HISTORICAL_CHEBI_REVIEW_PACKET_CHANGED")
        reviewed = read(path)
        # Retrieval time is transport metadata. The entire record and
        # capture provenance must still match a reviewed immutable packet.
        if (digest({k: v for k, v in packet.items() if k != "retrieved_at"}) ==
                digest({k: v for k, v in reviewed.items() if k != "retrieved_at"})
                and any(digest(raw) == digest(row) for row in reviewed["records"])):
            return
    raise ValueError("REVIEWED_CHEBI_FIXTURE_REQUIRED_USE_FULL_ADAPTER")
