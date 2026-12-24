import itertools
from dataclasses import dataclass

import rdflib
from rdflib import OWL, RDF, XSD, BNode, Literal, Namespace, URIRef

OM = Namespace("https://w3id.org/vartari/ontology#")
INJECTED = Namespace("https://w3id.org/vartari/example#injected_")
HOPS = (1, 2, 3, 5, 10)
FAMILIES = ("disjoint", "functional", "transitive")
CONTROL_HOPS = (3, 10)


@dataclass(frozen=True)
class Injection:
    name: str
    family: str
    hops: int
    inconsistent: bool
    store: rdflib.Graph
    delta: rdflib.Graph
    delta_node: URIRef
    far_node: URIRef


def chain(name: str, hops: int, predicate: URIRef) -> tuple[URIRef, list[URIRef], rdflib.Graph, rdflib.Graph]:
    delta_node = INJECTED[f"{name}_delta"]
    nodes = [INJECTED[f"{name}_n{index}"] for index in range(1, hops + 1)]
    delta = rdflib.Graph()
    store = rdflib.Graph()
    delta.add((delta_node, predicate, nodes[0]))
    for before, after in itertools.pairwise(nodes):
        store.add((before, predicate, after))
    return delta_node, nodes, delta, store


def injection(family: str, hops: int) -> Injection:
    name = f"{family}_{hops}"
    predicate = OM.hasEarlierVersion if family == "transitive" else OWL.sameAs
    delta_node, nodes, delta, store = chain(name, hops, predicate)
    if family == "disjoint":
        delta.add((delta_node, RDF.type, OM.Retraction))
        store.add((nodes[-1], RDF.type, OM.Erasure))
    elif family == "functional":
        delta.add((delta_node, OM.startOffset, Literal(5, datatype=XSD.integer)))
        store.add((nodes[-1], OM.startOffset, Literal(7, datatype=XSD.integer)))
    else:
        restriction = BNode()
        delta.add((delta_node, RDF.type, restriction))
        delta.add((restriction, RDF.type, OWL.Restriction))
        delta.add((restriction, OWL.onProperty, OM.hasEarlierVersion))
        delta.add((restriction, OWL.allValuesFrom, OM.Retraction))
        store.add((nodes[-1], RDF.type, OM.Erasure))
    return Injection(name, family, hops, True, store, delta, delta_node, nodes[-1])


def control(hops: int) -> Injection:
    name = f"control_{hops}"
    delta_node, nodes, delta, store = chain(name, hops, OWL.sameAs)
    delta.add((delta_node, RDF.type, OM.Retraction))
    store.add((nodes[-1], RDF.type, OM.Retraction))
    return Injection(name, "control", hops, False, store, delta, delta_node, nodes[-1])


def injections() -> list[Injection]:
    found = [injection(family, hops) for family in FAMILIES for hops in HOPS]
    return [*found, *(control(hops) for hops in CONTROL_HOPS)]
