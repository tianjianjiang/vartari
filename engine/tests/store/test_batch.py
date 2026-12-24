from pathlib import Path

import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    CHECK_IRI,
    CONFIRMATION_IRI,
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    open_store,
    record_check,
)
from vartari.store.chain import EventKind, Verdict
from vartari.store.ledger import HEAD_INTENT_NAME, Ledger
from vartari.store.states import RecordState
from vartari.store.store import Store, StoreError


class InjectedCrashError(RuntimeError):
    pass


def write_batch(store: Store) -> None:
    with store.batch():
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES)
        record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def test_should_commit_every_entry_of_a_batch_together(store: Store) -> None:
    write_batch(store)
    assert [entry.record_iri for entry in store.entries()] == [UNIT_IRI, ANNOTATION_IRI, CHECK_IRI]
    assert store.state(ANNOTATION_IRI).state is RecordState.ACCEPTED
    assert store.verify().ok
    assert store._ledger.read_anchor() == (store.entries()[-1].seq, store.entries()[-1].hash)
    assert not (store.root / HEAD_INTENT_NAME).exists()


def test_should_write_none_of_a_batch_when_it_fails_between_two_entries(store_root: Path) -> None:
    with open_store(store_root) as store:
        with pytest.raises(InjectedCrashError), store.batch():
            store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
            raise InjectedCrashError
        assert store.entries() == []
        assert store.lexical("code word", 10) == []
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        assert store.verify().ok
    with open_store(store_root) as reopened:
        assert [entry.record_iri for entry in reopened.entries()] == [UNIT_IRI]
        assert reopened.verify().ok


def test_should_refresh_the_anchor_when_a_crash_hits_after_a_batch_commit(
    store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Ledger._write_anchor
    with open_store(store_root) as store:
        store._append(EventKind.LAYER1_UNIT, CONFIRMATION_IRI, b"Confirmed.")
        monkeypatch.setattr(Ledger, "_write_anchor", lambda self: (_ for _ in ()).throw(InjectedCrashError()))
        with pytest.raises(InjectedCrashError):
            write_batch(store)
        monkeypatch.setattr(Ledger, "_write_anchor", original)
    assert (store_root / HEAD_INTENT_NAME).exists()
    with open_store(store_root) as reopened:
        assert reopened.verify().ok
        assert len(reopened.entries()) == 4
        assert not (store_root / HEAD_INTENT_NAME).exists()
        reopened._append(EventKind.LAYER1_UNIT, "urn:uuid:5f0b7b8e-35c1-5b0a-9d0e-6a3f2d6c1a11", b"After the crash.")
        assert reopened.verify().ok


def test_should_clear_a_stale_intent_when_the_batch_never_committed(store_root: Path) -> None:
    with open_store(store_root) as store:
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    (store_root / HEAD_INTENT_NAME).write_bytes(b'{"hash":"' + b"0" * 64 + b'","seq":7}')
    with open_store(store_root) as reopened:
        assert reopened.verify().ok
        assert not (store_root / HEAD_INTENT_NAME).exists()


def test_should_refuse_an_intent_that_does_not_match_the_extended_chain(store_root: Path) -> None:
    with open_store(store_root) as store:
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        stale = (store_root / "ledger.head").read_bytes()
        write_batch_entries = [
            (EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES),
            (EventKind.LAYER1_UNIT, CONFIRMATION_IRI, b"Confirmed."),
        ]
        for kind, iri, body in write_batch_entries:
            store._append(kind, iri, body)
    (store_root / "ledger.head").write_bytes(stale)
    (store_root / HEAD_INTENT_NAME).write_bytes(b'{"hash":"' + b"0" * 64 + b'","seq":2}')
    with open_store(store_root) as reopened:
        assert not reopened.verify().ok


def test_should_refuse_a_nested_batch_and_a_transition_inside_a_batch(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, CONFIRMATION_IRI, b"Confirmed.")
    with store.batch():
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        with pytest.raises(StoreError), store.batch():
            pass
        with pytest.raises(StoreError):
            store._retract([UNIT_IRI], CONFIRMATION_IRI, USER_IRI)
    assert [entry.record_iri for entry in store.entries()] == [CONFIRMATION_IRI, UNIT_IRI]
