from pathlib import Path

import pytest

from tests.store.support import (
    ANNOTATION_IRI,
    INDEX_FILE_NAMES,
    NEEDLE,
    TWIN_UNIT_IRI,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    PopulatedStore,
    confirm,
    execute_on_ledger,
    opaque_iri,
    open_store,
)
from vartari.store.chain import EntryDraft, ErasureReason, EventKind, VerifyResult
from vartari.store.ledger import HEAD_ANCHOR_NAME, REASON_HEAD_MISMATCH, REASON_MALFORMED_ROW, HeadMismatchError
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import RecordState
from vartari.store.store import ChainIntegrityError, Store

LAST_SEQ = 4
LATER_UNIT_IRI = opaque_iri("unit-later")
LATER_UNIT_BYTES = b"A later passage about lunch."


def anchor_bytes(root: Path) -> bytes:
    return (root / HEAD_ANCHOR_NAME).read_bytes()


def truncate_tail(root: Path) -> None:
    execute_on_ledger(root, "DELETE FROM chain WHERE seq = (SELECT max(seq) FROM chain)")


def head_mismatch(first_bad_seq: int) -> VerifyResult:
    return VerifyResult(ok=False, first_bad_seq=first_bad_seq, reason=REASON_HEAD_MISMATCH)


def attempt_every_write(store: Store) -> None:
    with pytest.raises(ChainIntegrityError):
        store._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
    with pytest.raises(ChainIntegrityError):
        store._retract([ANNOTATION_IRI], UNIT_IRI, USER_IRI)
    with pytest.raises(ChainIntegrityError):
        store._erase([ANNOTATION_IRI], ErasureReason.PRIVACY, UNIT_IRI, USER_IRI)


def test_should_refuse_every_write_and_keep_the_mismatch_when_the_tail_was_truncated(
    populated: PopulatedStore,
) -> None:
    truncate_tail(populated.root)
    anchor_before = anchor_bytes(populated.root)
    with open_store(populated.root) as reopened:
        assert reopened.verify() == head_mismatch(LAST_SEQ)
        entries_before = reopened.entries()
        attempt_every_write(reopened)
        assert reopened.entries() == entries_before
        assert reopened.verify() == head_mismatch(LAST_SEQ)
    assert anchor_bytes(populated.root) == anchor_before
    with open_store(populated.root) as again:
        assert again.verify() == head_mismatch(LAST_SEQ)


def test_should_refuse_a_ledger_append_when_the_tip_does_not_match_the_anchor(populated: PopulatedStore) -> None:
    truncate_tail(populated.root)
    with open_store(populated.root) as reopened:
        draft = EntryDraft(kind=EventKind.LAYER1_UNIT, record_iri=LATER_UNIT_IRI, at=reopened.clock())
        with pytest.raises(HeadMismatchError), reopened._ledger._transaction():
            reopened._ledger._record(draft, None)
        assert reopened.verify() == head_mismatch(LAST_SEQ)


def test_should_refuse_writes_when_the_anchor_file_is_missing(populated: PopulatedStore) -> None:
    (populated.root / HEAD_ANCHOR_NAME).unlink()
    with open_store(populated.root) as reopened:
        attempt_every_write(reopened)
        assert reopened.verify().reason == REASON_HEAD_MISMATCH
    assert not (populated.root / HEAD_ANCHOR_NAME).exists()


def test_should_keep_a_stale_anchor_and_refuse_writes_when_the_chain_is_two_entries_ahead(store_root: Path) -> None:
    with open_store(store_root) as store:
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        stale = anchor_bytes(store_root)
        store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, b"A second passage.")
        store._append(EventKind.LAYER1_UNIT, opaque_iri("unit-3"), b"A third passage.")
    (store_root / HEAD_ANCHOR_NAME).write_bytes(stale)
    with open_store(store_root) as reopened:
        assert reopened.verify() == head_mismatch(1)
        with pytest.raises(ChainIntegrityError):
            reopened._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
    assert anchor_bytes(store_root) == stale


def test_should_accept_a_write_when_the_anchor_trails_the_tip_by_one_committed_entry(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    stale = anchor_bytes(store.root)
    store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, b"A second passage.")
    (store.root / HEAD_ANCHOR_NAME).write_bytes(stale)
    entry = store._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
    assert store._ledger.read_anchor() == (entry.seq, entry.hash)
    assert store.verify().ok is True


def test_should_refuse_writes_when_the_anchor_trails_by_one_but_the_next_entry_does_not_link_to_it(
    store: Store,
) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    stale = anchor_bytes(store.root)
    tip = store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, b"A second passage.")
    execute_on_ledger(store.root, "UPDATE chain SET previous_hash = ? WHERE seq = ?", ("f" * 64, tip.seq))
    (store.root / HEAD_ANCHOR_NAME).write_bytes(stale)
    with pytest.raises(ChainIntegrityError):
        store._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
    assert anchor_bytes(store.root) == stale


def test_should_open_without_catching_up_and_refuse_writes_when_a_chain_row_is_malformed(store_root: Path) -> None:
    with open_store(store_root) as store:
        act = confirm(store)
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    execute_on_ledger(store_root, "UPDATE chain SET refs = 'not json' WHERE seq = 1")
    for name in INDEX_FILE_NAMES:
        (store_root / name).unlink(missing_ok=True)
    with open_store(store_root) as reopened:
        assert reopened.verify() == VerifyResult(ok=False, first_bad_seq=1, reason=REASON_MALFORMED_ROW)
        assert isinstance(reopened._index, SqliteIndex)
        assert reopened._index.applied_seq() == -1
        assert reopened.lexical(NEEDLE, 5, frozenset(RecordState)) == []
        with pytest.raises(ChainIntegrityError):
            reopened._append(EventKind.LAYER1_UNIT, LATER_UNIT_IRI, LATER_UNIT_BYTES)
        with pytest.raises(ChainIntegrityError):
            reopened._erase([UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
        assert reopened.verify() == VerifyResult(ok=False, first_bad_seq=1, reason=REASON_MALFORMED_ROW)
