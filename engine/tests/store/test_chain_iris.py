from tests.store.support import (
    ANNOTATION_IRI,
    UNIT_IRI,
    USER_IRI,
)
from vartari.store.chain import (
    EntryDraft,
    EventKind,
    chain_iri_problems,
)

READABLE_RECORD_IRI = "urn:x:sk-live-zqxchainneedle6610"
NOT_A_UUID_IRI = "urn:uuid:zqxchainneedle6610"
AT = "2026-10-23T09:00:00+09:00"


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
