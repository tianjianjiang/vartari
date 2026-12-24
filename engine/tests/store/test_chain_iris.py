import uuid

import pytest

from tests.store.support import (
    ANNOTATION_BYTES,
    ANNOTATION_IRI,
    CHECK_IRI,
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    opaque_iri,
    record_check,
)
from vartari.store.chain import (
    OPAQUE_IRI_PATTERN,
    EntryDraft,
    ErasureReason,
    EventKind,
    Verdict,
    chain_iri_problems,
    transition_refs,
)
from vartari.store.store import Store, StoreError

READABLE_RECORD_IRI = "urn:x:sk-live-zqxchainneedle6610"
UPPER_CASE_UUID_IRI = f"urn:uuid:{str(uuid.uuid5(uuid.NAMESPACE_URL, 'upper')).upper()}"
NOT_A_UUID_IRI = "urn:uuid:zqxchainneedle6610"
BARE_UUID = str(uuid.uuid5(uuid.NAMESPACE_URL, "bare"))
AT = "2026-10-23T09:00:00+09:00"


@pytest.mark.parametrize(
    "record_iri",
    [READABLE_RECORD_IRI, UPPER_CASE_UUID_IRI, NOT_A_UUID_IRI, f"urn:uuid:{BARE_UUID}/suffix"],
    ids=["readable", "upper-case-uuid", "not-a-uuid", "uuid-with-suffix"],
)
def test_should_refuse_a_record_iri_that_is_not_opaque_when_a_record_is_appended(store: Store, record_iri: str) -> None:
    before = store.entries()
    with pytest.raises(StoreError, match="opaque"):
        store._append(EventKind.LAYER1_UNIT, record_iri, UNIT_BYTES)
    assert store.entries() == before


def test_should_refuse_a_ref_that_is_not_opaque_when_an_annotation_is_appended(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    before = store.entries()
    with pytest.raises(StoreError, match="opaque"):
        store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(UNIT_IRI, READABLE_RECORD_IRI))
    assert store.entries() == before


def test_should_refuse_a_ref_that_is_not_opaque_when_a_check_result_is_recorded(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    before = store.entries()
    with pytest.raises(StoreError, match="opaque"):
        record_check(store, CHECK_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256, contest_with=(READABLE_RECORD_IRI,))
    with pytest.raises(StoreError, match="opaque"):
        record_check(store, READABLE_RECORD_IRI, UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.entries() == before


def test_should_refuse_the_user_iri_outside_the_attribution_position_when_a_record_is_appended(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(StoreError, match="opaque"):
        store._append(EventKind.ANNOTATION, ANNOTATION_IRI, ANNOTATION_BYTES, refs=(USER_IRI,))


def test_should_accept_the_user_iri_only_in_the_attribution_position_when_a_transition_is_written(
    store: Store,
) -> None:
    act = confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    retraction = store._retract([UNIT_IRI], act, USER_IRI)
    assert retraction.refs == (act, USER_IRI, UNIT_IRI)
    assert OPAQUE_IRI_PATTERN.fullmatch(retraction.record_iri) is not None
    swapped = EntryDraft(kind=EventKind.RETRACTION, record_iri=opaque_iri("t"), at=AT, refs=(USER_IRI, act, UNIT_IRI))
    assert chain_iri_problems(swapped, USER_IRI)
    in_targets = EntryDraft(
        kind=EventKind.RETRACTION, record_iri=opaque_iri("t"), at=AT, refs=transition_refs(act, USER_IRI, [USER_IRI])
    )
    assert chain_iri_problems(in_targets, USER_IRI)


def test_should_mint_an_opaque_record_iri_when_an_erasure_is_written(store: Store) -> None:
    act = confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
    assert OPAQUE_IRI_PATTERN.fullmatch(receipt.entry.record_iri) is not None
    assert chain_iri_problems(receipt.entry, USER_IRI) == []


def test_should_list_no_problem_when_every_chain_iri_is_opaque() -> None:
    draft = EntryDraft(kind=EventKind.ANNOTATION, record_iri=ANNOTATION_IRI, at=AT, refs=(UNIT_IRI,))
    assert chain_iri_problems(draft, USER_IRI) == []


def test_should_name_each_readable_position_when_chain_iris_are_checked() -> None:
    draft = EntryDraft(
        kind=EventKind.ANNOTATION, record_iri=READABLE_RECORD_IRI, at=AT, refs=(UNIT_IRI, NOT_A_UUID_IRI)
    )
    problems = chain_iri_problems(draft, USER_IRI)
    assert len(problems) == 2
    assert all("opaque" in problem for problem in problems)
    assert not any(READABLE_RECORD_IRI in problem or NOT_A_UUID_IRI in problem for problem in problems)
