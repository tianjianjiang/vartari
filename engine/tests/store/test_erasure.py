import pytest

from tests.store.support import (
    CHECK_IRI,
    CONFIRMATION_IRI,
    NEEDLE,
    ONTOLOGY_SHA256,
    TWIN_ORIGIN,
    TWIN_UNIT_IRI,
    UNIT_BYTES,
    UNIT_IRI,
    UNIT_ORIGIN,
    USER_IRI,
    confirm,
    files_under,
    needle_files,
    opaque_iri,
    query_ledger,
    record_check,
)
from vartari.hashing import sha256_hex
from vartari.store.chain import ErasureReason, EventKind, Verdict, verify
from vartari.store.ledger import HEAD_ANCHOR_NAME, LEDGER_NAME, Ledger, OriginLocation
from vartari.store.states import RecordState, derive_states
from vartari.store.store import LOCK_NAME, ErasureRefusedError, Store, UnknownRecordError

LEDGER_SIDE_FILES = {f"{LEDGER_NAME}-wal", f"{LEDGER_NAME}-shm"}
UNIT_ADDRESS = sha256_hex(UNIT_BYTES)


def chain_row(store: Store, seq: int) -> list[tuple[object, ...]]:
    return query_ledger(store.root, "SELECT * FROM chain WHERE seq = ?", (seq,))


def test_should_keep_chain_valid_when_content_is_erased(store: Store) -> None:
    confirm(store)
    unit = store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, origin_location=UNIT_ORIGIN)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    row_before = chain_row(store, unit.seq)
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    entries = store.entries()
    erasure = entries[-1]
    assert store.verify().ok is True
    assert verify(entries).ok is True
    assert erasure == receipt.entry
    assert erasure.kind is EventKind.ERASURE
    assert erasure.erased == (UNIT_ADDRESS,)
    assert erasure.reason is ErasureReason.PRIVACY
    assert erasure.refs == (CONFIRMATION_IRI, USER_IRI, UNIT_IRI)
    assert erasure.content_sha256 is None
    assert entries[unit.seq] == unit
    assert chain_row(store, unit.seq) == row_before
    assert store.content(UNIT_ADDRESS) is None
    assert receipt.erased_records == (UNIT_IRI,)
    assert receipt.origin_locations == (OriginLocation(UNIT_ADDRESS, UNIT_ORIGIN, unit.at),)


def test_should_derive_erased_state_when_erasure_entry_exists(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    confirm(store)
    store._erase([UNIT_IRI], ErasureReason.CONFIDENTIALITY, CONFIRMATION_IRI, USER_IRI)
    assert store.state(UNIT_IRI).state is RecordState.ERASED
    assert derive_states(store.entries())[UNIT_IRI].state is RecordState.ERASED


@pytest.mark.parametrize(
    ("authorized_by", "attributed_to"),
    [(None, USER_IRI), ("", USER_IRI), ("not an iri", USER_IRI), (CONFIRMATION_IRI, None)],
)
def test_should_refuse_erasure_when_no_confirmation_act_or_user_is_given(
    store: Store, authorized_by: str | None, attributed_to: str | None
) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(ErasureRefusedError):
        store._erase([UNIT_IRI], ErasureReason.PRIVACY, authorized_by, attributed_to)
    assert len(store.entries()) == 2
    assert store.content(UNIT_ADDRESS) == UNIT_BYTES


def test_should_refuse_erasure_when_a_record_is_unknown(store: Store) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(UnknownRecordError):
        store._erase([UNIT_IRI, opaque_iri("missing")], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    assert len(store.entries()) == 2


def test_should_erase_every_record_when_they_share_one_blob(store: Store) -> None:
    confirm(store)
    first = store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, origin_location=UNIT_ORIGIN)
    second = store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, UNIT_BYTES, origin_location=TWIN_ORIGIN)
    receipt = store._erase([UNIT_IRI], ErasureReason.LEGAL, CONFIRMATION_IRI, USER_IRI)
    assert receipt.erased_records == (UNIT_IRI, TWIN_UNIT_IRI)
    assert receipt.entry.refs[2:] == (UNIT_IRI, TWIN_UNIT_IRI)
    assert receipt.entry.erased == (UNIT_ADDRESS,)
    assert set(receipt.origin_locations) == {
        OriginLocation(UNIT_ADDRESS, UNIT_ORIGIN, first.at),
        OriginLocation(UNIT_ADDRESS, TWIN_ORIGIN, second.at),
    }
    assert store.state(UNIT_IRI).state is RecordState.ERASED
    assert store.state(TWIN_UNIT_IRI).state is RecordState.ERASED
    assert store.verify().ok is True


def test_should_leave_no_needle_bytes_in_any_ledger_file_when_erased(ledger_only_store: Store) -> None:
    store = ledger_only_store
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    before = files_under(store.root)
    assert needle_files(before)
    assert LEDGER_SIDE_FILES <= {path.name for path in before}
    store._erase([UNIT_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    after = files_under(store.root)
    assert {path.name for path in after} == {LEDGER_NAME, HEAD_ANCHOR_NAME, LOCK_NAME, *LEDGER_SIDE_FILES}
    assert set(after) == set(store.files())
    assert needle_files(after) == []
    assert store.verify().ok is True


def test_should_keep_needle_bytes_until_checkpoint_when_ledger_delete_skips_it(ledger_only_store: Store) -> None:
    store = ledger_only_store
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    ledger: Ledger = store._ledger
    ledger.checkpoint()
    ledger.connection.execute("DELETE FROM content WHERE sha256 = ?", (UNIT_ADDRESS,))
    assert needle_files(files_under(store.root)) == [LEDGER_NAME]
    ledger.checkpoint()
    assert needle_files(files_under(store.root)) == []
    assert NEEDLE.encode() not in b"".join(path.read_bytes() for path in store.files())
