from dataclasses import dataclass
from pathlib import Path

import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef
from rdflib.term import Node

from vartari.kernel.khop import tbox_terms
from vartari.store.closure import ClosureSchema

OM = Namespace("https://w3id.org/vartari/ontology#")
AS = Namespace("https://www.w3.org/ns/activitystreams#")
CLASS_TYPES = frozenset({OWL.Class, RDFS.Class})
PROPERTY_TYPES = frozenset(
    {
        OWL.ObjectProperty,
        OWL.DatatypeProperty,
        OWL.AnnotationProperty,
        RDF.Property,
        OWL.FunctionalProperty,
        OWL.InverseFunctionalProperty,
        OWL.TransitiveProperty,
        OWL.SymmetricProperty,
        OWL.AsymmetricProperty,
        OWL.ReflexiveProperty,
        OWL.IrreflexiveProperty,
    }
)
KERNEL_ONLY_ROOTS = (OM.KernelRecord, OM.StateTransition)


class UnsupportedTboxError(ValueError):
    pass


@dataclass(frozen=True)
class TboxFacts:
    graph: rdflib.Graph
    terms: frozenset[Node]
    classes: frozenset[URIRef]
    properties: frozenset[URIRef]
    record_classes: frozenset[URIRef]
    kernel_only_classes: frozenset[URIRef]
    functional_properties: frozenset[URIRef]
    closure_schema: ClosureSchema


def descendants(graph: rdflib.Graph, root: URIRef, predicate: URIRef) -> frozenset[URIRef]:
    found = {root}
    frontier = [root]
    while frontier:
        current = frontier.pop()
        for child in graph.subjects(predicate, current):
            if isinstance(child, URIRef) and child not in found:
                found.add(child)
                frontier.append(child)
    return frozenset(found)


def typed(graph: rdflib.Graph, types: frozenset[URIRef]) -> frozenset[URIRef]:
    return frozenset(
        subject for kind in types for subject in graph.subjects(RDF.type, kind) if isinstance(subject, URIRef)
    )


def term_of(node: URIRef) -> str:
    return f"<{node}>"


def refusal_problems(graph: rdflib.Graph) -> list[str]:
    problems = []
    transitive = typed(graph, frozenset({OWL.TransitiveProperty}))
    functional = typed(graph, frozenset({OWL.FunctionalProperty}))
    for prop in sorted(transitive & functional):
        problems.append(f"{prop} is both transitive and functional")
    if any(graph.subjects(RDF.type, OWL.InverseFunctionalProperty)):
        problems.append("the TBox declares an inverse-functional property")
    if any(graph.triples((None, OWL.hasKey, None))):
        problems.append("the TBox declares owl:hasKey")
    if any(graph.triples((None, OWL.propertyChainAxiom, None))):
        problems.append("the TBox declares a property chain")
    return problems


def closure_schema(graph: rdflib.Graph) -> ClosureSchema:
    transitive = sorted(typed(graph, frozenset({OWL.TransitiveProperty})))
    object_properties = typed(graph, frozenset({OWL.ObjectProperty}))
    functional = typed(graph, frozenset({OWL.FunctionalProperty})) & object_properties
    return ClosureSchema(
        transitive=tuple(
            (term_of(prop), frozenset(term_of(base) for base in descendants(graph, prop, RDFS.subPropertyOf)))
            for prop in transitive
        ),
        functional=frozenset(term_of(prop) for prop in functional),
    )


def tbox_facts(graph: rdflib.Graph) -> TboxFacts:
    problems = refusal_problems(graph)
    if problems:
        raise UnsupportedTboxError("; ".join(problems))
    classes = typed(graph, CLASS_TYPES) | frozenset(
        node for node in graph.objects(None, RDFS.subClassOf) if isinstance(node, URIRef)
    )
    kernel_only = frozenset().union(*(descendants(graph, root, RDFS.subClassOf) for root in KERNEL_ONLY_ROOTS))
    return TboxFacts(
        graph=graph,
        terms=tbox_terms(graph),
        classes=classes,
        properties=typed(graph, PROPERTY_TYPES),
        record_classes=descendants(graph, OM.Record, RDFS.subClassOf),
        kernel_only_classes=kernel_only,
        functional_properties=typed(graph, frozenset({OWL.FunctionalProperty})),
        closure_schema=closure_schema(graph),
    )


def load_tbox_facts(path: Path) -> TboxFacts:
    return tbox_facts(rdflib.Graph().parse(path, format="turtle"))
