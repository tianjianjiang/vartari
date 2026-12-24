from collections.abc import Sequence
from dataclasses import dataclass

import rdflib
from rdflib import RDF, RDFS, BNode, Literal, URIRef
from rdflib.term import Node

from vartari.kernel.khop import is_vocabulary
from vartari.kernel.tbox import OM, TboxFacts, descendants
from vartari.store.chain import EventKind
from vartari.store.ntriples import IRI_CLOSE, IRI_OPEN, iri_value, is_iri_term, parse_ntriples

GATED_ROOTS = (
    (OM.Annotation, EventKind.ANNOTATION),
    (OM.Assertion, EventKind.ONTOLOGY_ASSERTION),
)


class BatchShapeError(ValueError):
    pass


class UnrelatedCandidateError(ValueError):
    pass


@dataclass(frozen=True)
class SplitRecord:
    kind: EventKind
    record_iri: str
    body: bytes


def ntriples_bytes(graph: rdflib.Graph) -> bytes:
    text = graph.serialize(format="nt", encoding="utf-8").decode("utf-8")
    return "".join(f"{line}\n" for line in sorted(line for line in text.splitlines() if line.strip())).encode()


def blank_closure(graph: rdflib.Graph, start: Node) -> set[Node]:
    pending = [start]
    seen: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        pending.extend(obj for obj in graph.objects(node, None) if isinstance(obj, BNode))
    return seen


def gated_kind(graph: rdflib.Graph, node: URIRef, facts: TboxFacts) -> EventKind | None:
    types = set(graph.objects(node, RDF.type))
    for root, kind in GATED_ROOTS:
        if types & descendants(facts.graph, root, RDFS.subClassOf):
            return kind
    return None


def malformed_iris(graph: rdflib.Graph) -> list[str]:
    terms = {term for triple in graph for term in triple}
    datatypes = {term.datatype for term in terms if isinstance(term, Literal) and term.datatype is not None}
    iris = {term for term in terms if isinstance(term, URIRef)} | datatypes
    return sorted(str(iri) for iri in iris if not is_iri_term(f"{IRI_OPEN}{iri}{IRI_CLOSE}"))


def parsed_turtle(data: str | bytes) -> rdflib.Graph:
    try:
        graph = rdflib.Graph().parse(data=data, format="turtle")
    except Exception as error:
        raise BatchShapeError(f"the input is not Turtle: {error}") from error
    malformed = malformed_iris(graph)
    if malformed:
        raise BatchShapeError(f"the input is not Turtle: malformed IRIs {malformed!r}")
    return graph


def record_subjects(graph: rdflib.Graph, facts: TboxFacts) -> list[URIRef]:
    return sorted(
        {
            subject
            for subject, kind in graph.subject_objects(RDF.type)
            if isinstance(subject, URIRef) and kind in facts.record_classes
        }
    )


Triple = tuple[Node, Node, Node]


def naming_records(graph: rdflib.Graph, owners: dict[Node, URIRef], participant: Node) -> set[URIRef]:
    return {owners[subject] for subject in graph.subjects(None, participant) if subject in owners}


def participant_types(graph: rdflib.Graph, owners: dict[Node, URIRef]) -> dict[URIRef, set[Triple]]:
    typed: dict[URIRef, set[Triple]] = {}
    for participant, kind in graph.subject_objects(RDF.type):
        if participant in owners or not isinstance(participant, URIRef):
            continue
        for record in naming_records(graph, owners, participant):
            typed.setdefault(record, set()).add((participant, RDF.type, kind))
    return typed


def record_body(graph: rdflib.Graph, closure: set[Node], carried: set[Triple]) -> bytes:
    record = rdflib.Graph()
    for node in closure:
        for triple in graph.triples((node, None, None)):
            record.add(triple)
    for triple in carried:
        record.add(triple)
    return ntriples_bytes(record)


def split_records(data: str | bytes, facts: TboxFacts) -> tuple[SplitRecord, ...]:
    graph = parsed_turtle(data)
    owners: dict[Node, URIRef] = {}
    closures: list[tuple[EventKind, URIRef, set[Node]]] = []
    for subject in record_subjects(graph, facts):
        kind = gated_kind(graph, subject, facts)
        if kind is None:
            types = ", ".join(sorted(str(kind) for kind in graph.objects(subject, RDF.type)))
            raise BatchShapeError(f"{subject} is typed {types}, which is not a proposable annotation or assertion")
        closure = blank_closure(graph, subject)
        for node in closure:
            if node in owners:
                raise BatchShapeError(f"the blank node {node} belongs to both {owners[node]} and {subject}")
            owners[node] = subject
        closures.append((kind, subject, closure))
    carried = participant_types(graph, owners)
    attached = set().union(*carried.values())
    loose = sorted(f"{s.n3()} {p.n3()} {o.n3()}" for s, p, o in graph if s not in owners and (s, p, o) not in attached)
    if loose:
        raise BatchShapeError(f"{len(loose)} triples belong to no record: {'; '.join(loose[:5])}")
    if not closures:
        raise BatchShapeError("the input names no record")
    return tuple(
        SplitRecord(kind, str(subject), record_body(graph, closure, carried.get(subject, set())))
        for kind, subject, closure in closures
    )


def shareable_nodes(body: bytes | None, facts: TboxFacts) -> frozenset[str] | None:
    if body is None:
        return frozenset()
    try:
        triples = parse_ntriples(body)
    except ValueError:
        return None
    nodes = set()
    for subject, predicate, obj in triples:
        for term in (subject, obj) if predicate != f"<{RDF.type}>" else (subject,):
            if not is_iri_term(term):
                continue
            node = URIRef(iri_value(term))
            if node not in facts.terms and not is_vocabulary(node):
                nodes.add(str(node))
    return frozenset(nodes)


def require_shared(named: Sequence[tuple[str, frozenset[str] | None]]) -> None:
    if len(named) < 2:
        return
    unrelated = []
    for position, (name, nodes) in enumerate(named):
        if nodes is None:
            continue
        others = [other for index, (_, other) in enumerate(named) if index != position]
        if not any(other is None or nodes & other for other in others):
            unrelated.append(name)
    if unrelated:
        raise UnrelatedCandidateError(
            f"every candidate of a batch must share a node with another candidate; unrelated: {', '.join(unrelated)}"
        )
