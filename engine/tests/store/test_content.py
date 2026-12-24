import hashlib

import pytest

from tests.store.support import (
    TWIN_ORIGIN,
    TWIN_UNIT_IRI,
    UNIT_BYTES,
    UNIT_IRI,
    UNIT_ORIGIN,
    PopulatedStore,
    execute_on_ledger,
    open_store,
    query_ledger,
)
from vartari.store.chain import EventKind
from vartari.store.ledger import REASON_CONTENT_HASH_MISMATCH, REASON_CONTENT_MISSING, LedgerError, OriginLocation
from vartari.store.store import Store


def test_should_return_sha256_address_when_bytes_are_put(store: Store) -> None:
    first = store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, origin_location=UNIT_ORIGIN)
    second = store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, UNIT_BYTES, origin_location=TWIN_ORIGIN)
    address = hashlib.sha256(UNIT_BYTES).hexdigest()
    assert first.content_sha256 == second.content_sha256 == address
    assert store.content(address) == UNIT_BYTES
    assert query_ledger(store.root, "SELECT count(*) FROM content") == [(1,)]
    assert store.origins(address) == (
        OriginLocation(address, TWIN_ORIGIN, second.at),
        OriginLocation(address, UNIT_ORIGIN, first.at),
    )
    assert store.verify().ok is True


def test_should_return_none_when_address_was_never_put(store: Store) -> None:
    assert store.content("0" * 64) is None
    assert store.origins("0" * 64) == ()


def test_should_refuse_origin_location_when_there_is_no_body(store: Store) -> None:
    with pytest.raises(LedgerError):
        store._append(EventKind.SUSPECTED_FILL_IN, UNIT_IRI, origin_location=UNIT_ORIGIN)
    assert store.entries() == []


def test_should_detect_content_tamper_when_blob_bytes_change(populated: PopulatedStore) -> None:
    unit = populated.entries[0]
    execute_on_ledger(
        populated.root, "UPDATE content SET bytes = ? WHERE sha256 = ?", (b"rewritten", unit.content_sha256)
    )
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq, result.reason) == (False, unit.seq, REASON_CONTENT_HASH_MISMATCH)


def test_should_report_missing_content_when_blob_vanishes_without_erasure(populated: PopulatedStore) -> None:
    unit = populated.entries[0]
    execute_on_ledger(populated.root, "DELETE FROM content WHERE sha256 = ?", (unit.content_sha256,))
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq, result.reason) == (False, unit.seq, REASON_CONTENT_MISSING)
