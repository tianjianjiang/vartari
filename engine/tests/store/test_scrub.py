import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.support import (
    CHECK_IRI,
    NEEDLE,
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    cached_states,
    confirm,
    files_under,
    ledger_path,
    needle_files,
    opaque_iri,
    open_store,
    record_check,
)
from vartari.store.chain import ChainEntry, ErasureReason, EventKind, Verdict
from vartari.store.ledger import HEAD_ANCHOR_NAME
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import RecordState, derive_states
from vartari.store.store import DEFAULT_BUSY_TIMEOUT_MS, Store

ALL_STATES = frozenset(RecordState)
FAST_BUSY_TIMEOUT_MS = 50
LATER_UNIT_IRI = opaque_iri("unit-later")
LATER_UNIT_BYTES = b"A later passage about lunch."


class SimulatedCrashError(RuntimeError):
    pass


@contextlib.contextmanager
def open_reader(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("BEGIN")
        connection.execute("SELECT count(*) FROM content").fetchone()
        yield connection
    finally:
        connection.close()


def sqlite_index(store: Store) -> SqliteIndex:
    assert isinstance(store._index, SqliteIndex)
    return store._index


def append_accepted_unit(store: Store) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def assert_erased_everywhere(store: Store) -> None:
    cached = cached_states(sqlite_index(store))
    assert cached == derive_states(store.entries())
    assert cached[UNIT_IRI].state is RecordState.ERASED
    assert store.lexical(NEEDLE, 5, ALL_STATES) == []
    assert sqlite_index(store).applied_seq() == store.entries()[-1].seq


def test_should_set_a_busy_timeout_on_both_files_when_the_store_opens(store_root: Path) -> None:
    with open_store(store_root, busy_timeout_ms=FAST_BUSY_TIMEOUT_MS) as store:
        assert store._ledger.connection.execute("PRAGMA busy_timeout").fetchone()[0] == FAST_BUSY_TIMEOUT_MS
        assert sqlite_index(store).connection.execute("PRAGMA busy_timeout").fetchone()[0] == FAST_BUSY_TIMEOUT_MS
    assert DEFAULT_BUSY_TIMEOUT_MS > 0


def test_should_keep_the_index_consistent_when_a_reader_blocks_the_ledger_checkpoint(store_root: Path) -> None:
    with open_store(store_root, busy_timeout_ms=FAST_BUSY_TIMEOUT_MS) as store:
        append_accepted_unit(store)
        with open_reader(ledger_path(store_root)):
            receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
            assert receipt.scrubbed is False
            assert store._ledger.scrub_owed() is True
            assert_erased_everywhere(store)
            assert needle_files(files_under(store_root)) != []
        store._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
        assert store._ledger.scrub_owed() is False
        assert needle_files(files_under(store_root)) == []
        assert store.verify().ok is True


def test_should_complete_the_owed_scrub_when_the_store_is_opened_again(store_root: Path) -> None:
    with open_store(store_root, busy_timeout_ms=FAST_BUSY_TIMEOUT_MS) as store:
        append_accepted_unit(store)
        with open_reader(ledger_path(store_root)):
            receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
        assert receipt.scrubbed is False
    with open_store(store_root) as reopened:
        assert reopened._ledger.scrub_owed() is False
        assert_erased_everywhere(reopened)
        assert needle_files(files_under(store_root)) == []


def test_should_report_a_completed_scrub_when_nothing_blocks_the_checkpoints(store: Store) -> None:
    append_accepted_unit(store)
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    assert receipt.scrubbed is True
    assert store._ledger.scrub_owed() is False


def test_should_catch_up_the_index_when_the_store_crashed_after_the_ledger_commit(
    store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(entry: ChainEntry, body: bytes | None) -> None:
        raise SimulatedCrashError(entry.record_iri)

    with open_store(store_root) as store:
        append_accepted_unit(store)
        monkeypatch.setattr(store._index, "_apply", crash)
        with pytest.raises(SimulatedCrashError):
            store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
        assert store._ledger.scrub_owed() is True
    with open_store(store_root) as reopened:
        assert_erased_everywhere(reopened)
        assert reopened._ledger.scrub_owed() is False
        assert needle_files(files_under(store_root)) == []


def test_should_still_owe_the_scrub_when_the_index_cannot_apply_the_erasure(
    store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(entry: ChainEntry, body: bytes | None) -> None:
        raise SimulatedCrashError(entry.record_iri)

    with open_store(store_root) as store:
        append_accepted_unit(store)
        monkeypatch.setattr(store._index, "_apply", crash)
        with pytest.raises(SimulatedCrashError):
            store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    anchor = store_root / HEAD_ANCHOR_NAME
    intact = anchor.read_bytes()
    anchor.unlink()
    with open_store(store_root) as damaged:
        assert damaged.integrity_problem() is not None
        assert needle_files(files_under(store_root)) != []
        assert damaged._ledger.scrub_owed() is True
    anchor.write_bytes(intact)
    with open_store(store_root) as repaired:
        assert_erased_everywhere(repaired)
        assert repaired._ledger.scrub_owed() is False
        assert needle_files(files_under(store_root)) == []


def test_should_record_the_last_applied_seq_when_entries_are_written(store: Store) -> None:
    assert sqlite_index(store).applied_seq() == -1
    append_accepted_unit(store)
    assert sqlite_index(store).applied_seq() == store.entries()[-1].seq
