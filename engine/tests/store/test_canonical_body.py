import pytest

from tests.store.support import (
    ASSERTION_IRI,
    BLANK_ASSERTION_BYTES,
    SKOLEM_ASSERTION_BYTES,
    UNIT_BYTES,
    UNIT_IRI,
    USER_IRI,
    confirm,
    opaque_iri,
)
from vartari.hashing import sha256_hex
from vartari.store.chain import ErasureReason, EventKind
from vartari.store.store import DuplicateRecordError, Store, canonical_graph_body

SECOND_ASSERTION_IRI = opaque_iri("assertion-2")
SECOND_BLANK_BYTES = (
    f'<{SECOND_ASSERTION_IRI}> <urn:vartari-test:hasName> _:n0 .\n_:n0 <urn:x:label> "other" .\n'.encode()
)
UNSORTED_BYTES = b"<urn:x:b> <urn:x:p> <urn:x:o> .\n<urn:x:a> <urn:x:p> <urn:x:o> .\n<urn:x:b> <urn:x:p> <urn:x:o> .\n"
SORTED_BYTES = b"<urn:x:a> <urn:x:p> <urn:x:o> .\n<urn:x:b> <urn:x:p> <urn:x:o> .\n"


def sorted_lines(body: bytes) -> bytes:
    return b"".join(sorted(line + b"\n" for line in body.split(b"\n") if line))


def test_should_skolemise_blank_nodes_when_a_graph_body_is_written(store: Store) -> None:
    entry = store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, BLANK_ASSERTION_BYTES)
    expected = sorted_lines(SKOLEM_ASSERTION_BYTES)
    assert entry.content_sha256 == sha256_hex(expected)
    assert store.content(sha256_hex(expected)) == expected
    assert b"_:" not in expected


def test_should_hash_one_canonical_body_when_lines_differ_only_in_order_or_repeats(store: Store) -> None:
    assert canonical_graph_body("urn:x:any", UNSORTED_BYTES) == SORTED_BYTES
    first = store._append(EventKind.ANNOTATION, opaque_iri("annotation-a"), UNSORTED_BYTES)
    second = store._append(EventKind.ANNOTATION, opaque_iri("annotation-b"), SORTED_BYTES)
    assert first.content_sha256 == second.content_sha256 == sha256_hex(SORTED_BYTES)


def test_should_never_join_blank_nodes_across_records_when_neighbourhood_is_asked(store: Store) -> None:
    store._append(EventKind.ONTOLOGY_ASSERTION, ASSERTION_IRI, BLANK_ASSERTION_BYTES)
    store._append(EventKind.ONTOLOGY_ASSERTION, SECOND_ASSERTION_IRI, SECOND_BLANK_BYTES)
    reached = store.neighbourhood(ASSERTION_IRI, hops=3)
    assert reached == [f"{ASSERTION_IRI}/.well-known/genid/n0"]
    assert SECOND_ASSERTION_IRI not in reached


def test_should_keep_layer1_bytes_verbatim_when_a_unit_is_written(store: Store) -> None:
    entry = store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert entry.content_sha256 == sha256_hex(UNIT_BYTES)


def test_should_check_for_duplicates_inside_the_write_transaction_when_a_record_is_written(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    original = store._ledger.has_record

    def watched(record_iri: str) -> bool:
        seen.append(store._ledger.connection.in_transaction)
        return original(record_iri)

    monkeypatch.setattr(store._ledger, "has_record", watched)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    with pytest.raises(DuplicateRecordError):
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert seen
    assert all(seen)


def test_should_read_shared_blobs_inside_the_erasure_transaction_when_a_record_is_erased(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    confirm(store)
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    seen: list[bool] = []
    original = store._ledger.content

    def watched(sha256: str) -> bytes | None:
        seen.append(store._ledger.connection.in_transaction)
        return original(sha256)

    monkeypatch.setattr(store._ledger, "content", watched)
    store._erase([UNIT_IRI], ErasureReason.PRIVACY, confirm(store), USER_IRI)
    assert seen
    assert all(seen)
