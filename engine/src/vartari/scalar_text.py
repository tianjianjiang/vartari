import re

SURROGATE = re.compile(r"[\ud800-\udfff]")
REPLACEMENT_CHARACTER = "\ufffd"


def scalar_value_text(text: str) -> tuple[str, int]:
    return SURROGATE.subn(REPLACEMENT_CHARACTER, text)
