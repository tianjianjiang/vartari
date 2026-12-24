from pathlib import Path

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    ASSERTION_IRI,
    CHECK_IRI,
    CONTEST_IRI,
    INDEX_FILE_NAMES,
    NEEDLE,
    ONTOLOGY_SHA256,
    SKOLEM_ASSERTION_BYTES,
    SKOLEM_CHILD_IRI,
    SKOLEM_NEEDLE,
    TWIN_UNIT_IRI,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    cached_states,
    confirm,
    opaque_iri,
    open_store,
    query_index,
    record_check,
)
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.sqlite_index import FTS_TABLE, INDEX_NAME, SqliteIndex
from vartari.store.states import RecordState, derive_states
from vartari.store.store import Store

ALL_STATES = frozenset(RecordState)
SECOND_UNIT_IRI = opaque_iri("unit-second")
ERASED_UNIT_IRI = opaque_iri("unit-erased")
REAPPENDED_UNIT_IRI = opaque_iri("unit-reappended")
SECOND_UNIT_BYTES = b"A second passage about the review schedule and the code word."
ERASED_UNIT_BYTES = f"An erased passage that repeats {NEEDLE} and the schedule.".encode()
QUERIES = (NEEDLE, "schedule", "review", "code word", "passage")
NEIGHBOURHOOD_IRIS = (UNIT_IRI, ANNOTATION_IRI, ASSERTION_IRI, SKOLEM_CHILD_IRI, ERASED_UNIT_IRI, REAPPENDED_UNIT_IRI)


def accept(store: Store, check: str, target: str) -> None:
    record_check(store, check, target, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def build_history(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    accept(store, CHECK_IRI, UNIT_IRI)
    store._append(EventKind.LAYER1_UNIT, SECOND_UNIT_IRI, SECOND_UNIT_BYTES)
    record_check(store, opaque_iri("check-second"), SECOND_UNIT_IRI, Verdict.TIMEOUT, ONTOLOGY_SHA256)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))
    accept(store, opaque_iri("check-annotation"), ANNOTATION_IRI)
    store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, SKOLEM_ASSERTION_BYTES, refs=(ANNOTATION_IRI,))
    record_check(store, opaque_iri("check-assertion"), ASSERTION_IRI, Verdict.REJECTED, ONTOLOGY_SHA256)
    store._append(EventKind.CONTEST_MARK, CONTEST_IRI, refs=(ANNOTATION_IRI, UNIT_IRI), ontology_sha256=ONTOLOGY_SHA256)
    store._retract([ANNOTATION_IRI], confirm(store), USER_IRI)
    store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, b"A twin passage about the schedule.", refs=(UNIT_IRI,))
    accept(store, opaque_iri("check-twin"), TWIN_UNIT_IRI)
    store._append(EventKind.LAYER1_UNIT, ERASED_UNIT_IRI, ERASED_UNIT_BYTES, refs=(ANNOTATION_IRI,))
    accept(store, opaque_iri("check-erased"), ERASED_UNIT_IRI)
    store._erase([ERASED_UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    store._append(EventKind.LAYER1_UNIT, REAPPENDED_UNIT_IRI, ERASED_UNIT_BYTES)
    accept(store, opaque_iri("check-reappended"), REAPPENDED_UNIT_IRI)


def sqlite_index(store: Store) -> SqliteIndex:
    assert isinstance(store._index, SqliteIndex)
    return store._index


def snapshot(store: Store) -> dict[str, object]:
    return {
        "lexical_default": {query: store.lexical(query, 10) for query in QUERIES},
        "lexical_all_states": {query: store.lexical(query, 10, ALL_STATES) for query in QUERIES},
        "neighbourhood": {
            (iri, hops): store.neighbourhood(iri, hops) for iri in NEIGHBOURHOOD_IRIS for hops in (1, 2, 3)
        },
        "states": cached_states(sqlite_index(store)),
        "triples": sorted(query_index(store.root, "SELECT record_iri, s, p, o FROM triples")),
        "edges": sorted(query_index(store.root, "SELECT record_iri, source, target FROM edges")),
        "units": sorted(query_index(store.root, "SELECT record_iri FROM units")),
        "texts": sorted(query_index(store.root, f"SELECT text FROM {FTS_TABLE}")),
    }


def remove_index_files(root: Path) -> list[str]:
    removed = sorted(path.name for path in root.iterdir() if path.name in INDEX_FILE_NAMES)
    for name in removed:
        (root / name).unlink()
    return removed


def test_should_equal_live_index_when_rebuilt_in_place(store: Store) -> None:
    build_history(store)
    live = snapshot(store)
    store.rebuild_index()
    assert snapshot(store) == live


def test_should_equal_live_index_when_caught_up_and_rebuilt_after_index_files_are_dropped(store_root: Path) -> None:
    with open_store(store_root) as store:
        build_history(store)
        live = snapshot(store)
    removed = remove_index_files(store_root)
    assert INDEX_NAME in removed
    assert set(removed) <= INDEX_FILE_NAMES
    assert not {path.name for path in store_root.iterdir()} & INDEX_FILE_NAMES
    with open_store(store_root) as reopened:
        assert snapshot(reopened) == live
        reopened.rebuild_index()
        assert snapshot(reopened) == live


def test_should_match_derive_states_when_state_cache_is_rebuilt(store: Store) -> None:
    build_history(store)
    expected = derive_states(store.entries())
    assert cached_states(sqlite_index(store)) == expected
    store.rebuild_index()
    assert cached_states(sqlite_index(store)) == expected
    assert expected[ERASED_UNIT_IRI].state is RecordState.ERASED
    assert expected[REAPPENDED_UNIT_IRI].state is RecordState.ACCEPTED
    assert expected[SECOND_UNIT_IRI].state is RecordState.HELD_FOR_REINGESTION
    assert expected[ASSERTION_IRI].state is RecordState.REJECTED
    assert expected[ANNOTATION_IRI].state is RecordState.RETRACTED


def test_should_keep_erased_record_out_when_its_bytes_are_appended_again(store: Store) -> None:
    build_history(store)
    store.rebuild_index()
    assert sorted(store.lexical(NEEDLE, 10, ALL_STATES)) == sorted([UNIT_IRI, REAPPENDED_UNIT_IRI])
    assert query_index(store.root, "SELECT 1 FROM units WHERE record_iri = ?", (ERASED_UNIT_IRI,)) == []
    assert query_index(store.root, "SELECT 1 FROM edges WHERE record_iri = ?", (ERASED_UNIT_IRI,)) == []


def test_should_keep_skolem_literal_when_its_record_is_not_erased(store: Store) -> None:
    build_history(store)
    store.rebuild_index()
    rows = query_index(store.root, "SELECT s, o FROM triples WHERE record_iri = ?", (ASSERTION_IRI,))
    assert (f"<{SKOLEM_CHILD_IRI}>", f'"{SKOLEM_NEEDLE}"') in rows
