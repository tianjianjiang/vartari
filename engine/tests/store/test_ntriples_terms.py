import pytest

from tests.store.test_ntriples_grammar import VALID_BODIES
from vartari.store.ntriples import node_of, parse_ntriples, skolemised, statement_of, statement_texts, term_of

RECORD_IRI = "urn:x:record"
XSD_INTEGER = "<http://www.w3.org/2001/XMLSchema#integer>"
PLAIN_TRIPLE = ("<urn:x:s>", "<urn:x:p>", "<urn:x:o>")
EXPECTED_TRIPLES = {
    "tabs-and-runs": [("<urn:x:s>", "<urn:x:p>", '"a b"@en-GB')],
    "compact": [PLAIN_TRIPLE],
    "comments": [PLAIN_TRIPLE],
    "crlf": [PLAIN_TRIPLE, ("<urn:x:s>", "<urn:x:p>", "<urn:x:o2>")],
    "every-echar": [("<urn:x:s>", "<urn:x:p>", '"\\t\\b\\n\\r\\f\\"\\\'\\\\"')],
    "uchar": [("<urn:x:s>", "<urn:x:p>", '"caf\\u00E9 \\U0001F600"')],
    "datatype": [("<urn:x:s>", "<urn:x:p>", f'"5"^^{XSD_INTEGER}')],
    "blank-labels": [("_:a.b-1", "<urn:x:p>", "_:9z"), ("_:\u00e9t\u00e9", "<urn:x:p>", "_:a_\u00b7b")],
    "iri-uchar": [("<urn:x:caf\\u00E9>", "<urn:x:p>", "<urn:x:o>")],
    "hash-in-literal": [("<urn:x:s>", "<urn:x:p>", '"not # a comment"')],
}


@pytest.mark.parametrize("name", list(VALID_BODIES))
def test_should_read_exactly_the_stated_triples_when_a_body_is_valid(name: str) -> None:
    assert parse_ntriples(VALID_BODIES[name]) == EXPECTED_TRIPLES[name]


@pytest.mark.parametrize("name", list(VALID_BODIES))
def test_should_read_the_same_triples_back_when_each_is_written_as_a_statement(name: str) -> None:
    written = "".join(f"{statement_of(triple)}\n" for triple in EXPECTED_TRIPLES[name])
    assert parse_ntriples(written.encode()) == EXPECTED_TRIPLES[name]


def test_should_end_a_statement_with_a_dot() -> None:
    assert statement_of(PLAIN_TRIPLE) == "<urn:x:s> <urn:x:p> <urn:x:o> ."


def test_should_replace_a_blank_node_only_by_an_iri_under_its_record() -> None:
    assert skolemised(RECORD_IRI, "_:b0") == "<urn:x:record/.well-known/genid/b0>"
    assert skolemised(RECORD_IRI, "<urn:x:s>") == "<urn:x:s>"
    assert skolemised(RECORD_IRI, '"_:b0"') == '"_:b0"'


def test_should_write_an_iri_in_brackets_and_keep_a_blank_node_label() -> None:
    assert term_of("urn:x:s") == "<urn:x:s>"
    assert term_of("_:b0") == "_:b0"


def test_should_give_one_node_for_one_iri_in_either_spelling() -> None:
    assert node_of("<urn:x:caf\\u00E9>") == node_of("<urn:x:caf\u00e9>") == "urn:x:caf\u00e9"
    assert node_of("_:b0") == "_:b0"


def test_should_list_the_text_of_every_term_and_no_empty_text() -> None:
    body = f'_:b <urn:x:p> "v" .\n<urn:x:s> <urn:x:p> "w"@en .\n<urn:x:s> <urn:x:p> "5"^^{XSD_INTEGER} .\n'
    assert statement_texts(body.encode()) == [
        "_:b",
        "urn:x:p",
        "v",
        "urn:x:s",
        "urn:x:p",
        "w",
        "@en",
        "urn:x:s",
        "urn:x:p",
        "5",
        "http://www.w3.org/2001/XMLSchema#integer",
    ]
