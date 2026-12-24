import pytest

from tests.store.support import ANNOTATION_IRI, CONFIRMATION_IRI, UNIT_IRI, USER_IRI, opaque_iri
from vartari.store.chain import EntryDraft, EventKind, chain_iri_problems, is_opaque_iri

AT = "2026-10-23T09:00:00+09:00"
OTHER_USER_IRI = "urn:vartari-test:user-2"
NOT_OPAQUE_AT_1 = ["refs[1] is not an opaque urn:uuid IRI"]


@pytest.mark.parametrize(
    ("kind", "refs", "user_iri", "problems"),
    [
        (EventKind.RETRACTION, (CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI), USER_IRI, []),
        (EventKind.ERASURE, (CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI), USER_IRI, []),
        (EventKind.RETRACTION, (CONFIRMATION_IRI, USER_IRI, ANNOTATION_IRI), OTHER_USER_IRI, NOT_OPAQUE_AT_1),
        (EventKind.ANNOTATION, (UNIT_IRI, USER_IRI), USER_IRI, NOT_OPAQUE_AT_1),
        (EventKind.RETRACTION, (USER_IRI, UNIT_IRI, UNIT_IRI), USER_IRI, ["refs[0] is not an opaque urn:uuid IRI"]),
        (
            EventKind.RETRACTION,
            (CONFIRMATION_IRI, USER_IRI, USER_IRI),
            USER_IRI,
            ["refs[2] is not an opaque urn:uuid IRI"],
        ),
    ],
    ids=["retraction", "erasure", "another-user", "annotation", "user-as-the-act", "user-as-a-target"],
)
def test_should_accept_the_user_iri_only_where_a_transition_is_attributed(
    kind: EventKind, refs: tuple[str, ...], user_iri: str, problems: list[str]
) -> None:
    draft = EntryDraft(kind=kind, record_iri=opaque_iri("attributed"), at=AT, refs=refs)
    assert chain_iri_problems(draft, user_iri) == problems


@pytest.mark.parametrize(
    "value",
    ["urn:uuid:00000000-0000-9000-8000-000000000000", "urn:uuid:00000000-0000-4000-c000-000000000000"],
    ids=["version-nine", "variant-c"],
)
def test_should_not_call_a_uuid_of_no_known_form_opaque(value: str) -> None:
    assert not is_opaque_iri(value)
