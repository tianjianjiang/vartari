from collections.abc import Callable
from pathlib import Path

import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    CHECK_IRI,
    CONFIRMATION_IRI,
    ONTOLOGY_SHA256,
    TWIN_UNIT_IRI,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    opaque_iri,
    record_check,
)
from vartari.store.chain import ChainEntryError, EntryDraft, ErasureReason, EventKind, Verdict
from vartari.store.states import DerivedState, RecordState
from vartari.store.store import (
    ErasureRefusedError,
    RetractionRefusedError,
    Store,
    StoreError,
    UnknownRecordError,
)

NEVER_RECORDED_IRI = opaque_iri("never-recorded")
OTHER_ACTOR_IRI = "urn:vartari-test:anyone"
SECOND_CONFIRMATION_IRI = opaque_iri("confirmation-2")


def append_unit_and_annotation(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI,))
    record_check(store, CHECK_IRI, ANNOTATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def test_should_require_a_user_iri_when_the_store_opens(store_root: Path) -> None:
    opener: Callable[..., Store] = Store.open
    with pytest.raises(TypeError):
        opener(store_root)
    with pytest.raises(StoreError):
        Store.open(store_root, "not an iri")


@pytest.mark.parametrize(
    ("authorized_by", "attributed_to"),
    [
        (NEVER_RECORDED_IRI, USER_IRI),
        (CONFIRMATION_IRI, OTHER_ACTOR_IRI),
        (NEVER_RECORDED_IRI, OTHER_ACTOR_IRI),
        (UNIT_IRI, UNIT_IRI),
        (UNIT_IRI, USER_IRI),
        (ANNOTATION_IRI, USER_IRI),
    ],
    ids=["unrecorded-act", "other-actor", "probe-e7", "probe-e7b", "act-is-erased", "act-is-not-layer-1"],
)
def test_should_refuse_erasure_when_the_confirmation_act_or_the_user_is_not_valid(
    store: Store, authorized_by: str, attributed_to: str
) -> None:
    confirm(store)
    append_unit_and_annotation(store)
    before = store.entries()
    with pytest.raises(ErasureRefusedError):
        store._erase([UNIT_IRI], ErasureReason.PRIVACY, authorized_by, attributed_to)
    assert store.entries() == before
    assert store.state(UNIT_IRI).state is RecordState.PENDING


def test_should_refuse_erasure_when_the_confirmation_act_is_erased_with_a_shared_blob(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.LAYER1_UNIT, TWIN_UNIT_IRI, UNIT_BYTES)
    with pytest.raises(ErasureRefusedError):
        store._erase([UNIT_IRI], ErasureReason.PRIVACY, TWIN_UNIT_IRI, USER_IRI)
    assert len(store.entries()) == 2


@pytest.mark.parametrize("final_state", [RecordState.ERASED, RecordState.RETRACTED])
def test_should_refuse_erasure_when_the_confirmation_act_is_in_a_final_state(
    store: Store, final_state: RecordState
) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, SECOND_CONFIRMATION_IRI, b"An earlier yes that was withdrawn.")
    if final_state is RecordState.ERASED:
        store._erase([SECOND_CONFIRMATION_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    else:
        store._retract([SECOND_CONFIRMATION_IRI], CONFIRMATION_IRI, USER_IRI)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert store.state(SECOND_CONFIRMATION_IRI).state is final_state
    with pytest.raises(ErasureRefusedError):
        store._erase([UNIT_IRI], ErasureReason.PRIVACY, SECOND_CONFIRMATION_IRI, USER_IRI)
    assert store.state(UNIT_IRI).state is RecordState.PENDING


def test_should_accept_a_pending_layer1_unit_as_confirmation_when_form_and_channel_wait_for_the_m5_use_time_check(
    store: Store,
) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert store.state(CONFIRMATION_IRI).state is RecordState.PENDING
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, CONFIRMATION_IRI, USER_IRI)
    assert receipt.entry.refs == (CONFIRMATION_IRI, USER_IRI, UNIT_IRI)


def test_should_retract_the_targets_when_the_retraction_is_authorized(store: Store) -> None:
    confirm(store)
    append_unit_and_annotation(store)
    accepted = store.state(ANNOTATION_IRI)
    entry = store._retract([ANNOTATION_IRI], CONFIRMATION_IRI, USER_IRI)
    assert entry.kind is EventKind.RETRACTION
    assert entry.refs == (CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI)
    assert entry.content_sha256 is None
    assert store.state(ANNOTATION_IRI) == DerivedState(RecordState.RETRACTED, accepted_at=accepted.accepted_at)
    assert store.entries()[-1] == entry
    assert store.verify().ok is True


def test_should_never_retract_the_confirmation_act_when_it_is_in_the_refs(store: Store) -> None:
    confirm(store)
    record_check(store, CHECK_IRI, CONFIRMATION_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._retract([UNIT_IRI], CONFIRMATION_IRI, USER_IRI)
    assert store.state(CONFIRMATION_IRI).state is RecordState.ACCEPTED
    assert store.state(UNIT_IRI).state is RecordState.RETRACTED


@pytest.mark.parametrize(
    ("authorized_by", "attributed_to"),
    [
        (NEVER_RECORDED_IRI, USER_IRI),
        (CONFIRMATION_IRI, OTHER_ACTOR_IRI),
        (ANNOTATION_IRI, ANNOTATION_IRI),
        (ANNOTATION_IRI, USER_IRI),
        (None, USER_IRI),
    ],
    ids=["unrecorded-act", "other-actor", "probe-e8-self", "act-is-not-layer-1", "no-act"],
)
def test_should_refuse_retraction_when_the_confirmation_act_or_the_user_is_not_valid(
    store: Store, authorized_by: str | None, attributed_to: str
) -> None:
    confirm(store)
    append_unit_and_annotation(store)
    before = store.entries()
    with pytest.raises(RetractionRefusedError):
        store._retract([ANNOTATION_IRI], authorized_by, attributed_to)
    assert store.entries() == before
    assert store.state(ANNOTATION_IRI).state is RecordState.ACCEPTED


def test_should_refuse_retraction_when_the_act_is_one_of_its_targets(store: Store) -> None:
    confirm(store)
    with pytest.raises(RetractionRefusedError):
        store._retract([CONFIRMATION_IRI], CONFIRMATION_IRI, USER_IRI)
    assert store.state(CONFIRMATION_IRI).state is RecordState.PENDING


def test_should_refuse_retraction_when_a_target_is_unknown(store: Store) -> None:
    confirm(store)
    with pytest.raises(UnknownRecordError):
        store._retract([NEVER_RECORDED_IRI], CONFIRMATION_IRI, USER_IRI)
    assert len(store.entries()) == 1


@pytest.mark.parametrize("kind", [EventKind.RETRACTION, EventKind.ERASURE])
@pytest.mark.parametrize(
    "refs",
    [(), (CONFIRMATION_IRI,), (CONFIRMATION_IRI, USER_IRI), ("not an iri", USER_IRI, UNIT_IRI)],
    ids=["no-refs", "act-only", "act-and-user-without-target", "act-not-iri"],
)
def test_should_refuse_a_ledger_transition_draft_when_its_refs_lack_the_act_the_user_or_a_target(
    store: Store, kind: EventKind, refs: tuple[str, ...]
) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    before = store.entries()
    reason = ErasureReason.PRIVACY if kind is EventKind.ERASURE else None
    draft = EntryDraft(kind=kind, record_iri="urn:vartari-test:transition", at=store.clock(), refs=refs, reason=reason)
    with pytest.raises(ChainEntryError), store._ledger._transaction():
        store._ledger._record(draft, None)
    assert store.entries() == before
