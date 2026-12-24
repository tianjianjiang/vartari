import hashlib
import json
from pathlib import Path

import pytest

from tests.acceptance.support import copied_ontology
from vartari import cli
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME, RULES_NAME, SHAPES_NAME, tbox_graph

GOOD_LABEL = 'rdfs:label "decides about"@en ;'
BROKEN_LABEL = 'rdfs:label "decides "about"@en ;'
QUERY = "PREFIX om: <https://w3id.org/vartari/ontology#> SELECT ?unit WHERE { ?unit a om:DiscourseUnit . }"
TURTLE = "@prefix om: <https://w3id.org/vartari/ontology#> .\n<urn:uuid:00000000-0000-4000-8000-000000000001> a om:Assertion .\n"
BROKEN_TAIL = '\n<urn:x:broken> <urn:x:p> "a "b" .\n'


def broken_line(path: Path, good: str, bad: str) -> int:
    text = path.read_text(encoding="utf-8")
    assert text.count(good) == 1
    path.write_text(text.replace(good, bad), encoding="utf-8")
    return text[: text.index(good)].count("\n") + 1


def appended_break(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    path.write_text(text + BROKEN_TAIL, encoding="utf-8")
    return text.count("\n") + 2


@pytest.fixture
def broken_development(tmp_path: Path) -> tuple[Path, int]:
    directory = copied_ontology(tmp_path)
    return directory, broken_line(directory / DEVELOPMENT_NAME, GOOD_LABEL, BROKEN_LABEL)


def store_state(store: Path) -> dict[str, str]:
    return {
        str(path.relative_to(store)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(store.rglob("*"))
        if path.is_file()
    }


def staged_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    store = tmp_path / "store"
    assert cli.main(["--store", str(store), "note", "--text", "hello", "--channel", "user", "--session", "s"]) == 0
    capsys.readouterr()
    return store


def answer(capsys: pytest.CaptureFixture[str]) -> dict:
    return json.loads(capsys.readouterr().out)


def expected_error(name: str, line: int) -> dict:
    return {"error": "ontology does not parse", "file": name, "line": line}


@pytest.mark.parametrize(
    "command",
    [
        ["query", QUERY],
        ["validate"],
        ["resume", "--label", "t"],
        ["checkpoint", "--label", "t", "--session", "s"],
    ],
    ids=["query", "validate", "resume", "checkpoint"],
)
def test_should_brake_with_the_file_and_line_when_the_ontology_does_not_parse(
    command: list[str], broken_development: tuple[Path, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory, line = broken_development
    store = staged_store(tmp_path, capsys)
    before = store_state(store)
    status = cli.main(["--store", str(store), *command], open_kernel=lambda: Kernel.open(directory))
    found = answer(capsys)
    assert status == cli.EXIT_BRAKE, found
    assert {key: found.get(key) for key in ("error", "file", "line")} == expected_error(DEVELOPMENT_NAME, line)
    assert store_state(store) == before


@pytest.mark.parametrize("name", [SHAPES_NAME, RULES_NAME])
def test_should_name_the_shapes_or_rules_file_that_does_not_parse(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = copied_ontology(tmp_path)
    line = appended_break(directory / name)
    status = cli.main(["--store", str(tmp_path / "store"), "query", QUERY], open_kernel=lambda: Kernel.open(directory))
    found = answer(capsys)
    assert status == cli.EXIT_BRAKE, found
    assert {key: found.get(key) for key in ("error", "file", "line")} == expected_error(name, line)


@pytest.mark.parametrize("mode", ["annotation", "turtle"])
def test_should_brake_a_note_that_reads_the_ontology_when_it_does_not_parse(
    mode: str,
    broken_development: tuple[Path, int],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, line = broken_development
    monkeypatch.setattr(cli, "tbox_graph", lambda: tbox_graph(directory))
    store = tmp_path / "store"
    source = tmp_path / "note.ttl"
    source.write_text(TURTLE, encoding="utf-8")
    options = (
        ["--annotates", "urn:uuid:00000000-0000-4000-8000-000000000002", "--act", "Inform", "--model", "m"]
        if mode == "annotation"
        else [str(source)]
    )
    status = cli.main(["--store", str(store), "note", *options])
    found = answer(capsys)
    assert status == cli.EXIT_BRAKE, found
    assert {key: found.get(key) for key in ("error", "file", "line")} == expected_error(DEVELOPMENT_NAME, line)


def test_should_still_stage_a_text_note_when_the_ontology_does_not_parse(
    broken_development: tuple[Path, int],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, _ = broken_development
    monkeypatch.setattr(cli, "tbox_graph", lambda: tbox_graph(directory))
    status = cli.main(
        ["--store", str(tmp_path / "store"), "note", "--text", "hi", "--channel", "user", "--session", "s"]
    )
    found = answer(capsys)
    assert status == cli.EXIT_OK, found
    assert len(found["staged"]) == 1
