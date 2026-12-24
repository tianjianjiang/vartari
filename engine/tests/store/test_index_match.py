from pathlib import Path

import pytest

from tests.store.closure_support import OWL_SAME_AS, accept_record, append_record, body, statement, term
from tests.store.support import (
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    NullIndex,
    confirm,
    opaque_iri,
    query_index,
    record_check,
)
from vartari.store.chain import ChainEntryError, ErasureReason, EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

ACCEPTED = frozenset({RecordState.ACCEPTED})
LINK = f"<{OWL_SAME_AS}>"
DESCRIPTION_IRI = opaque_iri("unit-description-1")
DESCRIPTION_BYTES = f"<{UNIT_IRI}> <urn:vartari-test:channel> <urn:vartari-test:userChannel> .\n".encode()
DESCRIPTION_TRIPLE = (f"<{UNIT_IRI}>", "<urn:vartari-test:channel>", "<urn:vartari-test:userChannel>")


def describe_unit(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))


def test_should_return_only_accepted_records_triples_when_a_pattern_is_matched(store: Store) -> None:
    accept_record(store, "accepted", body(statement("a", OWL_SAME_AS, "b")))
    append_record(store, "pending", body(statement("a", OWL_SAME_AS, "c")))
    assert store.match(term("a"), None, None, ACCEPTED) == [(term("a"), LINK, term("b"))]
    assert sorted(store.match(term("a"), None, None, frozenset(RecordState))) == [
        (term("a"), LINK, term("b")),
        (term("a"), LINK, term("c")),
    ]


def test_should_answer_an_object_bound_pattern_from_the_object_first_index(store: Store) -> None:
    accept_record(store, "accepted", body(statement("a", OWL_SAME_AS, "b"), statement("c", OWL_SAME_AS, "b")))
    assert sorted(store.match(None, LINK, term("b"), ACCEPTED)) == [
        (term("a"), LINK, term("b")),
        (term("c"), LINK, term("b")),
    ]
    plan = query_index(store.root, "EXPLAIN QUERY PLAN SELECT s FROM triples WHERE o = ? AND p = ?", ("x", "y"))
    assert any("triples_by_object" in str(row) for row in plan)


def test_should_exclude_check_result_bodies_when_a_pattern_is_matched(store: Store) -> None:
    target = accept_record(store, "target", body(statement("a", OWL_SAME_AS, "b")))
    report = body(statement("report", OWL_SAME_AS, "b"))
    record_check(store, opaque_iri("check-with-body"), target, Verdict.ACCEPTED, ONTOLOGY_SHA256, body=report)
    assert store.match(None, None, term("b"), frozenset(RecordState)) == [(term("a"), LINK, term("b"))]


def test_should_refuse_a_pattern_without_subject_or_object(store: Store) -> None:
    with pytest.raises(ValueError, match="subject or an object"):
        store.match(None, LINK, None, ACCEPTED)


def test_should_drop_an_erased_record_from_matches_when_it_is_erased(store: Store) -> None:
    erased = accept_record(store, "erased", body(statement("a", OWL_SAME_AS, "b")))
    act = confirm(store)
    store._erase([erased], ErasureReason.PRIVACY, act, USER_IRI)
    assert store.match(term("a"), None, None, frozenset(RecordState)) == []


def test_should_return_nothing_when_the_index_is_the_null_index(tmp_path: Path) -> None:
    assert NullIndex(tmp_path).match("<urn:x:a>", None, None, ACCEPTED) == []


def test_should_show_a_unit_description_only_while_its_unit_is_accepted(store: Store) -> None:
    describe_unit(store)
    assert store.match(f"<{UNIT_IRI}>", None, None, ACCEPTED) == []
    record_check(store, opaque_iri("check-unit"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert store.match(f"<{UNIT_IRI}>", None, None, ACCEPTED) == [DESCRIPTION_TRIPLE]


def test_should_hide_a_unit_description_when_its_unit_is_held(store: Store) -> None:
    describe_unit(store)
    record_check(store, opaque_iri("check-unit"), UNIT_IRI, Verdict.TIMEOUT, ONTOLOGY_SHA256)
    assert store.state(UNIT_IRI).state is RecordState.HELD_FOR_REINGESTION
    assert store.match(f"<{UNIT_IRI}>", None, None, ACCEPTED) == []


def test_should_refuse_a_unit_description_without_exactly_one_ref(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(ChainEntryError, match="exactly one ref"):
        store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES)


def test_should_erase_a_unit_description_with_its_unit(store: Store) -> None:
    describe_unit(store)
    record_check(store, opaque_iri("check-unit"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    act = confirm(store)
    receipt = store._erase([UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
    assert DESCRIPTION_IRI in receipt.entry.refs
    description = next(entry for entry in store.entries() if entry.record_iri == DESCRIPTION_IRI)
    assert description.content_sha256 is not None and store.content(description.content_sha256) is None
    assert query_index(store.root, "SELECT * FROM triples WHERE record_iri = ?", (DESCRIPTION_IRI,)) == []


def test_should_leave_a_record_pending_when_its_check_result_is_deferred(store: Store) -> None:
    proposed = append_record(store, "deferred", body(statement("a", OWL_SAME_AS, "b")))
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(store, opaque_iri("check-proposed"), proposed, Verdict.DEFERRED, ONTOLOGY_SHA256)
    record_check(store, opaque_iri("check-unit"), UNIT_IRI, Verdict.DEFERRED, ONTOLOGY_SHA256)
    assert store.state(proposed).state is RecordState.PENDING
    assert store.state(UNIT_IRI).state is RecordState.PENDING


def test_should_find_the_chain_entry_of_a_record_when_it_is_looked_up(store: Store) -> None:
    proposed = append_record(store, "lookup", body(statement("a", OWL_SAME_AS, "b")))
    entry = store.record_entry(proposed)
    assert entry is not None and entry.kind is EventKind.ONTOLOGY_ASSERTION and entry.record_iri == proposed
    assert store.record_entry(opaque_iri("absent")) is None
