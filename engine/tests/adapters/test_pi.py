import json
from pathlib import Path

import pytest

from tests.pi_session import MODEL, SESSION, at, entry, message, reply, session_file, user
from vartari.adapters import SourceError, SourceUnit
from vartari.adapters.pi import read


def test_should_read_a_reply_as_a_model_unit_without_its_thinking(tmp_path: Path) -> None:
    source = read(session_file(tmp_path, [reply("a1", None, 2, "The limit is three.")]))
    assert source.units == (SourceUnit(SESSION, "a1", at(2), "model", "The limit is three.", activity=MODEL),)
    assert (source.source_system, source.container_kind) == ("pi", "session-transcript")
    assert source.directories == ("/work/project",)


def test_should_report_every_user_role_message_as_unclassified_and_never_as_the_words_of_the_user(
    tmp_path: Path,
) -> None:
    entries = [
        user("u1", None, 1, "typed or injected, the file does not say"),
        reply("a1", "u1", 2, "ok"),
        message("u2", "a1", 3, "user", "content given as a string"),
    ]
    source = read(session_file(tmp_path, entries))
    assert [(unit.position, unit.channel) for unit in source.units] == [("a1", "model")]
    assert source.unclassified == ("u1", "u2")


@pytest.mark.parametrize("stop_reason", ["toolUse", "length", "error", "aborted", "pending", "deferred"])
def test_should_leave_out_model_text_that_does_not_end_a_turn(tmp_path: Path, stop_reason: str) -> None:
    source = read(session_file(tmp_path, [reply("a1", None, 2, "Let me look.", stop_reason)]))
    assert (source.units, source.unclassified) == ((), ())


def test_should_leave_out_a_reply_without_text(tmp_path: Path) -> None:
    source = read(session_file(tmp_path, [reply("a1", None, 2, "")]))
    assert (source.units, source.unclassified) == ((), ())


def test_should_read_the_replies_of_every_branch(tmp_path: Path) -> None:
    entries = [
        user("u1", None, 1, "question"),
        reply("a1", "u1", 2, "first answer"),
        user("u2", "a1", 3, "left branch"),
        reply("a2", "u2", 4, "answer on the abandoned branch"),
        user("u3", "a1", 5, "right branch"),
        reply("a3", "u3", 6, "answer on the last branch"),
    ]
    source = read(session_file(tmp_path, entries))
    assert [unit.position for unit in source.units] == ["a1", "a2", "a3"]
    assert source.unclassified == ("u1", "u2", "u3")


def test_should_leave_out_summaries_and_entries_that_are_no_message(tmp_path: Path) -> None:
    entries = [
        entry("m1", None, 1, "model_change", provider="google", modelId=MODEL),
        entry("c1", "m1", 2, "compaction", summary="a summary of older words", firstKeptEntryId="c1", tokensBefore=9),
        entry("b1", "c1", 3, "branch_summary", summary="a summary of a branch", fromId="c1"),
        entry("x1", "b1", 4, "custom", customType="state", data={"text": "extension state"}),
        entry("x2", "x1", 5, "custom_message", customType="note", content="injected context", display=True),
        entry("n1", "x2", 6, "session_info", name="a session name"),
    ]
    source = read(session_file(tmp_path, entries))
    assert (source.units, source.unclassified) == ((), ())


def test_should_leave_out_messages_whose_role_says_that_no_person_wrote_them(tmp_path: Path) -> None:
    entries = [
        message("s1", None, 1, "system", "the system prompt"),
        message("t1", "s1", 2, "toolResult", [{"type": "text", "text": "file text"}], toolName="read"),
        message("c1", "t1", 3, "custom", "injected context", customType="note"),
        message("b1", "c1", 4, "branchSummary", None, summary="a summary"),
        message("d1", "b1", 5, "compactionSummary", None, summary="a summary"),
    ]
    source = read(session_file(tmp_path, entries))
    assert (source.units, source.unclassified) == ((), ())


@pytest.mark.parametrize("role", ["bashExecution", "a-role-of-a-later-version", None, ["user"]])
def test_should_report_a_message_whose_role_does_not_say_who_wrote_it(tmp_path: Path, role: object) -> None:
    source = read(session_file(tmp_path, [message("b1", None, 1, role, None, command="ls", output="README.md")]))
    assert (source.units, source.unclassified) == ((), ("b1",))


def test_should_ignore_a_last_line_that_is_still_being_written(tmp_path: Path) -> None:
    path = session_file(tmp_path, [reply("a1", None, 2, "done")])
    before = read(path)
    with path.open("a", encoding="utf-8") as appended:
        appended.write('{"type":"message","id":"a2"')
    assert read(path) == before


def without(record: dict, key: str) -> dict:
    return {name: value for name, value in record.items() if name != key}


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{not json", "line 2: not a JSON record"),
        ("[1, 2]", "line 2: not a JSON object"),
        (json.dumps(without(reply("a1", None, 2, "text"), "id")), "line 2: the record lacks 'id'"),
        (json.dumps(without(user("u1", None, 2, "text"), "id")), "line 2: the record lacks 'id'"),
        (json.dumps(without(reply("a1", None, 2, "text"), "timestamp")), "line 2: the record lacks 'timestamp'"),
        (json.dumps({**reply("a1", None, 2, "text"), "timestamp": "today"}), "line 2: the time 'today'"),
        (json.dumps(reply("a1", None, 2, 5)), "line 2: a text block holds no string"),
    ],
)
def test_should_refuse_a_complete_line_that_is_not_a_readable_entry(tmp_path: Path, line: str, message: str) -> None:
    path = session_file(tmp_path, [])
    with path.open("a", encoding="utf-8") as appended:
        appended.write(f"{line}\n")
    with pytest.raises(SourceError, match=message):
        read(path)


def test_should_refuse_a_session_header_without_an_id(tmp_path: Path) -> None:
    path = tmp_path / "pi-session.jsonl"
    path.write_text('{"type":"session","version":3}\n', encoding="utf-8")
    with pytest.raises(SourceError, match="line 1: the session header lacks 'id'"):
        read(path)


def test_should_refuse_a_file_whose_header_is_still_being_written(tmp_path: Path) -> None:
    path = tmp_path / "pi-session.jsonl"
    path.write_text(json.dumps({"type": "session", "id": SESSION}), encoding="utf-8")
    with pytest.raises(SourceError, match="the session header is not a complete line"):
        read(path)
