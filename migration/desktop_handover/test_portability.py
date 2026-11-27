"""Ensure a missing historical database never weakens fixture path protections."""
import os

import pytest

from canonical_registry.stage_c import fixture  # Initializes the shared resolver imports.
from canonical_registry.chemical_concept_registry import registry


def test_fixture_guard_when_historical_source_is_absent(tmp_path, monkeypatch):
    managed = tmp_path / 'fixtures'
    managed.mkdir()
    monkeypatch.setattr(registry, 'FIXTURES', managed)
    monkeypatch.setattr(registry, 'SOURCES', {tmp_path / 'absent.sqlite': 'checksum'})
    target = managed / 'permitted.sqlite'
    target.write_bytes(b'fixture path guard control')
    assert registry.fixture_path(target) == target
    outside = tmp_path / 'outside.sqlite'
    with pytest.raises(PermissionError, match='ONLY_POC_FIXTURE_PATHS_ALLOWED'):
        registry.fixture_path(outside)
    monkeypatch.setattr(registry, 'SOURCES', {target: 'checksum'})
    with pytest.raises(PermissionError, match='SHARED_FILE_REJECTED'):
        registry.fixture_path(target)
    monkeypatch.setattr(registry, 'SOURCES', {tmp_path / 'absent.sqlite': 'checksum'})
    os.link(target, outside)
    with pytest.raises(PermissionError, match='SHARED_FILE_REJECTED'):
        registry.fixture_path(target)
