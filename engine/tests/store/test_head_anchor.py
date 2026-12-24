from pathlib import Path

from tests.store.support import (
    UNIT_BYTES,
    UNIT_IRI,
    PopulatedStore,
    execute_on_ledger,
    opaque_iri,
    open_store,
)
from vartari.store.chain import GENESIS_HASH, EventKind
from vartari.store.ledger import HEAD_ANCHOR_NAME, REASON_HEAD_MISMATCH
from vartari.store.store import Store

LAST_SEQ = 4


def anchor_path(root: Path) -> Path:
    return root / HEAD_ANCHOR_NAME


def test_should_write_the_head_anchor_when_an_entry_is_committed(store: Store) -> None:
    assert store._ledger.read_anchor() == (-1, GENESIS_HASH)
    entry = store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert store._ledger.read_anchor() == (entry.seq, entry.hash)
    assert anchor_path(store.root) in store.files()


def test_should_detect_tail_truncation_when_the_last_entry_is_deleted(populated: PopulatedStore) -> None:
    execute_on_ledger(populated.root, "DELETE FROM chain WHERE seq = ?", (LAST_SEQ,))
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq, result.reason) == (False, LAST_SEQ, REASON_HEAD_MISMATCH)


def test_should_detect_a_missing_anchor_when_the_chain_is_not_empty(populated: PopulatedStore) -> None:
    anchor_path(populated.root).unlink()
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.reason) == (False, REASON_HEAD_MISMATCH)


def test_should_refresh_a_stale_anchor_when_the_chain_extends_past_it_after_a_crash(store_root: Path) -> None:
    with open_store(store_root) as store:
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        stale = anchor_path(store_root).read_bytes()
        store._append(EventKind.LAYER1_UNIT, opaque_iri("unit-2"), b"A second passage.")
    anchor_path(store_root).write_bytes(stale)
    with open_store(store_root) as reopened:
        assert reopened.verify().ok is True
        assert reopened._ledger.read_anchor() == (reopened.entries()[-1].seq, reopened.entries()[-1].hash)
