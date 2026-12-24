import time
import unicodedata

import pytest

from tests.store.support import (
    ANNOTATION_IRI,
    USER_IRI,
    confirm,
    files_under,
    opaque_iri,
    query_index,
)
from vartari.hashing import sha256_hex
from vartari.store.chain import ErasureReason, EventKind
from vartari.store.quotes import (
    PERCENT_DECODE_ROUNDS,
    VERBATIM_QUOTE_MIN_CHARS,
    normalise_for_match,
    passage_windows,
    reproduces_passage,
    shares_window,
)
from vartari.store.states import RecordState
from vartari.store.store import Store

QUOTE_NEEDLE = "zqxquoteneedle8812"
QUOTED_SENTENCE = f"secret is {QUOTE_NEEDLE} ok"
SOURCE_IRI = opaque_iri("unit-source")
QUOTING_UNIT_IRI = opaque_iri("unit-quoting")
UNRELATED_UNIT_IRI = opaque_iri("unit-unrelated")
SOURCE_BYTES = f"The user wrote: {QUOTED_SENTENCE}, and nothing else.".encode()
CONTROL_PASSAGE = "control passage 23 char"
CONTROL_SOURCE_BYTES = f"Before {CONTROL_PASSAGE} after.".encode()
CONTROL_NEEDLE = "zqxcontrolneedle4471"


def annotation_body(literal: str) -> bytes:
    return f'<{ANNOTATION_IRI}> <urn:vartari-test:quotes> "{literal}" .\n'.encode()


ESCAPED_SENTENCE_IRI = "urn:vartari-test:secret\\u0020is\\u0020zqxquoteneedle8812\\u0020ok"


@pytest.mark.parametrize(
    "body",
    [
        f"<{ANNOTATION_IRI}> <urn:vartari-test:quotes> <{ESCAPED_SENTENCE_IRI}> .\n",
        f'<{ANNOTATION_IRI}> <urn:vartari-test:quotes> "x"^^<{ESCAPED_SENTENCE_IRI}> .\n',
        f"<{ESCAPED_SENTENCE_IRI}> <urn:vartari-test:quotes> <{ANNOTATION_IRI}> .\n",
    ],
    ids=["object-iri", "datatype-iri", "subject-iri"],
)
def test_should_erase_an_annotation_with_its_source_when_an_iri_spells_the_erased_passage(
    store: Store, body: str
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, body.encode(), refs=(SOURCE_IRI,))
    assert needle_holders(store, QUOTE_NEEDLE)
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.erased_records == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))
    assert needle_holders(store, QUOTE_NEEDLE) == []
    assert store.verify().ok is True


def needle_holders(store: Store, needle: str) -> list[str]:
    return [path.name for path in files_under(store.root) if needle.encode() in path.read_bytes()]


@pytest.mark.parametrize(
    "literal",
    [QUOTED_SENTENCE, "secret is\\n   zqxquoteneedle8812 ok", "secret\\u0020is zqxquoteneedle8812 ok"],
    ids=["plain", "escaped-newline-and-spaces", "escaped-space"],
)
def test_should_erase_an_annotation_with_its_source_when_the_annotation_quotes_the_erased_passage(
    store: Store, literal: str
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    annotation = store._append(EventKind.ANNOTATION, ANNOTATION_IRI, annotation_body(literal), refs=(SOURCE_IRI,))
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.erased_records == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))
    assert set(receipt.entry.erased) == {sha256_hex(SOURCE_BYTES), annotation.content_sha256}
    assert store.state(ANNOTATION_IRI).state is RecordState.ERASED
    assert store.content(str(annotation.content_sha256)) is None
    assert store.state(confirmation).state is RecordState.PENDING
    assert store.verify().ok is True


def test_should_leave_no_byte_of_the_quoted_sentence_in_the_files_of_the_store_when_its_unit_is_erased(
    store: Store,
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, annotation_body(QUOTED_SENTENCE), refs=(SOURCE_IRI,))
    assert query_index(store.root, "SELECT o FROM triples WHERE record_iri = ?", (ANNOTATION_IRI,)) == [
        (f'"{QUOTED_SENTENCE}"',)
    ]
    assert needle_holders(store, QUOTED_SENTENCE)
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert query_index(store.root, "SELECT COUNT(*) FROM triples WHERE record_iri = ?", (ANNOTATION_IRI,)) == [(0,)]
    assert needle_holders(store, QUOTED_SENTENCE) == []
    assert needle_holders(store, QUOTE_NEEDLE) == []


def test_should_erase_another_unit_when_it_reproduces_the_erased_passage(store: Store) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    store._append(EventKind.LAYER1_UNIT, QUOTING_UNIT_IRI, f"Repeating it: {QUOTED_SENTENCE}!".encode())
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.erased_records == tuple(sorted((SOURCE_IRI, QUOTING_UNIT_IRI)))
    assert needle_holders(store, QUOTE_NEEDLE) == []


def test_should_keep_a_record_when_it_shares_only_a_23_character_substring(store: Store) -> None:
    assert len(CONTROL_PASSAGE) == VERBATIM_QUOTE_MIN_CHARS - 1
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, CONTROL_SOURCE_BYTES)
    store._append(
        EventKind.ANNOTATION, ANNOTATION_IRI, annotation_body(f"[{CONTROL_PASSAGE}] {CONTROL_NEEDLE}"), refs=()
    )
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.erased_records == (SOURCE_IRI,)
    assert store.state(ANNOTATION_IRI).state is RecordState.PENDING
    assert needle_holders(store, CONTROL_NEEDLE)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("x" * VERBATIM_QUOTE_MIN_CHARS, True),
        ("x" * (VERBATIM_QUOTE_MIN_CHARS - 1), False),
        (" ".join("x" * VERBATIM_QUOTE_MIN_CHARS), False),
    ],
)
def test_should_match_only_shared_substrings_of_the_minimum_length_when_passages_are_compared(
    text: str, expected: bool
) -> None:
    assert reproduces_passage("y" + "x" * 40 + "y", text) is expected


def test_should_collapse_whitespace_runs_when_text_is_normalised() -> None:
    assert normalise_for_match("  a\n\t b  c ") == "a b c"


PERCENT_ENCODED_IRI = f"urn:vartari-test:{QUOTED_SENTENCE.replace(' ', '%20')}"
DOUBLE_PERCENT_ENCODED_IRI = f"urn:vartari-test:{QUOTED_SENTENCE.replace(' ', '%2520')}"
ACCENTED_SENTENCE = "cr\u00e8me br\u00fbl\u00e9e zqxaccentneedle3391 ok"
CASE_CONTROL_PASSAGE = "Control Passage 23 Char"


def erased_with_source(store: Store, source: bytes, annotation: bytes) -> tuple[str, ...]:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, source)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, annotation, refs=(SOURCE_IRI,))
    return store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI).erased_records


@pytest.mark.parametrize(
    "iri", [PERCENT_ENCODED_IRI, DOUBLE_PERCENT_ENCODED_IRI], ids=["percent-encoded", "double-percent-encoded"]
)
def test_should_erase_an_annotation_with_its_source_when_an_iri_percent_encodes_the_erased_passage(
    store: Store, iri: str
) -> None:
    annotation = f"<{ANNOTATION_IRI}> <urn:vartari-test:quotes> <{iri}> .\n".encode()
    assert erased_with_source(store, SOURCE_BYTES, annotation) == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))
    assert needle_holders(store, iri) == []
    assert store.verify().ok is True


def test_should_erase_an_annotation_with_its_source_when_a_literal_repeats_the_passage_in_upper_case(
    store: Store,
) -> None:
    annotation = annotation_body(QUOTED_SENTENCE.upper())
    assert erased_with_source(store, SOURCE_BYTES, annotation) == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))
    assert needle_holders(store, QUOTE_NEEDLE.upper()) == []


def test_should_erase_an_annotation_with_its_source_when_the_passage_is_stored_in_nfd_and_quoted_in_nfc(
    store: Store,
) -> None:
    source = f"The user wrote: {unicodedata.normalize('NFD', ACCENTED_SENTENCE)}.".encode()
    annotation = annotation_body(unicodedata.normalize("NFC", ACCENTED_SENTENCE))
    assert source.decode() != f"The user wrote: {ACCENTED_SENTENCE}."
    assert erased_with_source(store, source, annotation) == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))


def test_should_keep_a_record_when_it_shares_only_23_characters_after_normalisation(store: Store) -> None:
    assert len(normalise_for_match(CASE_CONTROL_PASSAGE)) == VERBATIM_QUOTE_MIN_CHARS - 1
    annotation = annotation_body(f"[{CASE_CONTROL_PASSAGE.upper()}] {CONTROL_NEEDLE}")
    assert erased_with_source(store, CONTROL_SOURCE_BYTES, annotation) == (SOURCE_IRI,)
    assert store.state(ANNOTATION_IRI).state is RecordState.PENDING
    assert needle_holders(store, CONTROL_NEEDLE)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("My%20API%20Key%2541", "my api keya"),
        ("%2541", "a"),
        ("%" + "25" * 15 + "41", "a"),
        ("Stra\u00dfe", "strasse"),
        ("STRASSE", "strasse"),
        ("\u0130", "i\u0307"),
        ("CAF\u00c9", "caf\u00e9"),
        ("cafe\u0301", "caf\u00e9"),
        ("a%0A%09b", "a b"),
        ("100% sure", "100% sure"),
    ],
    ids=[
        "percent-then-case",
        "double-percent",
        "sixteen-fold-percent",
        "sharp-s",
        "upper-ss",
        "dotted-capital-i",
        "nfc-upper",
        "nfd",
        "encoded-whitespace",
        "lone-percent",
    ],
)
def test_should_decode_percent_then_fold_case_then_collapse_whitespace_when_text_is_normalised(
    text: str, expected: str
) -> None:
    assert normalise_for_match(text) == expected


def test_should_count_a_text_as_reproducing_the_passage_when_its_percent_encoding_exceeds_the_decode_bound() -> None:
    nested = "%" + "25" * (PERCENT_DECODE_ROUNDS + 1) + "41"
    assert shares_window(passage_windows(["an unrelated erased passage of some length"]), nested)


def encoded_past_the_decode_bound(text: str) -> str:
    return "".join("%" + "25" * (PERCENT_DECODE_ROUNDS + 1) + f"{ord(c):02X}" for c in text)


def test_should_take_the_windows_of_the_fully_decoded_source_when_the_source_exceeds_the_decode_bound() -> None:
    passage = "the erased passage is quite long here"
    assert passage_windows([encoded_past_the_decode_bound(passage)]) == passage_windows([passage])


def test_should_keep_an_unrelated_text_when_the_source_exceeds_the_decode_bound() -> None:
    windows = passage_windows([encoded_past_the_decode_bound("the erased passage is quite long here")])
    assert not shares_window(windows, "a different sentence that shares no window at all")


def test_should_erase_a_unit_and_only_its_quoting_records_when_the_unit_exceeds_the_decode_bound(
    store: Store,
) -> None:
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, encoded_past_the_decode_bound(SOURCE_BYTES.decode()).encode())
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, annotation_body(QUOTED_SENTENCE), refs=(SOURCE_IRI,))
    store._append(EventKind.LAYER1_UNIT, UNRELATED_UNIT_IRI, CONTROL_SOURCE_BYTES)
    receipt = store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert receipt.erased_records == tuple(sorted((ANNOTATION_IRI, SOURCE_IRI)))
    assert store.state(UNRELATED_UNIT_IRI).state is RecordState.PENDING
    assert store.state(confirmation).state is RecordState.PENDING
    assert needle_holders(store, QUOTE_NEEDLE) == []
    assert store.verify().ok is True


def test_should_decode_a_megabyte_of_nested_percent_encoding_in_under_a_second() -> None:
    nested = "%" + "25" * 500_000 + "41"
    started = time.monotonic()
    shares_window(passage_windows(["an unrelated erased passage of some length"]), nested)
    assert time.monotonic() - started < 1.0


def test_should_leave_no_byte_of_the_percent_encoded_passage_in_any_file_when_its_unit_is_erased(
    store: Store,
) -> None:
    annotation = f"<{ANNOTATION_IRI}> <urn:vartari-test:quotes> <{PERCENT_ENCODED_IRI}> .\n".encode()
    confirmation = confirm(store)
    store._append(EventKind.LAYER1_UNIT, SOURCE_IRI, SOURCE_BYTES)
    store._append(EventKind.ANNOTATION, ANNOTATION_IRI, annotation, refs=(SOURCE_IRI,))
    assert needle_holders(store, PERCENT_ENCODED_IRI)
    store._erase([SOURCE_IRI], ErasureReason.PRIVACY, confirmation, USER_IRI)
    assert query_index(store.root, "SELECT COUNT(*) FROM triples WHERE record_iri = ?", (ANNOTATION_IRI,)) == [(0,)]
    assert needle_holders(store, PERCENT_ENCODED_IRI) == []
    assert needle_holders(store, QUOTE_NEEDLE) == []
