import hashlib
from collections.abc import Iterator

import rdflib
from rdflib import BNode, Literal, URIRef
from rdflib.store import Store as RdflibStore
from rdflib.term import Node

from vartari.store.ntriples import (
    BLANK_PREFIX,
    SKOLEM_PATH,
    iri_value,
    is_iri_term,
    is_literal,
    literal_lexical_form,
    literal_parts,
    parse_ntriples,
)
from vartari.store.states import RecordState
from vartari.store.store import Store

SKOLEM_BLANK_DIGITS = 32
VISIBLE_STATES = frozenset({RecordState.ACCEPTED})
LITERAL_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r"}
Pattern = tuple[Node | None, Node | None, Node | None]
RdfTriple = tuple[Node, Node, Node]


def skolem_blank(iri: str) -> BNode:
    return BNode(hashlib.sha256(iri.encode("utf-8")).hexdigest()[:SKOLEM_BLANK_DIGITS])


def is_skolem_iri(iri: str) -> bool:
    return SKOLEM_PATH in iri


def literal_term(literal: Literal) -> str:
    lexical = "".join(LITERAL_ESCAPES.get(character, character) for character in str(literal))
    if literal.language:
        return f'"{lexical}"@{literal.language}'
    if literal.datatype is not None:
        return f'"{lexical}"^^<{literal.datatype}>'
    return f'"{lexical}"'


class TermCodec:
    def __init__(self) -> None:
        self.skolems: dict[BNode, str] = {}

    def node(self, term: str) -> Node:
        if is_iri_term(term):
            iri = iri_value(term)
            if not is_skolem_iri(iri):
                return URIRef(iri)
            blank = skolem_blank(iri)
            self.skolems[blank] = iri
            return blank
        if is_literal(term):
            lexical = literal_lexical_form(term)
            _, suffix = literal_parts(term)
            if suffix.startswith("^^"):
                return Literal(lexical, datatype=iri_value(suffix[len("^^") :]))
            if suffix.startswith("@"):
                return Literal(lexical, lang=suffix[1:])
            return Literal(lexical)
        return BNode(term[len(BLANK_PREFIX) :])

    def term(self, node: Node) -> str:
        if isinstance(node, BNode):
            skolem = self.skolems.get(node)
            return f"{BLANK_PREFIX}{node}" if skolem is None else f"<{skolem}>"
        if isinstance(node, Literal):
            return literal_term(node)
        return f"<{node}>"

    def triple(self, triple: tuple[str, str, str]) -> RdfTriple:
        subject, predicate, obj = triple
        return self.node(subject), self.node(predicate), self.node(obj)


def delta_graph(body: bytes, codec: TermCodec) -> rdflib.Graph:
    graph = rdflib.Graph()
    for triple in parse_ntriples(body):
        graph.add(codec.triple(triple))
    return graph


class IndexView(RdflibStore):
    context_aware = False
    formula_aware = False
    transaction_aware = False

    def __init__(self, store: Store, delta: rdflib.Graph, codec: TermCodec, tbox: rdflib.Graph) -> None:
        super().__init__()
        self.source = store
        self.delta = delta
        self.codec = codec
        self.tbox = tbox
        self.cache: dict[Pattern, list[RdfTriple]] = {}

    def stored(self, pattern: Pattern) -> list[RdfTriple]:
        cached = self.cache.get(pattern)
        if cached is not None:
            return cached
        subject, predicate, obj = pattern
        rows = self.source.match_applied(
            None if subject is None else self.codec.term(subject),
            None if predicate is None else self.codec.term(predicate),
            None if obj is None else self.codec.term(obj),
            VISIBLE_STATES,
        )
        found = [self.codec.triple(row) for row in rows]
        self.cache[pattern] = found
        return found

    def triples(self, triple_pattern: Pattern, context: object = None) -> Iterator[tuple[RdfTriple, Iterator[None]]]:
        subject, _, obj = triple_pattern
        if subject is None and obj is None:
            raise ValueError("an index view pattern needs a subject or an object, so a full scan never runs silently")
        seen: set[RdfTriple] = set()
        for graph in (self.delta, self.tbox):
            for triple in graph.triples(triple_pattern):
                if triple not in seen:
                    seen.add(triple)
                    yield triple, iter([None])
        for triple in self.stored(triple_pattern):
            if triple not in seen:
                seen.add(triple)
                yield triple, iter([None])

    def __len__(self, context: object = None) -> int:
        raise TypeError("an index view has no length: it never scans the whole store")

    def add(self, triple: RdfTriple, context: object, quoted: bool = False) -> None:
        raise TypeError("an index view is read-only")

    def remove(self, triple: Pattern, context: object = None) -> None:
        raise TypeError("an index view is read-only")


def view_graph(store: Store, delta: rdflib.Graph, codec: TermCodec, tbox: rdflib.Graph) -> rdflib.Graph:
    store.catch_up()
    return rdflib.Graph(store=IndexView(store, delta, codec, tbox))


def accepted_ground_triple(view: IndexView, triple: RdfTriple) -> bool:
    if any(isinstance(term, BNode) for term in triple):
        return False
    return triple in view.stored(triple)


def novel_triples(delta: rdflib.Graph, source: rdflib.Graph) -> rdflib.Graph:
    view = source.store
    if not isinstance(view, IndexView):
        raise TypeError("novel triples are found against an index view of the accepted records")
    novel = rdflib.Graph()
    for triple in delta:
        if not accepted_ground_triple(view, triple):
            novel.add(triple)
    return novel
