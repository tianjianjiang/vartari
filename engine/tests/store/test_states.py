import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    CHECK_IRI,
    CONFIRMATION_IRI,
    CONTEST_IRI,
    NEEDLE,
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    opaque_iri,
    record_check,
)
from vartari.store.chain import ChainEntryError, ErasureReason, EventKind, Verdict
from vartari.store.states import DerivedState, RecordState, copy_description_iri, derive_states
from vartari.store.store import DuplicateRecordError, Store, UnknownRecordError

RECHECK_IRI = opaque_iri("check-2")
FILL_IN_IRI = opaque_iri("fill-in-1")
DESCRIPTION_IRI = opaque_iri("description-1")
COPY_DESCRIPTION_IRI = copy_description_iri(UNIT_IRI)
DESCRIPTION_BYTES = f"<{UNIT_IRI}> <urn:vartari-test:channel> <urn:vartari-test:userChannel> .\n".encode()


def append_annotation(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))


def test_should_derive_pending_when_a_record_has_no_check_result(store: Store) -> None:
    append_annotation(store)
    store._append(EventKind.CONTEST_MARK, CONTEST_IRI, refs=(ANNOTATION_IRI,), ontology_sha256=ONTOLOGY_SHA256)
    store._append(EventKind.SUSPECTED_FILL_IN, FILL_IN_IRI, refs=(ANNOTATION_IRI,))
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.PENDING)
    assert store.state(UNIT_IRI) == DerivedState(RecordState.PENDING)
    assert set(store.states()) == {UNIT_IRI, ANNOTATION_IRI}


def test_should_derive_accepted_at_check_time_when_the_verdict_is_accepted(store: Store) -> None:
    append_annotation(store)
    check = record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.ACCEPTED, accepted_at=check.at)


def test_should_derive_accepted_at_description_time_when_an_ingested_copy_is_described(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert store.lexical(NEEDLE, 10) == []
    description = store._append(EventKind.UNIT_DESCRIPTION, COPY_DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    assert store.state(UNIT_IRI) == DerivedState(RecordState.ACCEPTED, accepted_at=description.at)
    assert store.lexical(NEEDLE, 10) == [UNIT_IRI]


def test_should_keep_a_layer1_unit_pending_when_its_description_is_not_an_ingested_copy_description(
    store: Store,
) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    assert store.state(UNIT_IRI) == DerivedState(RecordState.PENDING)
    assert store.lexical(NEEDLE, 10) == []


def test_should_keep_a_held_layer1_unit_held_when_a_description_follows(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, CHECK_IRI, UNIT_IRI, Verdict.REJECTED, ONTOLOGY_SHA256)
    store._append(EventKind.UNIT_DESCRIPTION, COPY_DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    assert store.state(UNIT_IRI) == DerivedState(RecordState.HELD_FOR_REINGESTION)
    assert store.lexical(NEEDLE, 10) == []


@pytest.mark.parametrize(
    ("verdict", "unit_state", "annotation_state"),
    [
        (Verdict.REJECTED, RecordState.HELD_FOR_REINGESTION, RecordState.REJECTED),
        (Verdict.TIMEOUT, RecordState.HELD_FOR_REINGESTION, RecordState.PENDING),
    ],
)
def test_should_derive_layer_specific_state_when_the_check_does_not_pass(
    store: Store, verdict: Verdict, unit_state: RecordState, annotation_state: RecordState
) -> None:
    append_annotation(store)
    record_check(store, CHECK_IRI, UNIT_IRI, verdict, ONTOLOGY_SHA256)
    record_check(store, RECHECK_IRI, ANNOTATION_IRI, verdict, ONTOLOGY_SHA256)
    assert store.state(UNIT_IRI) == DerivedState(unit_state)
    assert store.state(ANNOTATION_IRI) == DerivedState(annotation_state)


def test_should_follow_the_last_check_result_when_a_record_is_rechecked(store: Store) -> None:
    append_annotation(store)
    record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.TIMEOUT, ONTOLOGY_SHA256)
    recheck = record_check(store, RECHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.ACCEPTED, accepted_at=recheck.at)


def test_should_derive_retracted_when_a_retraction_refers_to_the_record(store: Store) -> None:
    append_annotation(store)
    check = record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    store._retract([ANNOTATION_IRI], confirm(store), USER_IRI)
    record_check(store, RECHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.RETRACTED, accepted_at=check.at)
    assert store.state(UNIT_IRI) == DerivedState(RecordState.PENDING)


def test_should_keep_erased_final_when_a_retraction_follows(store: Store) -> None:
    append_annotation(store)
    store._erase([ANNOTATION_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    store._retract([ANNOTATION_IRI], CONFIRMATION_IRI, USER_IRI)
    assert store.state(ANNOTATION_IRI).state is RecordState.ERASED


def test_should_derive_states_from_chain_entries_only_when_called_on_a_list(store: Store) -> None:
    append_annotation(store)
    record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    entries = store.entries()
    assert derive_states(entries) == store.states()
    assert derive_states(entries[:2]) == {
        UNIT_IRI: DerivedState(RecordState.PENDING),
        ANNOTATION_IRI: DerivedState(RecordState.PENDING),
    }


@pytest.mark.parametrize("ontology_sha256", [None, "", "not-a-hash", "A" * 64])
def test_should_refuse_check_result_when_ontology_hash_is_missing(store: Store, ontology_sha256: str | None) -> None:
    append_annotation(store)
    with pytest.raises(ChainEntryError):
        record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ontology_sha256)
    assert len(store.entries()) == 2
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.PENDING)


def test_should_refuse_contest_mark_when_ontology_hash_is_missing(store: Store) -> None:
    append_annotation(store)
    with pytest.raises(ChainEntryError):
        store._append(EventKind.CONTEST_MARK, CONTEST_IRI, refs=(ANNOTATION_IRI,))
    assert len(store.entries()) == 2


def test_should_refuse_check_result_when_the_target_is_unknown(store: Store) -> None:
    with pytest.raises(UnknownRecordError):
        record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.entries() == []


def test_should_refuse_append_when_the_record_iri_is_already_on_the_chain(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(DuplicateRecordError):
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, b"other bytes")
    assert len(store.entries()) == 1


def test_should_raise_unknown_record_when_state_is_asked_for_a_missing_iri(store: Store) -> None:
    with pytest.raises(UnknownRecordError):
        store.state(UNIT_IRI)
