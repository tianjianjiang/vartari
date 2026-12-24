import contextlib
import itertools
import sqlite3
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vartari.hashing import sha256_hex
from vartari.ontology import ontology_hash
from vartari.store.chain import ChainEntry, EventKind, Verdict, check_result_draft
from vartari.store.closure import ClosureChange, ClosureLookup, IdentityClosure
from vartari.store.index import NOTHING_APPLIED_SEQ, ContentReader
from vartari.store.ledger import HEAD_ANCHOR_NAME, LEDGER_NAME
from vartari.store.ntriples import Triple
from vartari.store.sqlite_index import INDEX_NAME, SqliteIndex
from vartari.store.states import SEARCHABLE_STATES, DerivedState, RecordState
from vartari.store.store import DEFAULT_BUSY_TIMEOUT_MS, LOCK_NAME, Store, prepared_body

TEST_OFFSET = timezone(timedelta(hours=9))
CLOCK_START = datetime(2026, 10, 23, 9, 0, 0, tzinfo=TEST_OFFSET)
ONTOLOGY_SHA256 = ontology_hash()
NEEDLE = "zqxledgerneedle5521"
TEST_IRI_PREFIX = "urn:vartari-test:"


def opaque_iri(name: str) -> str:
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, TEST_IRI_PREFIX + name)}"


UNIT_IRI = opaque_iri("unit-1")
TWIN_UNIT_IRI = opaque_iri("unit-2")
ANNOTATION_IRI = opaque_iri("annotation-1")
CHECK_IRI = opaque_iri("check-1")
CONTEST_IRI = opaque_iri("contest-1")
CONFIRMATION_IRI = opaque_iri("confirmation-1")
USER_IRI = f"{TEST_IRI_PREFIX}user-1"
UNIT_ORIGIN = "file:///notes/session.md#L10-L12"
TWIN_ORIGIN = "file:///notes/other-session.md#L3-L5"
UNIT_BYTES = f"The user said the code word is {NEEDLE} during the review.".encode()
ANNOTATION_BYTES = f"<{ANNOTATION_IRI}> <urn:vartari-test:ofUnit> <{UNIT_IRI}> .\n".encode()
ASSERTION_IRI = opaque_iri("assertion-1")
SKOLEM_CHILD_IRI = f"{ASSERTION_IRI}/.well-known/genid/n0"
SKOLEM_NEEDLE = "zqxskolemneedle7731"
SKOLEM_ASSERTION_BYTES = (
    f"<{ASSERTION_IRI}> <urn:vartari-test:hasName> <{SKOLEM_CHILD_IRI}> .\n"
    f'<{SKOLEM_CHILD_IRI}> <urn:vartari-test:label> "{SKOLEM_NEEDLE}" .\n'
).encode()
BLANK_ASSERTION_BYTES = (
    f'<{ASSERTION_IRI}> <urn:vartari-test:hasName> _:n0 .\n_:n0 <urn:vartari-test:label> "{SKOLEM_NEEDLE}" .\n'
).encode()
LEDGER_FILE_NAMES = frozenset({LEDGER_NAME, f"{LEDGER_NAME}-wal", f"{LEDGER_NAME}-shm", HEAD_ANCHOR_NAME})
STORE_FILE_NAMES = LEDGER_FILE_NAMES | {LOCK_NAME, INDEX_NAME, f"{INDEX_NAME}-wal", f"{INDEX_NAME}-shm"}
INDEX_FILE_NAMES = frozenset({INDEX_NAME, f"{INDEX_NAME}-wal", f"{INDEX_NAME}-shm"})


class TickingClock:
    def __init__(self) -> None:
        self.ticks = itertools.count()

    def __call__(self) -> str:
        return (CLOCK_START + timedelta(seconds=next(self.ticks))).isoformat()


@dataclass(frozen=True)
class PopulatedStore:
    root: Path
    entries: tuple[ChainEntry, ...]


def open_store(root: Path, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS) -> Store:
    return Store.open(root, USER_IRI, clock=TickingClock(), busy_timeout_ms=busy_timeout_ms)


def open_ledger_only_store(root: Path) -> Store:
    return Store.open(root, USER_IRI, index_factory=NullIndex, clock=TickingClock())


def confirmation_bytes(iri: str) -> bytes:
    return f"Confirmed {iri}".encode()


def confirm(store: Store, iri: str = CONFIRMATION_IRI) -> str:
    if not store._ledger.has_record(iri):
        store._append(EventKind.LAYER1_UNIT, iri, confirmation_bytes(iri))
    return iri


def index_path(root: Path) -> Path:
    return root / INDEX_NAME


def query_index(root: Path, statement: str, parameters: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(index_path(root))
    try:
        return connection.execute(statement, parameters).fetchall()
    finally:
        connection.close()


def ledger_path(root: Path) -> Path:
    return root / LEDGER_NAME


def execute_on_ledger(root: Path, statement: str, parameters: tuple[object, ...] = ()) -> None:
    connection = sqlite3.connect(ledger_path(root))
    try:
        connection.execute(statement, parameters)
        connection.commit()
    finally:
        connection.close()


def query_ledger(root: Path, statement: str, parameters: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(ledger_path(root))
    try:
        return connection.execute(statement, parameters).fetchall()
    finally:
        connection.close()


def populate(store: Store) -> tuple[ChainEntry, ...]:
    return (
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, origin_location=UNIT_ORIGIN),
        store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,)),
        record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256),
        store._append(
            EventKind.CONTEST_MARK, CONTEST_IRI, refs=(ANNOTATION_IRI, UNIT_IRI), ontology_sha256=ONTOLOGY_SHA256
        ),
        store._retract([ANNOTATION_IRI], UNIT_IRI, USER_IRI),
    )


def files_under(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


def needle_files(files: list[Path], needle: str = NEEDLE) -> list[str]:
    return [path.name for path in files if needle.encode() in path.read_bytes()]


def record_check(
    store: Store,
    record_iri: str,
    target_iri: str,
    verdict: Verdict,
    ontology_sha256: str | None,
    body: bytes | None = None,
    contest_with: tuple[str, ...] = (),
) -> ChainEntry:
    prepared = prepared_body(EventKind.CHECK_RESULT, record_iri, body)
    content_sha256 = None if prepared is None else sha256_hex(prepared)
    draft = check_result_draft(
        record_iri, target_iri, verdict, ontology_sha256, store.clock(), content_sha256, contest_with
    )
    return store._write(draft, prepared, None, required=(target_iri,))


class NullIndex:
    def __init__(self, root: Path, busy_timeout_ms: int = 0) -> None:
        self.root = root
        self.last_applied = NOTHING_APPLIED_SEQ

    def _apply(self, entry: ChainEntry, body: bytes | None) -> None:
        self.last_applied = max(self.last_applied, entry.seq)

    def applied_seq(self) -> int:
        return self.last_applied

    def checkpoint(self) -> bool:
        return True

    def _rebuild(self, entries: Sequence[ChainEntry], content: ContentReader) -> None:
        self.last_applied = entries[-1].seq if entries else NOTHING_APPLIED_SEQ

    def files(self) -> list[Path]:
        return []

    def lexical(
        self,
        query: str,
        k: int,
        states: frozenset[RecordState] = SEARCHABLE_STATES,
        session_prefix: str | None = None,
    ) -> list[str]:
        return []

    def neighbourhood(self, iri: str, hops: int = 1) -> list[str]:
        return []

    def match(self, s: str | None, p: str | None, o: str | None, states: frozenset[RecordState]) -> list[Triple]:
        return []

    def accepted_triples(self) -> list[Triple]:
        return []

    @contextlib.contextmanager
    def _tentative_closure(self, record_iris: Sequence[str]) -> Iterator[tuple[ClosureLookup, ClosureChange]]:
        yield IdentityClosure(), ClosureChange()

    def close(self) -> None:
        return None


def cached_states(index: SqliteIndex) -> dict[str, DerivedState]:
    rows = index.connection.execute("SELECT record_iri, state, accepted_at FROM record_states ORDER BY record_iri")
    return {iri: DerivedState(state=RecordState(state), accepted_at=accepted_at) for iri, state, accepted_at in rows}
