import contextlib
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.pi_session import SESSION, reply, session_file, user
from vartari import cli
from vartari.api import open_store

ENTRIES = [user("u1", None, 1, "a question"), reply("a1", "u1", 2, "The limit is three.")]


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path.resolve()


def run(capsys: pytest.CaptureFixture[str], repository: Path, *arguments: str) -> dict:
    with contextlib.chdir(repository):
        code = cli.main(list(arguments))
    printed = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK, printed
    return printed


def stored_texts(store: Path, records: list[str]) -> list[str]:
    with open_store(store) as opened:
        return [opened.content(opened.record_entry(iri).content_sha256).decode("utf-8") for iri in records]


def test_should_save_the_replies_of_a_pi_session_once_and_report_its_user_messages(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    source = session_file(tmp_path, ENTRIES)
    arguments = ("checkpoint", "--label", "pi", "--source", str(source), "--store", str(store))
    first = run(capsys, repository, *arguments)["ingested"]
    assert stored_texts(store, first["staged"]) == ["The limit is three."]
    assert first["unclassified"] == ["u1"]
    again = run(capsys, repository, *arguments)["ingested"]
    assert (again["staged"], again["unclassified"]) == ([], ["u1"])


def test_should_add_only_the_new_reply_of_a_pi_session_that_grew(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    arguments = ("checkpoint", "--label", "pi", "--store", str(store), "--source")
    run(capsys, repository, *arguments, str(session_file(tmp_path, ENTRIES)))
    grown = [*ENTRIES, user("u2", "a1", 3, "another"), reply("a2", "u2", 4, "Four.")]
    second = run(capsys, repository, *arguments, str(session_file(tmp_path, grown)))
    assert stored_texts(store, second["ingested"]["staged"]) == ["Four."]
    assert [counted["container_identifier"] for counted in second["user_units"]["sessions"]] == [SESSION]


def test_should_replay_the_ingest_of_a_pi_session(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    source = session_file(tmp_path, ENTRIES)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"steps": [{"ingest": source.name, "sha256": digest, "label": "pi"}]}), encoding="utf-8")
    run(capsys, repository, "replay", str(plan), "--store", str(store))
    source_again = ("checkpoint", "--label", "pi", "--source", str(source), "--store", str(store))
    assert run(capsys, repository, *source_again)["ingested"]["staged"] == []
    units = run(
        capsys,
        repository,
        "query",
        "PREFIX om: <https://w3id.org/vartari/ontology#> SELECT ?unit WHERE { ?unit om:channel om:modelChannel }",
        "--store",
        str(store),
    )["units"]
    assert [unit["text"] for unit in units] == ["The limit is three."]
