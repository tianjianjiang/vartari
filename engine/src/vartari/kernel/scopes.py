from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

import rdflib
from rdflib import OWL, RDF, BNode, Literal
from rdflib.term import Node

from vartari.kernel.index_view import TermCodec
from vartari.kernel.khop import KhopExtractor
from vartari.kernel.read_paths import ReadPathIndex
from vartari.kernel.scope import ScopeExtractor
from vartari.kernel.terms import iri_subjects
from vartari.store.closure import ClosureChange, ClosureLookup

KHOP_SCOPE = "khop1"
READ_PATH_SCOPE = "read_path"
CLOSURE_INDEX_SCOPE = "closure_index"


@dataclass(frozen=True)
class ClosureContext:
    lookup: ClosureLookup
    change: ClosureChange
    codec: TermCodec


@dataclass(frozen=True)
class ScopeRequest:
    source: rdflib.Graph
    delta: rdflib.Graph
    affected: frozenset[Node]
    closure: ClosureContext | None = None


@dataclass(frozen=True)
class Scope:
    graph: rdflib.Graph
    entailed: rdflib.Graph = field(default_factory=rdflib.Graph)
    tbox: rdflib.Graph = field(default_factory=rdflib.Graph)
    nodes: int = 0

    def dl_graph(self) -> rdflib.Graph:
        graph = rdflib.Graph()
        for triple in self.graph:
            if triple not in self.tbox:
                graph.add(triple)
        for triple in self.entailed:
            if triple not in self.tbox:
                graph.add(triple)
        headers = set(graph.subjects(RDF.type, OWL.Ontology))
        for subject in headers:
            graph.remove((subject, None, None))
        return graph


class CheckScope(Protocol):
    name: str
    uses_closure: bool

    def extract(self, request: ScopeRequest) -> Scope: ...


def blank_closure(source: rdflib.Graph, graph: rdflib.Graph) -> None:
    pending = [term for triple in graph for term in (triple[0], triple[2]) if isinstance(term, BNode)]
    closed: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in closed:
            continue
        closed.add(node)
        for triple in source.triples((node, None, None)):
            graph.add(triple)
            if isinstance(triple[2], BNode):
                pending.append(triple[2])


class ReadPathScope:
    name = READ_PATH_SCOPE
    uses_closure = False

    def __init__(self, read_paths: ReadPathIndex, tbox: rdflib.Graph) -> None:
        self.extractor = ScopeExtractor(read_paths, tbox)
        self.tbox = tbox

    def asserted(self, request: ScopeRequest) -> rdflib.Graph:
        graph = self.extractor.extract(request.source, request.affected)
        graph += request.delta
        return graph

    def extract(self, request: ScopeRequest) -> Scope:
        return Scope(graph=self.asserted(request), tbox=self.tbox, nodes=len(request.affected))


class KhopScope:
    uses_closure = False

    def __init__(self, read_paths: ReadPathIndex, tbox: rdflib.Graph, terms: frozenset[Node], hops: int = 1) -> None:
        self.name = f"khop{hops}"
        self.read_path = ReadPathScope(read_paths, tbox)
        self.extractor = KhopExtractor(terms)
        self.hops = hops
        self.tbox = tbox

    def extract(self, request: ScopeRequest) -> Scope:
        graph = self.read_path.asserted(request)
        seeds = iri_subjects(request.delta)
        for triple in self.extractor.extract(request.source, seeds, self.hops):
            graph.add(triple)
        reached = self.extractor.reach(request.source, seeds, self.hops)
        return Scope(graph=graph, tbox=self.tbox, nodes=len(reached))


class ClosureIndexScope:
    name = CLOSURE_INDEX_SCOPE
    uses_closure = True

    def __init__(self, read_paths: ReadPathIndex, tbox: rdflib.Graph, terms: frozenset[Node]) -> None:
        self.read_path = ReadPathScope(read_paths, tbox)
        self.extractor = KhopExtractor(terms)
        self.tbox = tbox

    def extract(self, request: ScopeRequest) -> Scope:
        if request.closure is None:
            raise ValueError("the closure-index scope needs the tentative closure of the delta")
        walk = ClosureWalk(request.source, request.closure, self.extractor)
        seeds = walk.seeds(request.delta)
        reached = walk.reached(seeds)
        graph = self.read_path.asserted(request)
        entailed = rdflib.Graph()
        walk.emit(reached, graph, entailed)
        blank_closure(request.source, graph)
        return Scope(graph=graph, entailed=entailed, tbox=self.tbox, nodes=len(reached))


class ClosureWalk:
    def __init__(self, source: rdflib.Graph, closure: ClosureContext, extractor: KhopExtractor) -> None:
        self.source = source
        self.closure = closure
        self.extractor = extractor

    def canonical(self, node: Node) -> Node:
        if isinstance(node, Literal):
            return node
        codec = self.closure.codec
        return codec.node(self.closure.lookup.representative(codec.term(node)))

    def members(self, node: Node) -> list[Node]:
        codec = self.closure.codec
        return [codec.node(member) for member in self.closure.lookup.members(codec.term(node))]

    def closed(self, node: Node) -> list[tuple[Node, Node, Node]]:
        codec = self.closure.codec
        return [
            codec.triple((subject, predicate, obj))
            for predicate, subject, obj in self.closure.lookup.closed_edges(codec.term(node))
        ]

    def seeds(self, delta: rdflib.Graph) -> set[Node]:
        found = {
            self.canonical(term)
            for triple in delta
            for term in (triple[0], triple[2])
            if self.extractor.traversable(term)
        }
        found |= {self.closure.codec.node(merged) for merged in self.closure.change.merged}
        return found

    def neighbours(self, node: Node) -> set[Node]:
        found: set[Node] = set()
        for member in self.members(node):
            for _, predicate, value in self.source.triples((member, None, None)):
                if predicate != RDF.type and self.extractor.traversable(value):
                    found.add(self.canonical(value))
            for subject, predicate, _ in self.source.triples((None, None, member)):
                if predicate != RDF.type and self.extractor.traversable(subject):
                    found.add(self.canonical(subject))
        for subject, _, obj in self.closed(node):
            found.update((subject, obj))
        found.discard(node)
        return found

    def reached(self, seeds: Iterable[Node]) -> set[Node]:
        reached = set(seeds)
        for seed in list(reached):
            reached |= self.neighbours(seed)
        return reached

    def emit(self, reached: set[Node], graph: rdflib.Graph, entailed: rdflib.Graph) -> None:
        for node in reached:
            for member in self.members(node):
                if member != node:
                    entailed.add((member, OWL.sameAs, node))
                for triple in self.source.triples((member, None, None)):
                    _, predicate, value = triple
                    if (
                        predicate == RDF.type
                        or not self.extractor.traversable(value)
                        or self.canonical(value) in reached
                    ):
                        graph.add(triple)
            for subject, predicate, obj in self.closed(node):
                if subject in reached and obj in reached:
                    entailed.add((subject, predicate, obj))


def build_scope(name: str, read_paths: ReadPathIndex, tbox: rdflib.Graph, terms: frozenset[Node]) -> CheckScope:
    if name == KHOP_SCOPE:
        return KhopScope(read_paths, tbox, terms)
    if name == READ_PATH_SCOPE:
        return ReadPathScope(read_paths, tbox)
    if name == CLOSURE_INDEX_SCOPE:
        return ClosureIndexScope(read_paths, tbox, terms)
    raise ValueError(f"unknown check scope {name!r}")
