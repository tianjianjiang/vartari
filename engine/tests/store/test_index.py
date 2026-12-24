import sqlite3

import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    ASSERTION_IRI,
    CHECK_IRI,
    CONFIRMATION_IRI,
    CONTEST_IRI,
    NEEDLE,
    ONTOLOGY_SHA256,
    SKOLEM_ASSERTION_BYTES,
    SKOLEM_CHILD_IRI,
    SKOLEM_NEEDLE,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    cached_states,
    confirm,
    opaque_iri,
    query_index,
    record_check,
)
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.sqlite_index import FTS_TABLE, SqliteIndex, fts_ddl
from vartari.store.states import SEARCHABLE_STATES, RecordState, derive_states
from vartari.store.store import Store, StoreError

ALL_STATES = frozenset(RecordState)
DECOY_TERM = "zqxdecoyterm"
DECOY_TEXT = f"{DECOY_TERM} {DECOY_TERM} {DECOY_TERM}".encode()
UNRELATED_NEEDLE_TEXT = f"Another note that names {NEEDLE} once.".encode()
WANTED_TEXT = f"A longer passage that mentions {DECOY_TERM} once among many other ordinary words here.".encode()


def unit_iri(name: str) -> str:
    return opaque_iri(f"unit-{name}")


def check_iri(name: str) -> str:
    return opaque_iri(f"check-{name}")


def sqlite_index(store: Store) -> SqliteIndex:
    assert isinstance(store._index, SqliteIndex)
    return store._index


def append_unit_in_state(store: Store, name: str, body: bytes, state: RecordState) -> str:
    iri = unit_iri(name)
    store._append(EventKind.LAYER1_UNIT, iri, body)
    if state is RecordState.HELD_FOR_REINGESTION:
        record_check(store, check_iri(name), iri, Verdict.REJECTED, ONTOLOGY_SHA256)
    if state in {RecordState.ACCEPTED, RecordState.RETRACTED, RecordState.ERASED}:
        record_check(store, check_iri(name), iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    if state is RecordState.RETRACTED:
        store._retract([iri], confirm(store), USER_IRI)
    if state is RecordState.ERASED:
        store._erase([iri], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    return iri


def test_should_be_the_default_index_when_store_opens(store: Store) -> None:
    assert isinstance(store._index, SqliteIndex)


def test_should_open_index_in_wal_with_secure_delete_when_created(store: Store) -> None:
    connection = sqlite_index(store).connection
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert connection.execute("PRAGMA secure_delete").fetchone()[0] == 1
    config = query_index(store.root, f"SELECT v FROM {FTS_TABLE}_config WHERE k = 'secure-delete'")
    assert config == [(1,)]


@pytest.mark.parametrize("options", ["text, contentless_delete=1", "text, content='', CONTENTLESS_DELETE=1"])
def test_should_refuse_fts_options_when_they_keep_erased_tokens(options: str) -> None:
    with pytest.raises(ValueError):
        fts_ddl(options)


def test_should_return_unit_when_it_is_accepted_and_matches(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert store.lexical(NEEDLE, 5) == []
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.lexical(NEEDLE, 5) == [UNIT_IRI]
    assert store.lexical("absentwordxyz", 5) == []
    assert store.lexical("", 5) == []


@pytest.mark.parametrize(
    "state",
    [RecordState.PENDING, RecordState.HELD_FOR_REINGESTION, RecordState.RETRACTED, RecordState.ERASED],
)
def test_should_never_return_unit_when_its_state_is_excluded_by_default(store: Store, state: RecordState) -> None:
    excluded = append_unit_in_state(store, "excluded", UNIT_BYTES, state)
    accepted = append_unit_in_state(store, "accepted", UNRELATED_NEEDLE_TEXT, RecordState.ACCEPTED)
    assert store.state(excluded).state is state
    assert store.lexical(NEEDLE, 10) == [accepted]
    assert excluded not in store.lexical(NEEDLE, 10, SEARCHABLE_STATES)


def test_should_return_requested_states_when_states_are_given(store: Store) -> None:
    held = append_unit_in_state(store, "held", UNIT_BYTES, RecordState.HELD_FOR_REINGESTION)
    append_unit_in_state(store, "accepted", UNRELATED_NEEDLE_TEXT, RecordState.ACCEPTED)
    assert store.lexical(NEEDLE, 10, frozenset({RecordState.HELD_FOR_REINGESTION})) == [held]


def test_should_exclude_default_states_from_the_default_set() -> None:
    excluded = {
        RecordState.REJECTED,
        RecordState.PENDING,
        RecordState.HELD_FOR_REINGESTION,
        RecordState.RETRACTED,
        RecordState.ERASED,
    }
    assert SEARCHABLE_STATES == frozenset({RecordState.ACCEPTED})
    assert not excluded & SEARCHABLE_STATES


def test_should_fill_k_with_allowed_states_when_excluded_decoys_rank_higher(store: Store) -> None:
    decoys = [
        append_unit_in_state(store, f"decoy-{position}", DECOY_TEXT + f" variant{position}".encode(), state)
        for position, state in enumerate(
            [RecordState.PENDING, RecordState.HELD_FOR_REINGESTION, RecordState.RETRACTED, RecordState.PENDING]
        )
    ]
    wanted = [
        append_unit_in_state(
            store, f"wanted-{position}", WANTED_TEXT + f" variant{position}".encode(), RecordState.ACCEPTED
        )
        for position in range(2)
    ]
    unfiltered_top = store.lexical(DECOY_TERM, 2, ALL_STATES)
    assert set(unfiltered_top) <= set(decoys)
    assert [iri for iri in unfiltered_top if iri in wanted] == []
    assert sorted(store.lexical(DECOY_TERM, 2)) == sorted(wanted)


def test_should_link_records_when_bodies_and_refs_name_them(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES)
    record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    store._append(EventKind.CONTEST_MARK, CONTEST_IRI, refs=(ANNOTATION_IRI, UNIT_IRI), ontology_sha256=ONTOLOGY_SHA256)
    store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, SKOLEM_ASSERTION_BYTES, refs=(ANNOTATION_IRI,))
    assert store.neighbourhood(UNIT_IRI) == sorted([ANNOTATION_IRI, CONTEST_IRI])
    assert store.neighbourhood(ANNOTATION_IRI) == sorted([UNIT_IRI, CHECK_IRI, CONTEST_IRI, ASSERTION_IRI])
    assert store.neighbourhood(UNIT_IRI, hops=2) == sorted([ANNOTATION_IRI, CONTEST_IRI, CHECK_IRI, ASSERTION_IRI])
    assert store.neighbourhood(ASSERTION_IRI) == sorted([ANNOTATION_IRI, SKOLEM_CHILD_IRI])
    assert store.neighbourhood(UNIT_IRI, hops=0) == []
    assert store.neighbourhood("urn:vartari-test:nowhere") == []


def test_should_keep_no_layer1_text_in_graph_rows_when_units_are_indexed(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, refs=(ANNOTATION_IRI,))
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))
    store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, SKOLEM_ASSERTION_BYTES)
    triples = query_index(store.root, "SELECT record_iri, s, p, o FROM triples")
    edges = query_index(store.root, "SELECT record_iri, source, target FROM edges")
    fts_rows = query_index(store.root, f"SELECT text FROM {FTS_TABLE}")
    assert triples
    assert edges
    assert any(NEEDLE in str(row[0]) for row in fts_rows)
    assert any(SKOLEM_NEEDLE in str(row[3]) for row in triples)
    assert [row for row in triples if any(NEEDLE in str(value) for value in row)] == []
    assert [row for row in edges if any(NEEDLE in str(value) for value in row)] == []
    assert [row for row in triples if row[0] == UNIT_IRI] == []


def test_should_cache_the_derived_states_when_entries_are_applied(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))
    record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    store._retract([ANNOTATION_IRI], confirm(store), USER_IRI)
    store._erase([UNIT_IRI], ErasureReason.LEGAL, CONFIRMATION_IRI, USER_IRI)
    cached = cached_states(sqlite_index(store))
    assert cached == derive_states(store.entries())
    assert cached[UNIT_IRI].state is RecordState.ERASED
    assert cached[ANNOTATION_IRI].state is RecordState.RETRACTED


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        (EventKind.ANNOTATION, b"free text instead of triples"),
        (EventKind.ONTOLOGY_ASSERTION, b"<urn:x:s> <urn:x:p> <urn:x:o>\n"),
        (EventKind.LAYER1_UNIT, b"\xff\xfe not utf-8"),
    ],
)
def test_should_refuse_body_when_the_index_cannot_read_it(store: Store, kind: EventKind, body: bytes) -> None:
    with pytest.raises(StoreError):
        store._append(kind, ANNOTATION_IRI, body)
    assert store.entries() == []
    assert query_index(store.root, "SELECT COUNT(*) FROM triples") == [(0,)]


def test_should_raise_when_the_index_connection_is_closed(store: Store) -> None:
    index = sqlite_index(store)
    index.close()
    with pytest.raises(sqlite3.ProgrammingError):
        index.lexical(NEEDLE, 1)
