import rdflib
from rdflib import RDF, BNode, Literal, URIRef

from vartari.kernel.terms import delta_signature, iri_subjects

SUBJECT = URIRef("urn:uuid:0b5e7c1e-6f43-4d8a-9a0e-3c2b1a0f9e8d")
OTHER = URIRef("urn:uuid:1c6f8d2f-7054-4e9b-8b1f-4d3c2b1a0f9e")
KIND = URIRef("https://w3id.org/vartari/ontology#Record")
LABEL = URIRef("http://www.w3.org/2000/01/rdf-schema#label")


def delta() -> rdflib.Graph:
    graph = rdflib.Graph()
    graph.add((SUBJECT, RDF.type, KIND))
    graph.add((SUBJECT, LABEL, Literal("a label")))
    blank = BNode()
    graph.add((blank, LABEL, OTHER))
    return graph


def test_should_list_only_iri_subjects_when_a_delta_has_blank_subjects() -> None:
    assert iri_subjects(delta()) == {SUBJECT}


def test_should_list_every_iri_term_sorted_when_the_signature_of_a_delta_is_taken() -> None:
    assert delta_signature(delta()) == sorted(str(term) for term in (SUBJECT, OTHER, KIND, LABEL, RDF.type))
