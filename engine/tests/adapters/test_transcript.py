import json
import os
from pathlib import Path

import pytest

from tests.pi_session import reply, session_file
from vartari.adapters import SourceError
from vartari.adapters.transcript import read

CLAUDE_CODE_RECORD = {
    "type": "assistant",
    "sessionId": "session-1",
    "uuid": "m1",
    "timestamp": "2026-11-05T10:00:00.000Z",
    "message": {"stop_reason": "end_turn", "content": "a reply"},
}


def test_should_recognise_a_pi_session_by_its_header_whatever_the_path_says(tmp_path: Path) -> None:
    folder = tmp_path / ".claude" / "projects"
    folder.mkdir(parents=True)
    assert read(session_file(folder, [reply("a1", None, 1, "a reply")])).source_system == "pi"


def test_should_read_a_file_without_a_pi_header_as_a_claude_code_transcript_whatever_the_path_says(
    tmp_path: Path,
) -> None:
    folder = tmp_path / ".pi" / "agent" / "sessions"
    folder.mkdir(parents=True)
    path = folder / "session.jsonl"
    path.write_text(f"{json.dumps(CLAUDE_CODE_RECORD)}\n", encoding="utf-8")
    source = read(path)
    assert source.source_system == "claude-code"
    assert [unit.position for unit in source.units] == ["m1"]


def test_should_not_take_a_later_record_for_the_header(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    header = {"type": "session", "id": "session-1"}
    path.write_text(f"{json.dumps(CLAUDE_CODE_RECORD)}\n{json.dumps(header)}\n", encoding="utf-8")
    assert read(path).source_system == "claude-code"


@pytest.mark.parametrize("line", ["{not json", "[1, 2]"])
def test_should_refuse_a_first_line_that_is_not_a_record(tmp_path: Path, line: str) -> None:
    path = tmp_path / "session.jsonl"
    path.write_text(f"{line}\n", encoding="utf-8")
    with pytest.raises(SourceError, match="line 1: not a JSON"):
        read(path)


def piped(content: bytes) -> Path:
    reader, writer = os.pipe()
    os.write(writer, content)
    os.close(writer)
    return Path(f"/dev/fd/{reader}")


def test_should_read_a_whole_transcript_from_a_pipe(tmp_path: Path) -> None:
    pi_file = session_file(tmp_path, [reply("a1", None, 1, "a reply")])
    claude_code_lines = f"{json.dumps(CLAUDE_CODE_RECORD)}\n".encode()
    assert [unit.position for unit in read(piped(claude_code_lines)).units] == ["m1"]
    assert read(piped(pi_file.read_bytes())) == read(pi_file)


def test_should_recognise_a_pi_session_after_a_blank_line(tmp_path: Path) -> None:
    path = session_file(tmp_path, [reply("a1", None, 1, "a reply")])
    path.write_text("\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert [unit.position for unit in read(path).units] == ["a1"]
