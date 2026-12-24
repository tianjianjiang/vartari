from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.store.closure_support import OWL_SAME_AS, body, closure_snapshot, open_closure_store, partitions, statement
from tests.store.closure_support import term as closure_term
from tests.store.support import (
    ONTOLOGY_SHA256,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    files_under,
    needle_files,
    opaque_iri,
    record_check,
)
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.store import Store

DESCRIPTION_IRI = opaque_iri("index-entry-description")
DESCRIPTION_BYTES = body(statement("described-a", OWL_SAME_AS, "described-b"))
DESCRIBED_PARTITION = (closure_term("described-a"), (closure_term("described-a"), closure_term("described-b")))
KEPT_DESCRIPTION_IRI = opaque_iri("index-entry-kept-description")
KEPT_DESCRIPTION_BYTES = body(statement("kept-a", OWL_SAME_AS, "kept-b"))
KEPT_PARTITION = (closure_term("kept-a"), (closure_term("kept-a"), closure_term("kept-b")))


@pytest.fixture
def closure_store(store_root: Path) -> Iterator[Store]:
    with open_closure_store(store_root) as opened:
        yield opened


def test_should_close_a_description_when_its_unit_is_already_accepted(closure_store: Store) -> None:
    closure_store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    record_check(closure_store, opaque_iri("index-entry-check"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert partitions(closure_store.root) == []
    closure_store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    live = closure_snapshot(closure_store.root)
    assert live["partitions"] == [DESCRIBED_PARTITION]
    closure_store.rebuild_index()
    assert closure_snapshot(closure_store.root) == live


def test_should_leave_a_description_out_of_the_closure_when_its_unit_is_pending(closure_store: Store) -> None:
    closure_store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    closure_store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    assert partitions(closure_store.root) == []


def test_should_close_a_description_when_its_unit_is_accepted_afterwards(closure_store: Store) -> None:
    closure_store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    closure_store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    record_check(closure_store, opaque_iri("index-entry-check"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert partitions(closure_store.root) == [DESCRIBED_PARTITION]


def test_should_leave_only_the_other_description_in_the_index_when_one_description_is_erased(
    closure_store: Store,
) -> None:
    confirmation = confirm(closure_store)
    closure_store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    closure_store._append(EventKind.UNIT_DESCRIPTION, DESCRIPTION_IRI, DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    closure_store._append(EventKind.UNIT_DESCRIPTION, KEPT_DESCRIPTION_IRI, KEPT_DESCRIPTION_BYTES, refs=(UNIT_IRI,))
    record_check(closure_store, opaque_iri("index-entry-check"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    assert partitions(closure_store.root) == [DESCRIBED_PARTITION, KEPT_PARTITION]
    receipt = closure_store._erase([DESCRIPTION_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.scrubbed is True
    assert partitions(closure_store.root) == [KEPT_PARTITION]
    assert needle_files(files_under(closure_store.root), "described-a") == []
    live = closure_snapshot(closure_store.root)
    closure_store.rebuild_index()
    assert closure_snapshot(closure_store.root) == live
