from tests.store.support import (
    CHECK_IRI,
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    record_check,
)
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.store import Store


def append_accepted_unit(store: Store) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def test_should_report_a_completed_scrub_when_nothing_blocks_the_checkpoints(store: Store) -> None:
    append_accepted_unit(store)
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    assert receipt.scrubbed is True
    assert store._ledger.scrub_owed() is False
