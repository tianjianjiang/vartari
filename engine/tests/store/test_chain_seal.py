import dataclasses

import pytest

from tests.store.support import ANNOTATION_IRI, CONFIRMATION_IRI, ONTOLOGY_SHA256, UNIT_IRI, USER_IRI, opaque_iri
from vartari.store.chain import (
    GENESIS_HASH,
    REASON_ENTRY_HASH_MISMATCH,
    REASON_SEQ_OUT_OF_ORDER,
    VERIFIED,
    ChainEntry,
    ChainEntryError,
    EntryDraft,
    ErasureReason,
    EventKind,
    Verdict,
    check_result_draft,
    described_unit,
    erased_records,
    link_digest,
    retracted_records,
    seal,
    transition_refs,
    transition_targets,
    verify,
)

AT = "2026-10-23T09:00:00+09:00"
LINK_OF_GENESIS_AND_A = "9ef814b42fa0be12d197c44d3e8e03441a4b1118237658368ba1351090e556ed"


def sealed_chain(*drafts: EntryDraft) -> list[ChainEntry]:
    entries: list[ChainEntry] = []
    previous_hash = GENESIS_HASH
    for seq, draft in enumerate(drafts):
        entries.append(seal(draft, seq, previous_hash))
        previous_hash = entries[-1].hash
    return entries


def unit_drafts(count: int) -> list[EntryDraft]:
    return [EntryDraft(kind=EventKind.LAYER1_UNIT, record_iri=opaque_iri(f"sealed-{n}"), at=AT) for n in range(count)]


def test_should_link_two_digests_to_the_digest_of_their_bytes() -> None:
    assert link_digest(GENESIS_HASH, "a" * 64) == LINK_OF_GENESIS_AND_A


def test_should_verify_the_entries_it_sealed_also_when_the_chain_is_cut_at_its_end() -> None:
    entries = sealed_chain(*unit_drafts(3))
    assert [entry.previous_hash for entry in entries] == [GENESIS_HASH, entries[0].hash, entries[1].hash]
    assert len({entry.hash for entry in entries}) == 3
    assert verify(entries) == VERIFIED
    assert verify(entries[:-1]) == VERIFIED


@pytest.mark.parametrize(
    ("field", "value"), [("at", "2026-10-23T09:00:01+09:00"), ("refs", (UNIT_IRI,)), ("record_iri", ANNOTATION_IRI)]
)
def test_should_name_the_entry_whose_field_was_changed(field: str, value: object) -> None:
    entries = sealed_chain(*unit_drafts(3))
    entries[1] = dataclasses.replace(entries[1], **{field: value})
    result = verify(entries)
    assert (result.ok, result.first_bad_seq, result.reason) == (False, 1, REASON_ENTRY_HASH_MISMATCH)


def test_should_report_a_missing_entry_that_has_a_later_one() -> None:
    entries = sealed_chain(*unit_drafts(3))
    result = verify([entries[0], entries[2]])
    assert (result.ok, result.first_bad_seq, result.reason) == (False, 1, REASON_SEQ_OUT_OF_ORDER)


def test_should_refuse_to_seal_a_draft_that_has_a_problem() -> None:
    with pytest.raises(ChainEntryError, match="record_iri is not an IRI"):
        seal(EntryDraft(kind=EventKind.LAYER1_UNIT, record_iri="no scheme", at=AT), 0, GENESIS_HASH)


def test_should_read_the_targets_of_each_transition_from_its_own_kind() -> None:
    refs = transition_refs(CONFIRMATION_IRI, USER_IRI, [UNIT_IRI, ANNOTATION_IRI, UNIT_IRI])
    assert refs == (CONFIRMATION_IRI, USER_IRI, *sorted({UNIT_IRI, ANNOTATION_IRI}))
    retraction, erasure = sealed_chain(
        EntryDraft(kind=EventKind.RETRACTION, record_iri=opaque_iri("retraction"), at=AT, refs=refs),
        EntryDraft(
            kind=EventKind.ERASURE, record_iri=opaque_iri("erasure"), at=AT, refs=refs, reason=ErasureReason.PRIVACY
        ),
    )
    targets = refs[2:]
    assert transition_targets(retraction) == transition_targets(erasure) == targets
    assert (retracted_records(retraction), erased_records(retraction)) == (targets, ())
    assert (retracted_records(erasure), erased_records(erasure)) == ((), targets)


def test_should_keep_the_contested_records_after_the_target_of_a_check_result() -> None:
    draft = check_result_draft(
        opaque_iri("check"), UNIT_IRI, Verdict.REJECTED, ONTOLOGY_SHA256, AT, contest_with=[ANNOTATION_IRI]
    )
    assert draft.refs == (UNIT_IRI, ANNOTATION_IRI)


def test_should_name_a_described_unit_only_for_a_unit_description() -> None:
    description, annotation = sealed_chain(
        EntryDraft(kind=EventKind.UNIT_DESCRIPTION, record_iri=opaque_iri("description"), at=AT, refs=(UNIT_IRI,)),
        EntryDraft(kind=EventKind.ANNOTATION, record_iri=ANNOTATION_IRI, at=AT, refs=(UNIT_IRI,)),
    )
    assert (described_unit(description), described_unit(annotation)) == (UNIT_IRI, None)
