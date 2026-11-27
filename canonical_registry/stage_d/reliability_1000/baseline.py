"""Pin protected sources, historical results and the official local ChEBI index."""

from contextlib import closing
from pathlib import Path

from canonical_registry.authoritative_lookup.sources import read, write, file_digest
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_c import fixture
from canonical_registry.stage_d.chebi_full.evaluate import DATA as PREVIOUS
from canonical_registry.stage_d.chebi_full.evaluate import CACHE as PREVIOUS_CACHE, guards
from canonical_registry.stage_d.chebi_full.reader import ARTIFACT, INDEX, SHA256, Reader

DATA = Path(__file__).parent / "data"


def state():
    protected = guards()
    old, concepts, _ = fixture.open_fixture(PREVIOUS / "fixture")
    previous = [file_digest(p) for p in (old.path, concepts.path, PREVIOUS_CACHE)]
    if previous != read(PREVIOUS / "checkpoint.json")["files"]:
        raise ValueError("Previous ChEBI FULL fixture changed")
    if file_digest(ARTIFACT) != SHA256:
        raise ValueError("Pinned ChEBI release changed")
    index_digest = file_digest(INDEX)
    if index_digest != read(PREVIOUS / "chebi_256.build.json")["index_sha256"]:
        raise ValueError("ChEBI source index changed")
    with Reader() as reader:
        schema = [list(row) for row in reader.db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name")]
        if reader.meta["release"] != "256" or reader.meta["artifact_sha256"] != SHA256:
            raise ValueError("Source index release mismatch")
    history = {}
    root = Path(__file__).resolve().parents[1]
    for directory in (root / "data", PREVIOUS):
        for path in sorted(directory.rglob("*")):
            if path.suffix in {".json", ".ttl", ".md", ".xml", ".py"} and path.is_file():
                history[str(path)] = file_digest(path)
    return {"authoritative": protected, "previous_full_fixture": previous,
            "index_sha256": index_digest, "index_schema": schema, "history": history}


def verify():
    expected = read(DATA / "baseline.json")
    if state() != expected:
        raise ValueError("Protected artifact fingerprints changed")
    return True


if __name__ == "__main__":
    if (DATA / "baseline.json").exists():
        raise FileExistsError("A baseline is already pinned")
    write(DATA / "baseline.json", state())
    print("BASELINE_PINNED", flush=True)
