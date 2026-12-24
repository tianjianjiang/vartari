from collections.abc import Callable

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
    record_check,
)
from vartari.store.chain import ChainEntry, ErasureReason, EventKind, Verdict
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import RecordState, derive_states
from vartari.store.store import Store

ALL_STATES = frozenset(RecordState)
READS: dict[str, Callable[[Store], object]] = {
    "lexical": lambda store: store.lexical(NEEDLE, 5, ALL_STATES),
    "neighbourhood": lambda store: store.neighbourhood(UNIT_IRI, 2),
    "state": lambda store: store.state(UNIT_IRI),
    "states": lambda store: store.states(),
    "match": lambda store: store.match(f"<{UNIT_IRI}>", None, None, ALL_STATES),
}


class SimulatedCrashError(RuntimeError):
    pass


def sqlite_index(store: Store) -> SqliteIndex:
    assert isinstance(store._index, SqliteIndex)
    return store._index


def erase_with_crashing_index(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(entry: ChainEntry, body: bytes | None) -> None:
        raise SimulatedCrashError(entry.record_iri)

    act = confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    monkeypatch.setattr(store._index, "_apply", crash)
    with pytest.raises(SimulatedCrashError):
        store._erase([UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
    monkeypatch.undo()


def test_should_not_serve_an_erased_record_when_the_index_missed_the_erasure_commit(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    erase_with_crashing_index(store, monkeypatch)
    assert sqlite_index(store).applied_seq() < store._ledger.last_seq()
    assert store.lexical(NEEDLE, 5, ALL_STATES) == []
    assert cached_states(sqlite_index(store)) == derive_states(store.entries())
    assert sqlite_index(store).applied_seq() == store._ledger.last_seq()


@pytest.mark.parametrize("read", list(READS.values()), ids=list(READS))
def test_should_catch_the_index_up_to_the_chain_when_any_read_runs(
    store: Store, monkeypatch: pytest.MonkeyPatch, read: Callable[[Store], object]
) -> None:
    erase_with_crashing_index(store, monkeypatch)
    read(store)
    assert sqlite_index(store).applied_seq() == store._ledger.last_seq()
    assert sqlite_index(store).lexical(NEEDLE, 5, ALL_STATES) == []
