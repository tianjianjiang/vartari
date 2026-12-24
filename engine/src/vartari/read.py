import hashlib
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import owlrl
import pyshacl
import rdflib
import rdflib.exceptions
from pyparsing import ParseException
from rdflib import RDF, RDFS, BNode, Literal, URIRef, Variable
from rdflib.namespace import PROV
from rdflib.plugins.sparql import prepareQuery
from rdflib.plugins.sparql.algebra import traverse
from rdflib.plugins.sparql.parserutils import CompValue
from rdflib.plugins.sparql.sparql import Query
from rdflib.term import Node

from vartari.engine_version import engine_sha256
from vartari.kernel.gate import Kernel
from vartari.kernel.index_view import TermCodec
from vartari.kernel.tbox import OM, descendants
from vartari.store.states import RecordState
from vartari.store.store import READ_CACHE_KEY, READ_CACHE_PREFIX, Store

ANSWERED_STATES = frozenset({RecordState.ACCEPTED})
SERVICE_PATTERN = "ServiceGraphPattern"
DATASET_CLAUSE = "DatasetClause"
Row = dict[str, object]
READ_CACHE = f"{READ_CACHE_PREFIX}derived.nt"
READ_CACHE_STATED = f"{READ_CACHE_PREFIX}stated.nt"


class QueryShapeError(ValueError):
    pass


def stored(
    store: Store, codec: TermCodec, subject: Node | None, obj: Node | None, predicate: Node | None = None
) -> list[tuple[Node, Node, Node]]:
    return [
        codec.triple(row)
        for row in store.match(
            None if subject is None else codec.term(subject),
            None if predicate is None else codec.term(predicate),
            None if obj is None else codec.term(obj),
            ANSWERED_STATES,
        )
    ]


def accepted_records(store: Store, codec: TermCodec, kinds: Iterable[URIRef]) -> set[Node]:
    return {subject for kind in kinds for subject, _, _ in stored(store, codec, None, kind, RDF.type)}


def stated_graph(store: Store, assertions: set[Node], codec: TermCodec) -> rdflib.Graph:
    graph = rdflib.Graph()
    for assertion in assertions:
        for triple in stored(store, codec, assertion, None):
            graph.add(triple)
    neighbours = {obj for obj in graph.objects() if isinstance(obj, (URIRef, BNode))} - assertions
    expanded: set[Node] = set()
    while neighbours:
        neighbour = neighbours.pop()
        expanded.add(neighbour)
        for triple in stored(store, codec, neighbour, None):
            graph.add(triple)
            if isinstance(triple[2], BNode) and triple[2] not in expanded:
                neighbours.add(triple[2])
    return graph


def entailed(stated: rdflib.Graph, tbox: rdflib.Graph, rules: rdflib.Graph) -> rdflib.Graph:
    graph = rdflib.Graph()
    graph += stated
    graph += tbox
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(graph)
    pyshacl.shacl_rules(graph, shacl_graph=rules, advanced=True, inplace=True)
    return graph


def single(values: Iterable[Node]) -> str | None:
    found = set(values)
    return str(found.pop()) if len(found) == 1 else None


def assertion_row(assertion: Node, stated: rdflib.Graph, derived: rdflib.Graph) -> Row:
    return {
        "assertion": str(assertion),
        "sources": sorted(str(source) for source in stated.objects(assertion, PROV.wasDerivedFrom)),
        "channel": single(derived.objects(assertion, OM.channel)),
    }


def stated_function(annotation: Node, stated: rdflib.Graph) -> str | None:
    acts = set(stated.objects(annotation, OM.dialogueAct))
    return single(stated.objects(acts.pop(), RDF.type)) if len(acts) == 1 else None


def annotation_row(annotation: Node, stated: rdflib.Graph, derived: rdflib.Graph) -> Row:
    return {
        "annotation": str(annotation),
        "annotates": single(stated.objects(annotation, OM.annotates)),
        "dialogueAct": stated_function(annotation, stated),
        "channel": single(derived.objects(annotation, OM.channel)),
    }


def unit_row(unit: Node, stated: rdflib.Graph, derived: rdflib.Graph) -> Row:
    return {
        "unit": str(unit),
        "respondsTo": single(stated.objects(unit, OM.respondsTo)),
        "channel": single(derived.objects(unit, OM.channel)),
    }


@dataclass(frozen=True)
class AnswerKind:
    variable: Variable
    record_class: URIRef
    key: str
    row: Callable[[Node, rdflib.Graph, rdflib.Graph], Row]


UNIT_VARIABLE = Variable("unit")
ANSWER_KINDS = (
    AnswerKind(Variable("assertion"), OM.Assertion, "assertions", assertion_row),
    AnswerKind(Variable("annotation"), OM.DiscourseAnnotation, "annotations", annotation_row),
    AnswerKind(UNIT_VARIABLE, OM.DiscourseUnit, "units", unit_row),
)
ANSWER_VARIABLES = "?assertion, ?annotation or ?unit"
SELECT_QUERY = "SelectQuery"


@dataclass(frozen=True)
class Answers:
    key: str
    rows: list[Row]


def answers(
    kind: AnswerKind, found: Iterable[Node], records: set[Node], stated: rdflib.Graph, derived: rdflib.Graph
) -> list[Row]:
    return [
        kind.row(record, stated, derived)
        for record in dict.fromkeys(found)
        if record in records and (None, OM.hasEarlierVersion, record) not in derived
    ]


def pattern_names(parsed: Query) -> set[str]:
    names: set[str] = set()

    def collect(node: object) -> None:
        if isinstance(node, CompValue):
            names.add(node.name)

    traverse(parsed.algebra, visitPre=collect)
    return names


def prepared(sparql: str) -> Query:
    try:
        parsed = prepareQuery(sparql)
    except ParseException as error:
        raise QueryShapeError(f"the query is not SPARQL: {error}") from error
    names = pattern_names(parsed)
    if SERVICE_PATTERN in names:
        raise QueryShapeError("a typed query answers from the local store only: SERVICE is refused")
    if DATASET_CLAUSE in names:
        raise QueryShapeError("a typed query answers from the local store only: FROM and FROM NAMED are refused")
    return parsed


def answer_kind(parsed: Query) -> AnswerKind:
    selected = set(parsed.algebra.get("PV") or []) if parsed.algebra.name == SELECT_QUERY else set()
    kinds = [kind for kind in ANSWER_KINDS if kind.variable in selected]
    if not kinds:
        raise QueryShapeError(f"a typed query must select {ANSWER_VARIABLES}")
    if len(kinds) > 1:
        raise QueryShapeError(f"a typed query selects only one of {ANSWER_VARIABLES}")
    return kinds[0]


@dataclass(frozen=True)
class ReadView:
    stated: rdflib.Graph
    derived: rdflib.Graph


def _view_key(store: Store, ontology_sha256: str) -> str:
    seq, last_hash = store.tip()
    return hashlib.sha256(f"{seq}:{last_hash}:{ontology_sha256}:{engine_sha256()}".encode()).hexdigest()


def fresh_view(store: Store, tbox: rdflib.Graph, rules: rdflib.Graph) -> ReadView:
    codec = TermCodec()
    answerable = {
        record_class
        for answer in ANSWER_KINDS
        for record_class in descendants(tbox, answer.record_class, RDFS.subClassOf)
    }
    stated = stated_graph(store, accepted_records(store, codec, answerable), codec)
    return ReadView(stated, entailed(stated, tbox, rules))


def load_view(root: Path, key: str) -> ReadView | None:
    key_path = root / READ_CACHE_KEY
    if not key_path.is_file() or key_path.read_text(encoding="utf-8") != key:
        return None
    stated, derived = rdflib.Graph(), rdflib.Graph()
    try:
        stated.parse(root / READ_CACHE_STATED, format="nt")
        derived.parse(root / READ_CACHE, format="nt")
    except (OSError, ValueError, rdflib.exceptions.ParserError):
        return None
    return ReadView(stated, derived)


def _atomic_write(path: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=READ_CACHE_PREFIX, suffix=".tmp")
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _save_view(root: Path, key: str, view: ReadView) -> None:
    (root / READ_CACHE_KEY).unlink(missing_ok=True)
    derived = rdflib.Graph()
    for triple in view.derived:
        if not isinstance(triple[0], Literal):
            derived.add(triple)
    _atomic_write(root / READ_CACHE_STATED, view.stated.serialize(format="nt", encoding="utf-8"))
    _atomic_write(root / READ_CACHE, derived.serialize(format="nt", encoding="utf-8"))
    _atomic_write(root / READ_CACHE_KEY, key.encode("utf-8"))


def _compiled_view(store: Store, tbox: rdflib.Graph, rules: rdflib.Graph, key: str) -> ReadView:
    cached = load_view(store.root, key)
    if cached is not None:
        return cached
    view = fresh_view(store, tbox, rules)
    if store.view_is_committed():
        _save_view(store.root, key, view)
    return view


def _typed_answers(store: Store, sparql: str, tbox: rdflib.Graph, rules: rdflib.Graph, key: str) -> Answers:
    return _view_answers(store, _compiled_view(store, tbox, rules, key), sparql, tbox)


def _view_answers(store: Store, view: ReadView, sparql: str, tbox: rdflib.Graph) -> Answers:
    parsed = prepared(sparql)
    kind = answer_kind(parsed)
    records = accepted_records(store, TermCodec(), descendants(tbox, kind.record_class, RDFS.subClassOf))
    found = (row[kind.variable] for row in view.derived.query(parsed) if row[kind.variable] is not None)
    rows = answers(kind, found, records, view.stated, view.derived)
    if kind.variable == UNIT_VARIABLE:
        rows = [{**row, "text": stored_text(store, row["unit"])} for row in rows]
    return Answers(kind.key, rows)


def stored_text(store: Store, unit: str) -> str | None:
    entry = store.record_entry(unit)
    content = None if entry is None or entry.content_sha256 is None else store.content(entry.content_sha256)
    return None if content is None else content.decode("utf-8")


def query_answers(kernel: Kernel, store: Store, sparql: str) -> Answers:
    return _typed_answers(store, sparql, kernel.tbox, kernel.rules, _view_key(store, kernel.ontology_sha256))


def query_answers_each(kernel: Kernel, store: Store, sparqls: Iterable[str]) -> list[Answers]:
    view = _compiled_view(store, kernel.tbox, kernel.rules, _view_key(store, kernel.ontology_sha256))
    return [_view_answers(store, view, sparql, kernel.tbox) for sparql in sparqls]


def compile_read_view(kernel: Kernel, store: Store) -> None:
    _compiled_view(store, kernel.tbox, kernel.rules, _view_key(store, kernel.ontology_sha256))
