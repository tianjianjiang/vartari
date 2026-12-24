import functools
from pathlib import Path

from tests.store.support import ONTOLOGY_SHA256, USER_IRI, TickingClock, opaque_iri, query_index, record_check
from vartari.store.chain import EventKind, Verdict
from vartari.store.closure import ClosureSchema
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.store import Store

OM = "https://w3id.org/vartari/ontology#"
OWL_SAME_AS = "http://www.w3.org/2002/07/owl#sameAs"
HAS_EARLIER_VERSION = f"{OM}hasEarlierVersion"
PREVIOUS_VERSION = f"{OM}previousVersion"
OF_UNIT = f"{OM}ofUnit"
QUOTE_ROLE = f"{OM}quoteRole"
NODE_PREFIX = "urn:vartari-test:node-"
CLOSURE_SCHEMA = ClosureSchema(
    transitive=((f"<{HAS_EARLIER_VERSION}>", frozenset({f"<{HAS_EARLIER_VERSION}>", f"<{PREVIOUS_VERSION}>"})),),
    functional=frozenset({f"<{OF_UNIT}>", f"<{QUOTE_ROLE}>", f"<{PREVIOUS_VERSION}>"}),
)


def node(name: str) -> str:
    return f"{NODE_PREFIX}{name}"


def term(name: str) -> str:
    return f"<{node(name)}>"


def statement(subject: str, predicate: str, obj: str) -> str:
    return f"<{node(subject)}> <{predicate}> <{node(obj)}> .\n"


def body(*statements: str) -> bytes:
    return "".join(statements).encode("utf-8")


def open_closure_store(root: Path, schema: ClosureSchema = CLOSURE_SCHEMA) -> Store:
    factory = functools.partial(SqliteIndex.open, closure_schema=schema)
    return Store.open(root, USER_IRI, index_factory=factory, clock=TickingClock())


def append_record(store: Store, name: str, data: bytes) -> str:
    record_iri = opaque_iri(f"closure-record-{name}")
    store._append(EventKind.ONTOLOGY_ASSERTION, record_iri, data)
    return record_iri


def accept_record(store: Store, name: str, data: bytes) -> str:
    record_iri = append_record(store, name, data)
    record_check(store, opaque_iri(f"closure-check-{name}"), record_iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    return record_iri


def partitions(root: Path) -> list[tuple[str, tuple[str, ...]]]:
    rows = query_index(
        root,
        "SELECT same_as_set.representative, same_as_member.node FROM same_as_member "
        "JOIN same_as_set ON same_as_set.set_id = same_as_member.set_id",
    )
    grouped: dict[str, list[str]] = {}
    for representative, member in rows:
        grouped.setdefault(str(representative), []).append(str(member))
    return sorted((representative, tuple(sorted(members))) for representative, members in grouped.items())


def closed_edges(root: Path) -> list[tuple[object, ...]]:
    return sorted(query_index(root, "SELECT p, s, o FROM closed_edge"))


def same_as_edges(root: Path) -> list[tuple[object, ...]]:
    return sorted(query_index(root, "SELECT record_iri, a, b FROM same_as_edge"))


def closure_snapshot(root: Path) -> dict[str, object]:
    return {"partitions": partitions(root), "closed": closed_edges(root), "same_as": same_as_edges(root)}


def closure_terms(root: Path) -> set[str]:
    terms: set[str] = set()
    for (member,) in query_index(root, "SELECT node FROM same_as_member"):
        terms.add(str(member))
    for (representative,) in query_index(root, "SELECT representative FROM same_as_set"):
        terms.add(str(representative))
    for _, subject, obj in closed_edges(root):
        terms.update((str(subject), str(obj)))
    for _, a, b in same_as_edges(root):
        terms.update((str(a), str(b)))
    return terms
