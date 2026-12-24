import pytest

from tests.store.support import ANNOTATION_IRI, CONFIRMATION_IRI, ONTOLOGY_SHA256, UNIT_IRI, USER_IRI, opaque_iri
from vartari.store.chain import EntryDraft, ErasureReason, EventKind, Verdict, draft_problems

AT = "2026-10-23T09:00:00+09:00"
DIGEST = "a" * 64
RECORD_IRI = opaque_iri("draft-problems-record")

DRAFT_CASES = {
    "valid_layer1_unit": (
        EntryDraft(kind=EventKind.LAYER1_UNIT, record_iri=RECORD_IRI, at=AT, content_sha256=DIGEST),
        [],
    ),
    "valid_check_result": (
        EntryDraft(
            kind=EventKind.CHECK_RESULT,
            record_iri=RECORD_IRI,
            at=AT,
            refs=(ANNOTATION_IRI,),
            ontology_sha256=ONTOLOGY_SHA256,
            verdict=Verdict.ACCEPTED,
        ),
        [],
    ),
    "valid_contest_mark": (
        EntryDraft(kind=EventKind.CONTEST_MARK, record_iri=RECORD_IRI, at=AT, ontology_sha256=ONTOLOGY_SHA256),
        [],
    ),
    "valid_erasure": (
        EntryDraft(
            kind=EventKind.ERASURE,
            record_iri=RECORD_IRI,
            at=AT,
            refs=(CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI),
            erased=(DIGEST,),
            reason=ErasureReason.PRIVACY,
        ),
        [],
    ),
    "valid_retraction": (
        EntryDraft(
            kind=EventKind.RETRACTION, record_iri=RECORD_IRI, at=AT, refs=(CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI)
        ),
        [],
    ),
    "valid_unit_description": (
        EntryDraft(kind=EventKind.UNIT_DESCRIPTION, record_iri=RECORD_IRI, at=AT, refs=(UNIT_IRI,)),
        [],
    ),
    "timestamp_without_offset": (
        EntryDraft(kind=EventKind.LAYER1_UNIT, record_iri=RECORD_IRI, at="2026-10-23T09:00:00"),
        ["at is not an ISO 8601 timestamp with an offset"],
    ),
    "every_field_malformed_on_an_annotation": (
        EntryDraft(
            kind=EventKind.ANNOTATION,
            record_iri="not an iri",
            at="yesterday",
            content_sha256="xyz",
            refs=("bad ref",),
            ontology_sha256="abc",
            verdict=Verdict.ACCEPTED,
            erased=("nothex",),
            reason=ErasureReason.PRIVACY,
        ),
        [
            "record_iri is not an IRI",
            "at is not an ISO 8601 timestamp with an offset",
            "content_sha256 is not a SHA-256 hex digest",
            "refs hold a value that is not an IRI",
            "ontology_sha256 is not a SHA-256 hex digest",
            "an ontology hash is carried only by a check result or a contest mark",
            "a verdict is carried by a check result and only by one",
            "erased holds a value that is not a SHA-256 hex digest",
            "erased and reason are carried only by an erasure",
        ],
    ),
    "bare_check_result": (
        EntryDraft(kind=EventKind.CHECK_RESULT, record_iri=RECORD_IRI, at=AT),
        [
            "check_result needs an ontology hash",
            "a verdict is carried by a check result and only by one",
            "a check result needs its target record in refs",
        ],
    ),
    "bare_erasure": (
        EntryDraft(kind=EventKind.ERASURE, record_iri=RECORD_IRI, at=AT),
        [
            "an erasure needs a reason category",
            "erasure needs its confirmation act, its user and at least one record in refs",
        ],
    ),
    "retraction_without_targets": (
        EntryDraft(kind=EventKind.RETRACTION, record_iri=RECORD_IRI, at=AT, refs=(CONFIRMATION_IRI, USER_IRI)),
        ["retraction needs its confirmation act, its user and at least one record in refs"],
    ),
    "unit_description_without_ref": (
        EntryDraft(kind=EventKind.UNIT_DESCRIPTION, record_iri=RECORD_IRI, at=AT),
        ["a unit description needs exactly one ref, its layer-1 unit"],
    ),
    "unit_description_with_two_refs": (
        EntryDraft(kind=EventKind.UNIT_DESCRIPTION, record_iri=RECORD_IRI, at=AT, refs=(UNIT_IRI, ANNOTATION_IRI)),
        ["a unit description needs exactly one ref, its layer-1 unit"],
    ),
    "erased_digest_outside_an_erasure": (
        EntryDraft(kind=EventKind.RETRY, record_iri=RECORD_IRI, at=AT, erased=(DIGEST,)),
        ["erased and reason are carried only by an erasure"],
    ),
    "reason_outside_an_erasure": (
        EntryDraft(kind=EventKind.RETRY, record_iri=RECORD_IRI, at=AT, reason=ErasureReason.PRIVACY),
        ["erased and reason are carried only by an erasure"],
    ),
    "contest_mark_without_ontology_hash": (
        EntryDraft(kind=EventKind.CONTEST_MARK, record_iri=RECORD_IRI, at=AT),
        ["contest_mark needs an ontology hash"],
    ),
    "kind_that_is_no_event_kind": (
        EntryDraft(kind="nonsense", record_iri=RECORD_IRI, at=AT),
        ["kind is not an event kind"],
    ),
    "verdict_that_is_no_verdict": (
        EntryDraft(
            kind=EventKind.CHECK_RESULT,
            record_iri=RECORD_IRI,
            at=AT,
            refs=(ANNOTATION_IRI,),
            ontology_sha256=ONTOLOGY_SHA256,
            verdict="bogus",
        ),
        ["verdict is not a verdict"],
    ),
    "reason_that_is_no_reason_category": (
        EntryDraft(
            kind=EventKind.ERASURE,
            record_iri=RECORD_IRI,
            at=AT,
            refs=(CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI),
            reason="bogus",
        ),
        ["reason is not a reason category"],
    ),
}


@pytest.mark.parametrize(("draft", "expected"), DRAFT_CASES.values(), ids=DRAFT_CASES.keys())
def test_should_list_draft_problems_in_rule_order_when_a_draft_is_checked(
    draft: EntryDraft, expected: list[str]
) -> None:
    assert draft_problems(draft) == expected
