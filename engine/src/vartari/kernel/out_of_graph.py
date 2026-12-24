import hashlib
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

import rdflib
from rdflib import RDF, Literal, Namespace, URIRef
from rdflib.term import Node

from vartari.kernel.tbox import OM, TboxFacts
from vartari.store.chain import EventKind
from vartari.store.states import RecordState
from vartari.store.store import Store

OBO = Namespace("http://purl.obolibrary.org/obo/")
QUOTE = "quote"
FILL_IN = "fill-in"
KERNEL_GENERATED = "kernel-generated"
RECORD_IDENTITY = "record-identity"
NOT_NTRIPLES = "not-ntriples"
SHACL = "shacl"
DL_LEVEL = "dl-level-{level}"
FRAGMENT_HASH_PREFIX = "sha256:"
QUOTABLE_STATES = frozenset({RecordState.ACCEPTED, RecordState.HELD_FOR_REINGESTION})
FILL_IN_EXEMPT_PREDICATES = frozenset({OM.contentAddress, OM.ingestionTime, OM.retryCount, OBO.SEPIO_0000168})


@dataclass(frozen=True)
class Violation:
    check: str
    detail: str
    focus: str | None = None


def fragment_hash(text: str) -> str:
    return FRAGMENT_HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def integer(value: Node | None) -> int | None:
    if not isinstance(value, Literal):
        return None
    python = value.toPython()
    return python if isinstance(python, int) and not isinstance(python, bool) else None


def unit_text(store: Store, unit: Node | None) -> tuple[str | None, str | None]:
    if not isinstance(unit, URIRef):
        return None, "the quote's om:ofUnit is not an IRI"
    entry = store.record_entry(str(unit))
    if entry is None or entry.kind is not EventKind.LAYER1_UNIT:
        return None, f"om:ofUnit {unit} is not a layer-1 unit on the chain"
    if store.state(str(unit)).state not in QUOTABLE_STATES:
        return None, f"om:ofUnit {unit} is {store.state(str(unit)).state}, not accepted or held"
    content = None if entry.content_sha256 is None else store.content(entry.content_sha256)
    if content is None:
        return None, f"the content of om:ofUnit {unit} is not in the store"
    return content.decode("utf-8"), None


def quote_fragment(graph: rdflib.Graph, quote: Node, store: Store) -> tuple[str | None, str | None]:
    text, problem = unit_text(store, graph.value(quote, OM.ofUnit))
    if text is None:
        return None, problem
    start, end = integer(graph.value(quote, OM.startOffset)), integer(graph.value(quote, OM.endOffset))
    if start is None or end is None or not 0 <= start < end <= len(text):
        return None, f"the quote offsets {start}..{end} do not fit a unit of {len(text)} code points"
    fragment = text[start:end]
    if str(graph.value(quote, OM.fragmentHash)) != fragment_hash(fragment):
        return None, "the quote's fragment hash does not match the unit text at its offsets"
    return fragment, None


def quote_nodes(graph: rdflib.Graph) -> list[Node]:
    return sorted(graph.subjects(RDF.type, OM.Quote), key=str)


def quote_violations(graph: rdflib.Graph, store: Store) -> list[Violation]:
    violations = []
    for quote in quote_nodes(graph):
        _, problem = quote_fragment(graph, quote, store)
        if problem is not None:
            violations.append(Violation(QUOTE, problem, str(quote)))
    return violations


def quote_texts(graph: rdflib.Graph, store: Store, role: URIRef) -> list[str]:
    texts = []
    for quote in quote_nodes(graph):
        if graph.value(quote, OM.quoteRole) != role:
            continue
        fragment, _ = quote_fragment(graph, quote, store)
        if fragment is not None:
            texts.append(fragment)
    return texts


def field_values(graph: rdflib.Graph) -> set[str]:
    quotes = set(quote_nodes(graph))
    return {
        str(obj)
        for subject, predicate, obj in graph
        if isinstance(obj, Literal) and subject not in quotes and predicate not in FILL_IN_EXEMPT_PREDICATES
    }


def fill_in_values(candidate: rdflib.Graph, previous: rdflib.Graph, content_quotes: Sequence[str]) -> list[str]:
    quoted = [unicodedata.normalize("NFC", text) for text in content_quotes]
    added = field_values(candidate) - field_values(previous)
    return sorted(value for value in added if not any(unicodedata.normalize("NFC", value) in text for text in quoted))


def kernel_generated_violations(graph: rdflib.Graph, facts: TboxFacts) -> list[Violation]:
    return [
        Violation(KERNEL_GENERATED, f"{subject} is typed {kind}, which only the kernel writes", str(subject))
        for subject, kind in sorted(graph.subject_objects(RDF.type), key=str)
        if kind in facts.kernel_only_classes
    ]


def record_identity_violations(graph: rdflib.Graph, facts: TboxFacts, record_iri: str) -> list[Violation]:
    nodes = {
        subject
        for subject, kind in graph.subject_objects(RDF.type)
        if isinstance(subject, URIRef) and kind in facts.record_classes
    }
    if nodes == {URIRef(record_iri)}:
        return []
    found = ", ".join(sorted(str(node) for node in nodes)) or "none"
    return [Violation(RECORD_IDENTITY, f"the record node must be exactly {record_iri}; found {found}")]
