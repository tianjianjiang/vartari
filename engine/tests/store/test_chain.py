import dataclasses
import hashlib
import json

import pytest

from tests.store.support import (
    ANNOTATION_IRI,
    NEEDLE,
    UNIT_BYTES,
    UNIT_IRI,
    PopulatedStore,
    execute_on_ledger,
    open_store,
    query_ledger,
)
from vartari.hashing import canonical_json
from vartari.store.chain import (
    CHAIN_FORMAT_VERSION,
    GENESIS_HASH,
    REASON_ENTRY_HASH_MISMATCH,
    REASON_PREVIOUS_HASH_MISMATCH,
    REASON_SEQ_OUT_OF_ORDER,
    ChainEntry,
    ChainEntryError,
    EventKind,
    canonical_entry_body,
    link_digest,
    link_hash,
    verify,
)
from vartari.store.ledger import CHAIN_COLUMNS, REASON_MALFORMED_ROW
from vartari.store.store import Store

TAMPERED_SEQ = 2
CHAIN_FIELDS = frozenset(
    {
        "seq",
        "kind",
        "record_iri",
        "at",
        "content_sha256",
        "refs",
        "ontology_sha256",
        "verdict",
        "erased",
        "reason",
        "previous_hash",
        "hash",
    }
)
TAMPERED_VALUES: dict[str, object] = {
    "seq": 1000,
    "kind": str(EventKind.CONTEST_MARK),
    "record_iri": "urn:vartari-test:tampered",
    "at": "2026-10-23T23:59:59+09:00",
    "content_sha256": "b" * 64,
    "refs": json.dumps(["urn:vartari-test:other"]),
    "ontology_sha256": "c" * 64,
    "verdict": "rejected",
    "erased": json.dumps(["d" * 64]),
    "reason": "legal",
    "previous_hash": "e" * 64,
    "hash": "f" * 64,
}
NON_SEQ_COLUMNS = tuple(column for column in CHAIN_COLUMNS if column != "seq")


def test_should_verify_when_entries_are_appended_in_order(populated: PopulatedStore) -> None:
    entries = populated.entries
    assert verify(entries).ok is True
    assert [entry.seq for entry in entries] == [0, 1, 2, 3, 4]
    assert len({entry.kind for entry in entries}) == len(entries)
    assert entries[0].previous_hash == GENESIS_HASH
    assert all(entries[index].previous_hash == entries[index - 1].hash for index in range(1, len(entries)))


def test_should_read_back_the_same_entries_when_store_reopens(populated: PopulatedStore) -> None:
    with open_store(populated.root) as reopened:
        assert tuple(reopened.entries()) == populated.entries
        assert reopened.verify().ok is True


def test_should_reproduce_hash_when_entry_is_reserialised(populated: PopulatedStore) -> None:
    entry = populated.entries[2]
    body = {
        "previous_hash": entry.previous_hash,
        "reason": None,
        "erased": [],
        "verdict": str(entry.verdict),
        "ontology_sha256": entry.ontology_sha256,
        "refs": list(entry.refs),
        "content_sha256": entry.content_sha256,
        "at": entry.at,
        "record_iri": entry.record_iri,
        "kind": str(entry.kind),
        "seq": entry.seq,
        "v": CHAIN_FORMAT_VERSION,
    }
    assert canonical_json(body) == canonical_entry_body(entry)
    inner = hashlib.sha256(canonical_json(body)).digest()
    assert hashlib.sha256(bytes.fromhex(entry.previous_hash) + inner).hexdigest() == entry.hash


def test_should_cover_every_chain_field_when_tamper_values_are_listed() -> None:
    assert {field.name for field in dataclasses.fields(ChainEntry)} == CHAIN_FIELDS
    assert set(TAMPERED_VALUES) == CHAIN_FIELDS
    assert set(CHAIN_COLUMNS) == CHAIN_FIELDS


@pytest.mark.parametrize("column", sorted(TAMPERED_VALUES))
def test_should_detect_tamper_when_any_hashed_field_changes(populated: PopulatedStore, column: str) -> None:
    execute_on_ledger(populated.root, f"UPDATE chain SET {column} = ? WHERE seq = ?", (TAMPERED_VALUES[column], 2))
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert result.ok is False
    assert result.first_bad_seq == TAMPERED_SEQ


def test_should_detect_tamper_when_an_entry_is_deleted(populated: PopulatedStore) -> None:
    execute_on_ledger(populated.root, "DELETE FROM chain WHERE seq = ?", (TAMPERED_SEQ,))
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq, result.reason) == (False, TAMPERED_SEQ, REASON_SEQ_OUT_OF_ORDER)


def test_should_detect_tamper_when_entries_are_reordered_in_the_ledger(populated: PopulatedStore) -> None:
    rows = {
        row[0]: row[1:]
        for row in query_ledger(
            populated.root, f"SELECT seq, {', '.join(NON_SEQ_COLUMNS)} FROM chain WHERE seq IN (2, 3)"
        )
    }
    assignments = ", ".join(f"{column} = ?" for column in NON_SEQ_COLUMNS)
    execute_on_ledger(populated.root, f"UPDATE chain SET {assignments} WHERE seq = 2", rows[3])
    execute_on_ledger(populated.root, f"UPDATE chain SET {assignments} WHERE seq = 3", rows[2])
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq) == (False, TAMPERED_SEQ)
    assert result.reason in {REASON_PREVIOUS_HASH_MISMATCH, REASON_ENTRY_HASH_MISMATCH}


def test_should_detect_tamper_when_entries_are_swapped_in_a_list(populated: PopulatedStore) -> None:
    entries = list(populated.entries)
    entries[2], entries[3] = entries[3], entries[2]
    result = verify(entries)
    assert (result.ok, result.first_bad_seq, result.reason) == (False, TAMPERED_SEQ, REASON_SEQ_OUT_OF_ORDER)


def test_should_keep_verbatim_text_out_of_chain_rows_when_a_unit_is_appended(store: Store) -> None:
    store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES)
    assert {field.name for field in dataclasses.fields(ChainEntry)} == CHAIN_FIELDS
    chain_rows = query_ledger(store.root, "SELECT * FROM chain")
    content_rows = query_ledger(store.root, "SELECT bytes FROM content")
    assert chain_rows
    assert all(NEEDLE not in str(value) for row in chain_rows for value in row)
    assert any(NEEDLE.encode() in bytes(row[0]) for row in content_rows)


@pytest.mark.parametrize(
    "refs", [("free text naming the passage",), (f"urn:vartari-test:{NEEDLE} with spaces",), ("",)]
)
def test_should_refuse_entry_when_a_ref_is_not_an_iri(store: Store, refs: tuple[str, ...]) -> None:
    with pytest.raises(ChainEntryError):
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_BYTES, refs=refs)
    assert store.entries() == []
    assert query_ledger(store.root, "SELECT count(*) FROM content") == [(0,)]


@pytest.mark.parametrize(
    ("column", "value"),
    [("refs", "not json"), ("kind", "bogus"), ("erased", '{"a": 1}'), ("refs", "5"), ("verdict", "maybe")],
    ids=["refs-not-json", "kind-bogus", "erased-object", "refs-number", "verdict-bogus"],
)
def test_should_report_a_malformed_row_when_a_column_cannot_be_decoded(
    populated: PopulatedStore, column: str, value: str
) -> None:
    execute_on_ledger(populated.root, f"UPDATE chain SET {column} = ? WHERE seq = ?", (value, TAMPERED_SEQ))
    with open_store(populated.root) as reopened:
        result = reopened.verify()
    assert (result.ok, result.first_bad_seq, result.reason) == (False, TAMPERED_SEQ, REASON_MALFORMED_ROW)


@pytest.mark.parametrize(
    "kind",
    [
        EventKind.LAYER1_UNIT,
        EventKind.ANNOTATION,
        EventKind.ONTOLOGY_ASSERTION,
        EventKind.SUSPECTED_FILL_IN,
        EventKind.RETRY,
    ],
)
def test_should_refuse_an_ontology_hash_when_the_kind_does_not_carry_one(store: Store, kind: EventKind) -> None:
    body = UNIT_BYTES if kind is EventKind.LAYER1_UNIT else None
    with pytest.raises(ChainEntryError):
        store._append(kind, UNIT_IRI, body, ontology_sha256="b" * 64)
    assert store.entries() == []


def test_should_link_a_body_by_the_digest_of_its_bytes() -> None:
    assert link_hash(GENESIS_HASH, b"body") == link_digest(GENESIS_HASH, hashlib.sha256(b"body").hexdigest())


def test_should_store_an_annotation_entry_under_the_kind_value_annotation(populated: PopulatedStore) -> None:
    stored = query_ledger(populated.root, "SELECT kind FROM chain WHERE record_iri = ?", (ANNOTATION_IRI,))
    assert stored == [("annotation",)]
    assert EventKind("annotation") is EventKind.ANNOTATION
