"""Verify the exact v0.7.0 → v0.8.0 graph delta and representative OWL closure."""

from pathlib import Path

from owlrl import DeductiveClosure, OWLRL_Semantics
from rdflib import Graph, Literal, OWL, RDF, RDFS, URIRef
from rdflib.compare import graph_diff, to_isomorphic
from .export import ONTOLOGY


def validate(active, archived):
    old = Graph().parse(Path(archived), format="turtle")
    new = Graph().parse(Path(active), format="turtle")
    identity = URIRef(str(ONTOLOGY).rstrip("#"))
    prop = ONTOLOGY.mapsToSubstance
    _, removed, added = graph_diff(to_isomorphic(old), to_isomorphic(new))
    assert set(removed) == {
        (prop, RDFS.domain, ONTOLOGY.IngredientConcept),
        (prop, RDFS.comment, old.value(prop, RDFS.comment)),
        (identity, OWL.versionInfo, Literal("0.7.0")),
        (identity, OWL.versionIRI, URIRef(f"{identity}:0.7.0")),
    }
    assert set(added) == {
        (prop, RDFS.comment, new.value(prop, RDFS.comment)),
        (identity, OWL.versionInfo, Literal("0.8.0")),
        (identity, OWL.versionIRI, URIRef(f"{identity}:0.8.0")),
    }
    foreign, ingredient, target = (URIRef(f"urn:stage-d:reasoning:{x}") for x in ("foreign", "ingredient", "target"))
    witness = {(foreign, prop, target), (ingredient, prop, target),
               (ingredient, RDF.type, ONTOLOGY.CosmeticsIngredientConcept)}
    for version, graph in (("0.7.0", old), ("0.8.0", new)):
        for triple in witness:
            graph.add(triple)
        DeductiveClosure(OWLRL_Semantics).expand(graph)
        assert (ingredient, RDF.type, ONTOLOGY.IngredientConcept) in graph
        assert (target, RDF.type, ONTOLOGY.Substance) in graph
        assert ((foreign, RDF.type, ONTOLOGY.IngredientConcept) in graph) == (version == "0.7.0")
        for left, right in ((foreign, ingredient), (foreign, target), (ingredient, target)):
            assert (left, OWL.sameAs, right) not in graph and (right, OWL.sameAs, left) not in graph
    return {"old": "0.7.0", "new": "0.8.0", "removed_triples": len(removed), "added_triples": len(added),
            "owlrl_rule_closure": "PASS", "remote_imports_resolved": False}
