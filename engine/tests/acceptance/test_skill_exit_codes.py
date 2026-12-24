import re

from tests.acceptance.support import REPOSITORY_DIR
from vartari import cli

SKILL = REPOSITORY_DIR / "skills/vartari/SKILL.md"
EXIT_LINE = re.compile(r"Exit codes: (?P<codes>.*?)\.\n\n", re.DOTALL)


def stated_codes() -> dict[int, str]:
    found = EXIT_LINE.search(SKILL.read_text(encoding="utf-8"))
    assert found is not None
    text = " ".join(found.group("codes").split())
    return {int(code): meaning for code, meaning in re.findall(r"`(\d)` ([^,`]*(?:\([^)]*\))?)", text)}


def test_should_state_every_exit_code_of_the_command_line_in_the_skill() -> None:
    codes = {cli.EXIT_OK, cli.EXIT_NOT_ACCEPTED, cli.EXIT_REFUSED, cli.EXIT_BRAKE}
    assert set(stated_codes()) == codes


def test_should_state_that_an_ontology_parse_failure_is_an_emergency_brake() -> None:
    assert "the ontology does not parse" in stated_codes()[cli.EXIT_BRAKE]


def test_should_tell_the_agent_how_to_act_on_a_parse_brake_naming_file_and_line() -> None:
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "Exit `3`: stop and report; when the output names `file` and `line`, the ontology does not parse" in text
