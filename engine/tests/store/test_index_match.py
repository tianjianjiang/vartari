from pathlib import Path

import pytest

from tests.store.closure_support import OWL_SAME_AS, append_record, body, statement
from tests.store.support import (
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    NullIndex,
    opaque_iri,
    record_check,
)
from vartari.store.chain import ChainEntryError, EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

ACCEPTED = frozenset({RecordState.ACCEPTED})
DESCRIPTION_IRI = opaque_iri("unit-description-1")
DESCRIPTION_BYTES = f"<{UNIT_IRI}> <urn:vartari-test:channel> <urn:vartari-test:userChannel> .\n".encode()


def test_should_return_nothing_when_the_index_is_the_null_index(tmp_path: Path) -> None:
    assert NullIndex(tmp_path).match("<urn:x:a>", None, None, ACCEPTED) == []


def test_should_refuse_a_unit_description_without_exactly_one_ref(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(ChainEntryError, match="exactly one ref"):
        store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES)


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
