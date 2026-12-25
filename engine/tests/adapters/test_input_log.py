import json
from pathlib import Path

import pytest

from tests.pi_session import SESSION, at, entry, logged, message, reply, session_file, user, write_log
from vartari.adapters import SourceError, SourceRead
from vartari.adapters.pi import read

QUESTION = user("u1", None, 1, "a question")
ANSWER = reply("a1", "u1", 10, "Shall I set the limit to three?")


def read_with_log(tmp_path: Path, entries: list[dict], lines: list[dict]) -> SourceRead:
    return read(session_file(tmp_path, entries), write_log(tmp_path / "log", lines))


def user_replies(source: SourceRead) -> list[tuple[str, str | None]]:
    return [(unit.text, unit.replies_to) for unit in source.units if unit.channel == "user"]


def test_should_read_an_interactive_input_as_the_words_of_the_user_with_the_text_and_time_of_the_log(
    tmp_path: Path,
) -> None:
    source = read_with_log(tmp_path, [QUESTION], [logged(0, "/skill:review the plan")])
    (unit,) = source.units
    assert (unit.container_id, unit.position, unit.channel) == (SESSION, f"input:1:{at(0)}", "user")
    assert (unit.text, unit.observed_at) == ("/skill:review the plan", at(0))
    assert unit.container_kind == "input-log"
    assert unit.container_hash.startswith("sha256:")
    assert unit.container_hash != source.content_hash
    assert source.unclassified == ("u1",)


@pytest.mark.parametrize("source_name", ["rpc", "extension", "", "Interactive", "a-later-source"])
def test_should_never_read_an_input_of_another_source_as_the_words_of_the_user(
    tmp_path: Path, source_name: str
) -> None:
    source = read_with_log(tmp_path, [QUESTION, ANSWER], [logged(0, "a question", source_name)])
    assert [unit.position for unit in source.units] == ["a1"]
    assert source.unclassified == ("u1",)


def test_should_leave_out_the_inputs_of_another_session(tmp_path: Path) -> None:
    source = read_with_log(tmp_path, [QUESTION], [{**logged(0, "words"), "session": "another-session"}])
    assert source.units == ()


def test_should_leave_out_an_input_without_text(tmp_path: Path) -> None:
    assert read_with_log(tmp_path, [QUESTION], [logged(0, "")]).units == ()


def test_should_read_a_session_without_a_log_file_as_if_no_folder_was_named(tmp_path: Path) -> None:
    path = session_file(tmp_path, [QUESTION, ANSWER])
    assert read(path, tmp_path / "missing") == read(path)


def test_should_link_a_typed_answer_to_the_reply_it_follows(tmp_path: Path) -> None:
    entries = [
        QUESTION,
        ANSWER,
        entry("m1", "a1", 11, "model_change", provider="google", modelId="other"),
        message("s1", "m1", 12, "system", ""),
        user("u2", "s1", 14, "yes"),
    ]
    source = read_with_log(tmp_path, entries, [logged(0, "a question"), logged(13, "yes")])
    assert user_replies(source) == [("a question", None), ("yes", "a1")]


def test_should_compare_times_of_different_offsets(tmp_path: Path) -> None:
    line = {**logged(13, "yes"), "time": "2026-12-25T16:43:13+09:00"}
    source = read_with_log(tmp_path, [QUESTION, ANSWER, user("u2", "a1", 14, "yes")], [line])
    assert user_replies(source) == [("yes", "a1")]


def test_should_link_an_answer_to_the_reply_on_its_own_branch(tmp_path: Path) -> None:
    entries = [
        QUESTION,
        ANSWER,
        user("u2", "a1", 14, "no"),
        reply("a2", "u2", 16, "Then five?"),
        user("u3", "a1", 20, "yes"),
    ]
    source = read_with_log(tmp_path, entries, [logged(13, "no"), logged(19, "yes")])
    assert user_replies(source) == [("no", "a1"), ("yes", "a1")]


def test_should_not_link_an_input_that_arrived_before_the_reply_was_stored(tmp_path: Path) -> None:
    entries = [QUESTION, ANSWER, user("u2", "a1", 14, "queued words")]
    assert user_replies(read_with_log(tmp_path, entries, [logged(5, "queued words")])) == [("queued words", None)]


@pytest.mark.parametrize("other_source", ["interactive", "extension", "rpc"])
def test_should_not_link_an_input_when_another_input_could_be_the_same_message(
    tmp_path: Path, other_source: str
) -> None:
    entries = [QUESTION, ANSWER, user("u2", "a1", 14, "yes")]
    lines = [logged(12, "other", other_source), logged(13, "yes")]
    assert ("yes", None) in user_replies(read_with_log(tmp_path, entries, lines))


def test_should_not_link_an_input_that_follows_a_message_other_than_a_reply(tmp_path: Path) -> None:
    entries = [QUESTION, ANSWER, message("b1", "a1", 11, "bashExecution", None), user("u2", "b1", 14, "yes")]
    assert user_replies(read_with_log(tmp_path, entries, [logged(13, "yes")])) == [("yes", None)]


def test_should_not_link_an_input_that_follows_a_message_of_an_extension(tmp_path: Path) -> None:
    injected = entry("x1", "a1", 11, "custom_message", customType="note", content="Deploy now?", display=True)
    source = read_with_log(tmp_path, [QUESTION, ANSWER, injected, user("u2", "x1", 14, "yes")], [logged(13, "yes")])
    assert user_replies(source) == [("yes", None)]


def test_should_link_an_answer_after_a_compaction_to_the_reply_before_it(tmp_path: Path) -> None:
    compaction = entry("c1", "a1", 11, "compaction", summary="a summary", firstKeptEntryId="a1", tokensBefore=9)
    source = read_with_log(tmp_path, [QUESTION, ANSWER, compaction, user("u2", "c1", 14, "yes")], [logged(13, "yes")])
    assert user_replies(source) == [("yes", "a1")]


def test_should_tell_the_same_line_of_two_logs_apart(tmp_path: Path) -> None:
    first = read_with_log(tmp_path, [QUESTION], [logged(0, "old log")])
    replaced = write_log(tmp_path / "new-log", [logged(9, "new log")])
    second = read(session_file(tmp_path, [QUESTION]), replaced)
    assert first.units[0].position != second.units[0].position


def test_should_not_link_an_input_that_follows_a_reply_that_was_not_saved(tmp_path: Path) -> None:
    entries = [QUESTION, reply("a1", "u1", 10, "I was", "aborted"), user("u2", "a1", 14, "stop")]
    assert user_replies(read_with_log(tmp_path, entries, [logged(13, "stop")])) == [("stop", None)]


def test_should_not_link_an_input_that_no_stored_message_follows(tmp_path: Path) -> None:
    assert user_replies(read_with_log(tmp_path, [QUESTION, ANSWER], [logged(13, "yes")])) == [("yes", None)]


def test_should_end_on_a_file_whose_parents_form_a_loop(tmp_path: Path) -> None:
    entries = [
        entry("m1", "m2", 1, "model_change"),
        entry("m2", "m1", 2, "model_change"),
        user("u1", "m2", 3, "words"),
    ]
    assert user_replies(read_with_log(tmp_path, entries, [logged(2, "words")])) == [("words", None)]


def test_should_ignore_a_last_log_line_that_is_still_being_written(tmp_path: Path) -> None:
    folder = write_log(tmp_path / "log", [logged(0, "words")])
    path = session_file(tmp_path, [QUESTION])
    before = read(path, folder)
    with (folder / f"{SESSION}.jsonl").open("a", encoding="utf-8") as appended:
        appended.write('{"version":1')
    assert read(path, folder) == before


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("{not json", "line 1: not a JSON record"),
        (json.dumps({**logged(0, "words"), "version": 2}), "line 1: the version 2 is not supported"),
        (json.dumps({"session": SESSION}), "line 1: the record lacks 'version'"),
        (json.dumps({**logged(0, "words"), "time": "2026-12-25T07:43:00"}), "line 1: .* has no offset"),
        (json.dumps({**logged(0, "words"), "time": "yesterday"}), "line 1: the time 'yesterday'"),
        (json.dumps({**logged(0, "words"), "text": None}), "line 1: the text None is not a string"),
        (json.dumps({**logged(0, "words"), "source": None}), "line 1: the source None is not a string"),
    ],
)
def test_should_refuse_a_log_line_that_does_not_follow_the_format_and_name_the_log(
    tmp_path: Path, line: str, reason: str
) -> None:
    folder = tmp_path / "log"
    folder.mkdir()
    (folder / f"{SESSION}.jsonl").write_text(f"{line}\n", encoding="utf-8")
    with pytest.raises(SourceError, match=f"input log {SESSION}.jsonl: {reason}"):
        read(session_file(tmp_path, [QUESTION]), folder)


def test_should_refuse_a_stored_message_without_a_time_when_a_log_is_read(tmp_path: Path) -> None:
    question = {name: value for name, value in QUESTION.items() if name != "timestamp"}
    with pytest.raises(SourceError, match="entry u1: the time None"):
        read_with_log(tmp_path, [question], [logged(0, "words")])
