"""Streaming RDF/XML reader and bounded local ChEBI FULL lookup."""

from contextlib import closing
from functools import lru_cache
import gzip
from hashlib import file_digest
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter

from lxml import etree

from canonical_registry.identity_sufficiency.contract import digest

VERSION = "chebi-full-reader-v1"
RELEASE = "256"
SHA256 = "1c9bca8c9b9dde991c0ee2ed50d2c2ac37e8347c62fc09fb9eaccd86edd2c0f1"
URL = "https://ftp.ebi.ac.uk/pub/databases/chebi/archive/rel256/ontology/chebi.owl.gz"
ROOT = Path(__file__).resolve().parents[3]
ARTIFACT = ROOT / "audit/chebi_source_fidelity/chebi-256-full.owl.gz"
INDEX = Path(__file__).parent / "data/chebi_256.sqlite"
OBO = "http://purl.obolibrary.org/obo/"
OWL = "http://www.w3.org/2002/07/owl#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OIO = "http://www.geneontology.org/formats/oboInOwl#"
CHEM = "https://w3id.org/chemrof/"
DEFINITION = OBO + "IAO_0000115"
REPLACEMENT = OBO + "IAO_0100001"
FIELDS = {"name": RDFS + "label", "definition": DEFINITION, "smiles": CHEM + "smiles_string",
          "inchi": CHEM + "inchi_string", "inchikey": CHEM + "inchi_key_string",
          "formula": CHEM + "generalized_empirical_formula", "charge": CHEM + "charge",
          "wurcs": CHEM + "wurcs_representation", "secondary": OIO + "hasAlternativeId",
          "deprecated": OWL + "deprecated", "replacement": REPLACEMENT,
          "xrefs": OIO + "hasDbXref", "subsets": OIO + "inSubset"}
SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE record(accession TEXT PRIMARY KEY, iri TEXT UNIQUE NOT NULL, assertions TEXT NOT NULL);
CREATE TABLE annotation(accession TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(accession,ordinal));
CREATE TABLE secondary(accession TEXT NOT NULL, primary_accession TEXT NOT NULL,
 PRIMARY KEY(accession,primary_accession));
CREATE TABLE relation(subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,
 pattern TEXT NOT NULL, locator TEXT NOT NULL, PRIMARY KEY(subject,predicate,object,pattern,locator));
CREATE TABLE declaration(iri TEXT PRIMARY KEY, payload TEXT NOT NULL);
"""


def json_value(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_file(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=256)
def tag(iri):
    at = max(iri.rfind("#"), iri.rfind("/")) + 1
    return "{" + iri[:at] + "}" + iri[at:]


def iri(tag):
    return tag.replace("{", "", 1).replace("}", "", 1)


def accession(value):
    match = re.fullmatch(re.escape(OBO) + r"CHEBI_([1-9][0-9]*)", value)
    return "CHEBI:" + match[1] if match else None


def extract(node):
    result = {"predicate": iri(node.tag), "value": node.get(tag(RDF + "resource")) or node.text or ""}
    result.update({iri(k): v for k, v in node.attrib.items()})
    if len(node):
        result["children"] = [extract(child) for child in node]
    return result


def values(assertions, predicate):
    return [r["value"] for r in assertions if r["predicate"] == predicate]


def build(artifact=ARTIFACT, destination=INDEX):
    artifact, destination = Path(artifact), Path(destination)
    if hash_file(artifact) != SHA256:
        raise ValueError("CHEBI_RELEASE_256_CHECKSUM_MISMATCH")
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_suffix(".pending.sqlite")
    if pending.exists():
        raise FileExistsError(pending)
    started = perf_counter()
    classes = annotations = edges = 0
    header = None
    with closing(sqlite3.connect(pending)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.executescript(SCHEMA)
        db.execute("BEGIN")
        with gzip.open(artifact, "rb") as stream:
            for _, element in etree.iterparse(stream, events=("end",), resolve_entities=False, no_network=True,
                                               load_dtd=False, huge_tree=True):
                parent = element.getparent()
                if parent is None or parent.getparent() is not None:
                    continue
                kind = iri(element.tag)
                subject = element.get(tag(RDF + "about"), "")
                aid = accession(subject)
                content = [extract(node) for node in element]
                if kind == OWL + "Class" and aid:
                    db.execute("INSERT INTO record VALUES(?,?,?)", (aid, subject, json_value(content)))
                    classes += 1
                    for alias in values(content, FIELDS["secondary"]):
                        if not re.fullmatch(r"CHEBI:[1-9][0-9]*", alias):
                            raise ValueError("Unexpected secondary accession")
                        db.execute("INSERT INTO secondary VALUES(?,?)", (alias, aid))
                    for ordinal, node in enumerate(element):
                        if node.tag != tag(RDFS + "subClassOf"):
                            continue
                        obj = node.get(tag(RDF + "resource"))
                        pred, pattern = RDFS + "subClassOf", "NAMED_SUBCLASS"
                        if not obj:
                            restriction = node.find(tag(OWL + "Restriction"))
                            if restriction is None:
                                continue
                            property_node = restriction.find(tag(OWL + "onProperty"))
                            filler = restriction.find(tag(OWL + "someValuesFrom"))
                            if property_node is None or filler is None:
                                continue
                            pred, obj = property_node.get(tag(RDF + "resource")), filler.get(tag(RDF + "resource"))
                            pattern = "SUBCLASS_SOME_VALUES_FROM"
                        if pred and obj:
                            db.execute("INSERT INTO relation VALUES(?,?,?,?,?)",
                                       (subject, pred, obj, pattern, f"{subject}#assertion[{ordinal}]"))
                            edges += 1
                elif kind == OWL + "Axiom":
                    source = element.find(tag(OWL + "annotatedSource"))
                    src = accession(source.get(tag(RDF + "resource"), "")) if source is not None else None
                    if src:
                        db.execute("INSERT INTO annotation VALUES(?,?,?)",
                                   (src, annotations, json_value(extract(element))))
                        annotations += 1
                elif kind == OWL + "Ontology":
                    header = {"iri": subject, "assertions": content}
                elif kind in {OWL + "ObjectProperty", OWL + "AnnotationProperty"} and subject:
                    db.execute("INSERT INTO declaration VALUES(?,?)", (subject, json_value(content)))
                element.clear()
                while element.getprevious() is not None:
                    del parent[0]
        if not header or values(header["assertions"], OWL + "versionInfo") != [RELEASE]:
            raise ValueError("CHEBI_ONTOLOGY_VERSION_MISMATCH")
        manifest = {"release": RELEASE, "artifact_sha256": SHA256, "source_url": URL,
                    "reader_version": VERSION, "reader_sha256": hash_file(Path(__file__)),
                    "ontology": header, "records": classes, "annotations": annotations, "relations": edges}
        db.executemany("INSERT INTO metadata VALUES(?,?)", [(k, json_value(v)) for k, v in manifest.items()])
        db.execute("CREATE INDEX relation_object ON relation(object,predicate,subject)")
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("CHEBI_INDEX_INTEGRITY_FAILURE")
    if hash_file(artifact) != SHA256:
        raise ValueError("CHEBI_ARTIFACT_CHANGED_DURING_INDEX")
    pending.rename(destination)
    return {**manifest, "build_seconds": perf_counter() - started,
            "index_bytes": destination.stat().st_size, "index_sha256": hash_file(destination)}


class Reader:
    def __init__(self, index=INDEX):
        self.path = Path(index).resolve()
        self.db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        self.db.execute("PRAGMA query_only=ON")
        self.meta = {k: json.loads(v) for k, v in self.db.execute("SELECT key,value FROM metadata")}
        if (self.meta.get("release") != RELEASE or self.meta.get("artifact_sha256") != SHA256
                or self.meta.get("reader_version") != VERSION):
            self.close()
            raise ValueError("PINNED_CHEBI_INDEX_REQUIRED")

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _row(self, key):
        found = self.db.execute("SELECT iri,assertions FROM record WHERE accession=?", (key,)).fetchone()
        if not found:
            return None
        subject, serialized = found
        assertions = json.loads(serialized)
        return {"accession": key, "iri": subject, "assertions": assertions,
                "annotated_axioms": [json.loads(v) for v, in self.db.execute(
                    "SELECT payload FROM annotation WHERE accession=? ORDER BY ordinal", (key,))]}

    def lookup(self, requested, *, relationship_limit=64):
        if not re.fullmatch(r"CHEBI:[1-9][0-9]*", requested) or not 1 <= relationship_limit <= 256:
            raise ValueError("INVALID_CHEBI_LOOKUP")
        own = self._row(requested)
        targets = [k for k, in self.db.execute(
            "SELECT primary_accession FROM secondary WHERE accession=? ORDER BY primary_accession", (requested,))]
        resolved, lifecycle = own, "PRIMARY"
        if targets:
            if len(targets) != 1:
                lifecycle = "AMBIGUOUS_SECONDARY"
            else:
                target = self._row(targets[0])
                replacements = values(own["assertions"], REPLACEMENT) if own else []
                if target and (own is None or (
                        values(own["assertions"], FIELDS["deprecated"]) == ["true"] and
                        replacements == [target["iri"]])):
                    resolved, lifecycle = target, "VERIFIED_SECONDARY_REDIRECT"
                else:
                    lifecycle = "SECONDARY_REPLACEMENT_DISAGREEMENT"
        elif own and values(own["assertions"], FIELDS["deprecated"]) == ["true"]:
            lifecycle = "DEPRECATED_RECORD"
        elif own is None:
            lifecycle = "NOT_FOUND"
        relationships = {}
        if resolved:
            for direction, column in (("outgoing", "subject"), ("incoming", "object")):
                total = self.db.execute(f"SELECT count(*) FROM relation WHERE {column}=?",
                                        (resolved["iri"],)).fetchone()[0]
                rows = self.db.execute(
                    f"SELECT subject,predicate,object,pattern,locator FROM relation WHERE {column}=? "
                    "ORDER BY predicate,subject,object,pattern,locator LIMIT ?",
                    (resolved["iri"], relationship_limit)).fetchall()
                relationships[direction] = {"total": total, "truncated": total > len(rows), "assertions": [
                    dict(zip(("subject", "predicate", "object", "pattern", "locator"), row)) for row in rows]}
        packet = {"requested_accession": requested, "resolved_accession": resolved["accession"] if resolved else None,
                  "lifecycle": lifecycle, "requested_record": own if own != resolved else None, "record": resolved,
                  "relationships": relationships, "source": {"release": RELEASE, "artifact_sha256": SHA256,
                    "document": URL, "version_iri": values(self.meta["ontology"]["assertions"], OWL + "versionIRI")[0],
                    "reader_version": VERSION}, "relationship_limit": relationship_limit}
        return {**packet, "revision": digest(packet)}

    def definition(self, target):
        key = accession(target)
        row = self._row(key) if key else None
        return values(row["assertions"], DEFINITION) if row else []


if __name__ == "__main__":
    from canonical_registry.authoritative_lookup.sources import write
    write(INDEX.with_suffix(".build.json"), build())

