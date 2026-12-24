import re

from tests.acceptance.support import REPOSITORY_DIR

SKILL = REPOSITORY_DIR / "skills/vartari/SKILL.md"
STORE_SECTION = re.compile(r"^## Store\n(?P<body>.*?)(?=^## |\Z)", re.DOTALL | re.MULTILINE)


def store_section() -> str:
    found = STORE_SECTION.search(SKILL.read_text(encoding="utf-8"))
    assert found is not None
    return " ".join(found.group("body").split())


def test_should_state_that_a_command_naming_no_store_is_refused() -> None:
    assert "with neither, every command is refused with a JSON `error` and exit `2`" in store_section()


def test_should_name_no_fallback_store() -> None:
    assert "else `~/.local/share/vartari/dogfood`" not in store_section()
