import rdflib
from rdflib import URIRef


def iri_subjects(graph: rdflib.Graph) -> set[URIRef]:
    return {subject for subject in graph.subjects() if isinstance(subject, URIRef)}


def delta_signature(delta: rdflib.Graph) -> list[str]:
    terms = {term for triple in delta for term in triple if isinstance(term, URIRef)}
    return sorted(str(term) for term in terms)
