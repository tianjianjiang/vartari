import re

Triple = tuple[str, str, str]

STATEMENT_END = " ."
IRI_OPEN = "<"
IRI_CLOSE = ">"
BLANK_PREFIX = "_:"
LITERAL_OPEN = '"'
LITERAL_ESCAPE = "\\"
SKOLEM_PATH = "/.well-known/genid/"
MAX_CODE_POINT = 0x10FFFF
SURROGATE_CODE_POINTS = range(0xD800, 0xE000)
HEX = "[0-9A-Fa-f]"
UCHAR = r"\\u" + HEX + "{4}|" + r"\\U" + HEX + "{8}"
ECHAR = r"\\[tbnrf\"'\\]"
IRIREF = r"<(?:[^\x00-\x20<>\"{}|^`\\]|" + UCHAR + ")*>"
PN_CHARS_BASE = (
    "A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02ff\u0370-\u037d\u037f-\u1fff\u200c-\u200d"
    "\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff"
)
PN_CHARS_U = PN_CHARS_BASE + "_:"
PN_CHARS = PN_CHARS_U + r"\-0-9\u00b7\u0300-\u036f\u203f-\u2040"
BLANK_NODE_LABEL = "_:[" + PN_CHARS_U + "0-9](?:[" + PN_CHARS + ".]*[" + PN_CHARS + "])?"
STRING_LITERAL_QUOTE = r'"(?:[^"\\\n\r]|' + ECHAR + "|" + UCHAR + ')*"'
LANGTAG = "@[a-zA-Z]+(?:-[a-zA-Z0-9]+)*"
LITERAL = STRING_LITERAL_QUOTE + r"(?:\^\^" + IRIREF + "|" + LANGTAG + ")?"
SPACE = "[ \t]*"
COMMENT = r"(?:#[^\n\r]*)?"
IRIREF_PATTERN = re.compile(IRIREF)
BLANK_NODE_PATTERN = re.compile(BLANK_NODE_LABEL)
LITERAL_PATTERN = re.compile(LITERAL)
STATEMENT_PATTERN = re.compile(
    SPACE
    + f"({IRIREF}|{BLANK_NODE_LABEL})"
    + SPACE
    + f"({IRIREF})"
    + SPACE
    + f"({IRIREF}|{BLANK_NODE_LABEL}|{LITERAL})"
    + SPACE
    + r"\."
    + SPACE
    + COMMENT
)
EMPTY_LINE_PATTERN = re.compile(SPACE + COMMENT)
LINE_BREAK_PATTERN = re.compile(r"\r\n|\n|\r")
ABSOLUTE_IRI_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
UCHAR_PATTERN = re.compile(r"\\u(" + HEX + "{4})|" + r"\\U(" + HEX + "{8})")
LITERAL_ESCAPE_PATTERN = re.compile(r"\\(?:u(" + HEX + "{4})|U(" + HEX + "{8})|(.))", re.DOTALL)
LITERAL_ECHARS = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f", '"': '"', "'": "'", "\\": "\\"}


def is_iri_term(term: str) -> bool:
    return IRIREF_PATTERN.fullmatch(term) is not None


def is_blank_term(term: str) -> bool:
    return BLANK_NODE_PATTERN.fullmatch(term) is not None


def is_literal(term: str) -> bool:
    return term.startswith(LITERAL_OPEN)


def is_node(term: str) -> bool:
    return is_iri_term(term) or is_blank_term(term)


def node_of(term: str) -> str:
    return iri_value(term) if is_iri_term(term) else term


def term_of(iri: str) -> str:
    return iri if iri.startswith(BLANK_PREFIX) else f"{IRI_OPEN}{iri}{IRI_CLOSE}"


def code_point_of(hex_digits: str) -> str:
    code_point = int(hex_digits, 16)
    if code_point > MAX_CODE_POINT or code_point in SURROGATE_CODE_POINTS:
        raise ValueError(f"not a Unicode scalar value: U+{code_point:X}")
    return chr(code_point)


def unescape_iri_match(match: re.Match[str]) -> str:
    short, long = match.groups()
    return code_point_of(short or long)


def iri_value(term: str) -> str:
    return UCHAR_PATTERN.sub(unescape_iri_match, term[len(IRI_OPEN) : -len(IRI_CLOSE)])


def require_absolute_iri(term: str) -> None:
    if ABSOLUTE_IRI_PATTERN.match(iri_value(term)) is None:
        raise ValueError(f"not an absolute IRI: {term!r}")


def literal_parts(term: str) -> tuple[str, str]:
    position = len(LITERAL_OPEN)
    while position < len(term) and term[position] != LITERAL_OPEN:
        position += 2 if term[position] == LITERAL_ESCAPE else 1
    if position >= len(term):
        raise ValueError(f"not an N-Triples literal: {term!r}")
    return term[len(LITERAL_OPEN) : position], term[position + len(LITERAL_OPEN) :]


def unescape_literal_match(match: re.Match[str]) -> str:
    short, long, echar = match.groups()
    code_point = short or long
    if code_point is not None:
        return code_point_of(code_point)
    if echar not in LITERAL_ECHARS:
        raise ValueError(f"not an N-Triples escape: {LITERAL_ESCAPE}{echar}")
    return LITERAL_ECHARS[echar]


def literal_lexical_form(term: str) -> str:
    lexical, _ = literal_parts(term)
    return LITERAL_ESCAPE_PATTERN.sub(unescape_literal_match, lexical)


def require_valid_term(term: str) -> None:
    if is_iri_term(term):
        require_absolute_iri(term)
    elif is_literal(term):
        literal_lexical_form(term)
        _, suffix = literal_parts(term)
        if suffix.startswith("^^"):
            require_absolute_iri(suffix[len("^^") :])


def parse_line(line: str) -> Triple | None:
    if EMPTY_LINE_PATTERN.fullmatch(line):
        return None
    match = STATEMENT_PATTERN.fullmatch(line)
    if match is None:
        raise ValueError(f"not an N-Triples statement: {line!r}")
    subject, predicate, obj = match.groups()
    for term in (subject, predicate, obj):
        require_valid_term(term)
    return subject, predicate, obj


def parse_ntriples(body: bytes) -> list[Triple]:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("an N-Triples body must be UTF-8") from error
    return [triple for line in LINE_BREAK_PATTERN.split(text) if (triple := parse_line(line)) is not None]


def skolem_iri(record_iri: str, blank_term: str) -> str:
    return f"{record_iri}{SKOLEM_PATH}{blank_term[len(BLANK_PREFIX) :]}"


def skolemised(record_iri: str, term: str) -> str:
    if not is_blank_term(term):
        return term
    skolem = f"{IRI_OPEN}{skolem_iri(record_iri, term)}{IRI_CLOSE}"
    if not is_iri_term(skolem):
        raise ValueError(f"the skolem IRI of {term} under {record_iri!r} is not an N-Triples IRI")
    return skolem


def statement_of(triple: Triple) -> str:
    subject, predicate, obj = triple
    return f"{subject} {predicate} {obj}{STATEMENT_END}"


def literal_texts(body: bytes) -> list[str]:
    return [literal_lexical_form(obj) for _, _, obj in parse_ntriples(body) if is_literal(obj)]


def term_texts(term: str) -> list[str]:
    if is_iri_term(term):
        return [iri_value(term)]
    if is_literal(term):
        _, suffix = literal_parts(term)
        if suffix.startswith("^^"):
            return [literal_lexical_form(term), iri_value(suffix[len("^^") :])]
        return [literal_lexical_form(term), *([suffix] if suffix else [])]
    return [term]


def statement_texts(body: bytes) -> list[str]:
    return [text for triple in parse_ntriples(body) for term in triple for text in term_texts(term)]
