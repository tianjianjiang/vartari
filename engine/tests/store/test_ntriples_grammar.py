import pytest

from tests.store.support import NEEDLE, USER_IRI, confirm, opaque_iri, query_ledger
from vartari.store.chain import ErasureReason, EventKind
from vartari.store.ntriples import literal_lexical_form, literal_texts, parse_ntriples
from vartari.store.store import Store, StoreError, canonical_graph_body

SECRET_UNIT_IRI = opaque_iri("secret-unit")
SECRET_UNIT_BYTES = f"secret {NEEDLE} here".encode()
BAD_ESCAPE_BODY = b'<urn:vartari-test:c1> <urn:vartari-test:q> "bad \\q escape" .\n'
UNTERMINATED_LITERAL_BODY = b'<urn:vartari-test:c2> <urn:vartari-test:q> "open .\n'
INVALID_BODIES = {
    "echar-unknown": BAD_ESCAPE_BODY,
    "literal-unterminated": UNTERMINATED_LITERAL_BODY,
    "uchar-short": b'<urn:x:s> <urn:x:p> "\\u12" .\n',
    "uchar-long-short": b'<urn:x:s> <urn:x:p> "\\U0001F60" .\n',
    "uchar-surrogate": b'<urn:x:s> <urn:x:p> "\\uD800" .\n',
    "uchar-out-of-range": b'<urn:x:s> <urn:x:p> "\\U00110000" .\n',
    "literal-trailing-backslash": b'<urn:x:s> <urn:x:p> "a\\" .\n',
    "literal-raw-quote": b'<urn:x:s> <urn:x:p> "a"b" .\n',
    "iri-space": b"<urn:x:s> <urn:x:p> <urn:x:a b> .\n",
    "iri-brace": b"<urn:x:s> <urn:x:p> <urn:x:a{b> .\n",
    "iri-relative": b"<s> <urn:x:p> <urn:x:o> .\n",
    "datatype-relative": b'<urn:x:s> <urn:x:p> "x"^^<string> .\n',
    "iri-bad-uchar": b"<urn:x:s> <urn:x:p> <urn:x:\\u00> .\n",
    "blank-leading-hyphen": b"_:-x <urn:x:p> <urn:x:o> .\n",
    "blank-trailing-dot": b"_:a. <urn:x:p> <urn:x:o> .\n",
    "blank-empty": b"_: <urn:x:p> <urn:x:o> .\n",
    "blank-predicate": b"<urn:x:s> _:p <urn:x:o> .\n",
    "langtag-empty": b'<urn:x:s> <urn:x:p> "x"@ .\n',
    "langtag-trailing-hyphen": b'<urn:x:s> <urn:x:p> "x"@en- .\n',
    "datatype-not-iri": b'<urn:x:s> <urn:x:p> "x"^^xsd:string .\n',
    "literal-subject": b'"x" <urn:x:p> <urn:x:o> .\n',
    "missing-dot": b"<urn:x:s> <urn:x:p> <urn:x:o>\n",
    "trailing-garbage": b"<urn:x:s> <urn:x:p> <urn:x:o> . x\n",
    "two-statements-one-line": b"<urn:x:s> <urn:x:p> <urn:x:o> . <urn:x:s> <urn:x:p> <urn:x:o> .\n",
    "not-utf8": b"\xff\xfe",
}
VALID_BODIES = {
    "tabs-and-runs": b'<urn:x:s>\t<urn:x:p>   "a b"@en-GB .  \n',
    "compact": b"<urn:x:s><urn:x:p><urn:x:o>.\n",
    "comments": b"# heading\n<urn:x:s> <urn:x:p> <urn:x:o> . # trailing\n   \n",
    "crlf": b"<urn:x:s> <urn:x:p> <urn:x:o> .\r\n<urn:x:s> <urn:x:p> <urn:x:o2> .\r\n",
    "every-echar": b'<urn:x:s> <urn:x:p> "\\t\\b\\n\\r\\f\\"\\\'\\\\" .\n',
    "uchar": b'<urn:x:s> <urn:x:p> "caf\\u00E9 \\U0001F600" .\n',
    "datatype": b'<urn:x:s> <urn:x:p> "5"^^<http://www.w3.org/2001/XMLSchema#integer> .\n',
    "blank-labels": b"_:a.b-1 <urn:x:p> _:9z .\n_:\xc3\xa9t\xc3\xa9 <urn:x:p> _:a_\xc2\xb7b .\n",
    "iri-uchar": b"<urn:x:caf\\u00E9> <urn:x:p> <urn:x:o> .\n",
    "hash-in-literal": b'<urn:x:s> <urn:x:p> "not # a comment" .\n',
}
EXPECTED_LEXICAL_FORMS = {
    "every-echar": ["\t\b\n\r\f\"'\\"],
    "uchar": ["caf\u00e9 \U0001f600"],
    "hash-in-literal": ["not # a comment"],
}


@pytest.mark.parametrize("body", list(INVALID_BODIES.values()), ids=list(INVALID_BODIES))
def test_should_raise_value_error_when_a_body_breaks_the_n_triples_grammar(body: bytes) -> None:
    with pytest.raises(ValueError):
        parse_ntriples(body)


@pytest.mark.parametrize("name", list(VALID_BODIES))
def test_should_read_every_literal_when_a_body_follows_the_n_triples_grammar(name: str) -> None:
    triples = parse_ntriples(VALID_BODIES[name])
    assert triples
    texts = literal_texts(VALID_BODIES[name])
    if name in EXPECTED_LEXICAL_FORMS:
        assert texts == EXPECTED_LEXICAL_FORMS[name]


@pytest.mark.parametrize("name", list(VALID_BODIES))
def test_should_store_a_body_that_parses_again_when_a_valid_body_is_canonicalised(name: str) -> None:
    canonical = canonical_graph_body("urn:vartari-test:record", VALID_BODIES[name])
    assert canonical_graph_body("urn:vartari-test:record", canonical) == canonical
    for _, _, obj in parse_ntriples(canonical):
        if obj.startswith('"'):
            literal_lexical_form(obj)


def test_should_write_the_canonical_spacing_when_a_body_uses_tabs_and_comments() -> None:
    body = b'<urn:x:s>\t<urn:x:p>  "a b"@en .  # note\r\n'
    assert canonical_graph_body("urn:x:r", body) == b'<urn:x:s> <urn:x:p> "a b"@en .\n'


@pytest.mark.parametrize("kind", [EventKind.ANNOTATION, EventKind.ONTOLOGY_ASSERTION])
@pytest.mark.parametrize("body", list(INVALID_BODIES.values()), ids=list(INVALID_BODIES))
def test_should_refuse_a_graph_body_before_any_ledger_write_when_it_is_not_n_triples(
    store: Store, kind: EventKind, body: bytes
) -> None:
    confirm(store)
    before = store.entries()
    with pytest.raises(StoreError):
        store._append(kind, opaque_iri("invalid-annotation"), body)
    assert store.entries() == before
    assert query_ledger(store.root, "SELECT count(*) FROM content") == [(len(before),)]


def test_should_erase_a_unit_when_malformed_annotation_bodies_were_offered_before(store: Store) -> None:
    act = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SECRET_UNIT_IRI, SECRET_UNIT_BYTES)
    for record_iri, body in (
        (opaque_iri("c1"), BAD_ESCAPE_BODY),
        (opaque_iri("c2"), UNTERMINATED_LITERAL_BODY),
    ):
        with pytest.raises(StoreError):
            store._append(EventKind.ANNOTATION, record_iri, body)
    receipt = store._erase([SECRET_UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
    assert receipt.erased_records == (SECRET_UNIT_IRI,)
    assert store.verify().ok is True
