"""Export source descriptions and current exact associations from one read snapshot."""

import json

from rdflib import Graph, Literal, Namespace, RDF, RDFS, URIRef


ONTOLOGY = Namespace("urn:webprotege:ontology:2f93bcd3-5905-4dd8-9df9-3d50544f97f9#")


def source_iri(concept_id):
    return URIRef("urn:patsnap:source-concept:" + concept_id)


def export(db, concept_ids):
    graph = Graph()
    graph.bind("substance", ONTOLOGY)
    for concept_id in sorted(set(concept_ids)):
        row = db.execute(
            "SELECT c.source_record_type, r.evidence_json, a.substance_id "
            "FROM source_concept c JOIN source_concept_head h USING(concept_id) "
            "JOIN source_concept_revision r ON r.concept_id=c.concept_id AND r.revision_id=h.revision_id "
            "LEFT JOIN current_exact_association a USING(concept_id) WHERE c.concept_id=?",
            (concept_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Source has no registered current revision: {concept_id}")
        record_type, payload, substance_id = row
        subject = source_iri(concept_id)
        designation = json.loads(payload)["incoming"]["name"]
        graph.add((subject, RDFS.label, Literal(designation)))
        if record_type == "CosIng ingredient record":
            graph.add((subject, RDF.type, ONTOLOGY.CosmeticsIngredientConcept))
        if substance_id:
            target = URIRef("urn:patsnap:canonical-substance:" + substance_id)
            graph.add((target, RDF.type, ONTOLOGY.Substance))
            graph.add((subject, ONTOLOGY.mapsToSubstance, target))
    return graph
