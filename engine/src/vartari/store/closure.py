import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from vartari.hashing import canonical_json, sha256_hex
from vartari.store.ntriples import is_literal, node_of
from vartari.store.states import RecordState

SAME_AS = "<http://www.w3.org/2002/07/owl#sameAs>"
CLOSURE_META_ROW_ID = 0
CLOSURE_TABLES = ("same_as_set", "same_as_member", "same_as_edge", "closed_edge", "closure_meta")
CLOSURE_SCHEMA_STATEMENTS = (
    (
        "CREATE TABLE IF NOT EXISTS same_as_set (set_id INTEGER PRIMARY KEY, representative TEXT NOT NULL UNIQUE, "
        "size INTEGER NOT NULL CHECK (size >= 2))"
    ),
    (
        "CREATE TABLE IF NOT EXISTS same_as_member (node TEXT PRIMARY KEY, "
        "set_id INTEGER NOT NULL REFERENCES same_as_set (set_id)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS same_as_member_by_set ON same_as_member (set_id, node)",
    (
        "CREATE TABLE IF NOT EXISTS same_as_edge (record_iri TEXT NOT NULL, a TEXT NOT NULL, b TEXT NOT NULL, "
        "PRIMARY KEY (record_iri, a, b)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS same_as_edge_by_a ON same_as_edge (a, b)",
    "CREATE INDEX IF NOT EXISTS same_as_edge_by_b ON same_as_edge (b, a)",
    (
        "CREATE TABLE IF NOT EXISTS closed_edge (p TEXT NOT NULL, s TEXT NOT NULL, o TEXT NOT NULL, "
        "PRIMARY KEY (p, s, o)) WITHOUT ROWID"
    ),
    "CREATE INDEX IF NOT EXISTS closed_edge_by_object ON closed_edge (p, o, s)",
    "CREATE INDEX IF NOT EXISTS closed_edge_by_subject_only ON closed_edge (s)",
    "CREATE INDEX IF NOT EXISTS closed_edge_by_object_only ON closed_edge (o)",
    "CREATE TABLE IF NOT EXISTS closure_meta (id INTEGER PRIMARY KEY CHECK (id = 0), schema_sha256 TEXT NOT NULL)",
)
VISIBLE_TRIPLES = (
    "SELECT COALESCE(w.owner, t.record_iri) AS owner, t.s AS s, t.p AS p, t.o AS o FROM triples t "
    "LEFT JOIN owned_records w ON w.record_iri = t.record_iri "
    "JOIN record_states r ON r.record_iri = COALESCE(w.owner, t.record_iri) "
    f"WHERE r.state = '{RecordState.ACCEPTED}'"
)

ClosedEdge = tuple[str, str, str]


@dataclass(frozen=True)
class ClosureSchema:
    transitive: tuple[tuple[str, frozenset[str]], ...] = ()
    functional: frozenset[str] = frozenset()

    def fingerprint(self) -> str:
        payload = {
            "transitive": sorted([prop, sorted(bases)] for prop, bases in self.transitive),
            "functional": sorted(self.functional),
        }
        return sha256_hex(canonical_json(payload))

    def transitive_properties_of(self, predicate: str) -> list[str]:
        return [prop for prop, bases in self.transitive if predicate in bases]

    def base_predicates(self) -> frozenset[str]:
        return frozenset(base for _, bases in self.transitive for base in bases)


EMPTY_CLOSURE_SCHEMA = ClosureSchema()


@dataclass(frozen=True)
class ClosureChange:
    merged: frozenset[str] = frozenset()
    rows_touched: int = 0


class ClosureLookup(Protocol):
    def representative(self, term: str) -> str: ...

    def members(self, representative: str) -> list[str]: ...

    def closed_edges(self, term: str) -> list[ClosedEdge]: ...


class IdentityClosure:
    def representative(self, term: str) -> str:
        return term

    def members(self, representative: str) -> list[str]:
        return [representative]

    def closed_edges(self, term: str) -> list[ClosedEdge]:
        return []


def placeholders(count: int) -> str:
    return ", ".join("?" for _ in range(count))


def byte_order_key(term: str) -> str:
    return node_of(term)


def chunks(values: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


@dataclass
class Maintenance:
    merged: set[str] = field(default_factory=set)
    rows_touched: int = 0

    def change(self) -> ClosureChange:
        return ClosureChange(merged=frozenset(self.merged), rows_touched=self.rows_touched)


class ClosureTables:
    def __init__(self, connection: sqlite3.Connection, schema: ClosureSchema) -> None:
        self.connection = connection
        self.schema = schema

    def set_row(self, term: str) -> tuple[int, str, int] | None:
        row = self.connection.execute(
            "SELECT same_as_set.set_id, representative, size FROM same_as_member "
            "JOIN same_as_set ON same_as_set.set_id = same_as_member.set_id WHERE node = ?",
            (term,),
        ).fetchone()
        return None if row is None else (int(row[0]), str(row[1]), int(row[2]))

    def representative(self, term: str) -> str:
        row = self.set_row(term)
        return term if row is None else row[1]

    def members(self, representative: str) -> list[str]:
        row = self.set_row(representative)
        if row is None:
            return [representative]
        rows = self.connection.execute("SELECT node FROM same_as_member WHERE set_id = ? ORDER BY node", (row[0],))
        return [str(member) for (member,) in rows]

    def closed_edges(self, term: str) -> list[ClosedEdge]:
        node = self.representative(term)
        rows = self.connection.execute(
            "SELECT p, s, o FROM closed_edge WHERE s = ? UNION SELECT p, s, o FROM closed_edge WHERE o = ?",
            (node, node),
        ).fetchall()
        return sorted((str(p), str(s), str(o)) for p, s, o in rows)

    def with_owned(self, record_iris: Sequence[str]) -> list[str]:
        records = set(record_iris)
        for part in chunks(sorted(records)):
            rows = self.connection.execute(
                f"SELECT record_iri FROM owned_records WHERE owner IN ({placeholders(len(part))})", tuple(part)
            )
            records.update(str(record_iri) for (record_iri,) in rows)
        return sorted(records)

    def owners(self, record_iris: Sequence[str]) -> list[str]:
        found: set[str] = set()
        for part in chunks(list(record_iris)):
            rows = self.connection.execute(
                f"SELECT owner FROM owned_records WHERE record_iri IN ({placeholders(len(part))})", tuple(part)
            )
            found.update(str(owner) for (owner,) in rows)
        return sorted(found)

    def visible_triples(self, record_iris: Sequence[str]) -> list[tuple[str, str, str, str]]:
        found: list[tuple[str, str, str, str]] = []
        for part in chunks(self.with_owned(record_iris)):
            rows = self.connection.execute(
                "SELECT COALESCE(w.owner, t.record_iri), t.s, t.p, t.o FROM triples t "
                "LEFT JOIN owned_records w ON w.record_iri = t.record_iri "
                "JOIN record_states r ON r.record_iri = COALESCE(w.owner, t.record_iri) "
                f"WHERE r.state = ? AND t.record_iri IN ({placeholders(len(part))})",
                (str(RecordState.ACCEPTED), *part),
            )
            found.extend((str(owner), str(s), str(p), str(o)) for owner, s, p, o in rows)
        return found

    def record_terms(self, record_iris: Sequence[str]) -> set[str]:
        terms: set[str] = set()
        for part in chunks(self.with_owned(record_iris)):
            rows = self.connection.execute(
                f"SELECT s, o FROM triples WHERE record_iri IN ({placeholders(len(part))})", tuple(part)
            )
            for subject, obj in rows:
                terms.add(str(subject))
                if not is_literal(str(obj)):
                    terms.add(str(obj))
        return terms

    def functional_values(self, subjects: Sequence[str], predicate: str) -> list[str]:
        values: set[str] = set()
        for part in chunks(list(subjects)):
            rows = self.connection.execute(
                f"SELECT DISTINCT o FROM ({VISIBLE_TRIPLES}) WHERE p = ? AND s IN ({placeholders(len(part))})",
                (predicate, *part),
            )
            values.update(str(obj) for (obj,) in rows if not is_literal(str(obj)))
        return sorted(values)

    def ancestors(self, prop: str, node: str) -> list[str]:
        rows = self.connection.execute("SELECT s FROM closed_edge WHERE p = ? AND o = ?", (prop, node))
        return [str(subject) for (subject,) in rows]

    def descendants(self, prop: str, node: str) -> list[str]:
        rows = self.connection.execute("SELECT o FROM closed_edge WHERE p = ? AND s = ?", (prop, node))
        return [str(obj) for (obj,) in rows]

    def insert_closed(self, rows: Iterable[ClosedEdge]) -> int:
        before = self.connection.total_changes
        self.connection.executemany("INSERT OR IGNORE INTO closed_edge (p, s, o) VALUES (?, ?, ?)", list(rows))
        return self.connection.total_changes - before

    def close_pair(self, prop: str, subject: str, obj: str) -> int:
        sources = [subject, *self.ancestors(prop, subject)]
        targets = [obj, *self.descendants(prop, obj)]
        return self.insert_closed((prop, source, target) for source in sources for target in targets)

    def rename_closed(self, old: str, new: str) -> int:
        rows = self.connection.execute("SELECT p, s, o FROM closed_edge WHERE s = ? OR o = ?", (old, old)).fetchall()
        renamed = [(str(p), new if s == old else str(s), new if o == old else str(o)) for p, s, o in rows]
        self.connection.execute("DELETE FROM closed_edge WHERE s = ? OR o = ?", (old, old))
        return len(rows) + self.insert_closed(renamed)

    def union(self, left: str, right: str) -> tuple[str, list[str], int] | None:
        left_set, right_set = self.set_row(left), self.set_row(right)
        left_rep = left if left_set is None else left_set[1]
        right_rep = right if right_set is None else right_set[1]
        if left_rep == right_rep:
            return None
        representative = min(left_rep, right_rep, key=byte_order_key)
        retired = [rep for rep in (left_rep, right_rep) if rep != representative]
        if left_set is None and right_set is None:
            set_id = self.connection.execute(
                "INSERT INTO same_as_set (representative, size) VALUES (?, 2) RETURNING set_id", (representative,)
            ).fetchone()[0]
            self.connection.executemany(
                "INSERT INTO same_as_member (node, set_id) VALUES (?, ?)", [(left, set_id), (right, set_id)]
            )
            return representative, retired, 2
        if left_set is None or right_set is None:
            joined, single = (right_set, left) if left_set is None else (left_set, right)
            assert joined is not None
            self.connection.execute("INSERT INTO same_as_member (node, set_id) VALUES (?, ?)", (single, joined[0]))
            self.connection.execute(
                "UPDATE same_as_set SET size = size + 1, representative = ? WHERE set_id = ?",
                (representative, joined[0]),
            )
            return representative, retired, 1
        larger, smaller = sorted((left_set, right_set), key=lambda row: (-row[2], row[0]))
        self.connection.execute("UPDATE same_as_member SET set_id = ? WHERE set_id = ?", (larger[0], smaller[0]))
        self.connection.execute("DELETE FROM same_as_set WHERE set_id = ?", (smaller[0],))
        self.connection.execute(
            "UPDATE same_as_set SET size = ?, representative = ? WHERE set_id = ?",
            (larger[2] + smaller[2], representative, larger[0]),
        )
        return representative, retired, smaller[2]

    def merge_all(self, pairs: list[tuple[str, str]], maintenance: Maintenance, *, close: bool) -> None:
        while pairs:
            left, right = pairs.pop()
            joined = self.union(left, right)
            if joined is None:
                continue
            representative, retired, relabelled = joined
            maintenance.merged.add(representative)
            maintenance.rows_touched += relabelled
            if close:
                for old in retired:
                    maintenance.rows_touched += self.rename_closed(old, representative)
                for prop, _ in self.schema.transitive:
                    sources = self.ancestors(prop, representative)
                    targets = self.descendants(prop, representative)
                    maintenance.rows_touched += self.insert_closed(
                        (prop, source, target) for source in sources for target in targets
                    )
            pairs.extend(self.functional_pairs([representative]))

    def functional_pairs(self, representatives: Iterable[str]) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for representative in set(representatives):
            subjects = self.members(representative)
            for predicate in sorted(self.schema.functional):
                canonical = sorted(
                    {self.representative(value) for value in self.functional_values(subjects, predicate)}
                )
                pairs.extend((canonical[0], other) for other in canonical[1:])
        return pairs

    def insert(self, record_iris: Sequence[str]) -> ClosureChange:
        maintenance = Maintenance()
        rows = self.visible_triples(record_iris)
        same_as = sorted({(owner, s, o) for owner, s, p, o in rows if p == SAME_AS and s != o and not is_literal(o)})
        self.connection.executemany("INSERT OR IGNORE INTO same_as_edge (record_iri, a, b) VALUES (?, ?, ?)", same_as)
        pairs = [(s, o) for _, s, o in same_as]
        functional_subjects = [s for _, s, p, _ in rows if p in self.schema.functional]
        pairs.extend(self.functional_pairs(self.representative(subject) for subject in functional_subjects))
        self.merge_all(pairs, maintenance, close=True)
        for _, subject, predicate, obj in rows:
            if is_literal(obj):
                continue
            for prop in self.schema.transitive_properties_of(predicate):
                maintenance.rows_touched += self.close_pair(
                    prop, self.representative(subject), self.representative(obj)
                )
        return maintenance.change()

    def forget_same_as(self, record_iris: Sequence[str]) -> None:
        for part in chunks(list(record_iris)):
            self.connection.execute(
                f"DELETE FROM same_as_edge WHERE record_iri IN ({placeholders(len(part))})", tuple(part)
            )

    def neighbours(self, node: str, linking: Sequence[str]) -> set[str]:
        found: set[str] = set(self.members(self.representative(node)))
        rows = self.connection.execute(
            "SELECT b FROM same_as_edge WHERE a = ? UNION SELECT a FROM same_as_edge WHERE b = ? "
            "UNION SELECT o FROM closed_edge WHERE s = ? UNION SELECT s FROM closed_edge WHERE o = ?",
            (node, node, node, node),
        )
        found.update(str(other) for (other,) in rows)
        if linking:
            rows = self.connection.execute(
                f"SELECT o FROM ({VISIBLE_TRIPLES}) WHERE s = ? AND p IN ({placeholders(len(linking))}) "
                f"UNION SELECT s FROM ({VISIBLE_TRIPLES}) WHERE o = ? AND p IN ({placeholders(len(linking))})",
                (node, *linking, node, *linking),
            )
            found.update(str(other) for (other,) in rows if not is_literal(str(other)))
        found.discard(node)
        return found

    def component(self, seeds: Iterable[str]) -> set[str]:
        linking = sorted({SAME_AS, *self.schema.functional, *self.schema.base_predicates()})
        seen: set[str] = set()
        stack = list(seeds)
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            stack.extend(self.neighbours(node, linking) - seen)
        return seen

    def clear(self, nodes: set[str]) -> None:
        ordered = sorted(nodes)
        set_ids: set[int] = set()
        for part in chunks(ordered):
            rows = self.connection.execute(
                f"SELECT DISTINCT set_id FROM same_as_member WHERE node IN ({placeholders(len(part))})", tuple(part)
            )
            set_ids.update(int(set_id) for (set_id,) in rows)
            marks = placeholders(len(part))
            self.connection.execute(f"DELETE FROM closed_edge WHERE s IN ({marks}) OR o IN ({marks})", (*part, *part))
        for set_id in sorted(set_ids):
            self.connection.execute("DELETE FROM same_as_member WHERE set_id = ?", (set_id,))
            self.connection.execute("DELETE FROM same_as_set WHERE set_id = ?", (set_id,))

    def recompute(self, seeds: Iterable[str]) -> None:
        nodes = self.component(seeds)
        if not nodes:
            return
        self.clear(nodes)
        maintenance = Maintenance()
        ordered = sorted(nodes)
        pairs: list[tuple[str, str]] = []
        for part in chunks(ordered):
            marks = placeholders(len(part))
            rows = self.connection.execute(
                f"SELECT a, b FROM same_as_edge WHERE a IN ({marks}) OR b IN ({marks})", (*part, *part)
            )
            pairs.extend((str(a), str(b)) for a, b in rows)
        pairs.extend(self.functional_pairs(ordered))
        self.merge_all(pairs, maintenance, close=False)
        self.close_component(ordered)

    def close_component(self, nodes: Sequence[str]) -> None:
        for prop, bases in self.schema.transitive:
            successors: dict[str, set[str]] = defaultdict(set)
            ordered_bases = sorted(bases)
            for part in chunks(list(nodes)):
                rows = self.connection.execute(
                    f"SELECT s, o FROM ({VISIBLE_TRIPLES}) WHERE p IN ({placeholders(len(ordered_bases))}) "
                    f"AND s IN ({placeholders(len(part))})",
                    (*ordered_bases, *part),
                )
                for subject, obj in rows:
                    if not is_literal(str(obj)):
                        successors[self.representative(str(subject))].add(self.representative(str(obj)))
            rows_to_insert: list[ClosedEdge] = []
            for start in sorted(successors):
                reached: set[str] = set()
                stack = list(successors[start])
                while stack:
                    current = stack.pop()
                    if current in reached:
                        continue
                    reached.add(current)
                    stack.extend(successors.get(current, ()))
                rows_to_insert.extend((prop, start, target) for target in sorted(reached))
            self.insert_closed(rows_to_insert)

    def rebuild_all(self) -> None:
        for table in ("same_as_member", "same_as_set", "same_as_edge", "closed_edge"):
            self.connection.execute(f"DELETE FROM {table}")
        accepted = [
            str(record_iri)
            for (record_iri,) in self.connection.execute(
                "SELECT record_iri FROM record_states WHERE state = ? ORDER BY record_iri", (str(RecordState.ACCEPTED),)
            )
        ]
        self.insert(accepted)

    def schema_matches(self) -> bool:
        row = self.connection.execute(
            "SELECT schema_sha256 FROM closure_meta WHERE id = ?", (CLOSURE_META_ROW_ID,)
        ).fetchone()
        return row is not None and row[0] == self.schema.fingerprint()

    def record_schema(self) -> None:
        self.connection.execute(
            "INSERT INTO closure_meta (id, schema_sha256) VALUES (?, ?) "
            "ON CONFLICT (id) DO UPDATE SET schema_sha256 = excluded.schema_sha256",
            (CLOSURE_META_ROW_ID, self.schema.fingerprint()),
        )


def create_closure_schema(connection: sqlite3.Connection) -> None:
    for statement in CLOSURE_SCHEMA_STATEMENTS:
        connection.execute(statement)
