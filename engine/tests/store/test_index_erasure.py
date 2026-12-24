import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    ASSERTION_IRI,
    BLANK_ASSERTION_BYTES,
    CHECK_IRI,
    CONFIRMATION_IRI,
    INDEX_FILE_NAMES,
    NEEDLE,
    ONTOLOGY_SHA256,
    SKOLEM_ASSERTION_BYTES,
    SKOLEM_NEEDLE,
    STORE_FILE_NAMES,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    cached_states,
    confirm,
    files_under,
    needle_files,
    open_store,
    query_index,
    record_check,
)
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.ledger import LEDGER_NAME
from vartari.store.sqlite_index import INDEX_NAME, SqliteIndex
from vartari.store.states import RecordState
from vartari.store.store import Store

ALL_STATES = frozenset(RecordState)
FAST_BUSY_TIMEOUT_MS = 50


def sqlite_index(store: Store) -> SqliteIndex:
    assert isinstance(store._index, SqliteIndex)
    return store._index


def append_accepted_unit(store: Store) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))


def test_should_leave_no_needle_bytes_in_any_store_file_when_erased(store: Store) -> None:
    append_accepted_unit(store)
    before = files_under(store.root)
    assert before
    assert {path.name for path in before} == STORE_FILE_NAMES
    assert set(before) == set(store.files())
    holders = set(needle_files(before))
    assert holders & {LEDGER_NAME, f"{LEDGER_NAME}-wal"}
    assert holders & INDEX_FILE_NAMES
    assert store.lexical(NEEDLE, 5) == [UNIT_IRI]
    store._erase([UNIT_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    after = files_under(store.root)
    assert after
    assert {path.name for path in after} == STORE_FILE_NAMES
    assert set(after) == set(store.files())
    assert needle_files(after) == []
    assert store.lexical(NEEDLE, 5, ALL_STATES) == []
    assert cached_states(sqlite_index(store))[UNIT_IRI].state is RecordState.ERASED
    assert store.verify().ok is True


@contextlib.contextmanager
def blocked_checkpoints(root: Path) -> Iterator[None]:
    readers = [sqlite3.connect(root / name, isolation_level=None) for name in (LEDGER_NAME, INDEX_NAME)]
    try:
        for reader in readers:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM sqlite_master").fetchone()
        yield
    finally:
        for reader in readers:
            reader.close()


def test_should_keep_needle_bytes_until_checkpoint_when_store_scrub_skips_it(store_root: Path) -> None:
    with open_store(store_root, busy_timeout_ms=FAST_BUSY_TIMEOUT_MS) as store:
        append_accepted_unit(store)
        index = sqlite_index(store)
        store._ledger.checkpoint()
        index.checkpoint()
        with blocked_checkpoints(store_root):
            receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
        assert receipt.scrubbed is False
        assert query_index(store.root, "SELECT 1 FROM units WHERE record_iri = ?", (UNIT_IRI,)) == []
        holders = set(needle_files(files_under(store.root)))
        assert LEDGER_NAME in holders
        assert holders & INDEX_FILE_NAMES
        store._ledger.checkpoint()
        index.checkpoint()
        assert needle_files(files_under(store.root)) == []


@pytest.mark.parametrize("body", [SKOLEM_ASSERTION_BYTES, BLANK_ASSERTION_BYTES], ids=["skolem", "blank"])
def test_should_leave_no_literal_bytes_when_erased_record_has_a_literal_on_a_child_node(
    store: Store, body: bytes
) -> None:
    confirm(store)
    store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, body)
    literal_rows = query_index(store.root, "SELECT s FROM triples WHERE o LIKE ?", (f"%{SKOLEM_NEEDLE}%",))
    assert literal_rows
    assert all(row[0] != f"<{ASSERTION_IRI}>" for row in literal_rows)
    assert needle_files(files_under(store.root), SKOLEM_NEEDLE)
    store._erase([ASSERTION_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    after = files_under(store.root)
    assert {path.name for path in after} == STORE_FILE_NAMES
    assert needle_files(after, SKOLEM_NEEDLE) == []
    assert query_index(store.root, "SELECT COUNT(*) FROM triples WHERE record_iri = ?", (ASSERTION_IRI,)) == [(0,)]
    assert store.neighbourhood(ASSERTION_IRI) == []
