import time

import pytest

from vartari.store.quotes import (
    PERCENT_DECODE_ROUNDS,
    VERBATIM_QUOTE_MIN_CHARS,
    normalise_for_match,
    passage_windows,
    reproduces_passage,
    shares_window,
)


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


def test_should_decode_a_megabyte_of_nested_percent_encoding_in_under_a_second() -> None:
    nested = "%" + "25" * 500_000 + "41"
    started = time.monotonic()
    shares_window(passage_windows(["an unrelated erased passage of some length"]), nested)
    assert time.monotonic() - started < 1.0
