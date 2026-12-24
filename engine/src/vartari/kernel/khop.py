from collections.abc import Iterable

import rdflib
from rdflib import OWL, RDF, RDFS, XSD, BNode, Literal, URIRef
from rdflib.term import Node

Triple = tuple[Node, Node, Node]
VOCABULARY_NAMESPACES = (str(RDF), str(RDFS), str(OWL), str(XSD))


def tbox_terms(tbox: rdflib.Graph) -> frozenset[Node]:
    return frozenset(term for triple in tbox for term in triple if isinstance(term, URIRef))


def is_vocabulary(term: Node) -> bool:
    return isinstance(term, URIRef) and str(term).startswith(VOCABULARY_NAMESPACES)


class KhopExtractor:
    def __init__(self, terms: frozenset[Node]) -> None:
        self.terms = terms

    def traversable(self, term: Node) -> bool:
        return not isinstance(term, Literal) and term not in self.terms and not is_vocabulary(term)

    def neighbours(self, graph: rdflib.Graph, node: Node) -> Iterable[Node]:
        for _, predicate, value in graph.triples((node, None, None)):
            if predicate != RDF.type and self.traversable(value):
                yield value
        for subject, predicate, _ in graph.triples((None, None, node)):
            if predicate != RDF.type and self.traversable(subject):
                yield subject

    def reach(self, graph: rdflib.Graph, seeds: Iterable[Node], hops: int) -> set[Node]:
        reached = set(seeds)
        frontier = set(reached)
        for _ in range(hops):
            frontier = {other for node in frontier for other in self.neighbours(graph, node)} - reached
            reached |= frontier
        return reached

    def extract(self, graph: rdflib.Graph, seeds: Iterable[Node], hops: int) -> list[Triple]:
        nodes = self.reach(graph, seeds, hops)
        triples: list[Triple] = []
        class_expressions: list[Node] = []
        for node in nodes:
            for triple in graph.triples((node, None, None)):
                _, predicate, value = triple
                if predicate == RDF.type or not self.traversable(value) or value in nodes:
                    triples.append(triple)
                    if predicate == RDF.type and isinstance(value, BNode):
                        class_expressions.append(value)
        closed: set[Node] = set()
        while class_expressions:
            node = class_expressions.pop()
            if node in closed:
                continue
            closed.add(node)
            for triple in graph.triples((node, None, None)):
                triples.append(triple)
                if isinstance(triple[2], BNode):
                    class_expressions.append(triple[2])
        return triples
