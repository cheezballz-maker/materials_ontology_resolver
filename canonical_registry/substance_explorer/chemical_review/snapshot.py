"""Allowlisted source projection and read-only, hash-bound review snapshots."""
from contextlib import closing
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SEALED = ROOT.parents[1] / "stage_d/reliability_1000/data"
COHORT = "stage-d-1000-original-v1"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def source_projection(key, packet):
    """Do not copy referent.evidence, translation, candidate graphs or analysis."""
    source = packet["source"]
    rev = source["revision"]
    payload = rev["payload"]
    native = payload.get("native_source")
    if native is not None:
        original = {k: native[k] for k in (
            "record", "relationships", "relationship_limit", "source", "revision",
            "lifecycle", "requested_accession", "resolved_accession", "requested_record") if k in native}
        assertions = original["record"]["assertions"]
        name = next((a["value"] for a in assertions if a["predicate"].endswith("#label")), key)
        version = "ChEBI FULL release " + str(original["source"]["release"])
        domain = "ChEBI"
    else:
        original = {k: payload[k] for k in ("source", "aliases", "concept_id")}
        name = original["source"]["inci"]
        version = "Frozen CosIng source rows; updated_ts=" + str(original["source"].get("updated_ts"))
        domain = "CosIng"
    return {"case_id": "RV_" + digest(key)[:20], "source_key": key,
            "domain": domain, "source_identity": source["key"], "name": name,
            "source_revision": rev["source_revision"], "source_timestamp": rev.get("source_timestamp"),
            "source_dataset_version": version, "original": original}


def prepare():
    """One-time copy from saved artifacts; refuse to replace any frozen dataset."""
    from canonical_registry.substance_explorer.registry_search import Registry
    DATA.mkdir(parents=True, exist_ok=True)
    if any(DATA.iterdir()):
        raise FileExistsError("Review snapshot already exists; it will not be replaced.")
    decisions_path = SEALED / "checkpoint_1000/decisions.json"
    canonical_path = SEALED / "checkpoint_1000/substances.sqlite"
    original_manifest = read(SEALED / "manifest.json")
    decisions = read(decisions_path)
    registry = Registry(canonical_path)
    sources, predictions, accepted = {}, {}, []
    packet_hashes = {}
    for row in original_manifest["selection"]:
        key = row["key"]
        path = SEALED / "packets" / (key.replace(":", "_") + ".json")
        source = source_projection(key, read(path))
        case = source["case_id"]
        sources[case] = source
        prediction = decisions[key]
        predictions[case] = {"decision": prediction,
                             "canonical": registry.detail(prediction["substance_id"]) if prediction.get("substance_id") else None}
        if prediction["status"] == "RESOLVED_SUBSTANCE":
            if not prediction.get("current_mapping") or not prediction["association"]["committed"]:
                raise ValueError("Accepted queue requires saved committed associations")
            accepted.append(case)
        packet_hashes[key] = sha(path)
    if len(sources) != 1000 or len(accepted) != 176:
        raise ValueError("Sealed cohort counts do not match")
    files = {"sources.json": sources, "predictions.json": predictions,
             "membership.json": {"Review set A": sorted(accepted), "Mixed source set": sorted(sources)}}
    for name, value in files.items():
        (DATA / name).write_text(encoded(value) + "\n", encoding="utf-8")
    manifest = {"cohort": COHORT, "schema_version": 1,
                "files": {name: sha(DATA / name) for name in files},
                "original_manifest_sha256": sha(SEALED / "manifest.json"),
                "prediction_version": sha(decisions_path), "canonical_sha256": sha(canonical_path),
                "packet_sha256": packet_hashes, "source_projection_version": "native-allowlist-v1"}
    (DATA / "manifest.json").write_text(encoded(manifest) + "\n", encoding="utf-8")
    print("PREPARED", len(accepted), "review cases;", len(sources), "mixed cases")


class Snapshot:
    def __init__(self):
        self.manifest = read(DATA / "manifest.json")
        for name, expected in self.manifest["files"].items():
            if sha(DATA / name) != expected:
                raise ValueError("Frozen review snapshot changed: " + name)
        self.binding = sha(DATA / "manifest.json")
        self.sources = read(DATA / "sources.json")
        self.membership = read(DATA / "membership.json")
        self._predictions = None

    def source(self, case):
        return json.loads(encoded(self.sources[case]))

    def _prediction(self, case):
        # UI and exports call this only through ReviewStore.reveal/prediction.
        if sha(DATA / "predictions.json") != self.manifest["files"]["predictions.json"]:
            raise ValueError("Frozen predictions changed")
        if self._predictions is None:
            self._predictions = read(DATA / "predictions.json")
        return json.loads(encoded(self._predictions[case]))


if __name__ == "__main__":
    prepare()
