import contextlib
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

from vartari.store.chain import TRANSITION_KINDS, ChainEntry, EventKind, described_unit, erased_records
from vartari.store.closure import (
    CLOSURE_TABLES,
    EMPTY_CLOSURE_SCHEMA,
    ClosureChange,
    ClosureSchema,
    ClosureTables,
    create_closure_schema,
)
from vartari.store.index import NOTHING_APPLIED_SEQ, ContentReader
from vartari.store.ntriples import IRI_OPEN, Triple, is_literal, node_of, parse_ntriples, term_of
from vartari.store.states import (
    GATED_KINDS,
    SEARCHABLE_STATES,
    DerivedState,
    RecordState,
    TrackedState,
    advance,
    entry_dependencies,
    touched_records,
)

INDEX_NAME = "index.db"
SQLITE_SIDE_FILE_SUFFIXES = ("-wal", "-shm")
FTS_TABLE = "record_text"
FTS_OPTIONS = "text, tokenize='unicode61'"
FORBIDDEN_FTS_OPTIONS = ("contentless_delete",)
DERIVED_TABLES = (
    "units",
    "triples",
    "edges",
    "record_states",
    "dependencies",
    "owned_records",
    "applied",
    FTS_TABLE,
    *CLOSURE_TABLES,
)
TENTATIVE_SAVEPOINT = "closure_check"
APPLIED_ROW_ID = 0
UNREFERENCING_KINDS = frozenset({EventKind.ERASURE})
PROV_GENERATED_BY = "http://www.w3.org/ns/prov#wasGeneratedBy"
PROV_INFORMED_BY = "http://www.w3.org/ns/prov#wasInformedBy"


class SqliteIndexError(RuntimeError):
    pass


def fts_ddl(options: str = FTS_OPTIONS) -> str:
    lowered = options.lower()
    for forbidden in FORBIDDEN_FTS_OPTIONS:
        if forbidden in lowered:
            raise ValueError(f"FTS5 option {forbidden} keeps erased tokens in the index; refused")
    return f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5({options})"


SCHEMA_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS units (id INTEGER PRIMARY KEY, record_iri TEXT NOT NULL UNIQUE)",
    (
        "CREATE TABLE IF NOT EXISTS triples (record_iri TEXT NOT NULL, s TEXT NOT NULL, p TEXT NOT NULL, "
        "o TEXT NOT NULL, PRIMARY KEY (record_iri, s, p, o)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS triples_by_subject ON triples (s)",
    "CREATE INDEX IF NOT EXISTS triples_by_object ON triples (o, p)",
    (
        "CREATE TABLE IF NOT EXISTS edges (record_iri TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, "
        "PRIMARY KEY (record_iri, source, target)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS edges_by_source ON edges (source, target)",
    "CREATE INDEX IF NOT EXISTS edges_by_target ON edges (target, source)",
    (
        "CREATE TABLE IF NOT EXISTS record_states (record_iri TEXT PRIMARY KEY, kind TEXT NOT NULL, "
        "state TEXT NOT NULL, accepted_at TEXT)"
    ),
    (
        "CREATE TABLE IF NOT EXISTS dependencies (record_iri TEXT NOT NULL, ref TEXT NOT NULL, "
        "PRIMARY KEY (record_iri, ref)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS dependencies_by_ref ON dependencies (ref)",
    "CREATE TABLE IF NOT EXISTS owned_records (record_iri TEXT PRIMARY KEY, owner TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS owned_records_by_owner ON owned_records (owner)",
    "CREATE TABLE IF NOT EXISTS applied (id INTEGER PRIMARY KEY CHECK (id = 0), seq INTEGER NOT NULL)",
    fts_ddl(),
    f"INSERT INTO {FTS_TABLE}({FTS_TABLE}, rank) VALUES ('secure-delete', 1)",
)


def placeholders(count: int) -> str:
    return ", ".join("?" for _ in range(count))


def fts_query(query: str) -> str:
    return " ".join('"' + word.replace('"', '""') + '"' for word in query.split())


def session_condition(session_prefix: str | None) -> tuple[str, tuple[str, ...]]:
    if session_prefix is None:
        return "", ()
    term_prefix = f"{IRI_OPEN}{session_prefix}"
    condition = (
        "AND EXISTS (SELECT 1 FROM triples generated JOIN triples informed ON informed.s = generated.o "
        "WHERE generated.s = '<' || units.record_iri || '>' AND generated.p = ? "
        "AND informed.p = ? AND substr(informed.o, 1, length(?)) = ?) "
    )
    return condition, (term_of(PROV_GENERATED_BY), term_of(PROV_INFORMED_BY), term_prefix, term_prefix)


def expand(start: str, hops: int, one_hop: Callable[[str], Iterable[str]]) -> list[str]:
    seen = {start}
    frontier = [start]
    for _ in range(hops):
        reached = []
        for node in frontier:
            for neighbour in one_hop(node):
                if neighbour not in seen:
                    seen.add(neighbour)
                    reached.append(neighbour)
        frontier = reached
    seen.discard(start)
    return sorted(seen)


def triple_edges(record_iri: str, triples: Iterable[Triple]) -> list[tuple[str, str, str]]:
    return [(record_iri, node_of(s), node_of(o)) for s, _, o in triples if not is_literal(o)]


def ref_edges(entry: ChainEntry) -> list[tuple[str, str, str]]:
    if entry.kind in UNREFERENCING_KINDS:
        return []
    return [(entry.record_iri, entry.record_iri, ref) for ref in entry.refs]


class SqliteIndex:
    def __init__(self, path: Path, connection: sqlite3.Connection, closure_schema: ClosureSchema) -> None:
        self.path = path
        self.connection = connection
        self.closure_schema = closure_schema

    @classmethod
    def open(cls, root: Path, busy_timeout_ms: int, closure_schema: ClosureSchema = EMPTY_CLOSURE_SCHEMA) -> Self:
        root.mkdir(parents=True, exist_ok=True)
        path = root / INDEX_NAME
        connection = sqlite3.connect(path, isolation_level=None)
        connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        journal_mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if journal_mode != "wal":
            connection.close()
            raise SqliteIndexError(f"{path} refused WAL mode and reports {journal_mode}")
        connection.execute("PRAGMA secure_delete=ON")
        index = cls(path, connection, closure_schema)
        with index._transaction() as opened:
            create_schema(opened)
            closure = ClosureTables(opened, closure_schema)
            if not closure.schema_matches():
                closure.rebuild_all()
                closure.record_schema()
        return index

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    def checkpoint(self) -> bool:
        busy, _, _ = self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return not busy

    def require_checkpoint(self) -> None:
        if not self.checkpoint():
            raise SqliteIndexError(f"{self.path} checkpoint was blocked by another connection")

    def applied_seq(self) -> int:
        return read_applied_seq(self.connection)

    def files(self) -> list[Path]:
        candidates = [
            self.path,
            *(self.path.with_name(self.path.name + suffix) for suffix in SQLITE_SIDE_FILE_SUFFIXES),
        ]
        return [path for path in candidates if path.exists()]

    def _apply(self, entry: ChainEntry, body: bytes | None) -> None:
        with self._transaction() as connection:
            if entry.seq > read_applied_seq(connection):
                index_entry(connection, entry, body, self.closure_schema)

    def _rebuild(self, entries: Sequence[ChainEntry], content: ContentReader) -> None:
        with self._transaction() as connection:
            for table in DERIVED_TABLES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            create_schema(connection)
            ClosureTables(connection, self.closure_schema).record_schema()
            for entry in entries:
                body = None if entry.content_sha256 is None else content.content(entry.content_sha256)
                index_entry(connection, entry, body, self.closure_schema)
        self.require_checkpoint()

    def lexical(
        self,
        query: str,
        k: int,
        states: frozenset[RecordState] = SEARCHABLE_STATES,
        session_prefix: str | None = None,
    ) -> list[str]:
        match = fts_query(query)
        ordered_states = sorted(states)
        if not match or not ordered_states or k <= 0:
            return []
        session_filter, session_parameters = session_condition(session_prefix)
        rows = self.connection.execute(
            f"SELECT units.record_iri FROM {FTS_TABLE} "
            f"JOIN units ON units.id = {FTS_TABLE}.rowid "
            "JOIN record_states ON record_states.record_iri = units.record_iri "
            f"WHERE {FTS_TABLE} MATCH ? AND record_states.state IN ({placeholders(len(ordered_states))}) "
            f"{session_filter}"
            f"ORDER BY {FTS_TABLE}.rank, units.record_iri LIMIT ?",
            (match, *ordered_states, *session_parameters, k),
        ).fetchall()
        return [row[0] for row in rows]

    def one_hop(self, node: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT target FROM edges WHERE source = ? UNION SELECT source FROM edges WHERE target = ?", (node, node)
        ).fetchall()
        return [row[0] for row in rows]

    def neighbourhood(self, iri: str, hops: int = 1) -> list[str]:
        return expand(iri, hops, self.one_hop)

    def accepted_triples(self) -> list[Triple]:
        rows = self.connection.execute(
            "SELECT DISTINCT t.s, t.p, t.o FROM triples t "
            "LEFT JOIN owned_records w ON w.record_iri = t.record_iri "
            "JOIN record_states r ON r.record_iri = COALESCE(w.owner, t.record_iri) "
            "WHERE r.state = ? ORDER BY t.s, t.p, t.o",
            (str(RecordState.ACCEPTED),),
        ).fetchall()
        return [(str(subject), str(predicate), str(obj)) for subject, predicate, obj in rows]

    def match(self, s: str | None, p: str | None, o: str | None, states: frozenset[RecordState]) -> list[Triple]:
        if s is None and o is None:
            raise ValueError("a match pattern needs a subject or an object, so a full scan never runs silently")
        ordered_states = sorted(states)
        if not ordered_states:
            return []
        conditions = [f"r.state IN ({placeholders(len(ordered_states))})"]
        parameters: list[str] = [str(state) for state in ordered_states]
        for column, value in (("s", s), ("p", p), ("o", o)):
            if value is not None:
                conditions.append(f"t.{column} = ?")
                parameters.append(value)
        rows = self.connection.execute(
            "SELECT DISTINCT t.s, t.p, t.o FROM triples t "
            "LEFT JOIN owned_records w ON w.record_iri = t.record_iri "
            "JOIN record_states r ON r.record_iri = COALESCE(w.owner, t.record_iri) "
            f"WHERE {' AND '.join(conditions)} ORDER BY t.s, t.p, t.o",
            parameters,
        ).fetchall()
        return [(str(subject), str(predicate), str(obj)) for subject, predicate, obj in rows]

    @contextlib.contextmanager
    def _tentative_closure(self, record_iris: Sequence[str]) -> Iterator[tuple[ClosureTables, ClosureChange]]:
        self.connection.execute(f"SAVEPOINT {TENTATIVE_SAVEPOINT}")
        try:
            ordered = sorted(set(record_iris))
            if ordered:
                self.connection.execute(
                    f"UPDATE record_states SET state = ? WHERE record_iri IN ({placeholders(len(ordered))})",
                    (str(RecordState.ACCEPTED), *ordered),
                )
            closure = ClosureTables(self.connection, self.closure_schema)
            yield closure, closure.insert(ordered)
        finally:
            self.connection.execute(f"ROLLBACK TO {TENTATIVE_SAVEPOINT}")
            self.connection.execute(f"RELEASE {TENTATIVE_SAVEPOINT}")


def create_schema(connection: sqlite3.Connection) -> None:
    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)
    create_closure_schema(connection)


def load_dependencies(connection: sqlite3.Connection, record_iris: Sequence[str]) -> dict[str, list[str]]:
    rows = connection.execute(
        f"SELECT record_iri, ref FROM dependencies WHERE record_iri IN ({placeholders(len(record_iris))}) "
        "ORDER BY record_iri, ref",
        tuple(record_iris),
    ).fetchall()
    refs: dict[str, list[str]] = {}
    for iri, ref in rows:
        refs.setdefault(iri, []).append(ref)
    return refs


def load_tracked(connection: sqlite3.Connection, record_iris: Sequence[str]) -> dict[str, TrackedState]:
    if not record_iris:
        return {}
    rows = connection.execute(
        f"SELECT record_iri, kind, state, accepted_at FROM record_states "
        f"WHERE record_iri IN ({placeholders(len(record_iris))})",
        tuple(record_iris),
    ).fetchall()
    refs = load_dependencies(connection, record_iris)
    return {
        iri: TrackedState(
            kind=EventKind(kind),
            derived=DerivedState(state=RecordState(state), accepted_at=accepted_at),
            refs=tuple(refs.get(iri, ())),
        )
        for iri, kind, state, accepted_at in rows
    }


def load_dependents(connection: sqlite3.Connection, record_iris: Sequence[str]) -> dict[str, list[str]]:
    if not record_iris:
        return {}
    rows = connection.execute(
        "WITH RECURSIVE reached(record_iri) AS ("
        f"SELECT record_iri FROM dependencies WHERE ref IN ({placeholders(len(record_iris))}) "
        "UNION SELECT d.record_iri FROM dependencies d JOIN reached ON d.ref = reached.record_iri) "
        "SELECT d.ref, d.record_iri FROM dependencies d "
        "WHERE d.record_iri IN (SELECT record_iri FROM reached) ORDER BY d.ref, d.record_iri",
        tuple(record_iris),
    ).fetchall()
    dependents: dict[str, list[str]] = {}
    for ref, record_iri in rows:
        dependents.setdefault(ref, []).append(record_iri)
    return dependents


def store_tracked(connection: sqlite3.Connection, changes: dict[str, TrackedState]) -> None:
    connection.executemany(
        "INSERT OR REPLACE INTO record_states (record_iri, kind, state, accepted_at) VALUES (?, ?, ?, ?)",
        [
            (iri, str(tracked.kind), str(tracked.derived.state), tracked.derived.accepted_at)
            for iri, tracked in changes.items()
        ],
    )


class TrackedRecords:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def __contains__(self, record_iri: object) -> bool:
        query = "SELECT 1 FROM record_states WHERE record_iri = ?"
        return self.connection.execute(query, (record_iri,)).fetchone() is not None


def store_dependencies(connection: sqlite3.Connection, entry: ChainEntry, body: bytes | None) -> None:
    if entry.kind in GATED_KINDS:
        connection.executemany(
            "INSERT OR IGNORE INTO dependencies (record_iri, ref) VALUES (?, ?)",
            [(entry.record_iri, ref) for ref in entry_dependencies(entry, body, TrackedRecords(connection))],
        )


def tracked_context(
    connection: sqlite3.Connection, entry: ChainEntry
) -> tuple[dict[str, TrackedState], dict[str, list[str]]]:
    touched = list(touched_records(entry))
    dependents: dict[str, list[str]] = {}
    if entry.kind in TRANSITION_KINDS:
        dependents = load_dependents(connection, touched)
        touched.extend(record_iri for found in dependents.values() for record_iri in found)
    elif entry.kind is EventKind.CHECK_RESULT:
        touched.extend(ref for found in load_dependencies(connection, touched).values() for ref in found)
    return load_tracked(connection, sorted(set(touched))), dependents


def index_unit_text(connection: sqlite3.Connection, record_iri: str, body: bytes) -> None:
    unit_id = connection.execute("INSERT INTO units (record_iri) VALUES (?) RETURNING id", (record_iri,)).fetchone()[0]
    connection.execute(f"INSERT INTO {FTS_TABLE} (rowid, text) VALUES (?, ?)", (unit_id, body.decode("utf-8")))


def index_graph_body(connection: sqlite3.Connection, record_iri: str, body: bytes) -> None:
    triples = parse_ntriples(body)
    connection.executemany(
        "INSERT OR IGNORE INTO triples (record_iri, s, p, o) VALUES (?, ?, ?, ?)",
        [(record_iri, s, p, o) for s, p, o in triples],
    )
    connection.executemany(
        "INSERT OR IGNORE INTO edges (record_iri, source, target) VALUES (?, ?, ?)",
        triple_edges(record_iri, triples),
    )


def read_applied_seq(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT seq FROM applied WHERE id = ?", (APPLIED_ROW_ID,)).fetchone()
    return NOTHING_APPLIED_SEQ if row is None else row[0]


def is_accepted(tracked: TrackedState | None) -> bool:
    return tracked is not None and tracked.derived.state is RecordState.ACCEPTED


def store_applied_seq(connection: sqlite3.Connection, seq: int) -> None:
    connection.execute(
        "INSERT INTO applied (id, seq) VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET seq = excluded.seq",
        (APPLIED_ROW_ID, seq),
    )


def acceptance_crossings(
    known: dict[str, TrackedState], changes: dict[str, TrackedState]
) -> tuple[list[str], list[str]]:
    leaving = sorted(
        iri for iri, tracked in changes.items() if is_accepted(known.get(iri)) and not is_accepted(tracked)
    )
    entering = sorted(
        iri for iri, tracked in changes.items() if is_accepted(tracked) and not is_accepted(known.get(iri))
    )
    return leaving, entering


def forget_records(
    connection: sqlite3.Connection, closure: ClosureTables, leaving: list[str], erased: list[str]
) -> None:
    owners = closure.owners(erased)
    affected = closure.record_terms([*leaving, *erased])
    closure.forget_same_as([*leaving, *erased, *owners])
    for record_iri in erased:
        remove_record_rows(connection, record_iri)
    closure.insert(owners)
    if affected:
        closure.recompute(affected)


def store_owner(connection: sqlite3.Connection, entry: ChainEntry) -> str | None:
    owner = described_unit(entry)
    if owner is not None:
        connection.execute(
            "INSERT OR REPLACE INTO owned_records (record_iri, owner) VALUES (?, ?)", (entry.record_iri, owner)
        )
    return owner


def index_body(connection: sqlite3.Connection, entry: ChainEntry, body: bytes | None) -> None:
    if body is not None and entry.kind is EventKind.LAYER1_UNIT:
        index_unit_text(connection, entry.record_iri, body)
    elif body is not None:
        index_graph_body(connection, entry.record_iri, body)


def close_accepted(
    connection: sqlite3.Connection, closure: ClosureTables, entering: list[str], owner: str | None
) -> None:
    if entering:
        closure.insert(entering)
    elif owner is not None and is_accepted(load_tracked(connection, [owner]).get(owner)):
        closure.insert([owner])


def index_entry(connection: sqlite3.Connection, entry: ChainEntry, body: bytes | None, schema: ClosureSchema) -> None:
    store_applied_seq(connection, entry.seq)
    store_dependencies(connection, entry, body)
    known, dependents = tracked_context(connection, entry)
    changes = advance(known, entry, dependents)
    store_tracked(connection, changes)
    leaving, entering = acceptance_crossings(known, changes)
    closure = ClosureTables(connection, schema)
    forget_records(connection, closure, leaving, list(erased_records(entry)))
    owner = store_owner(connection, entry)
    index_body(connection, entry, body)
    connection.executemany(
        "INSERT OR IGNORE INTO edges (record_iri, source, target) VALUES (?, ?, ?)", ref_edges(entry)
    )
    close_accepted(connection, closure, entering, owner)


def remove_record_rows(connection: sqlite3.Connection, record_iri: str) -> None:
    unit = connection.execute("SELECT id FROM units WHERE record_iri = ?", (record_iri,)).fetchone()
    if unit is not None:
        connection.execute(f"DELETE FROM {FTS_TABLE} WHERE rowid = ?", (unit[0],))
        connection.execute("DELETE FROM units WHERE id = ?", (unit[0],))
    connection.execute("DELETE FROM triples WHERE record_iri = ?", (record_iri,))
    connection.execute("DELETE FROM edges WHERE record_iri = ?", (record_iri,))
    connection.execute("DELETE FROM owned_records WHERE record_iri = ?", (record_iri,))
    connection.execute("DELETE FROM dependencies WHERE record_iri = ?", (record_iri,))
    connection.execute("DELETE FROM same_as_edge WHERE record_iri = ?", (record_iri,))
