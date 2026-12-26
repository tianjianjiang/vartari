import contextlib
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.pi_session import SESSION, logged, reply, session_file, user, write_log
from vartari import cli
from vartari.api import open_store
from vartari.kernel.tbox import AS, OM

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


def test_should_replay_the_ingest_of_a_pi_session_with_its_input_log(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    monkeypatch.setenv("VARTARI_INPUT_LOG", str(write_log(tmp_path / "log", [logged(0, "a question")])))
    source = session_file(tmp_path, ENTRIES)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"steps": [{"ingest": source.name, "sha256": digest, "label": "pi"}]}), encoding="utf-8")
    run(capsys, repository, "replay", str(plan), "--store", str(store))
    source_again = ("checkpoint", "--label", "pi", "--source", str(source), "--store", str(store))
    assert run(capsys, repository, *source_again)["ingested"]["staged"] == []
    assert [unit["text"] for unit in queried(capsys, repository, store, "?unit om:channel om:modelChannel")] == [
        "The limit is three."
    ]
    assert [unit["text"] for unit in queried(capsys, repository, store, "?unit om:channel om:userChannel")] == [
        "a question"
    ]


def test_should_replace_an_unpaired_surrogate_of_a_pi_reply_and_of_a_logged_input(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    typed = logged(0, "typed \ude00 \U0001f600")
    monkeypatch.setenv("VARTARI_INPUT_LOG", str(write_log(tmp_path / "log", [typed])))
    source = session_file(tmp_path, [ENTRIES[0], reply("a1", "u1", 2, "reply \ud83d")])
    arguments = ("checkpoint", "--label", "pi", "--source", str(source), "--store", str(store))
    ingested = run(capsys, repository, *arguments)["ingested"]
    assert stored_texts(store, ingested["staged"]) == ["reply \ufffd", "typed \ufffd \U0001f600"]
    assert ingested["replaced"] == [
        {"position": position, "record": record, "code_points": 1}
        for position, record in zip(["a1", f"input:1:{typed['time']}"], ingested["staged"], strict=True)
    ]


def queried(capsys: pytest.CaptureFixture[str], repository: Path, store: Path, pattern: str) -> list[dict]:
    query = f"PREFIX om: <{OM}> PREFIX as: <{AS}> SELECT ?unit WHERE {{ {pattern} }}"
    return run(capsys, repository, "query", query, "--store", str(store))["units"]


def test_should_save_a_typed_answer_as_the_words_of_the_user_and_link_it_to_the_reply(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    source = session_file(tmp_path, [*ENTRIES, user("u2", "a1", 5, "yes"), user("u3", "u2", 7, "injected")])
    lines = [logged(0, "a question"), logged(4, "yes"), logged(6, "injected", "extension")]
    monkeypatch.setenv("VARTARI_INPUT_LOG", str(write_log(tmp_path / "log", lines)))
    arguments = ("checkpoint", "--label", "pi", "--source", str(source), "--store", str(store))
    first = run(capsys, repository, *arguments)
    assert stored_texts(store, first["ingested"]["staged"]) == ["The limit is three.", "a question", "yes"]
    assert first["ingested"]["unclassified"] == ["u1", "u2", "u3"]
    users = queried(capsys, repository, store, "?unit om:channel om:userChannel ; om:form om:typedForm")
    assert sorted(unit["text"] for unit in users) == ["a question", "yes"]
    logged_units = '?unit om:sourceCoordinates/om:container/om:containerKind "input-log"'
    assert len(queried(capsys, repository, store, logged_units)) == 2
    linked = "?unit as:inReplyTo ?reply . ?reply om:channel om:modelChannel"
    assert [unit["text"] for unit in queried(capsys, repository, store, linked)] == ["yes"]
    assert run(capsys, repository, "validate", "--store", str(store))["conforms"] is True
    assert run(capsys, repository, *arguments)["ingested"]["staged"] == []
    with (tmp_path / "log" / f"{SESSION}.jsonl").open("a", encoding="utf-8") as appended:
        appended.write(json.dumps(logged(8, "one more")) + "\n")
    grown = run(capsys, repository, *arguments)["ingested"]["staged"]
    assert stored_texts(store, grown) == ["one more"]


def test_should_save_no_words_of_the_user_when_no_log_folder_is_named(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(tmp_path / "log", [logged(0, "a question")])
    arguments = ("--source", str(session_file(tmp_path, ENTRIES)), "--store", str(tmp_path / "store"))
    ingested = run(capsys, repository, "checkpoint", "--label", "pi", *arguments)["ingested"]
    assert stored_texts(tmp_path / "store", ingested["staged"]) == ["The limit is three."]
