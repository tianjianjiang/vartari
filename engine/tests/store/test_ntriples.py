import pytest

from tests.store.support import ANNOTATION_BYTES, ANNOTATION_IRI, SKOLEM_ASSERTION_BYTES, SKOLEM_CHILD_IRI, UNIT_IRI
from vartari.store.ntriples import is_literal, node_of, parse_ntriples


def test_should_parse_one_triple_per_line_when_body_is_n_triples() -> None:
    assert parse_ntriples(ANNOTATION_BYTES) == [(f"<{ANNOTATION_IRI}>", "<urn:vartari-test:ofUnit>", f"<{UNIT_IRI}>")]


def test_should_keep_literal_with_spaces_when_object_is_a_literal() -> None:
    body = b'<urn:x:s> <urn:x:p> "two words ." .\n'
    assert parse_ntriples(body) == [("<urn:x:s>", "<urn:x:p>", '"two words ."')]


def test_should_skip_blank_lines_when_body_has_them() -> None:
    assert len(parse_ntriples(b"\n" + SKOLEM_ASSERTION_BYTES + b"\n")) == 2


@pytest.mark.parametrize(
    "body",
    [
        b"plain text, not a triple\n",
        b"<urn:x:s> <urn:x:p> <urn:x:o>\n",
        b'"literal" <urn:x:p> <urn:x:o> .\n',
        b"<urn:x:s> _:p <urn:x:o> .\n",
        b"<urn:x:s> <urn:x:p> o .\n",
        b"\xff\xfe",
    ],
)
def test_should_raise_value_error_when_body_is_not_n_triples(body: bytes) -> None:
    with pytest.raises(ValueError):
        parse_ntriples(body)


def test_should_strip_angle_brackets_when_node_is_an_iri() -> None:
    assert node_of(f"<{SKOLEM_CHILD_IRI}>") == SKOLEM_CHILD_IRI
    assert node_of("_:n0") == "_:n0"
    assert is_literal('"x"@en') is True
    assert is_literal("<urn:x:o>") is False
