from pathlib import Path

import pytest

from tests.store.support import UNIT_BYTES, UNIT_IRI, opaque_iri, open_ledger_only_store, open_store
from vartari.store.chain import EventKind
from vartari.store.store import LOCK_NAME, StoreLockedError

SECOND_UNIT_IRI = opaque_iri("unit-2")


def test_should_refuse_a_second_open_when_another_store_holds_the_root(store_root: Path) -> None:
    with open_store(store_root) as first:
        first._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        with pytest.raises(StoreLockedError):
            open_store(store_root)
        with pytest.raises(StoreLockedError):
            open_ledger_only_store(store_root)
        first._append(EventKind.LAYER1_UNIT, SECOND_UNIT_IRI, b"Still writable.")
        assert first.verify().ok is True


def test_should_open_again_when_the_holding_store_is_closed(store_root: Path) -> None:
    with open_store(store_root) as first:
        assert store_root / LOCK_NAME in first.files()
    with open_store(store_root) as second:
        second._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
        assert second.verify().ok is True
