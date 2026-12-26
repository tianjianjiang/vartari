import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from tests.test_orca_repair import JOURNAL, RECORDS, SESSION, write_journal, write_transcript
from tools.orca_journal_snapshot import main, take_snapshot
from vartari.adapters import claude_code


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "projects", RECORDS)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return write_journal(tmp_path / "agent-session-domain.db", JOURNAL)


@pytest.fixture
def snapshot(tmp_path: Path, transcript: Path, database: Path) -> Path:
    path = tmp_path / "evidence" / "snapshot.json"
    take_snapshot(transcript, database, path)
    return path


def test_should_write_only_the_fields_rule_one_uses_and_no_message_text(snapshot: Path) -> None:
    taken = json.loads(snapshot.read_text(encoding="utf-8"))
    assert set(taken) == {"transcript", "rows"}
    assert set(taken["transcript"]) == {"session_id", "sha256"}
    assert {frozenset(row) for row in taken["rows"]} == {
        frozenset({"message_id", "origin", "source_kind", "typed_by", "record_uuid", "joined_via"})
    }
    assert "synthetic" not in snapshot.read_text(encoding="utf-8")


def test_should_snapshot_only_current_rows_that_join_to_the_transcript(snapshot: Path) -> None:
    rows = json.loads(snapshot.read_text(encoding="utf-8"))["rows"]
    assert sorted(row["message_id"] for row in rows) == sorted(f"m-{n}" for n in range(1, 14))
    joined = {row["record_uuid"]: row["joined_via"] for row in rows}
    assert joined["q-typed"] == "source_uuid"
    assert joined["a-typed"] == "uuid"


def test_should_record_who_orca_says_typed_each_message_and_null_when_it_says_nothing(snapshot: Path) -> None:
    rows = json.loads(snapshot.read_text(encoding="utf-8"))["rows"]
    typed_by = {row["message_id"]: row["typed_by"] for row in rows}
    assert (typed_by["m-1"], typed_by["m-11"], typed_by["m-13"], typed_by["m-12"]) == ("host", "device", "agent", None)


def test_should_record_null_for_a_row_without_an_admission_body(
    tmp_path: Path, transcript: Path, database: Path
) -> None:
    with contextlib.closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("update journal_submission_attempts set admission_body_json = null")
    destination = tmp_path / "no-body.json"
    take_snapshot(transcript, database, destination)
    assert {row["typed_by"] for row in json.loads(destination.read_text(encoding="utf-8"))["rows"]} == {None}


def test_should_record_the_transcript_hash_in_the_snapshot(transcript: Path, snapshot: Path) -> None:
    taken = json.loads(snapshot.read_text(encoding="utf-8"))
    assert taken["transcript"] == {"session_id": SESSION, "sha256": claude_code.read(transcript).content_hash}


def test_should_leave_the_orca_database_unchanged(tmp_path: Path, transcript: Path, database: Path) -> None:
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    take_snapshot(transcript, database, tmp_path / "other.json")
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_should_refuse_to_overwrite_an_existing_snapshot(transcript: Path, database: Path, snapshot: Path) -> None:
    before = snapshot.read_bytes()
    with pytest.raises(FileExistsError):
        take_snapshot(transcript, database, snapshot)
    assert snapshot.read_bytes() == before


def test_should_take_a_snapshot_from_the_command_line(tmp_path: Path, transcript: Path, database: Path) -> None:
    destination = tmp_path / "cli" / "snapshot.json"
    arguments = ["--transcript", str(transcript), "--database", str(database), "--snapshot", str(destination)]
    assert main(arguments) == 0
    assert json.loads(destination.read_text(encoding="utf-8"))["transcript"]["session_id"] == SESSION


def test_should_refuse_from_the_command_line_to_overwrite_a_snapshot(
    transcript: Path, database: Path, snapshot: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = snapshot.read_bytes()
    assert main(["--transcript", str(transcript), "--database", str(database), "--snapshot", str(snapshot)]) == 2
    assert "never overwritten" in capsys.readouterr().err
    assert snapshot.read_bytes() == before


def test_should_refuse_a_missing_database(tmp_path: Path, transcript: Path, capsys: pytest.CaptureFixture[str]) -> None:
    destination = tmp_path / "snapshot.json"
    missing = tmp_path / "missing.db"
    assert main(["--transcript", str(transcript), "--database", str(missing), "--snapshot", str(destination)]) == 2
    assert not destination.exists()
    assert not missing.exists()
