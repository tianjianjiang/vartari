from tests.store.support import opaque_iri
from vartari.store.chain import EventKind
from vartari.store.store import Store

OWL_SAME_AS = "http://www.w3.org/2002/07/owl#sameAs"
NODE_PREFIX = "urn:vartari-test:node-"


def node(name: str) -> str:
    return f"{NODE_PREFIX}{name}"


def statement(subject: str, predicate: str, obj: str) -> str:
    return f"<{node(subject)}> <{predicate}> <{node(obj)}> .\n"


def body(*statements: str) -> bytes:
    return "".join(statements).encode("utf-8")


def append_record(store: Store, name: str, data: bytes) -> str:
    record_iri = opaque_iri(f"closure-record-{name}")
    store._append(EventKind.ONTOLOGY_ASSERTION, record_iri, data)
    return record_iri
