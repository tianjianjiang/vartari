import re
import unicodedata
import urllib.parse
from collections.abc import Iterable

from vartari.store.chain import EventKind
from vartari.store.ntriples import statement_texts

VERBATIM_QUOTE_MIN_CHARS = 24
VERBATIM_QUOTE_RULE = (
    "a record reproduces an erased layer-1 passage verbatim when one of its texts shares a substring of at least "
    f"{VERBATIM_QUOTE_MIN_CHARS} characters with the erased text after both are percent-decoded, case-folded "
    "under Unicode canonical caseless matching and whitespace-normalised (provisional threshold)"
)
WHITESPACE_RUN = re.compile(r"\s+")
PERCENT_DECODE_ROUNDS = 32


def percent_decode_round(text: str) -> str:
    return urllib.parse.unquote(text, errors="replace")


def percent_decoded(text: str) -> tuple[str, bool]:
    for _ in range(PERCENT_DECODE_ROUNDS):
        decoded = percent_decode_round(text)
        if decoded == text:
            return text, True
        text = decoded
    return text, percent_decode_round(text) == text


def fully_percent_decoded(text: str) -> str:
    decoded = percent_decode_round(text)
    while decoded != text:
        text, decoded = decoded, percent_decode_round(decoded)
    return text


def folded(decoded: str) -> str:
    folded_text = unicodedata.normalize("NFD", decoded).casefold()
    return WHITESPACE_RUN.sub(" ", unicodedata.normalize("NFC", folded_text)).strip()


def normalised(text: str) -> tuple[str, bool]:
    decoded, settled = percent_decoded(text)
    return folded(decoded), settled


def normalise_for_match(text: str) -> str:
    return normalised(text)[0]


def passage_windows(texts: Iterable[str]) -> frozenset[str]:
    width = VERBATIM_QUOTE_MIN_CHARS
    windows: set[str] = set()
    for text in texts:
        normal = folded(fully_percent_decoded(text))
        windows.update(normal[start : start + width] for start in range(len(normal) - width + 1))
    return frozenset(windows)


def shares_window(windows: frozenset[str], text: str) -> bool:
    width = VERBATIM_QUOTE_MIN_CHARS
    normal, settled = normalised(text)
    if not settled:
        return True
    return any(normal[start : start + width] in windows for start in range(len(normal) - width + 1))


def reproduces_passage(source: str, candidate: str) -> bool:
    return shares_window(passage_windows([source]), candidate)


def record_texts(kind: EventKind, body: bytes) -> list[str]:
    if kind is EventKind.LAYER1_UNIT:
        return [body.decode("utf-8")]
    return statement_texts(body)
